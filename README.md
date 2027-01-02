# Ring security server

One Python process that watches the Raspberry Pi camera, serves the dashboard, and arms or disarms Ring. Ring is controlled by driving its web dashboard with Playwright (`server/ring`).

## Setup

1. Copy `.env.example` to `.env` and fill in the settings.
2. Create the virtual environment: `python3 -m venv venv`
3. Run `./service.sh install`. It installs the dependencies and Chromium, then starts the server now and at every login.
4. Open the dashboard and mark who is home.

## Running

The server runs in the background as a launchd agent, and is restarted if it crashes.

| Command | Description |
|---------|-------------|
| `./service.sh status` | Show whether it's running |
| `./service.sh logs` | Follow the log |
| `./service.sh restart` | Restart it, e.g. after changing the code or `.env` |
| `./service.sh stop` | Stop it until the next login or `./service.sh start` |
| `./service.sh uninstall` | Stop it, and don't start it at login |
| `./service.sh code 123456` | Give it the one-time code Ring sent you |

- It needs a logged-in user, so after a power cut it only starts once someone logs in to the Mac.
- Who is home is saved in `presence.json`, and restored after a restart. Arrivals and departures while the server is down are missed.
- The log is `server/logs/server.log`. If the server crashes, the reason is in `server/logs/service-output.log`.

To run it in a terminal instead, stop the service, then run `../venv/bin/python macbook_server.py` from `server`:

| Flag | Description |
|------|-------------|
| `-p NAME ...` | Members who are home, instead of whoever was home last time |
| `-t` | Test mode: simulate arming and disarming, and never open Ring |
| `-f` | Log the frame rate |
| `--force-test-otp` | Ignore the saved Ring session at startup, to test the login and one-time code |

## How Ring is controlled

- The browser runs on its own thread. `RingClient` is the only way in, and is safe to call from any thread.
- Login cookies are saved in `session.json`. Ring asks for a one-time code when they expire. To see when that is, run `venv/bin/python server/tools/cookies_expiry.py`.
- The dashboard tab reloads every 30 minutes, except from 11 PM to 7 AM Pacific. The browser restarts at 3:15 AM Pacific.
- If there is no network when it opens Ring, it retries every 30 seconds. After any other failure, run `./service.sh restart` to try again, or it retries at 3:15 AM.
- After a login, `server/logs/ring-login.png` shows the page that followed the password.

## One-time codes

The server tries each enabled option in this order, and otherwise waits for `./service.sh code 123456`. If the code has expired by then, run `./service.sh restart` to get a new one.

### iMessage

Reads Ring's SMS from Messages on this Mac, so you don't need to do anything. If no code arrives in time, the next option is used.

1. Sign in to Messages on this Mac with the same Apple Account as your iPhone, and stay logged in to the desktop (locking the screen is fine).
2. On the iPhone, turn on this Mac under Settings → Apps → Messages → Text Message Forwarding.
3. Install the reader: `brew install steipete/tap/imsg`
4. Give Python Full Disk Access, because it runs the service. In System Settings → Privacy & Security → Full Disk Access, click +, press Cmd+Shift+G, and paste the path this prints: `venv/bin/python -c "import sys, pathlib; print(pathlib.Path(sys.base_prefix) / 'Resources/Python.app')"`. This applies to every script run by that Python from launchd. Repeat it after Homebrew updates Python.
5. Set `ENABLE_IMESSAGE_OTP=true`. To only accept codes from one sender, set `RING_OTP_SENDER`.

### Twilio

Texts your phone, and waits for you to reply with the code. You need a Twilio number, [10DLC registration](https://www.twilio.com/docs/messaging/compliance/a2p-10dlc) for US numbers, and on a trial account, your own number [verified](https://www.twilio.com/docs/messaging/guides/how-to-use-your-free-trial-account). Set `ENABLE_TWILIO_OTP=true` and the `TWILIO_*` and `OTP_*` settings.

### OpenClaw

Asks you for the code on Discord, then passes it to `./service.sh code`. Set `ENABLE_OPENCLAW_WEBHOOK=true` and the `OPENCLAW_*` settings.

## Tests

From `server`, run `../venv/bin/python -m unittest`. The browser tests use a fake Ring site, and never contact Ring.
