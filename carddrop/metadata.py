"""Zero-dependency photo & video capture timestamp extraction + media classification.

Supports:
- JPEG EXIF (DateTimeOriginal / DateTimeDigitized / DateTime)
- TIFF-based RAW formats: CR2, ARW, NEF, NRW, DNG, ORF, RW2, PEF, SRW, TIF/TIFF
- Fuji RAF embedded JPEG EXIF
- Canon CR3 (ISOBMFF moov/uuid CMT1 & CMT2 EXIF + mvhd fallback)
- MP4 / MOV / M4V / HEIC (QuickTime/ISOBMFF com.apple.quicktime.creationdate & mvhd)
- Optional automatic exiftool acceleration when installed on PATH
- Safe fallback to filesystem modification time
"""

from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

PHOTO_RAW_EXTENSIONS = {
    ".cr2",
    ".cr3",
    ".arw",
    ".nef",
    ".nrw",
    ".dng",
    ".raf",
    ".orf",
    ".rw2",
    ".pef",
    ".srw",
    ".iiq",
    ".3fr",
    ".fff",
    ".erf",
    ".sr2",
    ".srf",
    ".raw",
}

PHOTO_JPG_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".heic",
    ".heif",
    ".hif",
    ".tif",
    ".tiff",
    ".png",
    ".webp",
}

VIDEO_EXTENSIONS = {
    ".mp4",
    ".mov",
    ".m4v",
    ".mxf",
    ".mts",
    ".m2ts",
    ".avi",
    ".mkv",
    ".braw",
    ".r3d",
    ".insv",
    ".lrv",
}

AUDIO_EXTENSIONS = {
    ".wav",
    ".mp3",
    ".aac",
    ".m4a",
    ".flac",
    ".aif",
    ".aiff",
}

SIDECAR_EXTENSIONS = {
    ".xmp",
    ".xml",
    ".thm",
    ".lrf",
    ".srt",
    ".pp3",
    ".cos",
    ".aae",
    ".cpi",
}

ALL_PRIMARY_MEDIA_EXTENSIONS = (
    PHOTO_RAW_EXTENSIONS | PHOTO_JPG_EXTENSIONS | VIDEO_EXTENSIONS | AUDIO_EXTENSIONS
)

# QuickTime epoch is 1904-01-01 00:00:00 UTC
_QT_EPOCH = datetime(1904, 1, 1, tzinfo=timezone.utc)
_EXIF_DATE_RE = re.compile(r"(\d{4})[:\-](\d{2})[:\-](\d{2})[ T](\d{2}):(\d{2}):(\d{2})")
_ISO_DATE_RE = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(Z|[+\-]\d{2}:?\d{2})?"
)


@dataclass
class MediaFile:
    """Represents a single discovered media file and its paired sidecars."""

    path: Path
    media_type: str  # "photo_raw" | "photo_jpg" | "video" | "audio"
    captured_at: datetime  # local naive datetime
    timestamp_source: str  # "exif" | "quicktime" | "exiftool" | "mtime"
    size_bytes: int
    sidecars: list[Path]


def classify_extension(path: Path) -> str | None:
    """Return media category for a file extension, or None if unsupported."""
    ext = path.suffix.lower()
    if ext in PHOTO_RAW_EXTENSIONS:
        return "photo_raw"
    if ext in PHOTO_JPG_EXTENSIONS:
        return "photo_jpg"
    if ext in VIDEO_EXTENSIONS:
        return "video"
    if ext in AUDIO_EXTENSIONS:
        return "audio"
    return None


def _parse_exif_datetime_str(text: str) -> datetime | None:
    m = _EXIF_DATE_RE.search(text)
    if not m:
        return None
    try:
        year, month, day, hour, minute, second = (int(g) for g in m.groups())
        if year < 1990 or year > 2100:
            return None
        return datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None


def _parse_iso_datetime_to_local(text: str) -> datetime | None:
    m = _ISO_DATE_RE.search(text)
    if not m:
        return None
    try:
        year, month, day, hour, minute, second = (int(g) for g in m.groups()[:6])
        tz_str = m.group(7)
        if year < 1990 or year > 2100:
            return None
        dt = datetime(year, month, day, hour, minute, second)
        if not tz_str:
            return dt
        if tz_str == "Z":
            return dt.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
        tz_clean = tz_str.replace(":", "")
        sign = 1 if tz_clean[0] == "+" else -1
        tz_hours = int(tz_clean[1:3])
        tz_mins = int(tz_clean[3:5])
        tz = timezone(timedelta(minutes=sign * (tz_hours * 60 + tz_mins)))
        return dt.replace(tzinfo=tz).astimezone().replace(tzinfo=None)
    except ValueError:
        return None


