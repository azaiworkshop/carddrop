"""Lightroom Classic handoff (Master Catalog, Per-Job Catalog via template, Develop Presets)
and cross-platform folder opening."""

from __future__ import annotations

import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from carddrop.config import (
    get_carddrop_home,
    get_lr_queue_dir,
    get_project_root,
    sanitize_job_name,
)


def detect_lightroom_executable(configured_path: str = "") -> Path | None:
    """Locate Adobe Lightroom Classic on Windows or macOS."""
    if configured_path:
        p = Path(configured_path).expanduser()
        if p.exists():
            return p

    sys_name = platform.system()
    candidates: list[Path] = []
    if sys_name == "Windows":
        candidates = [
            Path(r"C:\Program Files\Adobe\Adobe Lightroom Classic\Lightroom.exe"),
            Path(r"C:\Program Files\Adobe\Adobe Lightroom Classic CC\Lightroom.exe"),
            Path(r"C:\Program Files (x86)\Adobe\Adobe Lightroom Classic\Lightroom.exe"),
        ]
    elif sys_name == "Darwin":
        candidates = [
            Path("/Applications/Adobe Lightroom Classic/Adobe Lightroom Classic.app"),
            Path("/Applications/Adobe Lightroom Classic CC/Adobe Lightroom Classic CC.app"),
        ]

    for cand in candidates:
        if cand.exists():
            return cand
    return None


def get_lightroom_modules_dir() -> Path | None:
    """Return Lightroom Classic's auto-loaded Modules directory on Windows or macOS."""
    sys_name = platform.system()
    if sys_name == "Windows":
        appdata = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
        return appdata / "Adobe" / "Lightroom" / "Modules"
    if sys_name == "Darwin":
        return Path.home() / "Library" / "Application Support" / "Adobe" / "Lightroom" / "Modules"
    return None


def get_bundled_plugin_dir() -> Path:
    """Return the path to CardDrop.lrplugin bundled inside the CardDrop skill/repo."""
    return (get_project_root() / "lightroom_plugin" / "CardDrop.lrplugin").resolve()


def get_bundled_template_catalog() -> Path | None:
    """Return the first available built-in empty template .lrcat (user home first, then skill)."""
    candidates = [
        get_carddrop_home(create=False) / "CardDrop_Template.lrcat",
        get_project_root() / "lightroom_plugin" / "CardDrop_Template.lrcat",
    ]
    for cand in candidates:
        try:
            if cand.is_file():
                return cand.resolve()
        except OSError:
            continue
    return None


def install_lightroom_plugin(
    source_plugin_dir: Path | None = None,
    modules_dir: Path | None = None,
) -> dict[str, Any]:
    """Copy CardDrop.lrplugin directly into Lightroom Classic's auto-load Modules directory."""
    src = (source_plugin_dir or get_bundled_plugin_dir()).expanduser().resolve()
    if not src.exists():
        return {
            "installed": False,
            "platform": platform.system(),
            "error": f"Plugin source not found: {src}",
        }

    target_modules = modules_dir or get_lightroom_modules_dir()
    if target_modules is None:
        return {
            "installed": False,
            "platform": platform.system(),
            "error": "Lightroom Classic Modules directory is only supported on Windows and macOS.",
        }

    target_modules.mkdir(parents=True, exist_ok=True)
    dest = target_modules / "CardDrop.lrplugin"
    updated_existing = dest.exists()
    if updated_existing:
        shutil.rmtree(dest)
    shutil.copytree(src, dest)

    tmpl = get_bundled_template_catalog()
    return {
        "installed": True,
        "platform": platform.system(),
        "source": str(src),
        "destination": str(dest),
        "updated_existing": updated_existing,
        "bundled_template_catalog": str(tmpl) if tmpl else None,
    }


def _dedupe_existing_catalogs(raw_paths: list[str], case_insensitive: bool) -> list[Path]:
    """Normalize, filter to existing .lrcat files, and preserve first-seen order."""
    seen: set[str] = set()
    results: list[Path] = []
    for raw in raw_paths:
        cleaned = raw.strip()
        if not cleaned.lower().endswith(".lrcat"):
            continue
        p = Path(cleaned).expanduser()
        try:
            if not p.is_file():
                continue
            resolved = p.resolve()
        except OSError:
            continue
        key = str(resolved).lower() if case_insensitive else str(resolved)
        if key not in seen:
            seen.add(key)
            results.append(resolved)
    return results


