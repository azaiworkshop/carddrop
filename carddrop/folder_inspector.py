"""Inspect an existing photographer shoot folder to mirror their exact folder structure."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from carddrop.metadata import (
    AUDIO_EXTENSIONS,
    PHOTO_JPG_EXTENSIONS,
    PHOTO_RAW_EXTENSIONS,
    VIDEO_EXTENSIONS,
)

_YEAR_RE = re.compile(r"^20\d{2}$")
_DATE_PREFIX_PATTERNS = [
    (re.compile(r"^(20\d{2}-\d{2}-\d{2})([ _\-]+)(.+)$"), "%Y-%m-%d"),
    (re.compile(r"^(20\d{2}_\d{2}_\d{2})([ _\-]+)(.+)$"), "%Y_%m_%d"),
    (re.compile(r"^(20\d{2}\d{2}\d{2})([ _\-]+)(.+)$"), "%Y%m%d"),
    (re.compile(r"^(\d{2}-\d{2}-20\d{2})([ _\-]+)(.+)$"), "%m-%d-%Y"),
]


def _detect_name_style(sample_name: str) -> str:
    if "_" in sample_name and " " not in sample_name:
        return "underscores"
    if "-" in sample_name and " " not in sample_name:
        return "hyphens"
    return "spaces"


def inspect_existing_folder(sample_path: str | Path) -> dict[str, Any]:
    """Inspect a photographer's existing shoot folder or shoots root and infer config settings.

    Accepts either:
    - A single job folder (e.g., D:/Shoots/2026/2026-12-01_123_Main_St)
    - A shoots root containing year/job folders (e.g., D:/Shoots)

    Returns a dictionary of inferred config fields plus a human-readable summary & tree preview.
    """
    target = Path(sample_path).expanduser().resolve()
    if not target.exists() or not target.is_dir():
        raise FileNotFoundError(f"Folder does not exist: {target}")

    # Determine if user passed a single job folder or a parent shoots root
    child_dirs = sorted(
        [d for d in target.iterdir() if d.is_dir() and not d.name.startswith(".")]
    )
    job_folder = target
    destination_root = target.parent
    has_year_parent = bool(_YEAR_RE.match(target.parent.name))

    # Check if target itself is a root containing year folders (e.g. 2025, 2026)
    year_children = [d for d in child_dirs if _YEAR_RE.match(d.name)]
    if year_children:
        latest_year = sorted(year_children)[-1]
        year_jobs = sorted(
            [d for d in latest_year.iterdir() if d.is_dir() and not d.name.startswith(".")]
        )
        if year_jobs:
            destination_root = target
            job_folder = year_jobs[-1]
            has_year_parent = True
    elif has_year_parent:
        destination_root = target.parent.parent

    # Detect date format and job folder template from job_folder.name
    date_format = "%Y-%m-%d"
    job_name_style = "spaces"
    folder_pattern = "{date}_{job_name}"

    matched_date = False
    for regex, fmt in _DATE_PREFIX_PATTERNS:
        m = regex.match(job_folder.name)
        if m:
            matched_date = True
            date_format = fmt
            sep = m.group(2)
            name_part = m.group(3)
            job_name_style = _detect_name_style(name_part)
            folder_pattern = f"{{date}}{sep}{{job_name}}"
            break

    if not matched_date:
        job_name_style = _detect_name_style(job_folder.name)
        folder_pattern = "{date} - {job_name}"

    job_folder_template = f"{{year}}/{folder_pattern}" if has_year_parent else folder_pattern

    # Inspect subfolders inside the job folder to detect media routing & empty folders
    raw_hits: dict[str, int] = {}
    jpg_hits: dict[str, int] = {}
    vid_hits: dict[str, int] = {}
    aud_hits: dict[str, int] = {}
    lrcat_subfolders: list[str] = []
    all_subfolders: list[str] = []

    for dirpath, dirnames, filenames in os.walk(job_folder):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        rel = Path(dirpath).relative_to(job_folder)
        rel_str = "" if str(rel) == "." else rel.as_posix()
        if rel_str:
            all_subfolders.append(rel_str)

        for fname in filenames:
            ext = Path(fname).suffix.lower()
            if ext == ".lrcat":
                lrcat_subfolders.append(rel_str)
            elif ext in PHOTO_RAW_EXTENSIONS:
                raw_hits[rel_str] = raw_hits.get(rel_str, 0) + 1
            elif ext in PHOTO_JPG_EXTENSIONS:
                jpg_hits[rel_str] = jpg_hits.get(rel_str, 0) + 1
            elif ext in VIDEO_EXTENSIONS:
                vid_hits[rel_str] = vid_hits.get(rel_str, 0) + 1
            elif ext in AUDIO_EXTENSIONS:
                aud_hits[rel_str] = aud_hits.get(rel_str, 0) + 1

    # Heuristic fallback by folder name when folders are empty
    def _guess_by_name(keywords: tuple[str, ...], default: str) -> str:
        for sf in all_subfolders:
            lower = sf.lower()
            if any(k in lower for k in keywords):
                return sf
        return default

    photo_raw_dir = (
        max(raw_hits, key=raw_hits.get)
        if raw_hits
        else _guess_by_name(("raw", "photo", "stills", "images", "dng"), "01_Photos/RAW")
    )
    photo_jpg_dir = (
        max(jpg_hits, key=jpg_hits.get)
        if jpg_hits
        else _guess_by_name(("jpg", "jpeg", "select", "photo", "stills"), photo_raw_dir)
    )
    video_dir = (
        max(vid_hits, key=vid_hits.get)
        if vid_hits
        else _guess_by_name(("video", "footage", "clips", "mov", "mp4", "b-roll"), "02_Video")
    )
    audio_dir = (
        max(aud_hits, key=aud_hits.get)
        if aud_hits
        else _guess_by_name(("audio", "sound", "wav", "mic"), "03_Audio")
    )

    used_dirs = {photo_raw_dir, photo_jpg_dir, video_dir, audio_dir}
    extra_empty = [
        sf
        for sf in all_subfolders
        if sf not in used_dirs and not any(u.startswith(sf + "/") for u in used_dirs)
    ]

    lr_mode = "lightroom_per_job" if lrcat_subfolders else "folders_only"
    per_job_lr_sub = lrcat_subfolders[0] if lrcat_subfolders else "00_Lightroom"

    tree_lines = [f"{job_folder.name}/"]
    for sf in all_subfolders[:25]:
        depth = sf.count("/")
        indent = "  " * (depth + 1)
        tree_lines.append(f"{indent}{sf.split('/')[-1]}/")

    return {
        "inspected_job_folder": str(job_folder),
        "destination_root": str(destination_root),
        "job_folder_template": job_folder_template,
        "date_format": date_format,
        "job_name_style": job_name_style,
        "media_routing": {
            "photo_raw": photo_raw_dir,
            "photo_jpg": photo_jpg_dir,
            "video": video_dir,
            "audio": audio_dir,
            "sidecar": "same_as_parent",
        },
        "extra_empty_folders": extra_empty,
        "detected_lightroom_mode": lr_mode,
        "per_job_catalog_subfolder": per_job_lr_sub,
        "tree_preview": "\n".join(tree_lines),
    }
