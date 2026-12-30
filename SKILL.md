---
name: carddrop
description: >-
  Automatically ingests photos and videos from an SD card on Windows and macOS, reads real EXIF
  and QuickTime capture timestamps, checks the photographer's calendar (Google, Apple, Outlook,
  or CRM like HoneyBook) to split multi-shoot days into separate jobs, mirrors their exact folder
  structure, and hands shoots off to Lightroom Classic (master catalog or per-job catalog +
  Develop Presets). Runs silently in the background on login so SD cards auto-ingest whenever
  plugged in. Use whenever a photographer or creator asks to set up CardDrop, automate SD card
  ingest, sort shoots by calendar, mirror their shoot folder structure, or check/manage their
  CardDrop background watcher. Sets itself up on first use via a short workflow interview.
---

# CardDrop: Calendar-Aware Media Ingest Skill

CardDrop is a zero-dependency Python 3 + Lightroom Classic Lua tool that watches for inserted SD cards on Windows and macOS, reads photo and video capture timestamps, matches shoots against the user's calendar, safely copies files into their exact folder structure (never deleting card originals), and opens Lightroom Classic with their Develop Preset applied.

**License (`PolyForm-Small-Business-1.0.0`):** Free for commercial use by solo photographers, freelancers, and small studios with fewer than 100 people AND under $1,000,000 USD annual gross revenue. Companies above either threshold require a paid Commercial License (see `LICENSE.md` inside this skill folder).

All scripts live inside this skill's folder (`<SKILL_DIR>`). User configuration persists at `~/.carddrop/workflow_config.json` so it works from any workspace and survives skill updates.

---

## Step 0: Check Current State First

Before asking questions, silently check whether CardDrop is already configured on this machine:
- Check if `~/.carddrop/workflow_config.json` exists.
- Run `python "<SKILL_DIR>/carddrop_cli.py" autostart status` (use `python3` on macOS/Linux).

Branch based on what you find:
- **Not configured yet (or user asks to start from scratch / reconfigure):** Follow the **First-Time Setup Interview** below.
- **Already configured:** Tell the user their current status briefly (destination folder, Lightroom mode, and whether the background watcher is running) and execute whatever they asked for (ingest a card/folder, toggle auto-start, test calendar, update folder rules, or inspect the watcher log at `~/.carddrop/watcher.log`).

---

## First-Time Setup Interview (Conversational, Step by Step)

Keep this natural, plain-English, and easy for non-technical photographers. Ask **one short batch at a time** (do not dump a 15-question form all at once).

### Phase 1: Learn How They Shoot & Handle Files
Ask these 4 concise questions first:
1. **How you shoot:** Do you shoot photos, video, or both, and do you often have multiple shoots on the same SD card / same day?
2. **When you get back from a shoot:** What is your normal routine with your files? Do you copy to one main drive, or also mirror to a second backup drive/NAS?
3. **Your calendar / CRM:** Where are your shoot times scheduled (Google Calendar, Apple Calendar, Outlook, HoneyBook, Dubsado, Calendly)?
4. **Editing & Lightroom Classic:** Do you want CardDrop to only organize folders, import into **one big Master Lightroom Classic catalog**, or create a **separate Lightroom Classic catalog for each job**? (And do you want a Develop Preset applied automatically?)

### Phase 2: Confirm Summary, Ask Auto-Start Preference, and Request Existing Folder Layout
Once they answer Phase 1:
1. **Mirror their workflow back to confirm:**
   *"Okay great, it sounds like you do [A], [B], and [C]. Is that right?"*
2. **Ask the background auto-start question:**
   *"When you restart or shut down your computer, do you want to have to turn this on manually every time, or do you want CardDrop running automatically in the background whenever your computer starts so it is always ready the second you plug in an SD card? (Recommended: automatic in the background.)"*
3. **Ask to see their existing folder structure:**
   *"Can you show me a folder structure you already use? You can paste a real folder path on your computer, paste a folder list, or drop a screenshot of Finder / File Explorer in list view, and I will mirror it."*

### Phase 3: Inspect Folder Structure & Build `~/.carddrop/workflow_config.json`
- **If they give a local folder path:** Run `python "<SKILL_DIR>/carddrop_cli.py" inspect "<folder_path>"` to automatically detect their `destination_root`, `job_folder_template`, `date_format`, `job_name_style`, `media_routing`, and `extra_empty_folders`.
- **If they drop a screenshot or paste a folder list:** Read the exact folder naming, date format, media subfolders (`photo_raw`, `photo_jpg`, `video`, `audio`), and empty folders (`Exports`, `Delivery`, `Project Files`, etc.) directly from what they showed.
- **Calendar link helper:** Give them ONLY the 30-second step for whichever calendar/CRM they use:
  - *Google Calendar:* Desktop Calendar -> 3 dots next to calendar -> **Settings and sharing** -> copy **Secret address in iCal format** (`.ics`).
  - *Apple iCloud Calendar:* Calendar app or iCloud.com -> Share Calendar -> Public Calendar -> copy `webcal://...` link (or on macOS, offer `use_macos_apple_calendar: true` for local Apple Calendar).
  - *Outlook / M365:* Outlook Web -> Settings -> Calendar -> Shared calendars -> Publish a calendar -> copy **ICS** link.
  - *HoneyBook / Dubsado / Calendly:* Either sync it to Google/Apple Calendar (1 click inside the CRM) or paste the CRM's iCal/ICS feed URL.