def detect_recent_lightroom_catalogs(prefs_dir: Path | None = None) -> list[Path]:
    """Detect existing recent .lrcat catalogs from Lightroom Classic startup preferences."""
    sys_name = platform.system()
    agprefs_files: list[Path] = []

    if prefs_dir is not None:
        agprefs_files = sorted(prefs_dir.glob("*Startup Preferences.agprefs"))

    if sys_name == "Windows" or agprefs_files:
        target_prefs = prefs_dir or (
            Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
            / "Adobe"
            / "Lightroom"
            / "Preferences"
        )
        if not agprefs_files and target_prefs.exists():
            agprefs_files = sorted(target_prefs.glob("*Startup Preferences.agprefs"))

        raw_candidates: list[str] = []
        for pref_file in agprefs_files:
            try:
                text = pref_file.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for match in re.findall(r'"([^"]+?\.lrcat)"', text, flags=re.IGNORECASE):
                unescaped = match.replace("\\\\", "\\").replace('\\"', '"')
                raw_candidates.append(unescaped)
        return _dedupe_existing_catalogs(raw_candidates, case_insensitive=True)

    if sys_name == "Darwin":
        plist_path = Path.home() / "Library" / "Preferences" / "com.adobe.LightroomClassicCC7.plist"
        if not plist_path.exists():
            return []
        try:
            with plist_path.open("rb") as fh:
                data = plistlib.load(fh)
        except Exception:
            return []
        raw_candidates = []
        for key in ("libraryToLoad20", "recentLibraries20"):
            val = data.get(key)
            if isinstance(val, str):
                raw_candidates.extend(re.findall(r'"([^"]+?\.lrcat)"', val, flags=re.IGNORECASE))
                if val.strip().lower().endswith(".lrcat"):
                    raw_candidates.append(val.strip())
        return _dedupe_existing_catalogs(raw_candidates, case_insensitive=False)

    return []


def save_template_catalog(source_lrcat: str | Path, bundle_in_skill: bool = False) -> dict[str, Any]:
    """Register an empty .lrcat catalog in ~/.carddrop/ (and optionally inside the skill folder)."""
    src = Path(source_lrcat).expanduser().resolve()
    if not src.is_file() or src.suffix.lower() != ".lrcat":
        raise FileNotFoundError(f"Valid .lrcat catalog file not found: {src}")

    user_tmpl = get_carddrop_home(create=True) / "CardDrop_Template.lrcat"
    shutil.copy2(src, user_tmpl)

    bundled_tmpl: Path | None = None
    if bundle_in_skill:
        bundled_tmpl = get_project_root() / "lightroom_plugin" / "CardDrop_Template.lrcat"
        bundled_tmpl.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, bundled_tmpl)

    return {
        "saved": True,
        "source": str(src),
        "user_template": str(user_tmpl),
        "bundled_template": str(bundled_tmpl) if bundled_tmpl else None,
    }


def get_lightroom_plugin_status(
    modules_dir: Path | None = None,
    executable_path: str = "",
) -> dict[str, Any]:
    """Report Lightroom Classic installation, CardDrop plugin status, template catalog, and recent catalogs."""
    lr_exe = detect_lightroom_executable(executable_path)
    target_modules = modules_dir or get_lightroom_modules_dir()
    dest = (target_modules / "CardDrop.lrplugin") if target_modules else None
    plugin_installed = bool(dest and (dest / "Info.lua").exists())
    bundled_tmpl = get_bundled_template_catalog()
    recent = detect_recent_lightroom_catalogs()

    return {
        "platform": platform.system(),
        "lightroom_installed": lr_exe is not None,
        "executable_path": str(lr_exe) if lr_exe else None,
        "plugin_installed": plugin_installed,
        "plugin_path": str(dest) if dest else None,
        "bundled_template_catalog": str(bundled_tmpl) if bundled_tmpl else None,
        "recent_catalogs": [str(p) for p in recent],
    }


def resolve_develop_preset(job_name: str, lr_cfg: dict[str, Any]) -> str:
    """Resolve the Develop Preset name for a job using keyword rules or default preset."""
    rules = lr_cfg.get("preset_rules") or {}
    lower_job = job_name.lower()
    for keyword, preset_name in rules.items():
        if str(keyword).strip() and str(keyword).lower() in lower_job:
            return str(preset_name).strip()
    return str(lr_cfg.get("default_develop_preset", "")).strip()


