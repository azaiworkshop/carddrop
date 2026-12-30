"""End-to-end automated tests for CardDrop."""

from __future__ import annotations

import json
import struct
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

# Ensure project root is on sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from carddrop.autostart import (
    clear_current_watcher_pid,
    install_autostart,
    read_running_watcher_pid,
    register_current_watcher_pid,
    remove_autostart,
)
from carddrop.calendar_sync import load_calendar_events, match_media_to_shoots, parse_ics_content
from carddrop.config import DEFAULT_CONFIG, deep_merge, resolve_config_path
from carddrop.folder_inspector import inspect_existing_folder
from carddrop.ingest import run_ingest
from carddrop.lightroom import (
    detect_recent_lightroom_catalogs,
    get_lightroom_plugin_status,
    install_lightroom_plugin,
)
from carddrop.metadata import extract_capture_timestamp, scan_media_source
from carddrop.watcher import MountedVolume, _list_windows_volumes, looks_like_camera_card
from carddrop_cli import _make_sample_jpeg_with_exif, _make_sample_mp4_with_mvhd


def _make_sample_tiff_raw(path: Path, dt: datetime) -> None:
    """Create a minimal valid TIFF/RAW (e.g. .ARW / .DNG / .CR2 style) with EXIF DateTimeOriginal."""
    dt_bytes = dt.strftime("%Y:%m:%d %H:%M:%S").encode("ascii") + b"\x00"
    exif_ifd_offset = 8 + 18
    dt_offset = exif_ifd_offset + 18

    tiff = bytearray()
    tiff += b"II" + struct.pack("<HI", 42, 8)
    tiff += struct.pack("<H", 1)
    tiff += struct.pack("<HHII", 0x8769, 4, 1, exif_ifd_offset)
    tiff += struct.pack("<I", 0)
    tiff += struct.pack("<H", 1)
    tiff += struct.pack("<HHII", 0x9003, 2, len(dt_bytes), dt_offset)
    tiff += struct.pack("<I", 0)
    tiff += dt_bytes
    tiff += b"\x00" * 2048

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(tiff))


class CardDropEndToEndTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_metadata_extraction_jpeg_raw_and_mp4(self) -> None:
        jpg = self.root / "IMG_001.JPG"
        raw = self.root / "DSC_001.ARW"
        mp4 = self.root / "CLIP_001.MP4"

        t1 = datetime(2026, 12, 14, 10, 15, 30)
        t2 = datetime(2026, 12, 14, 11, 45, 0)
        t3 = datetime(2026, 12, 14, 14, 20, 10)

        _make_sample_jpeg_with_exif(jpg, t1)
        _make_sample_tiff_raw(raw, t2)
        _make_sample_mp4_with_mvhd(mp4, t3)

        dt1, src1 = extract_capture_timestamp(jpg)
        dt2, src2 = extract_capture_timestamp(raw)
        dt3, src3 = extract_capture_timestamp(mp4)

        self.assertEqual(dt1, t1)
        self.assertEqual(src1, "exif")
        self.assertEqual(dt2, t2)
        self.assertEqual(src2, "exif")
        self.assertEqual(dt3, t3)
        self.assertEqual(src3, "quicktime")

    def test_ics_parsing_buffer_and_ignore_keywords(self) -> None:
        ics = "\r\n".join(
            [
                "BEGIN:VCALENDAR",
                "VERSION:2.0",
                "BEGIN:VEVENT",
                "DTSTART:20261214T100000",
                "DTEND:20261214T110000",
                "SUMMARY:123 Main St\\, Suite 400",
                "END:VEVENT",
                "BEGIN:VEVENT",
                "DTSTART:20261214T120000",
                "DTEND:20261214T130000",
                "SUMMARY:Team Lunch Break",
                "END:VEVENT",
                "BEGIN:VEVENT",
                "DTSTART:20261214T140000",
                "DTEND:20261214T150000",
                "SUMMARY:Wispr Flow Studio Shoot",
                "END:VEVENT",
                "END:VCALENDAR",
            ]
        )
        ics_file = self.root / "cal.ics"
        ics_file.write_text(ics, encoding="utf-8")

        cfg = deep_merge(DEFAULT_CONFIG, {"calendar": {"ics_files": [str(ics_file)]}})
        events, warnings = load_calendar_events(cfg, {date(2026, 12, 14)})
        self.assertEqual(warnings, [])
        # "Team Lunch Break" should be ignored by default ignore_event_keywords
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0].title, "123 Main St, Suite 400")
        self.assertEqual(events[1].title, "Wispr Flow Studio Shoot")

    def test_full_multi_shoot_ingest_backup_idempotency_and_per_job_lr(self) -> None:
        sd = self.root / "SD_CARD"
        dest = self.root / "Shoots"
        backup = self.root / "BackupDrive"
        lr_queue_tmp = self.root / "lr_queue"
        tmpl_cat = self.root / "Template.lrcat"
        tmpl_cat.write_bytes(b"SQLite format 3\x00" + b"\x00" * 512)

        # Shoot 1: 10:10 AM (photos + sidecar + video)
        _make_sample_tiff_raw(sd / "DCIM" / "DSC0001.ARW", datetime(2026, 12, 14, 10, 10, 0))
        (sd / "DCIM" / "DSC0001.xmp").write_text("<x:xmpmeta/>", encoding="utf-8")
        _make_sample_mp4_with_mvhd(sd / "PRIVATE" / "C0001.MP4", datetime(2026, 12, 14, 10, 25, 0))

        # Shoot 2: 2:15 PM (within buffer after 2:00 PM event)
        _make_sample_jpeg_with_exif(sd / "DCIM" / "IMG_2001.JPG", datetime(2026, 12, 14, 14, 15, 0))

        # Unmatched Shoot 3: 6:00 PM (no calendar entry)
        _make_sample_jpeg_with_exif(sd / "DCIM" / "IMG_3001.JPG", datetime(2026, 12, 14, 18, 0, 0))

        ics_file = self.root / "shoots.ics"
        ics_file.write_text(
            "\r\n".join(
                [
                    "BEGIN:VCALENDAR",
                    "VERSION:2.0",
                    "BEGIN:VEVENT",
                    "DTSTART:20261214T100000",
                    "DTEND:20261214T110000",
                    "SUMMARY:Real Estate - 123 Main St",
                    "END:VEVENT",
                    "BEGIN:VEVENT",
                    "DTSTART:20261214T140000",
                    "DTEND:20261214T150000",
                    "SUMMARY:Portrait Session - Alex",
                    "END:VEVENT",
                    "END:VCALENDAR",
                ]
            ),
            encoding="utf-8",
        )

        cfg = deep_merge(
            DEFAULT_CONFIG,
            {
                "destination_root": str(dest),
                "backup_root": str(backup),
                "calendar": {"ics_files": [str(ics_file)]},
                "unmatched": {"prompt_user": False, "default_prefix": "Quick_Shoot"},
                "lightroom": {
                    "mode": "lightroom_per_job",
                    "template_catalog_path": str(tmpl_cat),
                    "default_develop_preset": "Clean Base",
                    "preset_rules": {
                        "real estate": "RE Clean Interior",
                        "portrait": "Warm Portrait",
                    },
                },
            },
        )

        with mock.patch("carddrop.lightroom.get_lr_queue_dir", return_value=lr_queue_tmp):
            lr_queue_tmp.mkdir(parents=True, exist_ok=True)
            res = run_ingest(sd, cfg, dry_run=False, use_gui=False, launch_apps=False, log_fn=lambda *_: None)

            self.assertEqual(res.total_files_found, 4)
            self.assertEqual(len(res.jobs), 3)

            # Verify preset matching + folder routing + sidecar + backup + per-job catalog clone
            job1 = res.jobs[0]
            self.assertEqual(job1.job_name, "Real Estate - 123 Main St")
            self.assertEqual(job1.develop_preset, "RE Clean Interior")
            self.assertEqual(job1.copied_count, 2)
            self.assertEqual(job1.sidecar_count, 1)
            self.assertTrue((job1.job_folder / "01_Photos" / "RAW" / "DSC0001.ARW").exists())
            self.assertTrue((job1.job_folder / "01_Photos" / "RAW" / "DSC0001.xmp").exists())
            self.assertTrue((job1.job_folder / "02_Video" / "C0001.MP4").exists())
            self.assertTrue((job1.job_folder / "04_Exports").is_dir())
            self.assertTrue((job1.job_folder / "ingest_manifest.json").exists())
            self.assertTrue((job1.backup_folder / "01_Photos" / "RAW" / "DSC0001.ARW").exists())
            self.assertTrue(
                (job1.job_folder / "00_Lightroom" / "Real Estate - 123 Main St.lrcat").exists()
            )

            job2 = res.jobs[1]
            self.assertEqual(job2.develop_preset, "Warm Portrait")

            job3 = res.jobs[2]
            self.assertEqual(job3.job_name, "Quick_Shoot")
            self.assertEqual(job3.develop_preset, "Clean Base")

            # Verify 3 Lightroom queue JSON tickets were written
            tickets = sorted(lr_queue_tmp.glob("*.json"))
            self.assertEqual(len(tickets), 3)
            first_ticket = json.loads(tickets[0].read_text(encoding="utf-8"))
            self.assertEqual(first_ticket["jobs"][0]["develop_preset"], "RE Clean Interior")

            # Verify idempotency: running a second time skips all 4 already-copied files
            res2 = run_ingest(sd, cfg, dry_run=False, use_gui=False, launch_apps=False, log_fn=lambda *_: None)
            self.assertEqual(sum(j.copied_count for j in res2.jobs), 0)
            self.assertEqual(sum(j.skipped_count for j in res2.jobs), 4)

    def test_master_lightroom_catalog_single_queue_ticket(self) -> None:
        sd = self.root / "SD_MASTER"
        dest = self.root / "ShootsMaster"
        lr_queue_tmp = self.root / "lr_queue_master"
        master_cat = self.root / "MasterCatalog.lrcat"
        master_cat.write_bytes(b"SQLite format 3\x00" + b"\x00" * 512)

        _make_sample_jpeg_with_exif(sd / "DCIM" / "A01.JPG", datetime(2026, 12, 14, 9, 15, 0))
        _make_sample_jpeg_with_exif(sd / "DCIM" / "B01.JPG", datetime(2026, 12, 14, 15, 15, 0))

        ics_file = self.root / "master.ics"
        ics_file.write_text(
            "\r\n".join(
                [
                    "BEGIN:VCALENDAR",
                    "VERSION:2.0",
                    "BEGIN:VEVENT",
                    "DTSTART:20261214T090000",
                    "DTEND:20261214T100000",
                    "SUMMARY:Morning Shoot",
                    "END:VEVENT",
                    "BEGIN:VEVENT",
                    "DTSTART:20261214T150000",
                    "DTEND:20261214T160000",
                    "SUMMARY:Afternoon Shoot",
                    "END:VEVENT",
                    "END:VCALENDAR",
                ]
            ),
            encoding="utf-8",
        )

        cfg = deep_merge(
            DEFAULT_CONFIG,
            {
                "destination_root": str(dest),
                "calendar": {"ics_files": [str(ics_file)]},
                "lightroom": {
                    "mode": "lightroom_master",
                    "master_catalog_path": str(master_cat),
                    "default_develop_preset": "Studio Clean",
                },
            },
        )

        with mock.patch("carddrop.lightroom.get_lr_queue_dir", return_value=lr_queue_tmp):
            lr_queue_tmp.mkdir(parents=True, exist_ok=True)
            res = run_ingest(sd, cfg, dry_run=False, use_gui=False, launch_apps=False, log_fn=lambda *_: None)
            self.assertEqual(len(res.jobs), 2)
            tickets = list(lr_queue_tmp.glob("*.json"))
            self.assertEqual(len(tickets), 1)
            payload = json.loads(tickets[0].read_text(encoding="utf-8"))
            self.assertEqual(len(payload["jobs"]), 2)
            self.assertEqual(payload["jobs"][0]["develop_preset"], "Studio Clean")
            self.assertEqual(payload["jobs"][1]["collection_name"], "2026-12-14 - Afternoon Shoot")

    def test_folder_inspector_mirrors_existing_layout(self) -> None:
        existing_root = self.root / "MyShoots"
        sample_job = existing_root / "2026" / "2026-11-20 - Downtown_Loft"
        _make_sample_tiff_raw(sample_job / "RAW_Stills" / "A001.ARW", datetime(2026, 11, 20, 9, 0))
        _make_sample_mp4_with_mvhd(sample_job / "Footage" / "V001.MP4", datetime(2026, 11, 20, 9, 10))
        (sample_job / "Finals").mkdir(parents=True, exist_ok=True)
        (sample_job / "Catalog" / "Downtown_Loft.lrcat").parent.mkdir(parents=True, exist_ok=True)
        (sample_job / "Catalog" / "Downtown_Loft.lrcat").write_bytes(b"fake")

        inferred = inspect_existing_folder(sample_job)
        self.assertEqual(inferred["destination_root"], str(existing_root.resolve()))
        self.assertEqual(inferred["job_folder_template"], "{year}/{date} - {job_name}")
        self.assertEqual(inferred["job_name_style"], "underscores")
        self.assertEqual(inferred["media_routing"]["photo_raw"], "RAW_Stills")
        self.assertEqual(inferred["media_routing"]["video"], "Footage")
        self.assertIn("Finals", inferred["extra_empty_folders"])
        self.assertEqual(inferred["detected_lightroom_mode"], "lightroom_per_job")
        self.assertEqual(inferred["per_job_catalog_subfolder"], "Catalog")

    def test_autostart_windows_and_macos_entry_generation_and_pid_lock(self) -> None:
        fake_home = self.root / "fake_carddrop_home"
        fake_home.mkdir(parents=True, exist_ok=True)
        fake_vbs = self.root / "Startup" / "CardDrop_Watcher.vbs"
        fake_plist = self.root / "LaunchAgents" / "com.carddrop.watcher.plist"

        with (
            mock.patch("carddrop.autostart.get_carddrop_home", return_value=fake_home),
            mock.patch("carddrop.autostart.get_windows_startup_script", return_value=fake_vbs),
            mock.patch("carddrop.autostart.get_macos_plist_path", return_value=fake_plist),
        ):
            # Test Windows VBS generation (without actually spawning a process)
            with mock.patch("carddrop.autostart.platform.system", return_value="Windows"):
                res_win = install_autostart(start_now=False)
                self.assertTrue(res_win["installed"])
                self.assertTrue(fake_vbs.exists())
                vbs_text = fake_vbs.read_text(encoding="utf-8")
                self.assertIn("carddrop_cli.py", vbs_text)
                self.assertIn("watch --background", vbs_text)
                rem_win = remove_autostart(stop_now=False)
                self.assertEqual(rem_win["removed_entry"], str(fake_vbs))
                self.assertFalse(fake_vbs.exists())

            # Test macOS LaunchAgent plist generation (without running launchctl)
            with mock.patch("carddrop.autostart.platform.system", return_value="Darwin"):
                res_mac = install_autostart(start_now=False)
                self.assertTrue(res_mac["installed"])
                self.assertTrue(fake_plist.exists())
                plist_bytes = fake_plist.read_bytes()
                self.assertIn(b"com.carddrop.watcher", plist_bytes)
                self.assertIn(b"--background", plist_bytes)
                with mock.patch("carddrop.autostart.subprocess.run"):
                    rem_mac = remove_autostart(stop_now=False)
                self.assertEqual(rem_mac["removed_entry"], str(fake_plist))
                self.assertFalse(fake_plist.exists())

            # Test single-instance PID lock
            self.assertIsNone(read_running_watcher_pid())
            self.assertTrue(register_current_watcher_pid())
            self.assertIsNotNone(read_running_watcher_pid())
            clear_current_watcher_pid()
            self.assertIsNone(read_running_watcher_pid())

    def test_lightroom_plugin_auto_install_and_status(self) -> None:
        modules_dir = self.root / "LightroomModules"
        first = install_lightroom_plugin(modules_dir=modules_dir)
        self.assertTrue(first["installed"])
        self.assertFalse(first["updated_existing"])
        self.assertTrue((modules_dir / "CardDrop.lrplugin" / "Info.lua").exists())

        status = get_lightroom_plugin_status(modules_dir=modules_dir)
        self.assertTrue(status["plugin_installed"])
        self.assertEqual(status["plugin_path"], str(modules_dir / "CardDrop.lrplugin"))

        second = install_lightroom_plugin(modules_dir=modules_dir)
        self.assertTrue(second["installed"])
        self.assertTrue(second["updated_existing"])

    def test_per_job_lightroom_uses_bundled_template_when_unconfigured(self) -> None:
        sd = self.root / "SD_BUNDLED"
        dest = self.root / "ShootsBundled"
        lr_queue_tmp = self.root / "lr_queue_bundled"
        bundled_cat = self.root / "CardDrop_Template.lrcat"
        bundled_cat.write_bytes(b"SQLite format 3\x00bundled")
        explicit_cat = self.root / "Custom_Template.lrcat"
        explicit_cat.write_bytes(b"SQLite format 3\x00custom")

        _make_sample_jpeg_with_exif(sd / "DCIM" / "IMG_001.JPG", datetime(2026, 12, 14, 10, 15, 0))
        ics_file = self.root / "bundled.ics"
        ics_file.write_text(
            "\r\n".join(
                [
                    "BEGIN:VCALENDAR",
                    "VERSION:2.0",
                    "BEGIN:VEVENT",
                    "DTSTART:20261214T100000",
                    "DTEND:20261214T110000",
                    "SUMMARY:Bundled Template Shoot",
                    "END:VEVENT",
                    "END:VCALENDAR",
                ]
            ),
            encoding="utf-8",
        )

        cfg = deep_merge(
            DEFAULT_CONFIG,
            {
                "destination_root": str(dest),
                "calendar": {"ics_files": [str(ics_file)]},
                "lightroom": {
                    "mode": "lightroom_per_job",
                    "template_catalog_path": "",
                },
            },
        )

        with (
            mock.patch("carddrop.lightroom.get_lr_queue_dir", return_value=lr_queue_tmp),
            mock.patch("carddrop.lightroom.get_bundled_template_catalog", return_value=bundled_cat),
        ):
            lr_queue_tmp.mkdir(parents=True, exist_ok=True)
            res = run_ingest(sd, cfg, dry_run=False, use_gui=False, launch_apps=False, log_fn=lambda *_: None)
            self.assertEqual(res.warnings, [])
            self.assertEqual(res.lightroom_report["warnings"], [])
            cloned = res.jobs[0].job_folder / "00_Lightroom" / "Bundled Template Shoot.lrcat"
            self.assertTrue(cloned.exists())
            self.assertEqual(cloned.read_bytes(), b"SQLite format 3\x00bundled")

            # Explicit template_catalog_path overrides bundled template
            dest_override = self.root / "ShootsOverride"
            cfg_override = deep_merge(
                cfg,
                {
                    "destination_root": str(dest_override),
                    "lightroom": {"template_catalog_path": str(explicit_cat)},
                },
            )
            res_override = run_ingest(
                sd, cfg_override, dry_run=False, use_gui=False, launch_apps=False, log_fn=lambda *_: None
            )
            cloned_override = res_override.jobs[0].job_folder / "00_Lightroom" / "Bundled Template Shoot.lrcat"
            self.assertEqual(cloned_override.read_bytes(), b"SQLite format 3\x00custom")

    def test_detect_recent_lightroom_catalogs_windows_agprefs(self) -> None:
        prefs_dir = self.root / "LrPrefs"
        prefs_dir.mkdir(parents=True, exist_ok=True)
        existing_cat = self.root / "Existing Catalog.lrcat"
        existing_cat.write_bytes(b"SQLite format 3\x00")
        missing_cat = self.root / "Missing Catalog.lrcat"

        esc_existing = str(existing_cat).replace("\\", "\\\\\\\\")
        esc_missing = str(missing_cat).replace("\\", "\\\\\\\\")
        startup_pref = prefs_dir / "Lightroom Classic CC 7 Startup Preferences.agprefs"
        startup_pref.write_text(
            'prefs = {\n'
            f'\tlibraryToLoad20 = "{esc_existing.replace("\\\\\\\\", "\\\\")}",\n'
            '\trecentLibraries20 = "recentLibraries = {\\\n'
            f'\t\\"{esc_existing}\\",\\\n'
            f'\t\\"{esc_missing}\\",\\\n'
            '}\\\n'
            '",\n'
            '}\n',
            encoding="utf-8",
        )

        found = detect_recent_lightroom_catalogs(prefs_dir=prefs_dir)
        self.assertEqual(found, [existing_cat.resolve()])

    def test_windows_watcher_skips_unready_and_missing_drives(self) -> None:
        # Bitmask for D: (idx 3), E: (idx 4), F: (idx 5)
        mask = (1 << 3) | (1 << 4) | (1 << 5)

        class FakeKernel32:
            def GetLogicalDrives(self) -> int:
                return mask

            def GetDriveTypeW(self, root: str) -> int:
                return 2  # DRIVE_REMOVABLE

            def GetVolumeInformationW(self, root, vol_buf, *_args) -> int:
                if root.startswith("D:"):
                    vol_buf.value = "EOS_DIGITAL"
                    return 1
                if root.startswith("E:"):
                    vol_buf.value = "VANISHING"
                    return 1
                # F: is an empty card reader slot (not ready)
                return 0

        orig_exists = Path.exists

        def fake_exists(path_obj: Path) -> bool:
            s = str(path_obj)
            if s.startswith("D:"):
                return True
            if s.startswith("E:"):
                raise OSError(433, "A device which does not exist was specified", s)
            return orig_exists(path_obj)

        fake_windll = mock.Mock(kernel32=FakeKernel32())
        with (
            mock.patch("carddrop.watcher.ctypes.windll", fake_windll, create=True),
            mock.patch.object(Path, "exists", fake_exists),
        ):
            vols = _list_windows_volumes()

        self.assertEqual(len(vols), 1)
        self.assertEqual(vols[0].path, Path("D:\\"))
        self.assertEqual(vols[0].label, "EOS_DIGITAL")
        self.assertTrue(vols[0].is_removable)

    def test_autostart_clears_stale_recycled_pid(self) -> None:
        fake_home = self.root / "fake_pid_home"
        fake_home.mkdir(parents=True, exist_ok=True)
        pid_file = fake_home / "watcher.pid"

        with mock.patch("carddrop.autostart.get_carddrop_home", return_value=fake_home):
            # Case 1: PID exists in OS, but belongs to a non-Python process (recycled PID)
            pid_file.write_text("28468\n123456789\n", encoding="utf-8")
            with (
                mock.patch("carddrop.autostart.is_pid_running", return_value=True),
                mock.patch("carddrop.autostart._is_python_process", return_value=False),
            ):
                self.assertIsNone(read_running_watcher_pid())
            self.assertFalse(pid_file.exists())

            # Case 2: PID belongs to Python on Windows, but process creation time does not match
            pid_file.write_text("28468\n111111111\n", encoding="utf-8")
            with (
                mock.patch("carddrop.autostart.platform.system", return_value="Windows"),
                mock.patch("carddrop.autostart.is_pid_running", return_value=True),
                mock.patch("carddrop.autostart._is_python_process", return_value=True),
                mock.patch("carddrop.autostart._get_windows_process_creation_time", return_value=999999999),
            ):
                self.assertIsNone(read_running_watcher_pid())
            self.assertFalse(pid_file.exists())

    def test_filename_collision_never_overwrites_and_pairs_sidecar(self) -> None:
        dest = self.root / "dest"
        backup = self.root / "backup"
        card_a = self.root / "card_a"
        card_b = self.root / "card_b"
        (card_a / "DCIM").mkdir(parents=True)
        (card_b / "DCIM").mkdir(parents=True)

        shoot_dt = datetime(2026, 12, 30, 10, 15, 0)
        ics = self.root / "shoots.ics"
        ics.write_text(
            "\n".join([
                "BEGIN:VCALENDAR",
                "VERSION:2.0",
                "BEGIN:VEVENT",
                "DTSTART:20261230T100000",
                "DTEND:20261230T113000",
                "SUMMARY:Multi Cam Test",
                "END:VEVENT",
                "END:VCALENDAR",
            ]),
            encoding="utf-8",
        )

        # Card A and Card B both have IMG_7384.MP4 with exact same byte size, different content
        clip_a = card_a / "DCIM" / "IMG_7384.MP4"
        clip_b = card_b / "DCIM" / "IMG_7384.MP4"
        _make_sample_mp4_with_mvhd(clip_a, shoot_dt)
        _make_sample_mp4_with_mvhd(clip_b, shoot_dt)
        clip_a_bytes = clip_a.read_bytes() + (b"A" * 1024)
        clip_b_bytes = clip_b.read_bytes() + (b"B" * 1024)
        clip_a.write_bytes(clip_a_bytes)
        clip_b.write_bytes(clip_b_bytes)
        self.assertEqual(len(clip_a_bytes), len(clip_b_bytes))
        self.assertNotEqual(clip_a_bytes, clip_b_bytes)

        sidecar_a = card_a / "DCIM" / "IMG_7384.xmp"
        sidecar_b = card_b / "DCIM" / "IMG_7384.xmp"
        sidecar_a.write_text("<xmp>camA</xmp>", encoding="utf-8")
        sidecar_b.write_text("<xmp>camB</xmp>", encoding="utf-8")

        cfg = deep_merge(DEFAULT_CONFIG, {
            "destination_root": str(dest),
            "backup_root": str(backup),
            "calendar": {"ics_files": [str(ics)]},
            "unmatched": {"prompt_user": False},
            "lightroom": {"mode": "folders_only", "auto_open_folders": False},
        })

        res_a = run_ingest(card_a, cfg, use_gui=False, launch_apps=False)
        res_b = run_ingest(card_b, cfg, use_gui=False, launch_apps=False)
        res_a_repeat = run_ingest(card_a, cfg, use_gui=False, launch_apps=False)

        self.assertEqual(res_a.jobs[0].copied_count, 1)
        self.assertEqual(res_b.jobs[0].copied_count, 1)
        self.assertEqual(res_a_repeat.jobs[0].skipped_count, 1)
        self.assertEqual(res_a_repeat.jobs[0].copied_count, 0)

        vid_dir = res_a.jobs[0].job_folder / "02_Video"
        self.assertEqual((vid_dir / "IMG_7384.MP4").read_bytes(), clip_a_bytes)
        self.assertEqual((vid_dir / "IMG_7384_2.MP4").read_bytes(), clip_b_bytes)
        self.assertFalse((vid_dir / "IMG_7384_3.MP4").exists())
        self.assertEqual((vid_dir / "IMG_7384.xmp").read_text(encoding="utf-8"), "<xmp>camA</xmp>")
        self.assertEqual((vid_dir / "IMG_7384_2.xmp").read_text(encoding="utf-8"), "<xmp>camB</xmp>")

        # Check copied_media_paths reports the renamed destination
        self.assertEqual(res_b.jobs[0].copied_media_paths, [vid_dir / "IMG_7384_2.MP4"])

        # Check backup also preserved both files and paired sidecars
        b_vid_dir = res_a.jobs[0].backup_folder / "02_Video"
        self.assertEqual((b_vid_dir / "IMG_7384.MP4").read_bytes(), clip_a_bytes)
        self.assertEqual((b_vid_dir / "IMG_7384_2.MP4").read_bytes(), clip_b_bytes)
        self.assertEqual((b_vid_dir / "IMG_7384_2.xmp").read_text(encoding="utf-8"), "<xmp>camB</xmp>")

    def test_watcher_rejects_backup_and_non_camera_drives(self) -> None:
        dest_root = self.root / "dest_drive" / "Shoots"
        backup_root = self.root / "backup_drive" / "Backup"
        plain_usb = self.root / "plain_usb"
        misc_usb = self.root / "misc_usb"
        real_dcim = self.root / "real_dcim"
        real_private = self.root / "real_private"
        real_m4root = self.root / "real_m4root"

        for d in (dest_root, backup_root, plain_usb, misc_usb / "MISC", real_dcim / "DCIM", real_private / "PRIVATE", real_m4root / "M4ROOT"):
            d.mkdir(parents=True, exist_ok=True)
        # Put a DCIM folder on backup_drive too: destination/backup guard must still block it
        (backup_root.parent / "DCIM").mkdir(parents=True, exist_ok=True)
        (plain_usb / "photo.jpg").write_bytes(b"fake" * 512)

        cfg = deep_merge(DEFAULT_CONFIG, {
            "destination_root": str(dest_root),
            "backup_root": str(backup_root),
        })

        self.assertTrue(cfg["watcher"]["require_camera_folders"])
        self.assertNotIn("MISC", cfg["watcher"]["camera_folder_hints"])
        self.assertFalse(looks_like_camera_card(MountedVolume(plain_usb, "USB", True), cfg))
        self.assertFalse(looks_like_camera_card(MountedVolume(misc_usb, "MISC_USB", True), cfg))
        self.assertFalse(looks_like_camera_card(MountedVolume(dest_root.parent, "DEST", True), cfg))
        self.assertFalse(looks_like_camera_card(MountedVolume(backup_root.parent, "BACKUP", True), cfg))
        self.assertTrue(looks_like_camera_card(MountedVolume(real_dcim, "EOS_DIGITAL", True), cfg))
        self.assertTrue(looks_like_camera_card(MountedVolume(real_private, "SONY_CARD", True), cfg))
        self.assertTrue(looks_like_camera_card(MountedVolume(real_m4root, "FX3", True), cfg))


if __name__ == "__main__":
    unittest.main(verbosity=2)
