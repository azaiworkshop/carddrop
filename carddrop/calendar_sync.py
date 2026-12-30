"""Universal calendar fetching (Google, Apple iCloud, Outlook, HoneyBook/CRM via ICS)
plus optional native macOS Apple Calendar support and media-to-job matching."""

from __future__ import annotations

import platform
import re
import subprocess
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from carddrop.metadata import MediaFile


@dataclass
class CalendarEvent:
    """Normalized local-time calendar event."""

    title: str
    start: datetime  # local naive datetime
    end: datetime  # local naive datetime
    is_all_day: bool = False
    location: str = ""
    description: str = ""
    source: str = ""


@dataclass
class ShootGroup:
    """A cluster of media files matched to one calendar shoot (or an unmatched session)."""

    shoot_date: date
    job_name: str
    matched_event: CalendarEvent | None
    files: list[MediaFile] = field(default_factory=list)
    is_unmatched: bool = False

    @property
    def start_time(self) -> datetime:
        return min(f.captured_at for f in self.files)

    @property
    def end_time(self) -> datetime:
        return max(f.captured_at for f in self.files)

    @property
    def photo_count(self) -> int:
        return sum(1 for f in self.files if f.media_type in ("photo_raw", "photo_jpg"))

    @property
    def video_count(self) -> int:
        return sum(1 for f in self.files if f.media_type == "video")

    @property
    def audio_count(self) -> int:
        return sum(1 for f in self.files if f.media_type == "audio")


def _unfold_ics_lines(raw_text: str) -> list[str]:
    """RFC 5545 line unfolding: lines starting with space/tab continue previous line."""
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    lines: list[str] = []
    for line in normalized.split("\n"):
        if line.startswith((" ", "\t")) and lines:
            lines[-1] += line[1:]
        else:
            lines.append(line)
    return lines


def _unescape_ics_text(val: str) -> str:
    return (
        val.replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
        .strip()
    )


