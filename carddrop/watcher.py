"""Cross-platform SD card / removable media watcher for Windows and macOS."""

from __future__ import annotations

import ctypes
import platform
import string
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from carddrop import APP_NAME, LICENSE_SUMMARY, __version__
from carddrop.autostart import (
    clear_current_watcher_pid,
    get_log_file,
    register_current_watcher_pid,
    send_os_notification,
)
from carddrop.ingest import run_ingest


@dataclass(frozen=True)
class MountedVolume:
    path: Path
    label: str
    is_removable: bool


def _list_windows_volumes() -> list[MountedVolume]:
    """List mounted Windows drive letters with volume label and removable flag."""
    kernel32 = ctypes.windll.kernel32
    DRIVE_REMOVABLE = 2
    DRIVE_FIXED = 3

    volumes: list[MountedVolume] = []
    bitmask = kernel32.GetLogicalDrives()
    for idx, letter in enumerate(string.ascii_uppercase):
        if not (bitmask & (1 << idx)):
            continue
        root = f"{letter}:\\"
        dtype = kernel32.GetDriveTypeW(root)
        if dtype not in (DRIVE_REMOVABLE, DRIVE_FIXED):
            continue
        # Never treat system drive C: as an SD card
        if letter.upper() == "C":
            continue

        vol_buf = ctypes.create_unicode_buffer(261)
        fs_buf = ctypes.create_unicode_buffer(261)
        ok = kernel32.GetVolumeInformationW(
            root, vol_buf, 261, None, None, None, fs_buf, 261
        )
        # Empty card reader slots or unmounted/disappearing drives fail GetVolumeInformationW
        if not ok:
            continue
        label = vol_buf.value or f"Drive_{letter}"
        p = Path(root)
        try:
            exists = p.exists()
        except OSError:
            continue
        if exists:
            volumes.append(
                MountedVolume(path=p, label=label, is_removable=(dtype == DRIVE_REMOVABLE))
            )
    return volumes


def _list_macos_volumes(ignored_names: set[str]) -> list[MountedVolume]:
    """List mounted volumes under /Volumes on macOS."""
    vol_root = Path("/Volumes")
    if not vol_root.exists():
        return []
    volumes: list[MountedVolume] = []
    for entry in sorted(vol_root.iterdir()):
        if entry.name.startswith(".") or entry.name in ignored_names:
            continue
        if entry.is_dir() and not entry.is_symlink():
            volumes.append(MountedVolume(path=entry, label=entry.name, is_removable=True))
    return volumes


def _list_linux_volumes(ignored_names: set[str]) -> list[MountedVolume]:
    """Fallback volume discovery on Linux (/media and /run/media)."""
    volumes: list[MountedVolume] = []
    for base in (Path("/media"), Path("/run/media")):
        if not base.exists():
            continue
        for sub in base.rglob("*"):
            if sub.is_dir() and sub.parent in (base, *(base.iterdir())) and sub.name not in ignored_names:
                volumes.append(MountedVolume(path=sub, label=sub.name, is_removable=True))
    return volumes


def list_candidate_volumes(config: dict[str, Any]) -> list[MountedVolume]:
    """Return currently mounted external/removable volumes on the active OS."""
    w_cfg = config.get("watcher", {})
    ignored = set(w_cfg.get("ignored_volume_names", []))
    sys_name = platform.system()
    if sys_name == "Windows":
        return [v for v in _list_windows_volumes() if v.label not in ignored]
    if sys_name == "Darwin":
        return _list_macos_volumes(ignored)
    return _list_linux_volumes(ignored)


def _path_overlaps_configured_root(vol_path: Path, raw_root: str) -> bool:
    """Return True if vol_path is the same as, a parent of, or inside raw_root."""
    root_str = str(raw_root or "").strip()
    if not root_str:
        return False
    try:
        vol_res = vol_path.expanduser().resolve()
        target_res = Path(root_str).expanduser().resolve()
        return (
            vol_res == target_res
            or target_res.is_relative_to(vol_res)
            or vol_res.is_relative_to(target_res)
        )
    except (OSError, ValueError):
        return False


def looks_like_camera_card(vol: MountedVolume, config: dict[str, Any]) -> bool:
    """Check whether a newly mounted volume contains camera folders and is not a destination/backup drive."""
    if _path_overlaps_configured_root(vol.path, str(config.get("destination_root", ""))):
        return False
    if _path_overlaps_configured_root(vol.path, str(config.get("backup_root", ""))):
        return False

    w_cfg = config.get("watcher", {})
    default_hints = [
        "DCIM",
        "PRIVATE",
        "AVCHD",
        "MP_ROOT",
        "M4ROOT",
        "XDROOT",
        "CLIP",
        "CANONMSC",
        "SONY",
    ]
    hints = {h.upper() for h in w_cfg.get("camera_folder_hints", default_hints)}
    require_hints = bool(w_cfg.get("require_camera_folders", True))

    try:
        top_names = {entry.name.upper() for entry in vol.path.iterdir()}
    except OSError:
        return False

    has_camera_dir = bool(top_names & hints)
    if require_hints:
        return has_camera_dir
    return vol.is_removable or has_camera_dir