def _read_tiff_datetime(data: bytes, base_offset: int = 0) -> datetime | None:
    """Parse EXIF DateTimeOriginal / DateTimeDigitized / DateTime from a TIFF byte buffer."""
    if len(data) < base_offset + 8:
        return None

    byte_order = data[base_offset : base_offset + 2]
    if byte_order == b"II":
        endian = "<"
    elif byte_order == b"MM":
        endian = ">"
    else:
        return None

    magic = struct.unpack_from(endian + "H", data, base_offset + 2)[0]
    # Standard TIFF = 42 (0x002A), Olympus ORF = 0x4F52 ('RO'), Panasonic RW2 = 0x0055
    if magic not in (42, 0x4F52, 0x0055):
        return None

    ifd0_rel = struct.unpack_from(endian + "I", data, base_offset + 4)[0]
    ifd0_offset = base_offset + ifd0_rel

    def read_ifd(offset: int) -> dict[int, bytes | int]:
        results: dict[int, bytes | int] = {}
        if offset < base_offset or offset + 2 > len(data):
            return results
        try:
            count = struct.unpack_from(endian + "H", data, offset)[0]
        except struct.error:
            return results
        if count > 512:
            return results

        pos = offset + 2
        for _ in range(count):
            if pos + 12 > len(data):
                break
            tag, field_type, num_values, value_or_offset = struct.unpack_from(
                endian + "HHII", data, pos
            )
            pos += 12

            # ExifIFD pointer (0x8769)
            if tag == 0x8769:
                results[tag] = value_or_offset
            # Date tags: 0x9003 DateTimeOriginal, 0x9004 DateTimeDigitized, 0x0132 DateTime
            elif tag in (0x9003, 0x9004, 0x0132) and field_type == 2 and 10 <= num_values <= 64:
                str_offset = base_offset + value_or_offset
                if base_offset <= str_offset and str_offset + num_values <= len(data):
                    raw_str = data[str_offset : str_offset + num_values]
                    results[tag] = raw_str
        return results

    ifd0 = read_ifd(ifd0_offset)
    exif_ifd: dict[int, bytes | int] = {}
    if 0x8769 in ifd0 and isinstance(ifd0[0x8769], int):
        exif_ifd = read_ifd(base_offset + ifd0[0x8769])

    for tag in (0x9003, 0x9004, 0x0132):
        val = exif_ifd.get(tag) or ifd0.get(tag)
        if isinstance(val, bytes):
            dt = _parse_exif_datetime_str(val.decode("ascii", errors="ignore"))
            if dt:
                return dt
    return None


def _extract_jpeg_exif_from_bytes(buf: bytes) -> datetime | None:
    """Locate APP1 Exif segment inside a JPEG header buffer and parse capture time."""
    if not buf.startswith(b"\xff\xd8"):
        return None
    pos = 2
    length = len(buf)
    while pos + 4 <= length:
        if buf[pos] != 0xFF:
            break
        while pos < length and buf[pos] == 0xFF:
            pos += 1
        if pos >= length:
            break
        marker = buf[pos]
        pos += 1
        if marker in (0xD9, 0xDA):  # EOI or Start of Scan
            break
        if pos + 2 > length:
            break
        seg_len = struct.unpack_from(">H", buf, pos)[0]
        if seg_len < 2 or pos + seg_len > length:
            break
        if marker == 0xE1:  # APP1
            seg_data = buf[pos + 2 : pos + seg_len]
            if seg_data.startswith(b"Exif\x00\x00"):
                dt = _read_tiff_datetime(seg_data, 6)
                if dt:
                    return dt
        pos += seg_len
    return None


def _extract_raf_datetime(path: Path) -> datetime | None:
    """Extract capture timestamp from Fujifilm RAF embedded JPEG preview."""
    with path.open("rb") as fh:
        header = fh.read(160)
        if not header.startswith(b"FUJIFILMCCD-RAW"):
            return None
        jpeg_offset = struct.unpack_from(">I", header, 84)[0]
        jpeg_len = struct.unpack_from(">I", header, 88)[0]
        if jpeg_offset <= 0 or jpeg_len <= 0:
            return None
        fh.seek(jpeg_offset)
        buf = fh.read(min(jpeg_len, 256 * 1024))
    return _extract_jpeg_exif_from_bytes(buf)