def open_folder_in_os(folder_path: Path) -> bool:
    """Open a local folder in Windows Explorer, macOS Finder, or Linux file manager."""
    folder_path = folder_path.resolve()
    if not folder_path.exists():
        return False
    sys_name = platform.system()
    try:
        if sys_name == "Windows":
            os.startfile(str(folder_path))  # type: ignore[attr-defined]
        elif sys_name == "Darwin":
            subprocess.Popen(["open", str(folder_path)])
        else:
            subprocess.Popen(["xdg-open", str(folder_path)])
        return True
    except Exception:
        return False


def launch_lightroom_catalog(catalog_path: Path, executable_path: str = "") -> tuple[bool, str]:
    """Launch Adobe Lightroom Classic targeting a specific .lrcat file."""
    catalog_path = catalog_path.resolve()
    if not catalog_path.exists():
        return False, f"Catalog file not found: {catalog_path}"

    sys_name = platform.system()
    lr_exe = detect_lightroom_executable(executable_path)

    try:
        if sys_name == "Windows":
            if lr_exe:
                subprocess.Popen([str(lr_exe), str(catalog_path)])
            else:
                os.startfile(str(catalog_path))  # type: ignore[attr-defined]
            return True, f"Launched Lightroom Classic with {catalog_path.name}"

        if sys_name == "Darwin":
            if lr_exe:
                subprocess.Popen(["open", "-a", str(lr_exe), str(catalog_path)])
            else:
                subprocess.Popen(["open", str(catalog_path)])
            return True, f"Launched Lightroom Classic with {catalog_path.name}"

        return False, "Lightroom Classic is only supported on Windows and macOS."
    except Exception as exc:
        return False, f"Failed to launch Lightroom Classic: {exc}"


def clone_template_catalog(
    template_catalog: Path,
    job_folder: Path,
    job_name: str,
    catalog_subfolder: str = "00_Lightroom",
) -> Path:
    """Copy a clean empty template .lrcat into a job folder as <JobName>.lrcat."""
    template_catalog = template_catalog.expanduser().resolve()
    if not template_catalog.exists():
        raise FileNotFoundError(
            f"Template Lightroom catalog not found at: {template_catalog}\n"
            "Create one clean empty catalog once in Lightroom Classic (File > New Catalog), "
            "close Lightroom, and point 'template_catalog_path' to that .lrcat file."
        )

    dest_dir = job_folder / catalog_subfolder if catalog_subfolder else job_folder
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_cat_name = sanitize_job_name(job_name, style="spaces")
    dest_cat = dest_dir / f"{safe_cat_name}.lrcat"
    if not dest_cat.exists():
        shutil.copy2(template_catalog, dest_cat)
    return dest_cat


def write_lightroom_queue_item(
    target_catalog: Path | str,
    jobs: list[dict[str, Any]],
    lr_cfg: dict[str, Any],
) -> Path:
    """Write a JSON job ticket into ~/.carddrop/lr_queue/ for CardDrop.lrplugin to pick up."""
    queue_dir = get_lr_queue_dir()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    ticket_path = queue_dir / f"ingest_{stamp}.json"

    if isinstance(target_catalog, Path):
        target_str = str(target_catalog.resolve())
    else:
        target_str = str(target_catalog)

    payload = {
        "schema_version": 1,
        "created_at": datetime.now().isoformat(),
        "target_catalog": target_str,
        "create_collection": bool(lr_cfg.get("create_collection", True)),
        "collection_set_name": str(lr_cfg.get("collection_set_name", "CardDrop Ingests")),
        "jobs": jobs,
    }

    # Atomic write via temp file so Lua poller never reads a partial JSON file
    tmp_path = ticket_path.with_suffix(".tmp")
    with tmp_path.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    tmp_path.replace(ticket_path)
    return ticket_path


