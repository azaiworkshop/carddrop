"""CardDrop CLI: watch, ingest, onboard, inspect, test-calendar, and demo."""

from __future__ import annotations

import argparse
import json
import struct
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from carddrop import APP_NAME, LICENSE_SPDX, LICENSE_SUMMARY, __version__
from carddrop.autostart import (
    get_autostart_status,
    install_autostart,
    remove_autostart,
    stop_running_watcher,
)
from carddrop.calendar_sync import load_calendar_events
from carddrop.config import load_config, resolve_config_path, save_config
from carddrop.folder_inspector import inspect_existing_folder
from carddrop.ingest import run_ingest
from carddrop.lightroom import (
    get_lightroom_plugin_status,
    install_lightroom_plugin,
    save_template_catalog,
)
from carddrop.watcher import watch_sd_cards


def _make_sample_jpeg_with_exif(path: Path, dt: datetime) -> None:
    """Write a minimal valid JPEG containing an EXIF DateTimeOriginal tag."""
    dt_bytes = dt.strftime("%Y:%m:%d %H:%M:%S").encode("ascii") + b"\x00"  # 20 bytes
    # Build little-endian TIFF block:
    # Header (8 bytes) + IFD0 (2 + 12 + 4 = 18 bytes) + ExifIFD (2 + 12 + 4 = 18 bytes) + dt_bytes (20 bytes)
    exif_ifd_offset = 8 + 18
    dt_offset = exif_ifd_offset + 18

    tiff = bytearray()
    tiff += b"II" + struct.pack("<HI", 42, 8)
    # IFD0: 1 entry (ExifIFD pointer 0x8769)
    tiff += struct.pack("<H", 1)
    tiff += struct.pack("<HHII", 0x8769, 4, 1, exif_ifd_offset)
    tiff += struct.pack("<I", 0)
    # ExifIFD: 1 entry (DateTimeOriginal 0x9003, ASCII, 20 bytes)
    tiff += struct.pack("<H", 1)
    tiff += struct.pack("<HHII", 0x9003, 2, len(dt_bytes), dt_offset)
    tiff += struct.pack("<I", 0)
    tiff += dt_bytes

    app1_payload = b"Exif\x00\x00" + bytes(tiff)
    app1 = b"\xff\xe1" + struct.pack(">H", len(app1_payload) + 2) + app1_payload
    # Pad image payload so size passes min_file_bytes check cleanly
    jpeg = b"\xff\xd8" + app1 + b"\xff\xda" + (b"\x00" * 2048) + b"\xff\xd9"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(jpeg)


def _make_sample_mp4_with_mvhd(path: Path, dt_local: datetime) -> None:
    """Write a minimal MP4 containing an mvhd creation timestamp."""
    qt_epoch = datetime(1904, 1, 1, tzinfo=timezone.utc)
    utc_dt = dt_local.astimezone(timezone.utc)
    qt_secs = int((utc_dt - qt_epoch).total_seconds())

    # mvhd version 0 payload (100 bytes)
    mvhd_payload = struct.pack(">B3sIIII", 0, b"\x00\x00\x00", qt_secs, qt_secs, 1000, 5000)
    mvhd_payload += b"\x00" * (100 - len(mvhd_payload))
    mvhd_box = struct.pack(">I4s", 8 + len(mvhd_payload), b"mvhd") + mvhd_payload
    moov_box = struct.pack(">I4s", 8 + len(mvhd_box), b"moov") + mvhd_box
    ftyp_payload = b"isom\x00\x00\x02\x00isommp41"
    ftyp_box = struct.pack(">I4s", 8 + len(ftyp_payload), b"ftyp") + ftyp_payload
    mdat_payload = b"\x00" * 2048
    mdat_box = struct.pack(">I4s", 8 + len(mdat_payload), b"mdat") + mdat_payload

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ftyp_box + moov_box + mdat_box)


