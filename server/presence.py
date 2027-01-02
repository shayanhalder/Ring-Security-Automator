"""Remembers who is home, so a restart doesn't forget."""
import json
import logging
import os
from pathlib import Path
from typing import Iterable

from security_types import AuthorizedMembers

logger = logging.getLogger(__name__)

PRESENCE_PATH = Path(__file__).parent.parent / "presence.json"


def load_presence(path: Path = PRESENCE_PATH) -> list[AuthorizedMembers]:
    try:
        names = json.loads(path.read_text())["home"]
        return [AuthorizedMembers[name] for name in names if name in AuthorizedMembers.__members__]
    except FileNotFoundError:
        logger.warning("Nobody is marked home: no saved presence yet")
    except (OSError, ValueError, KeyError, TypeError) as e:
        logger.error(f"Nobody is marked home: could not read the saved presence: {e}")
    return []


def save_presence(members: Iterable[AuthorizedMembers], path: Path = PRESENCE_PATH):
    temp_path = path.with_suffix(".tmp")
    try:
        temp_path.write_text(json.dumps({"home": [member.name for member in members]}) + "\n")
        os.replace(temp_path, path)  # so a crash can't leave half a file
    except OSError as e:
        logger.error(f"Could not save who is home: {e}")