def prepare_lightroom_handoff(
    ingested_jobs: list[dict[str, Any]],
    config: dict[str, Any],
    dry_run: bool = False,
    launch_apps: bool = True,
) -> dict[str, Any]:
    """Execute the configured Lightroom Classic or folder-opening handoff after copy completes.

    Each item in ingested_jobs expects:
      {"job_name": str, "shoot_date": str, "job_folder": Path, "copied_media": list[Path]}
    """
    lr_cfg = config.get("lightroom", {})
    mode = str(lr_cfg.get("mode", "folders_only")).strip().lower()
    report: dict[str, Any] = {
        "mode": mode,
        "queue_files": [],
        "catalogs": [],
        "opened_folders": [],
        "warnings": [],
    }

    if not ingested_jobs:
        return report

    if mode == "folders_only":
        if not dry_run and launch_apps and lr_cfg.get("auto_open_folders", True):
            for job in ingested_jobs:
                if open_folder_in_os(job["job_folder"]):
                    report["opened_folders"].append(str(job["job_folder"]))
        return report

    if mode == "lightroom_master":
        master_raw = str(lr_cfg.get("master_catalog_path", "")).strip()
        if not master_raw:
            report["warnings"].append(
                "lightroom.master_catalog_path is not set. Falling back to opening folders."
            )
            if not dry_run and launch_apps:
                for job in ingested_jobs:
                    open_folder_in_os(job["job_folder"])
            return report

        master_cat = Path(master_raw).expanduser().resolve()
        queue_jobs = []
        for job in ingested_jobs:
            preset = resolve_develop_preset(job["job_name"], lr_cfg)
            queue_jobs.append(
                {
                    "job_name": job["job_name"],
                    "collection_name": f"{job['shoot_date']} - {job['job_name']}",
                    "job_folder": str(job["job_folder"].resolve()),
                    "develop_preset": preset,
                    "files": [str(p.resolve()) for p in job["copied_media"]],
                }
            )

        if not dry_run:
            ticket = write_lightroom_queue_item(master_cat, queue_jobs, lr_cfg)
            report["queue_files"].append(str(ticket))
            report["catalogs"].append((ingested_jobs[0]["job_name"], master_cat, ingested_jobs[0]["job_folder"]))
            if launch_apps:
                ok, msg = launch_lightroom_catalog(
                    master_cat, str(lr_cfg.get("executable_path", ""))
                )
                if not ok:
                    report["warnings"].append(msg)
        return report

    if mode == "lightroom_per_job":
        tmpl_raw = str(lr_cfg.get("template_catalog_path", "")).strip()
        if tmpl_raw:
            tmpl_path = Path(tmpl_raw).expanduser().resolve()
        else:
            bundled = get_bundled_template_catalog()
            if bundled is None:
                report["warnings"].append(
                    "lightroom.template_catalog_path is not set and no bundled CardDrop_Template.lrcat was found. "
                    "Create one empty catalog in Lightroom Classic and register it with 'carddrop_cli.py lightroom set-template'."
                )
                if not dry_run and launch_apps:
                    for job in ingested_jobs:
                        open_folder_in_os(job["job_folder"])
                return report
            tmpl_path = bundled

        sub = str(lr_cfg.get("per_job_catalog_subfolder", "00_Lightroom")).strip()

        for idx, job in enumerate(ingested_jobs):
            preset = resolve_develop_preset(job["job_name"], lr_cfg)
            if dry_run:
                cat_path = (job["job_folder"] / sub / f"{sanitize_job_name(job['job_name'])}.lrcat")
                report["catalogs"].append((job["job_name"], cat_path, job["job_folder"]))
                continue

            try:
                cat_path = clone_template_catalog(tmpl_path, job["job_folder"], job["job_name"], sub)
            except Exception as exc:
                report["warnings"].append(str(exc))
                continue

            queue_job = {
                "job_name": job["job_name"],
                "collection_name": f"{job['shoot_date']} - {job['job_name']}",
                "job_folder": str(job["job_folder"].resolve()),
                "develop_preset": preset,
                "files": [str(p.resolve()) for p in job["copied_media"]],
            }
            ticket = write_lightroom_queue_item(cat_path, [queue_job], lr_cfg)
            report["queue_files"].append(str(ticket))
            report["catalogs"].append((job["job_name"], cat_path, job["job_folder"]))

            # Launch first catalog immediately (Lightroom Classic holds one catalog at a time)
            if idx == 0 and launch_apps:
                ok, msg = launch_lightroom_catalog(
                    cat_path, str(lr_cfg.get("executable_path", ""))
                )
                if not ok:
                    report["warnings"].append(msg)

        return report

    report["warnings"].append(f"Unknown lightroom.mode '{mode}'. No app launched.")
    return report
