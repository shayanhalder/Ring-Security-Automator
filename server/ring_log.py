"""Records Ring status changes to disk so the dashboard can show them in the activity log."""
import json
import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from activity_log import in_range, make_entry
from config import LOG_DIR
from security_types import STATUS_DISPLAY, SecurityStatus

logger = logging.getLogger(__name__)

RING_LOG_PATH = LOG_DIR / "ring_status.jsonl"


class RingStatusLog:
    """Append-only file with one JSON line per status change.

    `by_server` is false for changes made outside this server, such as in the Ring app. It's missing
    when that isn't known: in older lines, and in the first line of a new log.
    """

    def __init__(self, path: Path = RING_LOG_PATH):
        self._path = path
        self._lock = threading.Lock()
        # Carry on from the last recorded status, so a server restart isn't logged as a change.
        changes = self._load()
        self._last = changes[-1][1] if changes else None

    def record(self, status: SecurityStatus, by_server: bool):
        """Save the status if it differs from the last one."""
        if status == SecurityStatus.UNKNOWN:
            return
        with self._lock:
            if status == self._last:
                return
            row = {"epoch_ms": int(time.time() * 1000), "status": status.value}
            if self._last is not None:
                row["by_server"] = by_server
            self._last = status
            line = json.dumps(row)
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with open(self._path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except OSError as exc:
                logger.warning(f"Failed writing Ring status log: {exc}")

    def read(self, start_utc: datetime | None = None, end_utc: datetime | None = None) -> list[dict]:
        """Return changes in the time range as activity log entries, newest first."""
        with self._lock:
            changes = self._load()
        return [
            make_entry(dt, "Ring", STATUS_DISPLAY[status].lower(), "manual override" if by_server is False else "")
            for dt, status, by_server in reversed(changes)
            if in_range(dt, start_utc, end_utc)
        ]

    def _load(self) -> list[tuple[datetime, SecurityStatus, bool | None]]:
        changes = []
        try:
            with open(self._path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        row = json.loads(line)
                        dt = datetime.fromtimestamp(row["epoch_ms"] / 1000, timezone.utc)
                        changes.append((dt, SecurityStatus(row["status"]), row.get("by_server")))
                    except (ValueError, KeyError, TypeError):
                        continue  # e.g. a line cut short by a power loss
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.warning(f"Failed reading Ring status log: {exc}")
        return changes
