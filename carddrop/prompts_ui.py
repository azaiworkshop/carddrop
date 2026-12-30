"""Cross-platform native GUI dialogs (tkinter) with clean CLI fallback."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Callable


def prompt_unmatched_shoot_name(
    shoot_date_str: str,
    time_range_str: str,
    photo_count: int,
    video_count: int,
    audio_count: int,
    default_name: str,
    use_gui: bool = True,
) -> tuple[str | None, str]:
    """Ask the photographer what an unmatched shoot was for.

    Returns (chosen_name_or_None_if_skipped, action) where action in {"named", "auto", "skip"}.
    """
    counts_parts = []
    if photo_count:
        counts_parts.append(f"{photo_count} photo{'s' if photo_count != 1 else ''}")
    if video_count:
        counts_parts.append(f"{video_count} video{'s' if video_count != 1 else ''}")
    if audio_count:
        counts_parts.append(f"{audio_count} audio")
    counts_label = ", ".join(counts_parts) or "media files"

    if use_gui:
        try:
            return _tk_unmatched_dialog(
                shoot_date_str, time_range_str, counts_label, default_name
            )
        except Exception:
            # Headless / display unavailable -> fall back gracefully to terminal prompt
            pass

    return _cli_unmatched_prompt(
        shoot_date_str, time_range_str, counts_label, default_name
    )


def _tk_unmatched_dialog(
    shoot_date_str: str,
    time_range_str: str,
    counts_label: str,
    default_name: str,
) -> tuple[str | None, str]:
    import tkinter as tk
    from tkinter import ttk

    result: dict[str, str | None] = {"name": default_name, "action": "auto"}

    root = tk.Tk()
    root.title("CardDrop: Name Unmatched Shoot")
    root.resizable(False, False)
    root.attributes("-topmost", True)

    frame = ttk.Frame(root, padding=18)
    frame.grid(row=0, column=0, sticky="nsew")

    ttk.Label(
        frame,
        text="No calendar job found for this shoot",
        font=("Segoe UI", 12, "bold"),
    ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))

    details = (
        f"Date: {shoot_date_str}\n"
        f"Captured: {time_range_str}\n"
        f"Files found: {counts_label}"
    )
    ttk.Label(frame, text=details, justify="left").grid(
        row=1, column=0, columnspan=3, sticky="w", pady=(0, 12)
    )

    ttk.Label(frame, text="What shoot was this? (Leave blank to auto-name)").grid(
        row=2, column=0, columnspan=3, sticky="w", pady=(0, 4)
    )

    entry_var = tk.StringVar(value="")
    entry = ttk.Entry(frame, textvariable=entry_var, width=44)
    entry.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(0, 14))
    entry.focus_set()

    def on_submit(_event=None):
        val = entry_var.get().strip()
        if val:
            result["name"] = val
            result["action"] = "named"
        else:
            result["name"] = default_name
            result["action"] = "auto"
        root.destroy()

    def on_auto():
        result["name"] = default_name
        result["action"] = "auto"
        root.destroy()

    def on_skip():
        result["name"] = None
        result["action"] = "skip"
        root.destroy()

    btn_save = ttk.Button(frame, text="Use Name & Ingest", command=on_submit)
    btn_save.grid(row=4, column=0, padx=(0, 8), sticky="ew")

    btn_auto = ttk.Button(frame, text=f"Auto-Name ({default_name})", command=on_auto)
    btn_auto.grid(row=4, column=1, padx=(0, 8), sticky="ew")

    btn_skip = ttk.Button(frame, text="Skip Group", command=on_skip)
    btn_skip.grid(row=4, column=2, sticky="ew")

    root.bind("<Return>", on_submit)
    root.bind("<Escape>", lambda _e: on_auto())
    root.protocol("WM_DELETE_WINDOW", on_auto)

    # Center on screen
    root.update_idletasks()
    w = root.winfo_width()
    h = root.winfo_height()
    x = (root.winfo_screenwidth() - w) // 2
    y = (root.winfo_screenheight() - h) // 3
    root.geometry(f"+{x}+{y}")

    root.mainloop()
    return result["name"], str(result["action"])


def _cli_unmatched_prompt(
    shoot_date_str: str,
    time_range_str: str,
    counts_label: str,
    default_name: str,
) -> tuple[str | None, str]:
    print("\n" + "=" * 60)
    print("UNMATCHED SHOOT DETECTED (No calendar event matched)")
    print(f"  Date:     {shoot_date_str}")
    print(f"  Time:     {time_range_str}")
    print(f"  Files:    {counts_label}")
    print("=" * 60)
    try:
        ans = input(
            f"What shoot was this? [Enter = '{default_name}', type 'skip' to skip]: "
        ).strip()
    except EOFError:
        return default_name, "auto"

    if ans.lower() == "skip":
        return None, "skip"
    if not ans:
        return default_name, "auto"
    return ans, "named"


def show_multi_catalog_launcher(
    catalog_entries: list[tuple[str, Path, Path]],
    open_catalog_fn: Callable[[Path], None],
    open_folder_fn: Callable[[Path], None],
    use_gui: bool = True,
) -> None:
    """When multiple per-job catalogs are created from one SD card, let the user open each cleanly."""
    if not catalog_entries or not use_gui:
        return
    try:
        import tkinter as tk
        from tkinter import ttk
    except Exception:
        return

    root = tk.Tk()
    root.title("CardDrop: Ingested Shoot Catalogs")
    root.resizable(False, False)

    frame = ttk.Frame(root, padding=16)
    frame.grid(row=0, column=0, sticky="nsew")

    ttk.Label(
        frame,
        text="Multiple shoots ingested! Open any catalog below:",
        font=("Segoe UI", 11, "bold"),
    ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))

    ttk.Label(
        frame,
        text="Lightroom Classic opens one catalog at a time. Catalog #1 was launched automatically.",
    ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(0, 10))

    for idx, (job_name, cat_path, job_folder) in enumerate(catalog_entries, start=1):
        ttk.Label(frame, text=f"{idx}. {job_name}").grid(
            row=idx + 1, column=0, sticky="w", padx=(0, 12), pady=4
        )
        ttk.Button(
            frame,
            text="Open in Lightroom",
            command=lambda p=cat_path: open_catalog_fn(p),
        ).grid(row=idx + 1, column=1, padx=(0, 6), pady=4)
        ttk.Button(
            frame,
            text="Open Folder",
            command=lambda f=job_folder: open_folder_fn(f),
        ).grid(row=idx + 1, column=2, pady=4)

    ttk.Button(frame, text="Done", command=root.destroy).grid(
        row=len(catalog_entries) + 2, column=2, sticky="e", pady=(12, 0)
    )
    root.mainloop()


def format_time_range(start_dt: datetime, end_dt: datetime) -> str:
    """Format a human-friendly time span for dialogs and logs."""
    s = start_dt.strftime("%I:%M %p").lstrip("0")
    e = end_dt.strftime("%I:%M %p").lstrip("0")
    return s if s == e else f"{s} to {e}"
