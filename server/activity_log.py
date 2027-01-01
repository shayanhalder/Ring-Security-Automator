"""Reads member arrivals and departures, reported by phones or set manually, from the nginx log."""
import logging
import os
import re
from datetime import datetime, timedelta, timezone

from config import NGINX_ACCESS_LOG_PATH, PACIFIC_TZ

logger = logging.getLogger(__name__)

ACTIVITY_REQUEST_RE = re.compile(
    r'\[(?P<ts>[^\]]+)\]\s+"POST /(?P<manual>api/member-state/)?(?P<action>arrived|left)\s+HTTP/[^"]+"\s+(?P<status>\d{3})\b'
)
MEMBER_RE = re.compile(r'\bmember="([^"]*)"\s*$')

# Phones report an arrival twice: on entering the area around home and on joining the home wifi.
DUPLICATE_ARRIVAL_WINDOW = timedelta(minutes=5)


def read_activity_logs(
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    path: str = NGINX_ACCESS_LOG_PATH,
) -> list[dict]:
    """Return successful arrivals and departures in the time range, newest first."""
    if not os.path.exists(path):
        return []

    entries = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                entry = _parse_line(line)
                if entry is not None:
                    entries.append(entry)
    except OSError as exc:
        logger.warning(f"Failed reading nginx access log: {exc}")
        return []

    entries.sort(key=lambda item: item["epoch_ms"])
    # Filter by time last, so a duplicate stays hidden when the first arrival is just out of range.
    entries = [
        entry for entry in _drop_duplicate_arrivals(entries)
        if in_range(datetime.fromtimestamp(entry["epoch_ms"] / 1000, timezone.utc), start_utc, end_utc)
    ]
    entries.reverse()
    return entries


def _drop_duplicate_arrivals(entries: list[dict]) -> list[dict]:
    """Keep only the first of a member's repeated phone arrivals. Expects entries oldest first."""
    window_ms = DUPLICATE_ARRIVAL_WINDOW.total_seconds() * 1000
    kept = []
    last_by_name = {}  # each member's last kept entry, so leaving in between separates two arrivals
    for entry in entries:
        last = last_by_name.get(entry["name"])
        if (
            last is not None
            and entry["name"] != "Unknown"  # could be two different people
            and entry["action"] == last["action"] == "arrived"
            and not entry["note"] and not last["note"]  # manual overrides are always shown
            and entry["epoch_ms"] - last["epoch_ms"] <= window_ms
        ):
            continue
        kept.append(entry)
        last_by_name[entry["name"]] = entry
    return kept


def _parse_line(line: str) -> dict | None:
    request = ACTIVITY_REQUEST_RE.search(line)
    if not request or request.group("status") != "200":
        return None

    try:
        dt = datetime.strptime(request.group("ts"), "%d/%b/%Y:%H:%M:%S %z")
    except ValueError:
        return None

    member = MEMBER_RE.search(line)
    name = member.group(1).strip() if member else ""
    if name in ("", "-"):
        name = "Unknown"
    return make_entry(dt, name, request.group("action"), "manual override" if request.group("manual") else "")


def in_range(dt: datetime, start_utc: datetime | None, end_utc: datetime | None) -> bool:
    return (start_utc is None or dt >= start_utc) and (end_utc is None or dt <= end_utc)


def make_entry(dt: datetime, name: str, action: str, note: str = "") -> dict:
    timestamp = dt.astimezone(PACIFIC_TZ).strftime("%Y-%m-%d %I:%M:%S %p %Z")
    return {
        "timestamp_pst": timestamp,
        "epoch_ms": int(dt.timestamp() * 1000),
        "name": name,
        "action": action,
        "note": note,
        "formatted": f"[{timestamp}] {name} {action}" + (f" ({note})" if note else ""),
    }


def parse_pacific_datetime(raw: str, is_end: bool = False) -> datetime:
    """Parse a dashboard date/time as UTC. An end time without seconds covers its whole minute."""
    cleaned = raw.strip()
    dt = datetime.fromisoformat(cleaned)
    if is_end and len(cleaned) == 16:
        dt = dt.replace(second=59, microsecond=999999)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=PACIFIC_TZ)
    return dt.astimezone(timezone.utc)