- Write `~/.carddrop/workflow_config.json` (merging cleanly with all defaults from `<SKILL_DIR>/workflow_config.example.json`).
- If they provided a calendar URL, verify it right away with:
  `python "<SKILL_DIR>/carddrop_cli.py" test-calendar`

### Phase 4: Enable Background Auto-Start & Lightroom Plugin
1. **If they chose automatic background startup (Recommended):**
   Run:
   `python "<SKILL_DIR>/carddrop_cli.py" autostart install`
   *(Note on Windows/macOS: installing into the OS Startup folder / LaunchAgents and starting the persistent background watcher requires host access outside a restricted sandbox.)*
   Verify it is live with `python "<SKILL_DIR>/carddrop_cli.py" autostart status` and confirm both `autostart_enabled: true` and `watcher_running: true`.
2. **If they chose Lightroom Classic (`lightroom_master` or `lightroom_per_job`):**
   - Automatically install the companion plugin directly into Lightroom Classic's `Modules` folder so the user does not have to open Plug-in Manager:
     `python "<SKILL_DIR>/carddrop_cli.py" lightroom install-plugin`
     *(If auto-install fails for any reason, fall back to: Lightroom Classic -> File > Plug-in Manager... -> Add -> `<SKILL_DIR>/lightroom_plugin/CardDrop.lrplugin`.)*
   - Inspect Lightroom status, detected recent catalogs, and bundled template availability:
     `python "<SKILL_DIR>/carddrop_cli.py" lightroom status`
   - **If `lightroom_master`:** Offer the top catalog from `recent_catalogs` as the default for `lightroom.master_catalog_path`, or let the user provide a different `.lrcat` path.
   - **If `lightroom_per_job`:**
     - If `bundled_template_catalog` is already present and the user does not want to supply their own custom template catalog, leave `lightroom.template_catalog_path` blank so CardDrop clones the built-in empty template automatically with zero manual Lightroom steps.
     - Only if they want to use their own custom template catalog, OR if `bundled_template_catalog` is `null`: create a template folder, launch Lightroom Classic, ask them to click **File > New Catalog...** once and close Lightroom, then register it with `python "<SKILL_DIR>/carddrop_cli.py" lightroom set-template "<path_to_lrcat>"` (add `--bundle` if they want to bundle it inside `lightroom_plugin/` for future users).
   - If they want a Develop Preset applied and are unsure of the exact spelling, tell them to click **Library > Plug-in Extras > CardDrop: Export Available Develop Presets** in Lightroom, then read `~/.carddrop/available_presets.json` and pick the exact name.

### Phase 5: Safe First Test
Before copying real files on a live card:
- Offer a quick safe test: either run the built-in simulated multi-shoot demo (`python "<SKILL_DIR>/carddrop_cli.py" demo --dry-run`) OR run a dry-run on their actual plugged-in SD card (`python "<SKILL_DIR>/carddrop_cli.py" ingest "<drive_or_volume>" --dry-run`).
- Once the dry-run matches their expectations, let them run a real live test (either manually via `ingest` or by ejecting and re-inserting the SD card to watch the background watcher trigger automatically with a desktop notification!).

---

## Command Reference (`<SKILL_DIR>/carddrop_cli.py`)

```bash
# Check if background auto-start is enabled and currently running
python "<SKILL_DIR>/carddrop_cli.py" autostart status

# Enable silent auto-start on login (Windows Startup / macOS LaunchAgent) and start now
python "<SKILL_DIR>/carddrop_cli.py" autostart install

# Disable auto-start on login and stop the running watcher
python "<SKILL_DIR>/carddrop_cli.py" autostart remove

# Auto-install CardDrop.lrplugin into Lightroom Classic Modules & inspect Lightroom status
python "<SKILL_DIR>/carddrop_cli.py" lightroom install-plugin
python "<SKILL_DIR>/carddrop_cli.py" lightroom status

# Register a custom empty template .lrcat (add --bundle to save inside the skill too)
python "<SKILL_DIR>/carddrop_cli.py" lightroom set-template "<path_to_lrcat>"

# Inspect an existing shoot folder to mirror its exact structure
python "<SKILL_DIR>/carddrop_cli.py" inspect "<folder_path>"

# Verify calendar sync pulls shoots around today
python "<SKILL_DIR>/carddrop_cli.py" test-calendar --days 7

# Dry-run preview on an SD card or folder (copies nothing)
python "<SKILL_DIR>/carddrop_cli.py" ingest "<sd_path>" --dry-run

# Live ingest on an SD card or folder
python "<SKILL_DIR>/carddrop_cli.py" ingest "<sd_path>"

# Run safe simulated multi-shoot demo
python "<SKILL_DIR>/carddrop_cli.py" demo
```

## Troubleshooting & Safety Rules
- **Never deletes originals:** CardDrop only copies from SD cards and verifies file sizes. Re-inserting the same card safely skips already-copied files.
- **No calendar job on that day:** CardDrop clusters unmatched files by time gap (default 90 min) and pops up a clean dialog asking what the shoot was for (or lets the photographer click Auto-Name or Skip).
- **Check background logs:** If the background watcher seems quiet, inspect `~/.carddrop/watcher.log`.
- **Reset to test from scratch:** Delete or rename `~/.carddrop/workflow_config.json` (and optionally run `autostart remove`) to test the brand-new photographer experience again.
