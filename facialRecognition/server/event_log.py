"""Events the server records itself, for the dashboard's activity log.

Arrivals and departures reported by phones come from the nginx log instead (see activity_log).
"""
import json
import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from activity_log import in_range, make_entry
from security_types import STATUS_DISPLAY, AuthorizedMembers, SecurityStatus

logger = logging.getLogger(__name__)

LOG_DIR = Path(__file__).parent / "logs"
RING_LOG_PATH = LOG_DIR / "ring_status.jsonl"
OVERRIDE_LOG_PATH = LOG_DIR / "manual_overrides.jsonl"


class EventLog:
    """Append-only file with one JSON line per event."""

    def __init__(self, path: Path):
        self._path = path
        self._lock = threading.Lock()

    def read(self, start_utc: datetime | None = None, end_utc: datetime | None = None) -> list[dict]:
        """Return events in the time range as activity log entries, newest first."""
        with self._lock:
            events = self._load()
        return [
            self._to_entry(dt, event)
            for dt, event in reversed(events)
            if in_range(dt, start_utc, end_utc)
        ]

    def _parse(self, row: dict):
        """Turn a row into an event. Raises ValueError, KeyError or TypeError if it's malformed."""
        raise NotImplementedError

    def _to_entry(self, dt: datetime, event) -> dict:
        raise NotImplementedError

    def _append(self, **fields):
        """Add a row (call with the lock held)."""
        line = json.dumps({"epoch_ms": int(time.time() * 1000), **fields})
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with open(self._path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError as exc:
            logger.warning(f"Failed writing {self._path.name}: {exc}")

    def _load(self) -> list[tuple[datetime, object]]:
        events = []
        try:
            with open(self._path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        row = json.loads(line)
                        dt = datetime.fromtimestamp(row["epoch_ms"] / 1000, timezone.utc)
                        events.append((dt, self._parse(row)))
                    except (ValueError, KeyError, TypeError):
                        continue  # e.g. a line cut short by a power loss
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.warning(f"Failed reading {self._path.name}: {exc}")
        return events


class RingStatusLog(EventLog):
    """Ring status changes, however they were made."""

    def __init__(self, path: Path = RING_LOG_PATH):
        super().__init__(path)
        # Carry on from the last recorded status, so a server restart isn't logged as a change.
        events = self._load()
        self._last = events[-1][1] if events else None

    def record(self, status: SecurityStatus):
        """Save the status if it differs from the last one."""
        if status == SecurityStatus.UNKNOWN:
            return
        with self._lock:
            if status != self._last:
                self._last = status
                self._append(status=status.value)

    def _parse(self, row):
        return SecurityStatus(row["status"])

    def _to_entry(self, dt, status):
        return make_entry(dt, "Ring", STATUS_DISPLAY[status].lower())


class ManualOverrideLog(EventLog):
    """Members marked home or away from the dashboard."""

    def __init__(self, path: Path = OVERRIDE_LOG_PATH):
        super().__init__(path)

    def record(self, member: AuthorizedMembers, is_home: bool):
        with self._lock:
            self._append(member=member.name, is_home=is_home)

    def _parse(self, row):
        return AuthorizedMembers[row["member"]], row["is_home"]

    def _to_entry(self, dt, event):
        member, is_home = event
        return make_entry(dt, member.value.title(), "arrived" if is_home else "left", note="manual override")
