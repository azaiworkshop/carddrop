"""Core CardDrop ingest pipeline:
SD card scan -> EXIF/video timestamp read -> calendar match -> unmatched shoot prompt
-> safe verified copy (+ optional backup) -> manifest -> Lightroom / folder handoff."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from carddrop.calendar_sync import ShootGroup, load_calendar_events, match_media_to_shoots
from carddrop.config import render_job_folder
from carddrop.lightroom import (
    launch_lightroom_catalog,
    open_folder_in_os,
    prepare_lightroom_handoff,
    resolve_develop_preset,
)
from carddrop.metadata import MediaFile, scan_media_source
from carddrop.prompts_ui import (
    format_time_range,
    prompt_unmatched_shoot_name,
    show_multi_catalog_launcher,
)


@dataclass
class IngestJobSummary:
    job_name: str
    shoot_date: str
    job_folder: Path
    backup_folder: Path | None
    matched_calendar_title: str | None
    copied_count: int = 0
    skipped_count: int = 0
    sidecar_count: int = 0
    photo_count: int = 0
    video_count: int = 0
    audio_count: int = 0
    develop_preset: str = ""
    copied_media_paths: list[Path] = field(default_factory=list)


@dataclass
class IngestResult:
    source_path: Path
    total_files_found: int
    jobs: list[IngestJobSummary] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    lightroom_report: dict[str, Any] = field(default_factory=dict)


def _sha256_file(path: Path) -> str:
    """Compute the SHA-256 hex digest of a file in chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _files_match(src: Path, dest: Path) -> bool:
    """Return True only when src and dest have identical byte size and SHA-256 hash."""
    try:
        if src.stat().st_size != dest.stat().st_size:
            return False
        return _sha256_file(src) == _sha256_file(dest)
    except OSError:
        return False


def _resolve_unique_dest(dest: Path, src: Path, skip_existing: bool) -> tuple[Path, bool]:
    """Find a collision-safe destination path.

    Returns (candidate_path, is_exact_duplicate).
    If a different file already exists at dest (e.g. A-cam and B-cam both produced IMG_7384.MP4),
    appends _2, _3, ... so existing footage is never overwritten.
    """
    n = 1
    while True:
        candidate = dest if n == 1 else dest.with_name(f"{dest.stem}_{n}{dest.suffix}")
        if not candidate.exists():
            return candidate, False
        if skip_existing and _files_match(src, candidate):
            return candidate, True
        n += 1


def _sidecar_dest_name(sidecar_name: str, src_stem: str, actual_dest_stem: str) -> str:
    """Pair companion sidecars with a renamed clip (e.g. IMG_7384.xmp -> IMG_7384_2.xmp)."""
    if actual_dest_stem == src_stem:
        return sidecar_name
    if sidecar_name.startswith(src_stem):
        return f"{actual_dest_stem}{sidecar_name[len(src_stem):]}"
    return f"{actual_dest_stem}_{sidecar_name}"


def _safe_copy_file(
    src: Path,
    dest: Path,
    verify_size: bool = True,
    skip_existing: bool = True,
    dry_run: bool = False,
) -> tuple[str, Path]:
    """Copy a single file safely without touching the source or overwriting different files.

    Returns ('copied' | 'skipped', actual_dest_path).
    """
    src_size = src.stat().st_size
    actual_dest, is_duplicate = _resolve_unique_dest(dest, src, skip_existing=skip_existing)
    if is_duplicate:
        return "skipped", actual_dest

    if dry_run:
        return "copied", actual_dest

    actual_dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, actual_dest)
    if verify_size and actual_dest.stat().st_size != src_size:
        raise IOError(f"Size verification failed after copying {src} -> {actual_dest}")
    return "copied", actual_dest


def _resolve_media_dest_dir(job_folder: Path, media_type: str, routing: dict[str, Any]) -> Path:
    rel = str(routing.get(media_type, "")).strip()
    if not rel or rel == ".":
        return job_folder
    return job_folder.joinpath(*[p for p in rel.replace("\\", "/").split("/") if p])


def _scaffold_extra_folders(job_folder: Path, config: dict[str, Any], dry_run: bool) -> None:
    if dry_run:
        return
    job_folder.mkdir(parents=True, exist_ok=True)
    for rel in config.get("extra_empty_folders", []):
        rel_str = str(rel).strip()
        if rel_str:
            job_folder.joinpath(*[p for p in rel_str.replace("\\", "/").split("/") if p]).mkdir(
                parents=True, exist_ok=True
            )
    vid_cfg = config.get("video_editor", {})
    if vid_cfg.get("enabled") and vid_cfg.get("project_subfolder"):
        sub = str(vid_cfg["project_subfolder"]).strip()
        job_folder.joinpath(*[p for p in sub.replace("\\", "/").split("/") if p]).mkdir(
            parents=True, exist_ok=True
        )