def run_demo_command(args: argparse.Namespace) -> int:
    """Create a realistic simulated multi-shoot SD card + calendar and run the pipeline."""
    demo_root = Path.cwd() / "_carddrop_demo"
    fake_sd = demo_root / "FAKE_SD_CARD"
    dest_root = demo_root / "Ingested_Shoots"
    ics_path = demo_root / "demo_calendar.ics"

    today = date.today()
    s1_start = datetime.combine(today, datetime.strptime("09:30", "%H:%M").time())
    s2_start = datetime.combine(today, datetime.strptime("13:00", "%H:%M").time())
    unmatched_start = datetime.combine(today, datetime.strptime("16:30", "%H:%M").time())

    # Build fake SD card media (photos + videos + sidecar across 3 shoots in one day)
    dcim = fake_sd / "DCIM" / "100CANON"
    clips = fake_sd / "PRIVATE" / "M4ROOT" / "CLIP"

    _make_sample_jpeg_with_exif(dcim / "IMG_1001.JPG", s1_start + timedelta(minutes=5))
    _make_sample_jpeg_with_exif(dcim / "IMG_1002.JPG", s1_start + timedelta(minutes=22))
    _make_sample_mp4_with_mvhd(clips / "C0001.MP4", s1_start + timedelta(minutes=30))

    _make_sample_jpeg_with_exif(dcim / "IMG_1010.JPG", s2_start + timedelta(minutes=10))
    _make_sample_jpeg_with_exif(dcim / "IMG_1011.JPG", s2_start + timedelta(minutes=35))
    _make_sample_mp4_with_mvhd(clips / "C0005.MP4", s2_start + timedelta(minutes=40))

    # Bonus unmatched shoot later in the afternoon (no calendar entry!)
    _make_sample_jpeg_with_exif(dcim / "IMG_1020.JPG", unmatched_start + timedelta(minutes=5))
    _make_sample_mp4_with_mvhd(clips / "C0009.MP4", unmatched_start + timedelta(minutes=12))

    # Build matching demo ICS calendar
    def fmt_ics(dt: datetime) -> str:
        return dt.strftime("%Y%m%dT%H%M%S")

    ics_content = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//CardDrop//Demo Calendar//EN",
            "BEGIN:VEVENT",
            f"DTSTART:{fmt_ics(s1_start)}",
            f"DTEND:{fmt_ics(s1_start + timedelta(hours=1, minutes=30))}",
            "SUMMARY:123 Main St - Commercial Property Shoot",
            "END:VEVENT",
            "BEGIN:VEVENT",
            f"DTSTART:{fmt_ics(s2_start)}",
            f"DTEND:{fmt_ics(s2_start + timedelta(hours=1, minutes=30))}",
            "SUMMARY:450 Oak Ave - Exterior & Drone",
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )
    ics_path.write_text(ics_content, encoding="utf-8")

    cfg = load_config(args.config)
    cfg["destination_root"] = str(dest_root)
    cfg["backup_root"] = ""
    cfg["calendar"]["ics_urls"] = []
    cfg["calendar"]["ics_files"] = [str(ics_path)]
    cfg["lightroom"]["mode"] = "folders_only"
    cfg["unmatched"]["prompt_user"] = not args.no_prompt

    print("=" * 68)
    print(f" {APP_NAME} v{__version__} LIVE DEMO")
    print(f" Fake SD Card: {fake_sd}")
    print(f" Demo Cal:     {ics_path}")
    print(f" Output Root:  {dest_root}")
    print("=" * 68)

    run_ingest(
        fake_sd,
        cfg,
        dry_run=args.dry_run,
        use_gui=not args.no_gui,
        launch_apps=not args.no_launch,
    )
    return 0