def _iter_isobmff_boxes(data: bytes, start: int, end: int) -> Iterable[tuple[bytes, int, int]]:
    """Yield (box_type, payload_start, box_end) for ISOBMFF / QuickTime boxes."""
    pos = start
    while pos + 8 <= end:
        size, btype = struct.unpack_from(">I4s", data, pos)
        hdr = 8
        if size == 1:
            if pos + 16 > end:
                break
            size = struct.unpack_from(">Q", data, pos + 8)[0]
            hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr or pos + size > end:
            break
        yield btype, pos + hdr, pos + size
        pos += size


def _extract_isobmff_datetime(path: Path) -> tuple[datetime | None, str]:
    """Extract capture time from MP4, MOV, M4V, CR3, or HEIC via QuickTime/ISOBMFF atoms."""
    file_size = path.stat().st_size
    with path.open("rb") as fh:
        pos = 0
        moov_data: bytes | None = None
        meta_data: bytes | None = None

        while pos + 8 <= file_size:
            fh.seek(pos)
            hdr = fh.read(16)
            if len(hdr) < 8:
                break
            size, btype = struct.unpack_from(">I4s", hdr, 0)
            hdr_len = 8
            if size == 1 and len(hdr) >= 16:
                size = struct.unpack_from(">Q", hdr, 8)[0]
                hdr_len = 16
            elif size == 0:
                size = file_size - pos
            if size < hdr_len:
                break

            # Cap box read to 12 MB for safety (moov metadata is usually < 2 MB)
            if btype == b"moov" and size <= 12 * 1024 * 1024:
                fh.seek(pos + hdr_len)
                moov_data = fh.read(size - hdr_len)
                break
            if btype == b"meta" and size <= 4 * 1024 * 1024:
                fh.seek(pos + hdr_len)
                meta_data = fh.read(size - hdr_len)

            pos += size

    # 1. Check Canon CR3 CMT2/CMT1 EXIF blocks or QuickTime creationdate strings inside moov
    if moov_data:
        # Look for Canon CR3 embedded TIFF blocks (CMT2 holds ExifIFD with DateTimeOriginal)
        for marker in (b"CMT2", b"CMT1"):
            idx = moov_data.find(marker)
            if idx != -1 and idx + 12 < len(moov_data):
                dt = _read_tiff_datetime(moov_data, idx + 4)
                if dt:
                    return dt, "exif"

        # Look for Apple/Sony QuickTime ISO creationdate string (contains local timezone!)
        qt_key = moov_data.find(b"creationdate")
        if qt_key != -1:
            snippet = moov_data[qt_key : qt_key + 256].decode("latin-1", errors="ignore")
            dt = _parse_iso_datetime_to_local(snippet)
            if dt:
                return dt, "quicktime"

        # Standard MP4/MOV movie header (mvhd) creation time (UTC seconds since 1904)
        for btype, pstart, pend in _iter_isobmff_boxes(moov_data, 0, len(moov_data)):
            if btype == b"mvhd" and pstart + 12 <= pend:
                version = moov_data[pstart]
                if version == 0 and pstart + 8 <= pend:
                    created_secs = struct.unpack_from(">I", moov_data, pstart + 4)[0]
                elif version == 1 and pstart + 12 <= pend:
                    created_secs = struct.unpack_from(">Q", moov_data, pstart + 4)[0]
                else:
                    created_secs = 0
                if created_secs > 2_000_000_000:  # sanity check (> year 1967)
                    utc_dt = _QT_EPOCH + timedelta(seconds=created_secs)
                    local_dt = utc_dt.astimezone().replace(tzinfo=None)
                    if 1995 <= local_dt.year <= 2100:
                        return local_dt, "quicktime"

    # 2. Check HEIC/HEIF meta box for embedded Exif\x00\x00
    if meta_data:
        exif_idx = meta_data.find(b"Exif\x00\x00")
        if exif_idx != -1:
            dt = _read_tiff_datetime(meta_data, exif_idx + 6)
            if dt:
                return dt, "exif"

    return None, "none"


def extract_capture_timestamp(path: Path) -> tuple[datetime, str]:
    """Return (local naive datetime, source_label) for any supported photo or video."""
    ext = path.suffix.lower()
    try:
        if ext in (".jpg", ".jpeg"):
            with path.open("rb") as fh:
                buf = fh.read(256 * 1024)
            dt = _extract_jpeg_exif_from_bytes(buf)
            if dt:
                return dt, "exif"

        elif ext == ".raf":
            dt = _extract_raf_datetime(path)
            if dt:
                return dt, "exif"

        elif ext in (".cr3", ".mp4", ".mov", ".m4v", ".heic", ".heif", ".hif"):
            dt, src = _extract_isobmff_datetime(path)
            if dt:
                return dt, src

        elif ext in (
            ".cr2",
            ".arw",
            ".nef",
            ".nrw",
            ".dng",
            ".orf",
            ".rw2",
            ".pef",
            ".srw",
            ".tif",
            ".tiff",
            ".sr2",
            ".srf",
        ):
            with path.open("rb") as fh:
                buf = fh.read(512 * 1024)
            dt = _read_tiff_datetime(buf, 0)
            if dt:
                return dt, "exif"
    except OSError:
        pass

    # Safe fallback: file modification timestamp in local time
    mtime = datetime.fromtimestamp(path.stat().st_mtime)
    return mtime, "mtime"


