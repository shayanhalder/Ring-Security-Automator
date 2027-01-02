"""Gets Ring's one-time login code: from Messages, Twilio, or `./service.sh code`. Every function here blocks."""
import json
import logging
import os
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from config import LOG_DIR

logger = logging.getLogger(__name__)

IMSG_POLL_INTERVAL = 2.0
IMSG_COMMAND_TIMEOUT = 10
RECENT_CHAT_LIMIT = 20
TIMESTAMP_SLACK = timedelta(seconds=2)  # carrier timestamps can be rounded down to the second
OPENCLAW_TIMEOUT = 5
MANUAL_POLL_INTERVAL = 1.0

MANUAL_CODE_PATH = LOG_DIR / "ring-code"  # written by `./service.sh code`
SERVICE_SCRIPT = Path(__file__).parents[2] / "service.sh"

SIX_DIGITS = re.compile(r"\b([0-9]{6})\b")


def _enabled(name: str) -> bool:
    return os.getenv(name) == "true"


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, "").strip() or default


def _env_seconds(name: str, default_ms: int) -> float:
    """Read a setting given in milliseconds; missing or invalid values use the default."""
    try:
        value = int(_env(name))
    except ValueError:
        value = 0
    return (value if value > 0 else default_ms) / 1000


def get_otp_code(requested_at: datetime) -> str:
    """Return the code Ring texted after `requested_at`."""
    if _enabled("ENABLE_IMESSAGE_OTP"):
        try:
            return wait_for_imessage_code(requested_at)
        except Exception as e:
            logger.warning(f"[OTP] Could not read the code from Messages, falling back: {e}")

    if _enabled("ENABLE_TWILIO_OTP"):
        return request_code_by_sms()

    MANUAL_CODE_PATH.unlink(missing_ok=True)  # an old code
    if _enabled("ENABLE_OPENCLAW_WEBHOOK") and _env("OPENCLAW_WEBHOOK_TOKEN"):
        try:
            notify_openclaw()
        except Exception as e:
            logger.warning(f"[OTP] Failed to notify OpenClaw, waiting for a manual code: {e}")

    return wait_for_manual_code()


def wait_for_manual_code() -> str:
    logger.warning(f"[OTP] Ring needs a one-time code. Run: {SERVICE_SCRIPT} code 123456")
    while True:
        try:
            code = MANUAL_CODE_PATH.read_text().strip()
        except FileNotFoundError:
            time.sleep(MANUAL_POLL_INTERVAL)
            continue
        MANUAL_CODE_PATH.unlink()
        if re.fullmatch(r"[0-9]{6}", code):
            logger.info("[OTP] Received one-time code")
            return code
        logger.warning("[OTP] Ignored a code that isn't 6 digits")


# --- Messages on this Mac ---

def _run_imsg(*args: str) -> list[dict]:
    # imsg --json prints one JSON object per line
    result = subprocess.run(["imsg", *args, "--no-contacts", "--json"],
                            capture_output=True, text=True, timeout=IMSG_COMMAND_TIMEOUT, check=True)
    return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]


def _parse_ring_message(message: dict) -> str | None:
    expected_sender = _env("RING_OTP_SENDER")
    if message.get("is_from_me") or (expected_sender and message.get("sender") != expected_sender):
        return None
    text = message.get("text") or ""
    if not re.search(r"\bring\b", text, re.IGNORECASE):
        return None
    match = SIX_DIGITS.search(text)
    return match.group(1) if match else None


def _find_imessage_code(since: datetime) -> str | None:
    newest = None
    since_arg = since.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    for chat in _run_imsg("chats", "--limit", str(RECENT_CHAT_LIMIT)):
        last_message_at = chat.get("last_message_at")
        if not last_message_at or datetime.fromisoformat(last_message_at).timestamp() < since.timestamp():
            continue
        for message in _run_imsg("history", "--chat-id", str(chat["id"]), "--limit", "10", "--start", since_arg):
            code = _parse_ring_message(message)
            received_at = datetime.fromisoformat(message["created_at"]).timestamp()
            if code and received_at >= since.timestamp() and (newest is None or received_at > newest[0]):
                newest = (received_at, code)
    return newest[1] if newest else None


