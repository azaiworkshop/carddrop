# CardDrop: Calendar-Aware Media Ingest for Photographers & Video Creators

Plug in an SD card after a multi-shoot day. CardDrop reads the capture timestamps straight from your photo and video metadata, checks your calendar to see which jobs you shot, sorts every file into your exact folder structure, optionally mirrors to a backup drive, and hands everything off to **Lightroom Classic** (one big master catalog OR a fresh catalog per job) with your Develop Preset applied automatically.

Works on **Windows and macOS** with **Python 3.9+ and zero extra pip installs required**.

---

## Licensing (Read First)

CardDrop is dual-licensed under the **PolyForm Small Business License 1.0.0** (`PolyForm-Small-Business-1.0.0`):
* **Free for commercial use** by solo photographers, freelance shooters, and small studios under **$1,000,000/yr** gross revenue and fewer than **100 people** (employees + contractors).
* **Paid Commercial License required** for larger companies, real estate media networks, and agencies above either threshold. See [LICENSE.md](LICENSE.md) for commercial licensing contact details.

---

## What It Does

1. **Always-On Background Watcher (Windows & macOS):** Optional one-click login auto-start (Windows Startup / macOS LaunchAgent) runs silently whenever your computer turns on, showing native desktop notifications when an SD card is detected and when ingest completes. Never deletes originals; safe verified copy only.
2. **Reads Real Capture Metadata (Photos + Video):** Parses EXIF `DateTimeOriginal` from `JPG`, `CR2`, `CR3`, `ARW`, `NEF`, `DNG`, `RAF`, `ORF`, `RW2`, `HEIC`, plus QuickTime/ISOBMFF timestamps from `MP4` and `MOV` (and automatically pairs `.xmp`, `.xml`, `.srt`, `.lrf` sidecars). Uses `exiftool` automatically if installed, with built-in pure Python fallback.
3. **Universal Calendar Sync:** Works with **Google Calendar**, **Apple iCloud Calendar**, **Outlook / Office 365**, **HoneyBook**, **Dubsado**, **Calendly**, and local `.ics` files (plus optional native macOS Apple Calendar reading).
4. **Multi-Shoot & No-Job Handling:** Automatically splits a multi-shoot SD card into separate job folders. If files were shot outside any calendar event, a quick popup asks what the shoot was for (or lets you click Auto-Name or Skip).
5. **Mirrors Your Exact Folder Structure:** Use the AI onboarding prompt ([ONBOARDING_PROMPT.md](ONBOARDING_PROMPT.md)) or `python carddrop_cli.py onboard` to interview your workflow and inspect an existing shoot folder (or screenshot/folder list).
6. **Lightroom Classic Integration (3 Modes + Auto Presets):**
   * `folders_only`: Sorts everything cleanly and opens the new job folders.
   * `lightroom_master`: Auto-imports all new shoot folders into your single Master `.lrcat` catalog, creates a Collection per shoot, and applies your Develop Preset.
   * `lightroom_per_job`: Clones a clean empty template `.lrcat` into each shoot folder, opens Lightroom Classic, auto-imports that shoot, and applies your Develop Preset.
7. **Video-Ready:** Already routes video and audio files cleanly into their own folders and supports optional Premiere Pro / DaVinci Resolve folder scaffolding and Phase 2 post-ingest hooks.

---

## Quick Start (Windows & macOS)

### Option A: Double-Click Launcher
* **Windows:** Double-click `Start_CardDrop_Windows.bat`
* **macOS:** Double-click `Start_CardDrop_Mac.command` (first time on Mac, right-click -> Open, or run `chmod +x Start_CardDrop_Mac.command` in Terminal)

### Option B: Run in Terminal / PowerShell
```bash
# 1. Try the built-in simulated multi-shoot demo first (100% safe)
python carddrop_cli.py demo

# 2. Customize CardDrop to match your exact workflow & folder structure
python carddrop_cli.py onboard

# 3. Verify your calendar link pulls your shoots
python carddrop_cli.py test-calendar

# 4. Start watching for SD cards!
python carddrop_cli.py watch
```