def watch_sd_cards(
    config: dict[str, Any],
    dry_run: bool = False,
    use_gui: bool = True,
    launch_apps: bool = True,
    scan_existing_on_start: bool = False,
    background: bool = False,
) -> None:
    """Continuously watch for newly inserted SD cards and trigger CardDrop ingest."""
    if not register_current_watcher_pid():
        msg = "[Watcher] Another CardDrop watcher is already running. Exiting duplicate instance."
        print(msg)
        return

    log_fh = None
    if background:
        log_path = get_log_file()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_fh = log_path.open("a", encoding="utf-8", buffering=1)

    def log(msg: str) -> None:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{stamp}] {msg}" if background else msg
        if log_fh is not None:
            log_fh.write(line + "\n")
            log_fh.flush()
        else:
            print(line, flush=True)

    w_cfg = config.get("watcher", {})
    poll_interval = float(w_cfg.get("poll_interval_seconds", 2.0))
    settle_delay = float(w_cfg.get("settle_delay_seconds", 2.0))

    log("=" * 68)
    log(f" {APP_NAME} v{__version__}  |  SD Card Watcher ({platform.system()})")
    log(f" {LICENSE_SUMMARY}")
    log("=" * 68)
    log(f" Destination: {config.get('destination_root')}")
    log(f" Mode:        {config.get('lightroom', {}).get('mode', 'folders_only')}")
    if dry_run:
        log(" [DRY-RUN MODE: No files will be copied or launched]")
    log("Waiting for an SD card or camera media drive... (Press Ctrl+C to stop)")

    initial_volumes = list_candidate_volumes(config)
    seen_paths: set[Path] = {v.path for v in initial_volumes}

    def _process_volume(vol: MountedVolume) -> None:
        send_os_notification(
            f"{APP_NAME}: SD Card Detected",
            f"Scanning {vol.label} and checking your calendar...",
        )
        try:
            res = run_ingest(
                vol.path,
                config,
                dry_run=dry_run,
                use_gui=use_gui,
                launch_apps=launch_apps,
                log_fn=log,
            )
            if res.jobs:
                copied = sum(j.copied_count for j in res.jobs)
                skipped = sum(j.skipped_count for j in res.jobs)
                names = ", ".join(j.job_name for j in res.jobs[:3])
                if len(res.jobs) > 3:
                    names += f" +{len(res.jobs) - 3} more"
                send_os_notification(
                    f"{APP_NAME}: Ingest Complete",
                    f"{len(res.jobs)} shoot(s) ({copied} copied, {skipped} skipped): {names}",
                )
            else:
                send_os_notification(
                    f"{APP_NAME}: No Media Found",
                    f"No photos or videos found on {vol.label}.",
                )
        except Exception as exc:
            log(f"[Watcher] Ingest error for {vol.path}: {exc}")
            send_os_notification(
                f"{APP_NAME}: Ingest Error",
                f"Check log ({get_log_file().name}): {exc}",
            )

    try:
        if scan_existing_on_start:
            for vol in initial_volumes:
                if looks_like_camera_card(vol, config):
                    log(f"[Watcher] Existing camera card found: {vol.label} ({vol.path})")
                    _process_volume(vol)

        while True:
            try:
                current_vols = list_candidate_volumes(config)
                current_paths = {v.path for v in current_vols}

                # Detect ejected cards so re-inserting the same card triggers cleanly next time
                removed = seen_paths - current_paths
                for r in removed:
                    log(f"[Watcher] Drive disconnected: {r}")
                    seen_paths.discard(r)

                # Detect newly mounted drives
                for vol in current_vols:
                    if vol.path in seen_paths:
                        continue
                    seen_paths.add(vol.path)

                    if not looks_like_camera_card(vol, config):
                        log(f"[Watcher] Ignored non-camera drive: {vol.label} ({vol.path})")
                        continue

                    log(f"[Watcher] SD card detected: {vol.label} ({vol.path})")
                    log(f"[Watcher] Waiting {settle_delay:.0f}s for mount to settle...")
                    time.sleep(settle_delay)
                    _process_volume(vol)
                    log("Waiting for next SD card...")
            except OSError as exc:
                log(f"[Watcher] Transient drive poll error (retrying): {exc}")

            time.sleep(poll_interval)
    except KeyboardInterrupt:
        log("[Watcher] Stopped cleanly.")
    finally:
        clear_current_watcher_pid()
        if log_fh is not None:
            log_fh.close()