def _parse_ics_datetime(value: str, params: dict[str, str]) -> tuple[datetime | None, bool]:
    """Parse an ICS DTSTART/DTEND into (local naive datetime, is_all_day)."""
    val = value.strip()
    # All-day date format: YYYYMMDD
    if params.get("VALUE", "").upper() == "DATE" or (len(val) == 8 and val.isdigit()):
        try:
            d = datetime.strptime(val[:8], "%Y%m%d")
            return d, True
        except ValueError:
            return None, False

    # UTC format: YYYYMMDDTHHMMSSZ
    if val.endswith("Z"):
        try:
            dt_utc = datetime.strptime(val, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            return dt_utc.astimezone().replace(tzinfo=None), False
        except ValueError:
            return None, False

    # Floating or TZID format: YYYYMMDDTHHMMSS
    try:
        dt = datetime.strptime(val[:15], "%Y%m%dT%H%M%S")
    except ValueError:
        return None, False

    tzid = params.get("TZID", "").strip('"')
    if tzid:
        try:
            tz = ZoneInfo(tzid)
            return dt.replace(tzinfo=tz).astimezone().replace(tzinfo=None), False
        except Exception:
            # Windows TZ names (e.g. "Mountain Standard Time") fallback to local naive
            pass
    return dt, False


def _parse_ics_duration(dur: str) -> timedelta:
    """Parse basic ISO8601 duration like PT1H30M or P1D."""
    m = re.match(
        r"^-?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$",
        dur.strip(),
    )
    if not m:
        return timedelta(hours=1)
    weeks, days, hours, mins, secs = (int(x or 0) for x in m.groups())
    return timedelta(weeks=weeks, days=days, hours=hours, minutes=mins, seconds=secs)


def parse_ics_content(
    ics_text: str,
    target_dates: set[date] | None = None,
    source_label: str = "ics",
) -> list[CalendarEvent]:
    """Parse VEVENT entries from ICS text (including simple daily/weekly RRULEs)."""
    events: list[CalendarEvent] = []
    in_event = False
    props: dict[str, tuple[str, dict[str, str]]] = {}

    min_target = min(target_dates) - timedelta(days=1) if target_dates else None
    max_target = max(target_dates) + timedelta(days=1) if target_dates else None

    for line in _unfold_ics_lines(ics_text):
        upper = line.strip().upper()
        if upper == "BEGIN:VEVENT":
            in_event = True
            props = {}
            continue
        if upper == "END:VEVENT" and in_event:
            in_event = False
            ev = _build_event_from_props(props, source_label)
            if not ev:
                continue

            rrule_val = props.get("RRULE", ("", {}))[0]
            if rrule_val and min_target and max_target:
                events.extend(_expand_simple_rrule(ev, rrule_val, min_target, max_target))
            else:
                if not target_dates or _event_overlaps_dates(ev, target_dates):
                    events.append(ev)
            continue

        if not in_event or ":" not in line:
            continue

        left, value = line.split(":", 1)
        parts = left.split(";")
        prop_name = parts[0].strip().upper()
        params: dict[str, str] = {}
        for p in parts[1:]:
            if "=" in p:
                k, v = p.split("=", 1)
                params[k.strip().upper()] = v.strip()
        props[prop_name] = (value, params)

    events.sort(key=lambda e: (e.start, e.end))
    return events


def _build_event_from_props(
    props: dict[str, tuple[str, dict[str, str]]],
    source_label: str,
) -> CalendarEvent | None:
    if "DTSTART" not in props:
        return None
    status = props.get("STATUS", ("", {}))[0].strip().upper()
    if status == "CANCELLED":
        return None

    start_dt, is_all_day = _parse_ics_datetime(*props["DTSTART"])
    if not start_dt:
        return None

    end_dt: datetime | None = None
    if "DTEND" in props:
        end_dt, _ = _parse_ics_datetime(*props["DTEND"])
    elif "DURATION" in props:
        end_dt = start_dt + _parse_ics_duration(props["DURATION"][0])

    if not end_dt or end_dt <= start_dt:
        end_dt = start_dt + (timedelta(days=1) if is_all_day else timedelta(hours=1))

    title = _unescape_ics_text(props.get("SUMMARY", ("Untitled Event", {}))[0])
    location = _unescape_ics_text(props.get("LOCATION", ("", {}))[0])
    description = _unescape_ics_text(props.get("DESCRIPTION", ("", {}))[0])

    return CalendarEvent(
        title=title,
        start=start_dt,
        end=end_dt,
        is_all_day=is_all_day,
        location=location,
        description=description,
        source=source_label,
    )


def _expand_simple_rrule(
    base_event: CalendarEvent,
    rrule: str,
    window_start: date,
    window_end: date,
) -> list[CalendarEvent]:
    """Expand common DAILY / WEEKLY recurring calendar events into target date window."""
    parts = dict(item.split("=", 1) for item in rrule.upper().split(";") if "=" in item)
    freq = parts.get("FREQ")
    if freq not in ("DAILY", "WEEKLY"):
        return [base_event]

    interval = max(1, int(parts.get("INTERVAL", "1")))
    until_dt: datetime | None = None
    if "UNTIL" in parts:
        until_dt, _ = _parse_ics_datetime(parts["UNTIL"], {})
    max_count = int(parts.get("COUNT", "500"))
    duration = base_event.end - base_event.start

    step = timedelta(days=interval) if freq == "DAILY" else timedelta(weeks=interval)
    cur_start = base_event.start
    expanded: list[CalendarEvent] = []
    occurrences = 0

    while occurrences < max_count and cur_start.date() <= window_end:
        if until_dt and cur_start > until_dt:
            break
        cur_end = cur_start + duration
        if cur_end.date() >= window_start:
            expanded.append(
                CalendarEvent(
                    title=base_event.title,
                    start=cur_start,
                    end=cur_end,
                    is_all_day=base_event.is_all_day,
                    location=base_event.location,
                    description=base_event.description,
                    source=base_event.source,
                )
            )
        cur_start += step
        occurrences += 1
    return expanded


def _event_overlaps_dates(event: CalendarEvent, target_dates: set[date]) -> bool:
    for d in target_dates:
        day_start = datetime.combine(d, time.min)
        day_end = datetime.combine(d, time.max)
        # All-day events have exclusive midnight end date in ICS
        effective_end = event.end - timedelta(seconds=1) if event.is_all_day else event.end
        if event.start <= day_end and effective_end >= day_start:
            return True
    return False


def _fetch_macos_apple_calendar_events(
    target_dates: set[date],
    calendar_names: list[str] | None = None,
) -> list[CalendarEvent]:
    """Optional macOS-only reader for local Apple Calendar via AppleScript."""
    if platform.system() != "Darwin" or not target_dates:
        return []

    start_d = min(target_dates)
    end_d = max(target_dates) + timedelta(days=1)
    filter_clause = ""
    if calendar_names:
        escaped = ", ".join(f'"{c}"' for c in calendar_names)
        filter_clause = f"if name of c is in {{{escaped}}} then"
    else:
        filter_clause = "if true then"

    script = f'''
    set startDate to current date
    set year of startDate to {start_d.year}
    set month of startDate to {start_d.month}
    set day of startDate to {start_d.day}
    set time of startDate to 0

    set endDate to current date
    set year of endDate to {end_d.year}
    set month of endDate to {end_d.month}
    set day of endDate to {end_d.day}
    set time of endDate to 0

    set outputLines to ""
    tell application "Calendar"
        repeat with c in calendars
            {filter_clause}
                set evs to (every event of c whose start date >= startDate and start date < endDate)
                repeat with e in evs
                    set t to summary of e
                    set s to start date of e
                    set en to end date of e
                    set ad to allday event of e
                    set sIso to (year of s as string) & "-" & text -2 thru -1 of ("0" & ((month of s) as integer)) & "-" & text -2 thru -1 of ("0" & (day of s)) & "T" & text -2 thru -1 of ("0" & (hours of s)) & ":" & text -2 thru -1 of ("0" & (minutes of s)) & ":" & text -2 thru -1 of ("0" & (seconds of s))
                    set eIso to (year of en as string) & "-" & text -2 thru -1 of ("0" & ((month of en) as integer)) & "-" & text -2 thru -1 of ("0" & (day of en)) & "T" & text -2 thru -1 of ("0" & (hours of en)) & ":" & text -2 thru -1 of ("0" & (minutes of en)) & ":" & text -2 thru -1 of ("0" & (seconds of en))
                    set outputLines to outputLines & t & "|||" & sIso & "|||" & eIso & "|||" & (ad as string) & linefeed
                end repeat
            end if
        end repeat
    end tell
    return outputLines
    '''

    try:
        proc = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if proc.returncode != 0:
            return []
    except Exception:
        return []

    events: list[CalendarEvent] = []
    for line in proc.stdout.splitlines():
        parts = line.split("|||")
        if len(parts) != 4:
            continue
        title, s_iso, e_iso, ad_str = parts
        try:
            s_dt = datetime.fromisoformat(s_iso.strip())
            e_dt = datetime.fromisoformat(e_iso.strip())
        except ValueError:
            continue
        events.append(
            CalendarEvent(
                title=title.strip(),
                start=s_dt,
                end=e_dt,
                is_all_day=ad_str.strip().lower() == "true",
                source="apple_calendar",
            )
        )
    return events


def load_calendar_events(
    config: dict[str, Any],
    target_dates: set[date],
    extra_ics_files: list[Path] | None = None,
) -> tuple[list[CalendarEvent], list[str]]:
    """Fetch events from all configured ICS URLs, local ICS files, and optional Apple Calendar.

    Returns (events, warnings).
    """
    cal_cfg = config.get("calendar", {})
    events: list[CalendarEvent] = []
    warnings: list[str] = []

    # 1. Remote ICS feed URLs (Google, Apple iCloud, Outlook, HoneyBook, Dubsado, Calendly)
    for raw_url in cal_cfg.get("ics_urls", []):
        url = str(raw_url).strip()
        if not url:
            continue
        # Convert webcal:// links (common from Apple iCloud & HoneyBook) to https://
        if url.lower().startswith("webcal://"):
            url = "https://" + url[len("webcal://") :]
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "CardDrop/1.0 (Calendar Sync)"},
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                text = resp.read().decode("utf-8", errors="replace")
            events.extend(parse_ics_content(text, target_dates, source_label=url))
        except Exception as exc:
            warnings.append(f"Could not fetch calendar URL ({url[:48]}...): {exc}")

    # 2. Local .ics files (offline / exported / demo testing)
    ics_files = [Path(p).expanduser() for p in cal_cfg.get("ics_files", []) if str(p).strip()]
    if extra_ics_files:
        ics_files.extend(extra_ics_files)
    for fpath in ics_files:
        if not fpath.exists():
            warnings.append(f"Local ICS calendar file not found: {fpath}")
            continue
        try:
            text = fpath.read_text(encoding="utf-8", errors="replace")
            events.extend(parse_ics_content(text, target_dates, source_label=str(fpath)))
        except Exception as exc:
            warnings.append(f"Could not read local ICS file ({fpath}): {exc}")

    # 3. Optional macOS native Apple Calendar
    if cal_cfg.get("use_macos_apple_calendar") and platform.system() == "Darwin":
        events.extend(
            _fetch_macos_apple_calendar_events(
                target_dates, cal_cfg.get("macos_calendar_names") or None
            )
        )

    # Filter out ignored personal/non-shoot events
    ignore_words = [w.lower() for w in cal_cfg.get("ignore_event_keywords", []) if str(w).strip()]
    include_all_day = bool(cal_cfg.get("include_all_day_events", True))

    filtered: list[CalendarEvent] = []
    for ev in events:
        if ev.is_all_day and not include_all_day:
            continue
        title_lower = ev.title.lower()
        if any(word in title_lower for word in ignore_words):
            continue
        filtered.append(ev)

    return filtered, warnings


