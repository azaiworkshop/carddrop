"""Configuration loading, validation, defaults, and path templating for CardDrop."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_FILENAME = "workflow_config.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "photographer_name": "",
    "destination_root": str(Path.home() / "Pictures" / "Shoots"),
    "backup_root": "",
    "job_folder_template": "{year}/{date}_{job_name}",
    "date_format": "%Y-%m-%d",
    "job_name_style": "spaces",  # "spaces" | "underscores" | "hyphens"
    "media_routing": {
        "photo_raw": "01_Photos/RAW",
        "photo_jpg": "01_Photos/JPG",
        "video": "02_Video",
        "audio": "03_Audio",
        "sidecar": "same_as_parent",  # "same_as_parent" or a relative folder path
    },
    "extra_empty_folders": [
        "04_Exports",
        "05_Delivery",
    ],
    "calendar": {
        "ics_urls": [],
        "ics_files": [],
        "use_macos_apple_calendar": False,
        "macos_calendar_names": [],
        "buffer_before_minutes": 30,
        "buffer_after_minutes": 45,
        "ignore_event_keywords": [
            "lunch",
            "gym",
            "workout",
            "dentist",
            "doctor",
            "blocked",
            "hold",
            "out of office",
            "ooo",
            "personal",
        ],
        "include_all_day_events": True,
    },
    "unmatched": {
        "session_gap_minutes": 90,
        "prompt_user": True,
        "default_prefix": "Untitled_Shoot",
    },
    "copy": {
        "verify_size": True,
        "skip_existing": True,
        "ignore_hidden_files": True,
        "min_file_bytes": 1024,
    },
    "watcher": {
        "poll_interval_seconds": 2.0,
        "settle_delay_seconds": 2.0,
        "require_camera_folders": True,
        "camera_folder_hints": [
            "DCIM",
            "PRIVATE",
            "AVCHD",
            "MP_ROOT",
            "M4ROOT",
            "XDROOT",
            "CLIP",
            "CANONMSC",
            "SONY",
        ],
        "ignored_volume_names": [
            "Macintosh HD",
            "Macintosh HD - Data",
            "Recovery",
            "Preboot",
            "VM",
            "System Reserved",
        ],
    },
    "lightroom": {
        # "folders_only" | "lightroom_master" | "lightroom_per_job"
        "mode": "folders_only",
        "executable_path": "",
        "master_catalog_path": "",
        "template_catalog_path": "",
        "per_job_catalog_subfolder": "00_Lightroom",
        "create_collection": True,
        "collection_set_name": "CardDrop Ingests",
        "default_develop_preset": "",
        # Keyword-to-preset overrides: if shoot name contains key (case-insensitive), use preset
        "preset_rules": {},
        "auto_open_folders": True,
    },
    "video_editor": {
        # Phase 2 hook: ready for Premiere Pro / DaVinci Resolve project scaffolding
        "enabled": False,
        "editor": "none",  # "none" | "premiere" | "davinci"
        "project_subfolder": "06_Project_Files",
        "post_ingest_command": "",
    },
}


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge override into a copy of base."""
    merged = deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


def get_project_root() -> Path:
    """Return the root CardDrop repository directory."""
    return Path(__file__).resolve().parent.parent


def get_carddrop_home(create: bool = True) -> Path:
    """Return the per-user CardDrop data directory (~/.carddrop)."""
    home = Path.home() / ".carddrop"
    if create:
        home.mkdir(parents=True, exist_ok=True)
    return home


def get_lr_queue_dir(create: bool = True) -> Path:
    """Return the Lightroom Classic plugin queue directory (~/.carddrop/lr_queue)."""
    qdir = get_carddrop_home(create=create) / "lr_queue"
    if create:
        qdir.mkdir(parents=True, exist_ok=True)
    return qdir


def resolve_config_path(config_path: str | Path | None = None) -> Path:
    """Find workflow_config.json in explicit path, CWD (if present), or ~/.carddrop/workflow_config.json."""
    if config_path:
        return Path(config_path).expanduser().resolve()
    cwd_candidate = Path.cwd() / DEFAULT_CONFIG_FILENAME
    if cwd_candidate.exists():
        return cwd_candidate
    user_home_candidate = get_carddrop_home(create=False) / DEFAULT_CONFIG_FILENAME
    try:
        if user_home_candidate.exists():
            return user_home_candidate
    except OSError:
        pass
    repo_candidate = get_project_root() / DEFAULT_CONFIG_FILENAME
    if repo_candidate.exists():
        return repo_candidate
    # Default save location for new setups: ~/.carddrop/workflow_config.json
    # so it persists across workspaces and skill updates.
    return user_home_candidate


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load workflow_config.json merged over defaults."""
    path = resolve_config_path(config_path)
    if not path.exists():
        return deepcopy(DEFAULT_CONFIG)
    with path.open("r", encoding="utf-8") as fh:
        raw = json.load(fh)
    if not isinstance(raw, dict):
        raise ValueError(f"Config file must contain a JSON object: {path}")
    return deep_merge(DEFAULT_CONFIG, raw)


def save_config(config: dict[str, Any], config_path: str | Path | None = None) -> Path:
    """Persist configuration as clean indented JSON."""
    path = resolve_config_path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        json.dump(config, fh, indent=2)
        fh.write("\n")
    return path


def sanitize_job_name(name: str, style: str = "spaces") -> str:
    """Make a calendar event title or user shoot name safe for Windows & macOS folders."""
    cleaned = name.strip()
    # Replace illegal Windows/macOS path chars with a clean separator
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        cleaned = "Untitled Shoot"

    if style == "underscores":
        cleaned = re.sub(r"[\s\-]+", "_", cleaned)
        cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    elif style == "hyphens":
        cleaned = re.sub(r"[\s_]+", "-", cleaned)
        cleaned = re.sub(r"-+", "-", cleaned).strip("-")

    # Prevent absurdly long Windows path segments
    return cleaned[:80].rstrip(" .-_") or "Untitled"


def slugify(name: str) -> str:
    """Create a lowercase hyphenated slug."""
    s = sanitize_job_name(name, style="hyphens").lower()
    s = re.sub(r"[^a-z0-9\-]+", "", s)
    s = re.sub(r"-+", "-", s).strip("-")
    return s or "untitled"


def render_job_folder(
    config: dict[str, Any],
    shoot_date: datetime,
    raw_job_name: str,
    root_override: str | Path | None = None,
) -> Path:
    """Expand job_folder_template into a full destination Path."""
    root = Path(root_override or config["destination_root"]).expanduser()
    style = config.get("job_name_style", "spaces")
    date_fmt = config.get("date_format", "%Y-%m-%d")

    safe_name = sanitize_job_name(raw_job_name, style=style)
    tokens = {
        "year": shoot_date.strftime("%Y"),
        "month": shoot_date.strftime("%m"),
        "month_name": shoot_date.strftime("%B"),
        "month_short": shoot_date.strftime("%b"),
        "day": shoot_date.strftime("%d"),
        "date": shoot_date.strftime(date_fmt),
        "job_name": safe_name,
        "job_slug": slugify(raw_job_name),
    }

    template = config.get("job_folder_template", "{year}/{date}_{job_name}")
    rel = template.format(**tokens)
    # Normalize slashes across Windows and Mac
    parts = [p.strip() for p in re.split(r"[\\/]+", rel) if p.strip()]
    return root.joinpath(*parts)