def _batch_exiftool_timestamps(paths: list[Path]) -> dict[Path, datetime]:
    """Optional fast batch metadata extraction if exiftool is installed on PATH."""
    exiftool = shutil.which("exiftool")
    if not exiftool or not paths:
        return {}

    cmd = [
        exiftool,
        "-j",
        "-n",
        "-DateTimeOriginal",
        "-CreateDate",
        "-MediaCreateDate",
        "-TrackCreateDate",
        "-CreationDate",
    ] + [str(p) for p in paths]

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if proc.returncode not in (0, 1) or not proc.stdout.strip():
            return {}
        records = json.loads(proc.stdout)
    except Exception:
        return {}

    results: dict[Path, datetime] = {}
    for rec in records:
        src = rec.get("SourceFile")
        if not src:
            continue
        p = Path(src).resolve()
        for field in (
            "DateTimeOriginal",
            "CreationDate",
            "CreateDate",
            "MediaCreateDate",
            "TrackCreateDate",
        ):
            raw_val = rec.get(field)
            if isinstance(raw_val, str):
                dt = _parse_iso_datetime_to_local(raw_val) or _parse_exif_datetime_str(raw_val)
                if dt:
                    results[p] = dt
                    break
    return results


def scan_media_source(
    source_root: Path,
    ignore_hidden: bool = True,
    min_file_bytes: int = 1024,
) -> list[MediaFile]:
    """Recursively scan an SD card or folder for photos, videos, audio, and sidecars."""
    source_root = source_root.resolve()
    primary_paths: list[Path] = []
    sidecars_by_key: dict[tuple[Path, str], list[Path]] = {}

    for dirpath, dirnames, filenames in os.walk(source_root):
        if ignore_hidden:
            dirnames[:] = [
                d
                for d in dirnames
                if not d.startswith(".")
                and d not in ("System Volume Information", "$RECYCLE.BIN", ".Trashes", ".Spotlight-V100")
            ]

        dir_path_obj = Path(dirpath)
        for fname in filenames:
            if ignore_hidden and (fname.startswith(".") or fname.startswith("._")):
                continue
            fpath = dir_path_obj / fname
            ext = fpath.suffix.lower()

            if ext in SIDECAR_EXTENSIONS:
                key = (dir_path_obj, fpath.stem.lower())
                sidecars_by_key.setdefault(key, []).append(fpath)
                continue

            mtype = classify_extension(fpath)
            if not mtype:
                continue

            try:
                size = fpath.stat().st_size
            except OSError:
                continue
            if size < min_file_bytes:
                continue
            primary_paths.append(fpath)

    # Optionally accelerate large scans with exiftool if present
    exiftool_map = _batch_exiftool_timestamps(primary_paths) if len(primary_paths) >= 1 else {}

    media_files: list[MediaFile] = []
    for fpath in sorted(primary_paths):
        resolved = fpath.resolve()
        mtype = classify_extension(fpath) or "photo_jpg"
        size = fpath.stat().st_size

        if resolved in exiftool_map:
            captured_at = exiftool_map[resolved]
            src_label = "exiftool"
        else:
            captured_at, src_label = extract_capture_timestamp(fpath)

        # Pair companion sidecars (matching stem in same folder)
        stem_key = (fpath.parent, fpath.stem.lower())
        paired = list(sidecars_by_key.get(stem_key, []))
        # Also catch Sony/Canon sidecars like IMG_0001.CR3.xmp
        full_key = (fpath.parent, fpath.name.lower())
        for sc in sidecars_by_key.get(full_key, []):
            if sc not in paired:
                paired.append(sc)

        media_files.append(
            MediaFile(
                path=fpath,
                media_type=mtype,
                captured_at=captured_at,
                timestamp_source=src_label,
                size_bytes=size,
                sidecars=paired,
            )
        )

    media_files.sort(key=lambda m: (m.captured_at, str(m.path)))
    return media_files
