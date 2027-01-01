"""Signs in to Ring, and answers its "verify your account" prompts."""
import asyncio
import concurrent.futures
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from playwright.async_api import Page, TimeoutError as PlaywrightTimeout

from config import RingSettings
from ring.otp import get_otp_code

logger = logging.getLogger(__name__)

SCREENSHOT_PATH = Path(__file__).parent.parent / "logs" / "ring-login.png"

SIGN_IN_URL = "ring.com/users/sign_in"
VERIFY_IFRAME = 'iframe[title="Verify your account"]'
SUBMIT_BUTTON = 'button[data-testid="submit-button-final-sign-in-card"]'

# seconds
PASSWORD_SUBMIT_DELAY = 4.0
SETTLE_DELAY = 2.0
OTP_INPUT_TIMEOUT = 20.0

ReloginPrompt = Literal["sign_in", "verify_iframe"]


async def run_in_daemon_thread(func, *args):
    """Like asyncio.to_thread, but a call stuck waiting for input can't stop the server from exiting."""
    future = concurrent.futures.Future()

    def run():
        try:
            result = func(*args)
        except BaseException as e:
            outcome = (future.set_exception, e)
        else:
            outcome = (future.set_result, result)
        if future.set_running_or_notify_cancel():
            outcome[0](outcome[1])

    threading.Thread(target=run, name="ring-otp", daemon=True).start()
    return await asyncio.wrap_future(future)


def is_sign_in_page(page: Page) -> bool:
    return SIGN_IN_URL in page.url


async def login(page: Page, settings: RingSettings):
    """Run the full sign-in flow, including the one-time code if Ring asks for it."""
    await page.goto(settings.login_url)

    sign_in = page.frame_locator("iframe")
    await sign_in.locator('input[aria-label="Enter your email address"]').fill(settings.email)
    await sign_in.locator(SUBMIT_BUTTON).click()

    await sign_in.locator('input[aria-label="Enter your password"]').fill(settings.password)
    otp_requested_at = datetime.now(timezone.utc)  # Ring texts the code once the password is submitted
    await sign_in.locator(SUBMIT_BUTTON).click()
    await asyncio.sleep(PASSWORD_SUBMIT_DELAY)

    got_it = page.locator("button", has_text="Got it")
    if await got_it.is_visible():
        await got_it.click()
        await asyncio.sleep(1)

    try:
        await page.screenshot(path=SCREENSHOT_PATH, full_page=True)
    except Exception as e:
        logger.warning(f"Could not save the login screenshot: {e}")

    otp_frame = page.frame_locator("iframe#usiIFrame")
    otp_input = otp_frame.locator('input[aria-label="Enter the 6-digit code you received"]')
    try:
        await otp_input.wait_for(state="attached", timeout=OTP_INPUT_TIMEOUT * 1000)
    except PlaywrightTimeout:
        logger.info("[OTP] Ring did not ask for a one-time code")
        return

    await otp_input.fill(await run_in_daemon_thread(get_otp_code, otp_requested_at))
    await otp_frame.locator("#trustBrowser").click()  # stays signed in for 90 days
    await otp_frame.locator(SUBMIT_BUTTON).click()
    await asyncio.sleep(SETTLE_DELAY)


async def get_relogin_prompt(page: Page) -> ReloginPrompt | None:
    if is_sign_in_page(page):
        return "sign_in"
    if await page.locator(VERIFY_IFRAME).count() > 0:
        return "verify_iframe"
    return None


async def answer_relogin_prompt(page: Page, prompt: ReloginPrompt, settings: RingSettings):
    if prompt == "sign_in":
        logger.info("Redirected to the Ring sign-in page, running the full login flow...")
        await login(page, settings)
        return

    logger.info("Ring asked to verify the account, entering the password...")
    verify = page.frame_locator(VERIFY_IFRAME)
    await verify.locator("#password").fill(settings.password)
    await verify.locator('button[type="submit"].challenge-password-button.captcha-trigger').click()
    await asyncio.sleep(SETTLE_DELAY)
