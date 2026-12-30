"""Interactive CardDrop onboarding questionnaire for photographers and video creators.

Interviews the user about their shooting & file workflow, mirrors back a plain-English
summary to confirm, optionally inspects an existing shoot folder to clone its exact layout,
and saves workflow_config.json.
"""

from __future__ import annotations

import platform
from pathlib import Path

from carddrop import APP_NAME, LICENSE_SUMMARY, __version__
from carddrop.autostart import install_autostart, remove_autostart
from carddrop.config import load_config, resolve_config_path, save_config
from carddrop.folder_inspector import inspect_existing_folder
from carddrop.lightroom import (
    detect_lightroom_executable,
    detect_recent_lightroom_catalogs,
    get_bundled_template_catalog,
    install_lightroom_plugin,
)


def _ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        val = input(f"{prompt}{suffix}: ").strip()
    except EOFError:
        return default
    return val if val else default


def _ask_yes_no(prompt: str, default_yes: bool = True) -> bool:
    hint = "Y/n" if default_yes else "y/N"
    val = _ask(f"{prompt} ({hint})", "y" if default_yes else "n").lower()
    if val in ("y", "yes"):
        return True
    if val in ("n", "no"):
        return False
    return default_yes


def run_onboarding_wizard(config_path: str | None = None) -> int:
    cfg = load_config(config_path)

    print("\n" + "=" * 68)
    print(f" Welcome to {APP_NAME} v{__version__} Setup Wizard")
    print(f" {LICENSE_SUMMARY}")
    print("=" * 68)
    print("\nI will ask you a few quick questions about how you shoot and handle files,")
    print("confirm I got it right, and mirror your exact folder structure.\n")

    # 1. Who & how they shoot
    name = _ask("1. Your name or studio name (optional)", cfg.get("photographer_name", ""))
    cfg["photographer_name"] = name

    shoot_style = _ask(
        "2. What do you mainly shoot? (e.g., real estate, commercial, portraits, weddings, video)",
        "commercial / real estate",
    )
    multi_shoot = _ask_yes_no("3. Do you often shoot multiple jobs on the same SD card / same day?", True)
    shoot_media = _ask("4. Do you shoot photos, video, or both? (photos/video/both)", "both").lower()

    # 2. Existing folder structure mirroring
    print("\n5. Let's mirror how you already organize your shoot folders.")
    sample_folder = _ask(
        "   Paste the path to ONE existing shoot folder (or your main Shoots folder), or press Enter to set manually",
        "",
    ).strip('"').strip("'")

    inspected = None
    if sample_folder:
        try:
            inspected = inspect_existing_folder(sample_folder)
            print("\n   Here is the structure I found:")
            for line in inspected["tree_preview"].splitlines():
                print(f"     {line}")
            print(f"\n   Destination root:    {inspected['destination_root']}")
            print(f"   Job folder pattern:  {inspected['job_folder_template']}")
            print(f"   RAW photos go to:    {inspected['media_routing']['photo_raw'] or '(job root)'}")
            print(f"   JPG photos go to:    {inspected['media_routing']['photo_jpg'] or '(job root)'}")
            print(f"   Videos go to:        {inspected['media_routing']['video'] or '(job root)'}")
            if inspected["extra_empty_folders"]:
                print(f"   Extra folders:       {', '.join(inspected['extra_empty_folders'])}")

            if _ask_yes_no("\n   Does this look like your normal folder structure?", True):
                cfg["destination_root"] = inspected["destination_root"]
                cfg["job_folder_template"] = inspected["job_folder_template"]
                cfg["date_format"] = inspected["date_format"]
                cfg["job_name_style"] = inspected["job_name_style"]
                cfg["media_routing"] = inspected["media_routing"]
                cfg["extra_empty_folders"] = inspected["extra_empty_folders"]
        except Exception as exc:
            print(f"   Could not inspect that folder ({exc}). Let's set the main folder manually.")

    if not inspected:
        cfg["destination_root"] = _ask(
            "   Where should ingested shoot folders live?", cfg["destination_root"]
        ).strip('"').strip("'")
        cfg["job_folder_template"] = _ask(
            "   Job folder naming template (tokens: {year}, {month}, {date}, {job_name})",
            cfg["job_folder_template"],
        )

    backup = _ask(
        "6. Do you also copy to a second backup drive/NAS? Paste path or press Enter to skip",
        cfg.get("backup_root", ""),
    ).strip('"').strip("'")
    cfg["backup_root"] = backup

    # 3. Calendar connection
    print("\n7. Calendar sync (works with Google Calendar, Apple iCloud, Outlook, HoneyBook, Dubsado, Calendly):")
    print("   Paste your private ICS calendar URL (ends in .ics or starts with webcal://),")
    print("   or press Enter to skip and add it later.")
    existing_urls = cfg.get("calendar", {}).get("ics_urls", [])
    cal_url = _ask("   Calendar ICS URL", existing_urls[0] if existing_urls else "")
    if cal_url:
        cfg["calendar"]["ics_urls"] = [cal_url]

    if platform.system() == "Darwin":
        cfg["calendar"]["use_macos_apple_calendar"] = _ask_yes_no(
            "   Also read your local macOS Apple Calendar directly?", False
        )

    # 4. Lightroom Classic mode + Develop Presets
    print("\n8. Lightroom Classic handoff:")
    print("   [1] Folders only (sort files and open job folders)")
    print("   [2] One big Master Lightroom Classic catalog (auto-import all jobs into it)")
    print("   [3] Separate Lightroom Classic catalog per job (auto-cloned from a template catalog)")
    lr_choice = _ask("   Choose 1, 2, or 3", "2")

    detected_lr = detect_lightroom_executable(cfg["lightroom"].get("executable_path", ""))
    if detected_lr:
        cfg["lightroom"]["executable_path"] = str(detected_lr)

    recent_cats = detect_recent_lightroom_catalogs()
    bundled_tmpl = get_bundled_template_catalog()

    if lr_choice == "2":
        cfg["lightroom"]["mode"] = "lightroom_master"
        default_master = cfg["lightroom"].get("master_catalog_path", "") or (
            str(recent_cats[0]) if recent_cats else ""
        )
        if recent_cats and not cfg["lightroom"].get("master_catalog_path"):
            print(f"   Detected recent catalog: {recent_cats[0]}")
        cfg["lightroom"]["master_catalog_path"] = _ask(
            "   Path to your Master .lrcat catalog file",
            default_master,
        ).strip('"').strip("'")
    elif lr_choice == "3":
        cfg["lightroom"]["mode"] = "lightroom_per_job"
        existing_tmpl = cfg["lightroom"].get("template_catalog_path", "").strip()
        if bundled_tmpl and not existing_tmpl:
            print(f"   Built-in empty template catalog is ready: {bundled_tmpl}")
            custom_tmpl = _ask(
                "   Press Enter to use the built-in template, or paste your own custom .lrcat path",
                "",
            ).strip('"').strip("'")
            cfg["lightroom"]["template_catalog_path"] = custom_tmpl
        else:
            cfg["lightroom"]["template_catalog_path"] = _ask(
                "   Path to your clean empty template .lrcat file",
                existing_tmpl,
            ).strip('"').strip("'")
    else:
        cfg["lightroom"]["mode"] = "folders_only"

    if lr_choice in ("2", "3"):
        preset = _ask(
            "   Default Develop Preset name to apply automatically on import (Enter to skip)",
            cfg["lightroom"].get("default_develop_preset", ""),
        )
        cfg["lightroom"]["default_develop_preset"] = preset

    # 5. Video folder readiness
    if shoot_media in ("video", "both"):
        if _ask_yes_no("9. Also scaffold an empty project folder for Premiere / DaVinci Resolve?", False):
            cfg["video_editor"]["enabled"] = True
            editor = _ask("   Which editor? (premiere / davinci)", "premiere").lower()
            cfg["video_editor"]["editor"] = editor

    # 6. Always-on background auto-start on login vs manual
    print("\n10. Startup & Background Watcher:")
    print("    When you restart or shut down your computer, do you want CardDrop to start")
    print("    automatically in the background so it is always ready when you plug in an SD card,")
    print("    or would you rather start it manually yourself each time?")
    enable_autostart = _ask_yes_no(
        "    Run automatically in the background whenever your computer starts? (Recommended)",
        True,
    )

    # Mirror summary back for confirmation
    print("\n" + "=" * 68)
    print(" SUMMARY: Let's confirm your workflow")
    print("=" * 68)
    print(f"  Shoot focus:        {shoot_style} ({shoot_media}, multi-shoot days: {'Yes' if multi_shoot else 'No'})")
    print(f"  Main shoots folder: {cfg['destination_root']}")
    print(f"  Backup mirror:      {cfg['backup_root'] or 'None'}")
    print(f"  Folder pattern:     {cfg['job_folder_template']}")
    print(f"  Photos (RAW/JPG):   {cfg['media_routing']['photo_raw']}  |  {cfg['media_routing']['photo_jpg']}")
    print(f"  Videos:             {cfg['media_routing']['video']}")
    print(f"  Calendar ICS URLs:  {len(cfg['calendar']['ics_urls'])} configured")
    print(f"  Lightroom mode:     {cfg['lightroom']['mode']}")
    if cfg["lightroom"].get("default_develop_preset"):
        print(f"  Auto Preset:        {cfg['lightroom']['default_develop_preset']}")
    print(f"  Auto-start on boot: {'Yes (always ready in background)' if enable_autostart else 'No (manual start)'}")
    print("=" * 68)

    if not _ask_yes_no("\nSounds right? Save this workflow configuration?", True):
        print("Setup cancelled. No files were changed.")
        return 0

    out_path = save_config(cfg, config_path)
    print(f"\nSaved your custom workflow to: {out_path}")

    if cfg["lightroom"]["mode"] in ("lightroom_master", "lightroom_per_job"):
        lr_res = install_lightroom_plugin()
        if lr_res.get("installed"):
            print(f"\nLightroom Classic plugin auto-installed to: {lr_res.get('destination')}")
        else:
            print(f"\nNote: Could not auto-install Lightroom plugin ({lr_res.get('error', 'unknown error')}).")

    if enable_autostart:
        auto_res = install_autostart(config_path=config_path, start_now=True)
        print(f"\nBackground auto-start enabled ({auto_res.get('platform')}):")
        print(f"  Startup entry: {auto_res.get('startup_entry')}")
        print(f"  Watcher log:   {auto_res.get('log_file')}")
        print("  CardDrop is running silently now. Just plug in an SD card anytime!")
    else:
        remove_autostart(stop_now=False)
        print("\nManual mode selected. Start watching anytime with: python carddrop_cli.py watch")

    print("\nUseful commands:")
    print("  - Check watcher status:  python carddrop_cli.py autostart status")
    print("  - Test calendar sync:    python carddrop_cli.py test-calendar")
    print("  - Run a safe demo:       python carddrop_cli.py demo")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_onboarding_wizard())
