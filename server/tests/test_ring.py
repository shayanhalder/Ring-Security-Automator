"""Drives the real Ring code in Chromium against a fake Ring site."""
import json
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright

from config import PACIFIC_TZ, RingSettings
from ring import otp
from ring.client import RingClient, RingUnavailable, is_reload_paused, next_restart
from security_controller import SecurityController
from security_types import SecurityStatus as S

LABELS = {
    "Away": "To arm & set to away mode, press this button.",
    "Disarmed": "To disarm your Ring Alarm system, press this button.",
    "Home": "To arm & set to home mode, press this button.",
}
SIGN_IN_PATH = "/ring.com/users/sign_in"
SUBMIT = '<button data-testid="submit-button-final-sign-in-card" onclick="next()">Continue</button>'

DASHBOARD = """
<p id="alarm-mode-label">Connecting...</p>
%s
<div id="extra"></div>
<script>
const post = (path, body) => fetch(path, {method: 'POST', body});
async function show() { document.getElementById('alarm-mode-label').textContent = await (await fetch('/mode')).text(); }
async function setMode(mode) {
  const result = await (await post('/click', mode)).text();
  if (result === 'verify') {
    extra.innerHTML = '<iframe title="Verify your account" src="/verify"></iframe>';
  } else if (result === 'sign_in') {
    location = '%s';
  } else if (result === 'ok') {
    extra.innerHTML = '<div class="styled__Backdrop-x" style="position:fixed;inset:0">'
      + '<button onclick="post(\\'/back\\'); extra.innerHTML=\\'\\'">Back to Dashboard</button></div>';
    show();
  }
}
setTimeout(show, 100);
</script>
""" % ("".join(f'<div role="button" aria-label="{label.replace("&", "&amp;")}" onclick="setMode(\'{mode}\')">{mode}</div>'
               for mode, label in LABELS.items()), SIGN_IN_PATH)

VERIFY = """<input id="password">
<button type="submit" class="challenge-password-button captcha-trigger"
 onclick="fetch('/verified', {method: 'POST', body: password.value})">Verify</button>"""

SIGN_IN = '<iframe id="usiIFrame" src="/login-form"></iframe>'
LOGIN_FORM = """<div id="form"></div><script>
let step = 0;
const steps = ['<input aria-label="Enter your email address">', '<input aria-label="Enter your password">',
  '<input aria-label="Enter the 6-digit code you received"><input type="checkbox" id="trustBrowser">'];
const values = [];
function draw() { form.innerHTML = steps[step] + `%s`; }
async function next() {
  values.push(document.querySelector('input').value);
  if (++step < 3) return draw();
  await fetch('/login', {method: 'POST', body: JSON.stringify([...values, trustBrowser.checked])});
  top.location = '/dashboard';
}
draw();
</script>""" % SUBMIT


