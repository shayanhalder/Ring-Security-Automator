"""Reads and changes the alarm mode on Ring's web dashboard."""
import asyncio
import logging
import time

from playwright.async_api import Error as PlaywrightError, Locator, Page

from config import RingSettings
from ring.login import ReloginPrompt, answer_relogin_prompt, get_relogin_prompt, is_sign_in_page
from security_types import SecurityStatus

logger = logging.getLogger(__name__)

# seconds
POLL_INTERVAL = 0.25
SETTLE_DELAY = 2.0
STATUS_TIMEOUT = 10.0
RELOAD_STATUS_TIMEOUT = 30.0
CONNECT_TIMEOUT = 15.0
CONFIRM_TIMEOUT = 30.0
MODAL_TIMEOUT = 5.0  # how long "Back to Dashboard" may take to appear once the mode has changed

MODE_BUTTONS = {
    SecurityStatus.AWAY: 'div[aria-label="To arm & set to away mode, press this button."]',
    SecurityStatus.DISARMED: 'div[aria-label="To disarm your Ring Alarm system, press this button."]',
    SecurityStatus.HOME: 'div[aria-label="To arm & set to home mode, press this button."]',
}

DISMISS_SELECTORS = [
    'button[data-testid="modal__accept-button"]',
    'button:has-text("Back to Dashboard")',
    'div[data-testid="modal__close-button"]',
    '[role="alertdialog"] [aria-label*="close" i]',
    '[role="dialog"] button[aria-label*="close" i]',
    '[role="dialog"] button:has-text("Got it")',
    '[role="dialog"] button:has-text("Dismiss")',
]


class RingDashboard:
    """One logged-in dashboard tab. Calls must not overlap."""

    def __init__(self, page: Page, settings: RingSettings):
        self._page = page
        self._settings = settings

    # --- public ---

    async def get_status(self) -> SecurityStatus:
        await self._resolve_relogin()
        status = await self._wait_for_status(STATUS_TIMEOUT)
        if status != SecurityStatus.UNKNOWN:
            return status
        logger.info("Ring status is unavailable or stuck connecting, reloading the dashboard...")
        return await self.reload()

    async def reload(self) -> SecurityStatus:
        await self._open()
        await self._clear_blocking_modal()
        status = await self._wait_for_status(RELOAD_STATUS_TIMEOUT)
        await self.save_session()
        return status

    async def set_mode(self, target: SecurityStatus) -> bool:
        """Switch the alarm mode. Returns False if Ring still shows a different mode afterwards."""
        await self._clear_blocking_modal()
        if await self._wait_for_status(CONNECT_TIMEOUT) == target:
            logger.info(f"Ring is already in {target.value} mode")
            return True

        button = self._page.locator(MODE_BUTTONS[target])
        await button.click()
        await asyncio.sleep(SETTLE_DELAY)

        prompt = await self._resolve_relogin()
        if prompt:
            await self._clear_blocking_modal()
            # The click may have gone through before or after the login, so only retry if it didn't.
            if await self._wait_for_status(CONNECT_TIMEOUT) != target:
                if prompt == "sign_in" or await _is_visible(button):
                    logger.info("Logged in again, retrying the mode change...")
                    await button.click()
                    await asyncio.sleep(SETTLE_DELAY)
                    await self._resolve_relogin()

        return await self._confirm_mode(target)

    async def save_session(self):
        if not is_sign_in_page(self._page):
            path = self._settings.session_path
            temp_path = path.with_suffix(".tmp")
            temp_path.touch(mode=0o600)  # it holds login cookies
            await self._page.context.storage_state(path=temp_path)
            temp_path.replace(path)  # so stopping the server can't leave half a file

    # --- helpers ---

    async def _open(self):
        await self._page.goto(self._settings.dashboard_url)
        await asyncio.sleep(SETTLE_DELAY)

    async def _resolve_relogin(self) -> ReloginPrompt | None:
        """Log in again if Ring asks for it. Returns the kind of prompt that was answered."""
        prompt = await get_relogin_prompt(self._page)
        if prompt:
            await answer_relogin_prompt(self._page, prompt, self._settings)
            await self._open()
            await self.save_session()
        return prompt

    async def _read_status(self) -> SecurityStatus | None:
        """The mode shown right now, or None if it's missing or still connecting."""
        label = self._page.locator("p#alarm-mode-label")
        try:
            if not await label.is_visible():
                return None
            text = (await label.text_content(timeout=1000) or "").strip()
        except PlaywrightError:
            return None  # the page is changing
        if not text or "connecting" in text.lower():
            return None
        try:
            return SecurityStatus(text)
        except ValueError:
            return SecurityStatus.UNKNOWN

    async def _wait_for_status(self, timeout: float) -> SecurityStatus:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = await self._read_status()
            if status is not None:
                return status
            await asyncio.sleep(POLL_INTERVAL)
        return SecurityStatus.UNKNOWN

    async def _confirm_mode(self, target: SecurityStatus) -> bool:
        """Wait for Ring to show the new mode, closing the "Back to Dashboard" dialog if it appears."""
        back_button = self._page.get_by_role("button", name="Back to Dashboard")
        deadline = time.monotonic() + CONFIRM_TIMEOUT
        modal_deadline = None
        closed = False
        status = None
        while time.monotonic() < deadline:
            if await _is_visible(back_button):
                closed = await _try_click(back_button)
            status = await self._read_status()
            if status == target:
                modal_deadline = modal_deadline or time.monotonic() + MODAL_TIMEOUT
                if closed or time.monotonic() >= modal_deadline:
                    return True
            await asyncio.sleep(POLL_INTERVAL)

        if status in (None, SecurityStatus.UNKNOWN):
            # E.g. the label may show something else during the exit delay. The click itself worked.
            logger.warning(f"Could not confirm that Ring switched to {target.value}")
            return True
        return status == target

    async def _clear_blocking_modal(self):
        await self._resolve_relogin()

        backdrop = self._page.locator('div[class*="styled__Backdrop"]').first
        if not await _is_visible(backdrop):
            return

        logger.info("A dialog is covering the Ring dashboard, closing it...")
        for selector in DISMISS_SELECTORS:
            button = self._page.locator(selector).first
            if await _is_visible(button):
                await _try_click(button)
                await asyncio.sleep(0.5)
                if not await _is_visible(backdrop):
                    return

        await self._page.keyboard.press("Escape")
        await asyncio.sleep(0.5)
        if await _is_visible(backdrop):
            logger.info("The dialog is still open, reloading the dashboard...")
            await self._open()
            await self._resolve_relogin()


async def _is_visible(locator: Locator) -> bool:
    try:
        return await locator.is_visible()
    except PlaywrightError:
        return False


async def _try_click(locator: Locator) -> bool:
    try:
        await locator.click(timeout=5000)
        return True
    except PlaywrightError:
        return False