def wait_for_imessage_code(requested_at: datetime) -> str:
    """Wait for the code that iPhone Text Message Forwarding delivers to Messages on this Mac."""
    timeout = _env_seconds("IMESSAGE_OTP_TIMEOUT_MS", 90000)
    deadline = time.monotonic() + timeout
    logger.info("[OTP] Waiting for the Ring code to arrive in Messages...")
    while time.monotonic() < deadline:
        code = _find_imessage_code(requested_at - TIMESTAMP_SLACK)
        if code:
            logger.info("[OTP] Received one-time code via Messages")
            return code
        time.sleep(IMSG_POLL_INTERVAL)
    raise TimeoutError(f"No Ring code arrived in Messages within {timeout:g}s")


# --- Twilio ---

def _parse_sms_reply(body: str | None) -> str | None:
    text = (body or "").strip()
    match = SIX_DIGITS.search(text)
    if match:
        return match.group(1)
    return text if re.fullmatch(r"[0-9]+", text) else None


def request_code_by_sms() -> str:
    """Text the user asking for the code, then wait for the reply."""
    from twilio.rest import Client  # slow to import, and only needed here

    client = Client(os.environ["TWILIO_ACCOUNT_SID"], os.environ["TWILIO_AUTH_TOKEN"])
    twilio_number = re.sub(r"\s", "", os.environ["TWILIO_PHONE_NUMBER"])
    user_number = re.sub(r"\s", "", os.environ["OTP_PHONE_NUMBER"])
    timeout = _env_seconds("OTP_TIMEOUT_MS", 300000)
    poll_interval = _env_seconds("OTP_POLL_INTERVAL_MS", 2000)

    sent_at = datetime.now(timezone.utc)
    logger.info("[OTP] Sending SMS request for one-time code...")
    client.messages.create(
        body="Ring login needs your one-time code. Reply with the 6-digit code.",
        from_=twilio_number,
        to=user_number,
    )

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        replies = client.messages.list(from_=user_number, to=twilio_number, date_sent_after=sent_at, limit=10)
        for reply in replies:
            code = _parse_sms_reply(reply.body) if reply.direction == "inbound" else None
            if code:
                logger.info("[OTP] Received one-time code via SMS")
                return code
        time.sleep(poll_interval)
    raise TimeoutError(f"Timed out waiting for OTP SMS reply after {timeout:g}s")


# --- OpenClaw ---

def notify_openclaw():
    """Ask OpenClaw to get the code over Discord and pass it to `./service.sh code`."""
    discord_user_id = _env("OPENCLAW_DISCORD_USER_ID")
    target_hint = 'kind: "direct"' + (f' and target: "user:{discord_user_id}"' if discord_user_id else "")

    message = " ".join([
        "The Ring security server is waiting for a 6-digit one-time code.",
        f'Find the Discord DM conversation ({target_hint}) using conversations_list({{ channel: "discord" }}), '
        "then send a short DM asking for the 6-digit Ring OTP via conversations_send "
        "(do not call conversations_turn) and end this turn with NO_REPLY.",
        "Once the user replies in this DM with the 6-digit code, validate it strictly matches 6 digits and "
        f'pass it to the server by running: "{SERVICE_SCRIPT}" code <CODE>',
        "Do not echo passwords or tokens.",
    ])
    response = requests.post(
        _env("OPENCLAW_WEBHOOK_URL", "http://127.0.0.1:18789/hooks/agent"),
        headers={
            "Authorization": f"Bearer {_env('OPENCLAW_WEBHOOK_TOKEN')}",
            "Idempotency-Key": f"ring-otp-{int(time.time() * 1000)}",
        },
        json={
            "message": message,
            "name": "Ring OTP Request",
            "agentId": _env("OPENCLAW_AGENT_ID", "main"),
            "sessionKey": _env("OPENCLAW_SESSION_KEY", "agent:main:main"),
            "sessionMode": "persistent",
            "deliver": False,
            "timeoutSeconds": 120,
        },
        timeout=OPENCLAW_TIMEOUT,
    )
    response.raise_for_status()
    logger.info("[OTP] Notified OpenClaw webhook for Discord OTP prompt")