def _write_job_manifest(
    job_folder: Path,
    source_path: Path,
    group: ShootGroup,
    summary: IngestJobSummary,
) -> None:
    manifest = {
        "tool": "CardDrop",
        "ingested_at": datetime.now().isoformat(),
        "source_path": str(source_path),
        "job_name": summary.job_name,
        "shoot_date": summary.shoot_date,
        "capture_start": group.start_time.isoformat(),
        "capture_end": group.end_time.isoformat(),
        "matched_calendar_event": group.matched_event.title if group.matched_event else None,
        "counts": {
            "photos": summary.photo_count,
            "videos": summary.video_count,
            "audio": summary.audio_count,
            "copied": summary.copied_count,
            "skipped_existing": summary.skipped_count,
            "sidecars": summary.sidecar_count,
        },
        "develop_preset": summary.develop_preset,
    }
    mpath = job_folder / "ingest_manifest.json"
    with mpath.open("w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)
        fh.write("\n")


def _run_post_ingest_hook(job_folder: Path, summary: IngestJobSummary, config: dict[str, Any]) -> str | None:
    """Optional Phase 2 video/custom post-ingest command hook."""
    vid_cfg = config.get("video_editor", {})
    cmd_template = str(vid_cfg.get("post_ingest_command", "")).strip()
    if not vid_cfg.get("enabled") or not cmd_template:
        return None
    cmd = cmd_template.format(
        job_folder=str(job_folder),
        job_name=summary.job_name,
        shoot_date=summary.shoot_date,
    )
    try:
        subprocess.Popen(cmd, shell=True)
        return None
    except Exception as exc:
        return f"Post-ingest hook failed: {exc}"


def run_ingest(
    source_path: str | Path,
    config: dict[str, Any],
    dry_run: bool = False,
    use_gui: bool = True,
    launch_apps: bool = True,
    extra_ics_files: list[Path] | None = None,
    log_fn=print,
) -> IngestResult:
    """Run the complete CardDrop ingest workflow for a mounted SD card or source folder."""
    src = Path(source_path).expanduser().resolve()
    if not src.exists():
        raise FileNotFoundError(f"Source path not found: {src}")

    copy_cfg = config.get("copy", {})
    log_fn(f"\n[CardDrop] Scanning media in: {src}")
    media_files: list[MediaFile] = scan_media_source(
        src,
        ignore_hidden=bool(copy_cfg.get("ignore_hidden_files", True)),
        min_file_bytes=int(copy_cfg.get("min_file_bytes", 1024)),
    )

    result = IngestResult(source_path=src, total_files_found=len(media_files))
    if not media_files:
        log_fn("[CardDrop] No photo, video, or audio files found on this source.")
        return result

    shoot_dates = {mf.captured_at.date() for mf in media_files}
    log_fn(
        f"[CardDrop] Found {len(media_files)} media file(s) across "
        f"{len(shoot_dates)} date(s): {', '.join(str(d) for d in sorted(shoot_dates))}"
    )

    # Fetch calendar events for discovered shoot dates
    events, cal_warnings = load_calendar_events(config, shoot_dates, extra_ics_files=extra_ics_files)
    result.warnings.extend(cal_warnings)
    for w in cal_warnings:
        log_fn(f"[CardDrop] Warning: {w}")

    log_fn(f"[CardDrop] Loaded {len(events)} calendar event(s) for shoot date window.")

    # Match files to calendar jobs and cluster unmatched media
    groups = match_media_to_shoots(media_files, events, config)

    routing = config.get("media_routing", {})
    backup_root_raw = str(config.get("backup_root", "")).strip()
    verify_size = bool(copy_cfg.get("verify_size", True))
    skip_existing = bool(copy_cfg.get("skip_existing", True))
    prompt_unmatched = bool(config.get("unmatched", {}).get("prompt_user", True))
    lr_cfg = config.get("lightroom", {})

    lr_jobs_payload: list[dict[str, Any]] = []

    for group in groups:
        chosen_name = group.job_name
        if group.is_unmatched and prompt_unmatched:
            time_span = format_time_range(group.start_time, group.end_time)
            user_name, action = prompt_unmatched_shoot_name(
                shoot_date_str=group.shoot_date.isoformat(),
                time_range_str=time_span,
                photo_count=group.photo_count,
                video_count=group.video_count,
                audio_count=group.audio_count,
                default_name=group.job_name,
                use_gui=use_gui,
            )
            if action == "skip" or user_name is None:
                log_fn(f"[CardDrop] Skipped unmatched group from {group.shoot_date} ({time_span}).")
                continue
            chosen_name = user_name

        job_dt = datetime.combine(group.shoot_date, group.start_time.time())
        job_folder = render_job_folder(config, job_dt, chosen_name)
        backup_folder = (
            render_job_folder(config, job_dt, chosen_name, root_override=backup_root_raw)
            if backup_root_raw
            else None
        )

        preset = resolve_develop_preset(chosen_name, lr_cfg)
        summary = IngestJobSummary(
            job_name=chosen_name,
            shoot_date=group.shoot_date.isoformat(),
            job_folder=job_folder,
            backup_folder=backup_folder,
            matched_calendar_title=group.matched_event.title if group.matched_event else None,
            photo_count=group.photo_count,
            video_count=group.video_count,
            audio_count=group.audio_count,
            develop_preset=preset,
        )

        tag = "DRY-RUN" if dry_run else "INGEST"
        match_info = (
            f"matched calendar '{group.matched_event.title}'"
            if group.matched_event
            else "unmatched -> custom/auto name"
        )
        log_fn(
            f"\n[{tag}] Job: {chosen_name} ({match_info})\n"
            f"        Time:   {group.shoot_date} | {format_time_range(group.start_time, group.end_time)}\n"
            f"        Counts: {group.photo_count} photos, {group.video_count} videos, {group.audio_count} audio\n"
            f"        Dest:   {job_folder}"
        )
        if preset:
            log_fn(f"        Preset: {preset}")

        _scaffold_extra_folders(job_folder, config, dry_run)
        if backup_folder:
            _scaffold_extra_folders(backup_folder, config, dry_run)

        sidecar_route = str(routing.get("sidecar", "same_as_parent")).strip()

        for mf in group.files:
            dest_dir = _resolve_media_dest_dir(job_folder, mf.media_type, routing)
            dest_file = dest_dir / mf.path.name
            status, actual_dest = _safe_copy_file(
                mf.path,
                dest_file,
                verify_size=verify_size,
                skip_existing=skip_existing,
                dry_run=dry_run,
            )
            if status == "copied":
                summary.copied_count += 1
            else:
                summary.skipped_count += 1
            summary.copied_media_paths.append(actual_dest)

            b_actual_dest: Path | None = None
            if backup_folder:
                b_dir = _resolve_media_dest_dir(backup_folder, mf.media_type, routing)
                _, b_actual_dest = _safe_copy_file(
                    mf.path,
                    b_dir / mf.path.name,
                    verify_size=verify_size,
                    skip_existing=skip_existing,
                    dry_run=dry_run,
                )

            # Copy companion sidecars alongside parent (or configured subfolder), matching any _2 rename
            for sc in mf.sidecars:
                sc_dir = (
                    dest_dir
                    if sidecar_route == "same_as_parent"
                    else _resolve_media_dest_dir(job_folder, "sidecar", routing)
                )
                sc_dest_name = _sidecar_dest_name(sc.name, mf.path.stem, actual_dest.stem)
                _safe_copy_file(
                    sc,
                    sc_dir / sc_dest_name,
                    verify_size=verify_size,
                    skip_existing=skip_existing,
                    dry_run=dry_run,
                )
                summary.sidecar_count += 1
                if backup_folder and b_actual_dest is not None:
                    b_sc_dir = (
                        _resolve_media_dest_dir(backup_folder, mf.media_type, routing)
                        if sidecar_route == "same_as_parent"
                        else _resolve_media_dest_dir(backup_folder, "sidecar", routing)
                    )
                    b_sc_dest_name = _sidecar_dest_name(sc.name, mf.path.stem, b_actual_dest.stem)
                    _safe_copy_file(
                        sc,
                        b_sc_dir / b_sc_dest_name,
                        verify_size=verify_size,
                        skip_existing=skip_existing,
                        dry_run=dry_run,
                    )

        if not dry_run:
            _write_job_manifest(job_folder, src, group, summary)
            hook_err = _run_post_ingest_hook(job_folder, summary, config)
            if hook_err:
                result.warnings.append(hook_err)

        result.jobs.append(summary)
        lr_jobs_payload.append(
            {
                "job_name": summary.job_name,
                "shoot_date": summary.shoot_date,
                "job_folder": summary.job_folder,
                "copied_media": summary.copied_media_paths,
            }
        )

    # Lightroom Classic or Folder Handoff
    lr_report = prepare_lightroom_handoff(
        lr_jobs_payload,
        config,
        dry_run=dry_run,
        launch_apps=launch_apps,
    )
    result.lightroom_report = lr_report
    result.warnings.extend(lr_report.get("warnings", []))

    for w in lr_report.get("warnings", []):
        log_fn(f"[CardDrop] Note: {w}")

    if (
        not dry_run
        and launch_apps
        and lr_report.get("mode") == "lightroom_per_job"
        and len(lr_report.get("catalogs", [])) > 1
    ):
        exe = str(lr_cfg.get("executable_path", ""))
        show_multi_catalog_launcher(
            lr_report["catalogs"],
            open_catalog_fn=lambda p: launch_lightroom_catalog(p, exe),
            open_folder_fn=open_folder_in_os,
            use_gui=use_gui,
        )

    log_fn(
        f"\n[CardDrop] Done! Processed {len(result.jobs)} shoot(s) "
        f"({sum(j.copied_count for j in result.jobs)} copied, "
        f"{sum(j.skipped_count for j in result.jobs)} already present)."
    )
    return result
