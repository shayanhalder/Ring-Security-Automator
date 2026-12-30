"""Server settings from the environment, and logging setup."""
import logging
import os
from datetime import datetime
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

PACIFIC_TZ = ZoneInfo("America/Los_Angeles")
NGINX_ACCESS_LOG_PATH = os.getenv("NGINX_ACCESS_LOG_PATH", "/opt/homebrew/var/log/nginx/access.log")


def get_port() -> int:
    port = os.getenv("PORT")
    if not port:
        raise ValueError("PORT environment variable is not set")
    return int(port)


class PacificFormatter(logging.Formatter):
    """Formatter that renders log timestamps in Pacific time regardless of system timezone."""

    def formatTime(self, record, datefmt=None):
        dt = datetime.fromtimestamp(record.created, PACIFIC_TZ)
        return dt.strftime(datefmt or '%Y-%m-%d %I:%M:%S %p %Z')


def configure_logging():
    logging.basicConfig(level=logging.INFO)
    for handler in logging.getLogger().handlers:
        handler.setFormatter(PacificFormatter('%(asctime)s [%(levelname)s] %(message)s'))