*(On macOS, replace `python` with `python3` if needed.)*

### Option C: Install as an Agent Skill (Antigravity, Claude Code, Codex, Cursor)
Copy this entire `carddrop` folder into `~/.agents/skills/carddrop/`. Then open a fresh chat and say **"Set up CardDrop"**. The Skill automatically interviews you about how you shoot, mirrors an existing folder path or screenshot, configures `~/.carddrop/workflow_config.json`, and offers to enable silent background auto-start on login.

---

## Background Auto-Start Commands (Never Forget to Turn It On)

```bash
# Enable silent auto-start on every boot/login AND start watching right now
python carddrop_cli.py autostart install

# Check if auto-start is enabled and whether the watcher is currently live
python carddrop_cli.py autostart status

# Disable auto-start on login and stop the background watcher
python carddrop_cli.py autostart remove
```

---

## 30-Second Calendar Setup (Any Calendar or CRM)

CardDrop uses standard `.ics` calendar feeds so you do not need developer accounts or complex logins:

* **Google Calendar:** Open Calendar on desktop -> click the 3 dots next to your shoot calendar -> **Settings and sharing** -> scroll to **Secret address in iCal format** -> copy the `.ics` link into `calendar.ics_urls`.
* **Apple iCloud Calendar:** Open Calendar on Mac or iCloud.com -> right-click your calendar -> **Share Calendar** -> turn on **Public Calendar** -> copy the `webcal://...` link (CardDrop converts `webcal://` automatically). *Mac users can also turn on `use_macos_apple_calendar: true` in config to read local Apple Calendar directly.*
* **Outlook / Microsoft 365:** Outlook Web -> **Settings** -> **Calendar** -> **Shared calendars** -> **Publish a calendar** -> copy the **ICS** link.
* **HoneyBook / Dubsado / 17hats / Calendly:** Sync your CRM calendar to Google/Apple/Outlook (1 click inside your CRM settings), or paste your CRM's iCal/ICS feed URL directly into `calendar.ics_urls`.

---

## Setting Up Lightroom Classic Auto-Import & Presets (30 Seconds)

1. Auto-install the companion plugin directly into Lightroom Classic's `Modules` folder:
   ```bash
   python carddrop_cli.py lightroom install-plugin
   python carddrop_cli.py lightroom status
   ```
   *(Optional fallback: Open **Adobe Lightroom Classic** -> **File > Plug-in Manager...** -> **Add** -> select `lightroom_plugin/CardDrop.lrplugin` -> **Done**.)*
2. *(Optional, for exact Preset names)* In Lightroom's Library module, click **Library > Plug-in Extras > CardDrop: Export Available Develop Presets**. That saves every exact preset name to `~/.carddrop/available_presets.json`.
3. **If using Per-Job Catalogs (`lightroom_per_job`):**
   * If `lightroom status` already reports a `bundled_template_catalog`, CardDrop clones it automatically with no extra steps.
   * To register your own custom empty template catalog (or add one if none is bundled yet): in Lightroom Classic, go to **File > New Catalog...**, save one clean empty catalog (for example `CardDrop_Template.lrcat`), close Lightroom, and run:
     ```bash
     python carddrop_cli.py lightroom set-template "D:/Path/To/CardDrop_Template.lrcat"
     ```
     *(Add `--bundle` to also bundle the empty catalog inside `lightroom_plugin/`.)*
   * Every time you shoot a new job, CardDrop clones that clean template into the job folder so the Lightroom version schema always matches 100%.

---

## Useful Commands

```bash
# Dry-run test on a real SD card or folder (copies nothing, shows full plan)
python carddrop_cli.py ingest "E:\" --dry-run

# Manually ingest a card or folder right now
python carddrop_cli.py ingest "/Volumes/EOS_DIGITAL"

# Inspect an existing shoot folder to mirror its layout
python carddrop_cli.py inspect "D:/Shoots/2026/2026-12-01_123_Main_St"

# Watch for SD cards (and scan any card already plugged in)
python carddrop_cli.py watch --scan-existing
```
