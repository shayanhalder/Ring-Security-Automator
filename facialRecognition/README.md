# Ring security server

One Python process that watches the Raspberry Pi camera, serves the dashboard, and arms or disarms Ring. Ring is controlled by driving its web dashboard with Playwright (`server/ring`).

## Setup

1. Copy `.env.example` to `.env` and fill in the settings.
2. Create the virtual environment: `python3 -m venv venv`
3. From the repo root, run `./run.sh`. It installs the dependencies and Chromium, then starts the server in the tmux session `ring-security`.

Arguments are passed on to the server:

| Flag | Description |
|------|-------------|
| `-p NAME ...` | Members who are home at startup |
| `-t` | Test mode: simulate arming and disarming, and never open Ring |
| `-f` | Log the frame rate |
| `--force-test-otp` | Ignore the saved Ring session at startup, to test the login and one-time code |

## Moving from the TypeScript controller

1. Stop both old servers.
2. Copy the settings from `securityController/.env` into `facialRecognition/.env`, except `OPENCLAW_TMUX_TARGET`: the server now finds its own tmux pane.
3. Copy `securityController/session.json` to `facialRecognition/session.json` to stay logged in.
4. Run `./run.sh`. It also removes the old cron job that restarted the browser.

## How Ring is controlled

- The browser runs on its own thread. `RingClient` is the only way in, and is safe to call from any thread.
- Login cookies are saved in `facialRecognition/session.json`. Ring asks for a one-time code when they expire. To see when that is, run `venv/bin/python server/tools/cookies_expiry.py`.
- The dashboard tab reloads every 30 minutes, except from 11 PM to 7 AM Pacific. The browser restarts at 3:15 AM Pacific.
- If Ring could not be opened at startup, restart the server to try again. Otherwise it retries at 3:15 AM.
- After a login, `server/logs/ring-login.png` shows the page that followed the password.

## One-time codes

The server tries each enabled option in this order, and otherwise asks in the terminal.

### iMessage

Reads Ring's SMS from Messages on this Mac, so you don't need to do anything. If no code arrives in time, the next option is used.

1. Sign in to Messages on this Mac with the same Apple Account as your iPhone, and stay logged in to the desktop (locking the screen is fine).
2. On the iPhone, turn on this Mac under Settings → Apps → Messages → Text Message Forwarding.
3. Install the reader: `brew install steipete/tap/imsg`
4. Give the process that starts the server Full Disk Access. For SSH, use System Settings → General → Sharing → Remote Login → "Allow full disk access for remote users".
5. Set `ENABLE_IMESSAGE_OTP=true`. To only accept codes from one sender, set `RING_OTP_SENDER`.

### Twilio

Texts your phone, and waits for you to reply with the code. You need a Twilio number, [10DLC registration](https://www.twilio.com/docs/messaging/compliance/a2p-10dlc) for US numbers, and on a trial account, your own number [verified](https://www.twilio.com/docs/messaging/guides/how-to-use-your-free-trial-account). Set `ENABLE_TWILIO_OTP=true` and the `TWILIO_*` and `OTP_*` settings.

### OpenClaw

Asks you for the code on Discord, then types it into the server's tmux pane. Set `ENABLE_OPENCLAW_WEBHOOK=true` and the `OPENCLAW_*` settings.

## Tests

From `server`, run `../venv/bin/python -m unittest`. The browser tests use a fake Ring site, and never contact Ring.
