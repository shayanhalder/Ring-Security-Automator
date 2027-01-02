"""Server settings from the environment, and logging setup."""
import logging
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

LOG_DIR = Path(__file__).parent / "logs"
PACIFIC_TZ = ZoneInfo("America/Los_Angeles")
NGINX_ACCESS_LOG_PATH = os.getenv("NGINX_ACCESS_LOG_PATH", "/opt/homebrew/var/log/nginx/access.log")


def get_port() -> int:
    port = os.getenv("PORT")
    if not port:
        raise ValueError("PORT environment variable is not set")
    return int(port)


@dataclass(frozen=True)
class RingSettings:
    email: str
    password: str = field(repr=False)
    login_url: str
    dashboard_url: str
    headless: bool = False
    session_path: Path = Path(__file__).parent.parent / "session.json"  # saved login cookies

    @classmethod
    def from_env(cls) -> "RingSettings":
        names = ("EMAIL", "PASSWORD", "LOGIN_URL", "ACCOUNT_DASHBOARD_URL")
        missing = [name for name in names if not os.getenv(name)]
        if missing:
            raise ValueError(f"Missing Ring settings in .env: {', '.join(missing)}")
        return cls(*(os.environ[name] for name in names), headless=os.getenv("HEADLESS_MODE") == "true")


class PacificFormatter(logging.Formatter):
    """Formatter that renders log timestamps in Pacific time regardless of system timezone."""

    def formatTime(self, record, datefmt=None):
        dt = datetime.fromtimestamp(record.created, PACIFIC_TZ)
        return dt.strftime(datefmt or '%Y-%m-%d %I:%M:%S %p %Z')


def configure_logging():
    """Log to the terminal, or to logs/server.log when running as a service."""
    if sys.stderr.isatty():
        handler = logging.StreamHandler()
    else:
        LOG_DIR.mkdir(exist_ok=True)
        handler = RotatingFileHandler(LOG_DIR / "server.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    for handler in logging.getLogger().handlers:
        handler.setFormatter(PacificFormatter('%(asctime)s [%(levelname)s] %(message)s'))
