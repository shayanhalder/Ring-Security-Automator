"""Runs the Ring browser on its own thread, and lets any other thread use it."""
import asyncio
import concurrent.futures
import logging
import threading
from datetime import datetime, timedelta

from playwright.async_api import Browser, Error as PlaywrightError, Playwright, async_playwright

from config import PACIFIC_TZ, RingSettings
from ring.dashboard import RingDashboard
from ring.login import login
from security_types import SecurityStatus

logger = logging.getLogger(__name__)

# seconds
STATUS_TIMEOUT = 30.0
CHANGE_TIMEOUT = 120.0  # a change may have to log in again first
PAGE_LOAD_DELAY = 4.0
RELOAD_INTERVAL = 30 * 60
OFFLINE_RETRY_DELAY = 30.0

# Pacific time
RELOAD_PAUSE_START_HOUR = 23
RELOAD_PAUSE_END_HOUR = 7
RESTART_HOUR, RESTART_MINUTE = 3, 15


class RingUnavailable(Exception):
    """The browser is starting, or is busy and didn't get to the request in time."""


def is_reload_paused(now: datetime) -> bool:
    return now.hour >= RELOAD_PAUSE_START_HOUR or now.hour < RELOAD_PAUSE_END_HOUR


def next_restart(now: datetime) -> datetime:
    restart = now.replace(hour=RESTART_HOUR, minute=RESTART_MINUTE, second=0, microsecond=0)
    return restart if restart > now else restart + timedelta(days=1)


class RingClient:
    """Thread-safe, blocking access to the Ring dashboard.

    Playwright objects only work on the event loop that created them, so that loop runs on its own
    thread and every call is handed to it. `_page_lock` makes sure only one task uses the page at a time.
    """

    def __init__(self, settings: RingSettings):
        self._settings = settings
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="ring-browser", daemon=True)
        self._page_lock = asyncio.Lock()
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._dashboard: RingDashboard | None = None
        self._refreshing = False  # a scheduled reload or restart is running
        self._background: list[concurrent.futures.Future] = []

    # --- called from other threads ---

    def start(self, use_saved_session: bool = True):
        """Open Ring in the background. Until it's ready, other calls wait and then time out."""
        self._thread.start()
        # The first task takes the page lock before any later call can.
        for task in (self._first_open(use_saved_session), self._reload_regularly(), self._restart_nightly()):
            self._background.append(asyncio.run_coroutine_threadsafe(task, self._loop))

    def get_status(self) -> SecurityStatus | None:
        """Read the alarm mode, or return None during scheduled maintenance."""
        if self._refreshing:
            return None
        return self._call(lambda dashboard: dashboard.get_status(), STATUS_TIMEOUT)

    def set_mode(self, target: SecurityStatus) -> bool:
        return self._call(lambda dashboard: dashboard.set_mode(target), CHANGE_TIMEOUT)

    def stop(self):
        """Close the browser and end the thread."""
        for future in self._background:
            future.cancel()
        try:
            asyncio.run_coroutine_threadsafe(self._shut_down(), self._loop).result(10)
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(5)
            if not self._thread.is_alive():
                self._loop.close()

    def _call(self, action, timeout: float):
        started = threading.Event()

        async def run():
            async with self._page_lock:
                started.set()
                if self._dashboard is None:
                    raise RingUnavailable("the Ring browser isn't open")
                return await action(self._dashboard)

        future = asyncio.run_coroutine_threadsafe(run(), self._loop)
        try:
            return future.result(timeout)
        except concurrent.futures.TimeoutError:
            if future.done():
                raise  # raised by the action itself
            if started.is_set():
                # Stopping halfway could interrupt a login, so let it finish.
                raise RingUnavailable(f"still working after {timeout:g}s") from None
            # Never run it late: by then, arming or disarming could be wrong.
            future.cancel()
            raise RingUnavailable(f"the browser was busy for {timeout:g}s") from None

    # --- run on the browser thread ---

    async def _first_open(self, use_saved_session: bool):
        async with self._page_lock:
            try:
                await self._open_browser_once_online(use_saved_session)
                logger.info("Ring dashboard is open")
            except Exception:
                logger.exception("Failed to open Ring")

    async def _open_browser_once_online(self, use_saved_session: bool = True):
        """Keep trying while there's no network, e.g. when the Mac has just started."""
        while True:
            try:
                return await self._open_browser(use_saved_session)
            except PlaywrightError as e:
                # Don't retry anything else: every login attempt may make Ring text another code.
                if "net::ERR_" not in e.message:
                    raise
                logger.warning(f"Could not reach Ring, trying again in {OFFLINE_RETRY_DELAY:g}s: "
                               f"{e.message.splitlines()[0]}")
            await asyncio.sleep(OFFLINE_RETRY_DELAY)

    async def _open_browser(self, use_saved_session: bool = True):
        settings = self._settings
        if self._playwright is None:
            self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(headless=settings.headless)
        try:
            has_session = use_saved_session and settings.session_path.exists()
            logger.info("Opening Ring with the saved session..." if has_session
                        else "Opening Ring without a saved session...")
            context = await self._browser.new_context(storage_state=settings.session_path if has_session else None)
            page = await context.new_page()
            dashboard = RingDashboard(page, settings)

            await page.goto(settings.dashboard_url)
            await asyncio.sleep(PAGE_LOAD_DELAY)
            if page.url != settings.dashboard_url:  # Ring redirects when the session has expired
                logger.info("Not logged in to Ring, logging in...")
                await login(page, settings)
                await page.goto(settings.dashboard_url)
                await dashboard.save_session()
        except BaseException:
            await self._close_browser()
            raise
        self._dashboard = dashboard

    async def _close_browser(self):
        browser, self._browser, self._dashboard = self._browser, None, None
        if browser is not None:
            await browser.close()

    async def _shut_down(self):
        await self._close_browser()
        if self._playwright is not None:
            await self._playwright.stop()

    async def _reload(self):
        async with self._page_lock:
            if self._dashboard is None or is_reload_paused(datetime.now(PACIFIC_TZ)):
                return
            self._refreshing = True
            try:
                status = await self._dashboard.reload()
                logger.info(f"Reloaded the Ring dashboard (status: {status.value})")
            finally:
                self._refreshing = False

    async def _restart(self):
        async with self._page_lock:
            self._refreshing = True
            try:
                logger.info("Restarting the Ring browser...")
                try:
                    await self._close_browser()
                except Exception:
                    logger.exception("Error closing the old Ring browser")
                await self._open_browser_once_online()
                logger.info("Ring browser restarted")
            finally:
                self._refreshing = False

    async def _reload_regularly(self):
        while True:
            await asyncio.sleep(RELOAD_INTERVAL)
            try:
                await self._reload()
            except Exception:
                logger.exception("Error reloading the Ring dashboard")

    async def _restart_nightly(self):
        while True:
            restart_at = next_restart(datetime.now(PACIFIC_TZ))
            # Check the clock every minute: a single long sleep would run late if the Mac sleeps.
            while (remaining := (restart_at - datetime.now(PACIFIC_TZ)).total_seconds()) > 0:
                await asyncio.sleep(min(60, remaining))
            try:
                await self._restart()
            except Exception:
                logger.exception("Error restarting the Ring browser")