class FakeRing(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.mode = "Disarmed"
        self.logged_in = True
        self.prompt = None  # what the next click runs into: "verify", "sign_in" or "ignore"
        self.clicks, self.logins, self.passwords, self.backs = [], [], [], 0
        threading.Thread(target=self.serve_forever, daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body="", status=200, **headers):
        self.send_response(status)
        self.send_header("Content-Type", "text/html")
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        ring = self.server
        if self.path == "/dashboard":
            if ring.logged_in:
                self.reply(DASHBOARD)
            else:
                self.reply(status=302, Location=SIGN_IN_PATH)
        else:
            self.reply({SIGN_IN_PATH: SIGN_IN, "/login-form": LOGIN_FORM, "/verify": VERIFY,
                        "/mode": ring.mode}.get(self.path, ""))

    def do_POST(self):
        ring = self.server
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        if self.path == "/click":
            ring.clicks.append(body)
            prompt = ring.prompt
            if prompt == "sign_in":
                ring.logged_in = False
            if prompt in ("verify", "sign_in"):
                ring.prompt = None
            if prompt is None:
                ring.mode = body
            self.reply(prompt or "ok")
            return
        if self.path == "/login":
            ring.logins.append(json.loads(body))
            ring.logged_in = True
            self.reply(Set_Cookie="session=new; Max-Age=9999; Path=/")
            return
        if self.path == "/verified":
            ring.passwords.append(body)
        elif self.path == "/back":
            ring.backs += 1
        self.reply()


def chromium_installed() -> bool:
    with sync_playwright() as p:
        return Path(p.chromium.executable_path).exists()


@unittest.skipUnless(chromium_installed(), "run `playwright install chromium` first")
class RingClientTest(unittest.TestCase):
    def setUp(self):
        for name, value in {
            "ring.client.PAGE_LOAD_DELAY": 0.3, "ring.login.PASSWORD_SUBMIT_DELAY": 0.3,
            "ring.login.SETTLE_DELAY": 0.3, "ring.dashboard.SETTLE_DELAY": 0.3,
            "ring.dashboard.CONFIRM_TIMEOUT": 2, "ring.dashboard.MODAL_TIMEOUT": 1,
        }.items():
            self.enterContext(patch(name, value))
        self.get_code = self.enterContext(patch("ring.login.get_otp_code", return_value="123456"))
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("ring.login.SCREENSHOT_PATH", folder / "login.png"))

        self.site = FakeRing()
        self.addCleanup(self.site.server_close)
        self.addCleanup(self.site.shutdown)
        self.settings = RingSettings("me@example.com", "secret", self.site.url + SIGN_IN_PATH,
                                     self.site.url + "/dashboard", headless=True,
                                     session_path=folder / "session.json")
        self.ring = RingClient(self.settings)

    def start(self):
        self.ring.start()
        self.addCleanup(self.ring.stop)
        return SecurityController(self.ring)

    def test_changes_mode_and_closes_the_dialog(self):
        controller = self.start()
        self.assertEqual(controller.get_security_status(), S.DISARMED)
        for change, status in ((controller.arm_security_away, S.AWAY), (controller.arm_security_home, S.HOME),
                               (controller.disarm_security, S.DISARMED)):
            self.assertTrue(change())
            self.assertEqual(controller.get_security_status(), status)
        self.assertEqual(self.site.clicks, ["Away", "Home", "Disarmed"])
        self.assertEqual(self.site.backs, 3)

    def test_does_not_click_when_already_in_the_mode(self):
        self.assertTrue(self.start().disarm_security())
        self.assertEqual(self.site.clicks, [])

    def test_reports_failure_when_ring_ignores_the_click(self):
        self.site.prompt = "ignore"
        self.assertFalse(self.start().arm_security_away())

    def test_verifies_the_account_and_retries(self):
        self.site.prompt = "verify"
        self.assertTrue(self.start().arm_security_away())
        self.assertEqual(self.site.passwords, ["secret"])
        self.assertEqual(self.site.clicks, ["Away", "Away"])
        self.assertEqual(self.site.mode, "Away")

    def test_logs_in_again_and_retries(self):
        self.site.prompt = "sign_in"
        self.assertTrue(self.start().arm_security_away())
        self.assertEqual(self.site.logins, [["me@example.com", "secret", "123456", True]])
        self.assertEqual(self.site.mode, "Away")

    def test_logs_in_at_startup_and_saves_the_session(self):
        self.site.logged_in = False
        self.assertEqual(self.start().get_security_status(), S.DISARMED)
        self.assertEqual(self.site.logins, [["me@example.com", "secret", "123456", True]])
        cookies = json.loads(self.settings.session_path.read_text())["cookies"]
        self.assertEqual([cookie["value"] for cookie in cookies], ["new"])
        self.assertEqual(self.settings.session_path.stat().st_mode & 0o777, 0o600)

    def test_drops_requests_that_waited_too_long(self):
        """An arm request stuck behind a login must not run once the login is done."""
        code_entered = threading.Event()
        self.addCleanup(code_entered.set)
        self.get_code.side_effect = lambda _: code_entered.wait(20) and "123456"
        self.site.logged_in = False
        self.start()
        with patch("ring.client.CHANGE_TIMEOUT", 0.5), self.assertRaises(RingUnavailable):
            self.ring.set_mode(S.AWAY)
        code_entered.set()
        self.assertEqual(self.ring.get_status(), S.DISARMED)
        self.assertEqual(self.site.clicks, [])

    def test_calls_from_many_threads(self):
        controller = self.start()
        results = []
        threads = [threading.Thread(target=lambda: results.append(controller.get_security_status())) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        self.assertEqual(results, [S.DISARMED] * 8)

    def test_opens_once_the_network_is_back(self):
        online = self.settings
        offline = RingSettings(online.email, online.password, online.login_url, "http://127.0.0.1:1/dashboard",
                               headless=True, session_path=online.session_path)
        self.ring._settings = offline
        with patch("ring.client.OFFLINE_RETRY_DELAY", 0.5), self.assertLogs("ring.client", "WARNING") as logs:
            controller = self.start()
            deadline = time.monotonic() + 10
            while not logs.output and time.monotonic() < deadline:
                time.sleep(0.05)
            self.ring._settings = online
            self.assertEqual(controller.get_security_status(), S.DISARMED)
        self.assertIn("Could not reach Ring", logs.output[0])

    def test_reloads_and_restarts(self):
        with patch("ring.client.RELOAD_INTERVAL", 0.2), patch("ring.client.is_reload_paused", return_value=False), \
                self.assertLogs("ring.client", "INFO") as logs, \
                patch("ring.client.next_restart", side_effect=[
                    datetime.now(PACIFIC_TZ) + timedelta(seconds=2), datetime.now(PACIFIC_TZ) + timedelta(days=1)]):
            self.start()
            deadline = time.monotonic() + 15
            while "Ring browser restarted" not in str(logs.output) and time.monotonic() < deadline:
                time.sleep(0.1)
        self.assertIn("Reloaded the Ring dashboard (status: Disarmed)", str(logs.output))
        self.assertIn("Ring browser restarted", str(logs.output))


class ScheduleTest(unittest.TestCase):
    def test_reload_pause(self):
        paused = [h for h in range(24) if is_reload_paused(datetime(2027, 1, 1, h, tzinfo=PACIFIC_TZ))]
        self.assertEqual(paused, [0, 1, 2, 3, 4, 5, 6, 23])

    def test_next_restart(self):
        at = lambda day, hour, minute: datetime(2027, 1, day, hour, minute, tzinfo=PACIFIC_TZ)
        self.assertEqual(next_restart(at(1, 3, 14)), at(1, 3, 15))
        self.assertEqual(next_restart(at(1, 3, 15)), at(2, 3, 15))


class OtpTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)

    def message(self, text, seconds=1, **extra):
        created_at = (self.now + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")
        return {"text": text, "is_from_me": False, "sender": "RING", "created_at": created_at, **extra}

    def find(self, *messages):
        chats = [{"id": 1, "last_message_at": self.message("")["created_at"]}, {"id": 2}]
        with patch("ring.otp._run_imsg", side_effect=lambda command, *_: chats if command == "chats" else messages):
            return otp._find_imessage_code(self.now)

    def test_finds_the_newest_ring_code(self):
        self.assertEqual(self.find(self.message("Your Ring code is 222222", 2),
                                   self.message("Your Ring code is 111111", 1)), "222222")

    def test_ignores_other_messages(self):
        with patch.dict(os.environ, RING_OTP_SENDER="RING"):
            self.assertIsNone(self.find(
                self.message("Your Ring code is 111111", -60), self.message("Your bank code is 111111"),
                self.message("Ring 111111", is_from_me=True), self.message("Ring 111111", sender="other"),
                self.message("Ring order 1234567")))

    def test_falls_back_in_order(self):
        with patch.dict(os.environ, ENABLE_IMESSAGE_OTP="true", ENABLE_TWILIO_OTP="true"), \
                patch("ring.otp.wait_for_imessage_code", side_effect=TimeoutError), \
                patch("ring.otp.request_code_by_sms", return_value="333333"):
            self.assertEqual(otp.get_otp_code(self.now), "333333")

    def test_twilio_reply(self):
        reply = lambda body, direction="inbound": type("Reply", (), {"body": body, "direction": direction})
        env = dict.fromkeys(("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_PHONE_NUMBER", "OTP_PHONE_NUMBER"), "x")
        with patch.dict(os.environ, env), patch("twilio.rest.Client") as client:
            client.return_value.messages.list.return_value = [reply("999999", "outbound-api"), reply("it's 444444")]
            self.assertEqual(otp.request_code_by_sms(), "444444")

    def test_openclaw_is_told_how_to_pass_on_the_code(self):
        with patch("ring.otp.requests.post") as post:
            otp.notify_openclaw()
        self.assertIn('/service.sh" code <CODE>', post.call_args.kwargs["json"]["message"])
        self.assertTrue(os.access(otp.SERVICE_SCRIPT, os.X_OK))

    def test_manual_code_ignores_old_and_invalid_ones(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "code"
        path.write_text("111111")  # left over from an earlier login
        later = ["12345", "555555\n"]
        disabled = dict.fromkeys(("ENABLE_IMESSAGE_OTP", "ENABLE_TWILIO_OTP", "ENABLE_OPENCLAW_WEBHOOK"), "false")
        with patch.dict(os.environ, disabled), patch("ring.otp.MANUAL_CODE_PATH", path), \
                patch("ring.otp.time.sleep", side_effect=lambda _: path.write_text(later.pop(0))):
            self.assertEqual(otp.get_otp_code(self.now), "555555")
        self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
