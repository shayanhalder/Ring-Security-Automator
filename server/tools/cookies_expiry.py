"""Prints when each cookie in the saved Ring session expires."""
import json
from datetime import datetime
from pathlib import Path

SESSION_PATH = Path(__file__).parents[2] / "session.json"


def main():
    cookies = json.loads(SESSION_PATH.read_text())["cookies"]
    for number, cookie in enumerate(cookies, 1):
        expires = cookie["expires"]
        when = "when the browser closes" if expires == -1 else f"{datetime.fromtimestamp(expires):%m/%d/%Y %H:%M}"
        print(f"{number:2}. {cookie['name']}\n    Expires: {when}\n    Domain: {cookie['domain']}\n")


if __name__ == "__main__":
    main()