def run_test_calendar_command(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    today = date.today()
    days = int(args.days)
    target_dates = {today + timedelta(days=offset) for offset in range(-days, days + 1)}

    events, warnings = load_calendar_events(cfg, target_dates)
    for w in warnings:
        print(f"Warning: {w}")

    print(f"\nFound {len(events)} calendar event(s) within +/- {days} day(s) of {today}:")
    for ev in events:
        if ev.is_all_day:
            span = f"{ev.start.date()} (All Day)"
        else:
            span = f"{ev.start.strftime('%Y-%m-%d %I:%M %p')} -> {ev.end.strftime('%I:%M %p')}"
        print(f"  - {span}  |  {ev.title}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="carddrop",
        description=f"{APP_NAME} v{__version__} ({LICENSE_SPDX}): {LICENSE_SUMMARY}",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Path to workflow_config.json (defaults to ./workflow_config.json)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_watch = sub.add_parser("watch", help="Watch for SD cards and ingest automatically")
    p_watch.add_argument("--dry-run", action="store_true", help="Preview without copying files")
    p_watch.add_argument("--no-gui", action="store_true", help="Use terminal prompts instead of popup windows")
    p_watch.add_argument("--no-launch", action="store_true", help="Do not launch Lightroom or open folders")
    p_watch.add_argument("--scan-existing", action="store_true", help="Also scan already-inserted SD cards on startup")
    p_watch.add_argument("--background", action="store_true", help="Log output to ~/.carddrop/watcher.log (for silent login auto-start)")

    p_auto = sub.add_parser("autostart", help="Manage silent background auto-start on login (Windows & macOS)")
    p_auto.add_argument(
        "action",
        choices=["install", "remove", "status", "stop"],
        help="install = auto-start on login & start now; remove = disable & stop; status = check live status; stop = stop background watcher only",
    )
    p_auto.add_argument("--no-start", action="store_true", help="(install only) Add login startup entry without starting right now")

    p_ing = sub.add_parser("ingest", help="Manually ingest a folder or mounted SD card drive")
    p_ing.add_argument("source", help="Path to SD card (e.g. E:\\ or /Volumes/EOS_DIGITAL) or folder")
    p_ing.add_argument("--dry-run", action="store_true", help="Preview without copying files")
    p_ing.add_argument("--no-gui", action="store_true", help="Use terminal prompts instead of popup windows")
    p_ing.add_argument("--no-launch", action="store_true", help="Do not launch Lightroom or open folders")
    p_ing.add_argument("--ics", default=None, help="Optional extra local .ics calendar file for this run")

    p_ins = sub.add_parser("inspect", help="Inspect an existing shoot folder to mirror its structure")
    p_ins.add_argument("folder", help="Path to an existing shoot folder or shoots root directory")

    p_cal = sub.add_parser("test-calendar", help="Test your configured calendar links/files")
    p_cal.add_argument("--days", default=7, type=int, help="Days before/after today to inspect (default 7)")

    sub.add_parser("onboard", help="Run the interactive photographer setup questionnaire")

    p_demo = sub.add_parser("demo", help="Run a simulated multi-shoot SD card demo")
    p_demo.add_argument("--dry-run", action="store_true", help="Preview demo without copying")
    p_demo.add_argument("--no-gui", action="store_true", help="Use terminal prompts instead of popup windows")
    p_demo.add_argument("--no-launch", action="store_true", help="Do not auto-open folders after demo")
    p_demo.add_argument("--no-prompt", action="store_true", help="Auto-name unmatched demo shoot without prompting")

    p_lr = sub.add_parser(
        "lightroom",
        help="Install CardDrop Lightroom plugin, inspect status, or register a template catalog",
    )
    p_lr.add_argument(
        "action",
        choices=["install-plugin", "status", "set-template"],
        help="install-plugin = copy plugin into Lightroom Modules; status = inspect Lightroom/plugin/catalogs; set-template = save empty .lrcat template",
    )
    p_lr.add_argument(
        "catalog_path",
        nargs="?",
        default=None,
        help="(set-template only) Path to an empty .lrcat catalog",
    )
    p_lr.add_argument(
        "--bundle",
        action="store_true",
        help="(set-template only) Also bundle the empty catalog inside lightroom_plugin/ for future users",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "onboard":
        from onboard import run_onboarding_wizard

        return run_onboarding_wizard(args.config)

    if args.command == "inspect":
        info = inspect_existing_folder(args.folder)
        print("\nDetected Folder Structure:")
        print(info["tree_preview"])
        print("\nSuggested Config Snippet:")
        print(json.dumps(info, indent=2))
        return 0

    if args.command == "test-calendar":
        return run_test_calendar_command(args)

    if args.command == "demo":
        return run_demo_command(args)

    if args.command == "autostart":
        if args.action == "install":
            res = install_autostart(config_path=args.config, start_now=not args.no_start)
            print(json.dumps(res, indent=2))
            return 0
        if args.action == "remove":
            res = remove_autostart(stop_now=True)
            print(json.dumps(res, indent=2))
            return 0
        if args.action == "stop":
            ok, msg = stop_running_watcher()
            print(msg)
            return 0 if ok else 0
        if args.action == "status":
            res = get_autostart_status()
            print(json.dumps(res, indent=2))
            return 0

    if args.command == "lightroom":
        if args.action == "install-plugin":
            res = install_lightroom_plugin()
            print(json.dumps(res, indent=2))
            return 0 if res.get("installed") else 1
        if args.action == "status":
            cfg = load_config(args.config)
            exe_cfg = str(cfg.get("lightroom", {}).get("executable_path", ""))
            res = get_lightroom_plugin_status(executable_path=exe_cfg)
            print(json.dumps(res, indent=2))
            return 0
        if args.action == "set-template":
            if not args.catalog_path:
                parser.error("lightroom set-template requires a path to an .lrcat file")
            res = save_template_catalog(args.catalog_path, bundle_in_skill=args.bundle)
            cfg = load_config(args.config)
            cfg.setdefault("lightroom", {})["template_catalog_path"] = res["user_template"]
            cfg_saved = save_config(cfg, args.config)
            res["config_updated"] = str(cfg_saved)
            print(json.dumps(res, indent=2))
            return 0

    cfg = load_config(args.config)
    cfg_path = resolve_config_path(args.config)
    if not cfg_path.exists():
        print(
            f"[CardDrop] Notice: {cfg_path} not found yet; using default settings. "
            "Run 'python carddrop_cli.py onboard' to customize."
        )

    if args.command == "watch":
        watch_sd_cards(
            cfg,
            dry_run=args.dry_run,
            use_gui=not args.no_gui,
            launch_apps=not args.no_launch,
            scan_existing_on_start=args.scan_existing,
            background=args.background,
        )
        return 0

    if args.command == "ingest":
        extra_ics = [Path(args.ics)] if args.ics else None
        run_ingest(
            args.source,
            cfg,
            dry_run=args.dry_run,
            use_gui=not args.no_gui,
            launch_apps=not args.no_launch,
            extra_ics_files=extra_ics,
        )
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