def match_media_to_shoots(
    media_files: list[MediaFile],
    events: list[CalendarEvent],
    config: dict[str, Any],
) -> list[ShootGroup]:
    """Match discovered media files to calendar jobs and cluster unmatched files into sessions."""
    cal_cfg = config.get("calendar", {})
    unmatched_cfg = config.get("unmatched", {})

    buf_before = timedelta(minutes=int(cal_cfg.get("buffer_before_minutes", 30)))
    buf_after = timedelta(minutes=int(cal_cfg.get("buffer_after_minutes", 45)))
    session_gap = timedelta(minutes=int(unmatched_cfg.get("session_gap_minutes", 90)))

    timed_events = [e for e in events if not e.is_all_day]
    all_day_events = [e for e in events if e.is_all_day]

    matched_buckets: dict[tuple[date, str], ShootGroup] = {}
    unmatched_files: list[MediaFile] = []

    for mf in media_files:
        ts = mf.captured_at
        chosen_event: CalendarEvent | None = None

        # 1. Exact containment inside a timed calendar event wins first
        exact_timed = [e for e in timed_events if e.start <= ts <= e.end]
        if exact_timed:
            # Prefer shortest specific event if nested inside a wider block
            chosen_event = min(exact_timed, key=lambda e: (e.end - e.start))
        else:
            # 2. Buffer window around timed events (arrived early / stayed late)
            buffered = [
                e for e in timed_events if (e.start - buf_before) <= ts <= (e.end + buf_after)
            ]
            if buffered:
                # Pick the event whose actual start..end boundary is closest to ts
                def _distance(ev: CalendarEvent) -> float:
                    if ts < ev.start:
                        return (ev.start - ts).total_seconds()
                    if ts > ev.end:
                        return (ts - ev.end).total_seconds()
                    return 0.0

                chosen_event = min(buffered, key=_distance)

        # 3. Fallback to an all-day event covering this date (e.g., "Smith Wedding")
        if not chosen_event:
            day_matches = [
                e
                for e in all_day_events
                if e.start.date() <= ts.date() < e.end.date()
            ]
            if day_matches:
                chosen_event = day_matches[0]

        if chosen_event:
            shoot_day = chosen_event.start.date() if not chosen_event.is_all_day else ts.date()
            key = (shoot_day, f"{chosen_event.title}::{chosen_event.start.isoformat()}")
            if key not in matched_buckets:
                matched_buckets[key] = ShootGroup(
                    shoot_date=shoot_day,
                    job_name=chosen_event.title,
                    matched_event=chosen_event,
                    files=[],
                    is_unmatched=False,
                )
            matched_buckets[key].files.append(mf)
        else:
            unmatched_files.append(mf)

    groups: list[ShootGroup] = list(matched_buckets.values())

    # Cluster unmatched files into distinct sessions by date + time gap
    if unmatched_files:
        unmatched_files.sort(key=lambda m: m.captured_at)
        prefix = unmatched_cfg.get("default_prefix", "Untitled_Shoot")
        clusters: list[list[MediaFile]] = []
        for mf in unmatched_files:
            if not clusters:
                clusters.append([mf])
                continue
            prev = clusters[-1][-1]
            same_day = prev.captured_at.date() == mf.captured_at.date()
            within_gap = (mf.captured_at - prev.captured_at) <= session_gap
            if same_day and within_gap:
                clusters[-1].append(mf)
            else:
                clusters.append([mf])

        per_day_counter: dict[date, int] = {}
        for cluster in clusters:
            sdate = cluster[0].captured_at.date()
            per_day_counter[sdate] = per_day_counter.get(sdate, 0) + 1
            idx = per_day_counter[sdate]
            default_name = prefix if idx == 1 else f"{prefix}_{idx}"
            groups.append(
                ShootGroup(
                    shoot_date=sdate,
                    job_name=default_name,
                    matched_event=None,
                    files=cluster,
                    is_unmatched=True,
                )
            )

    groups.sort(key=lambda g: g.start_time)
    return groups
