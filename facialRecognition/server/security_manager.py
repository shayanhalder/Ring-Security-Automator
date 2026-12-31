"""Decides when to arm and disarm, based on who is home and which faces are seen."""
import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable

from security_types import AuthorizedMembers, SecurityStatus

logger = logging.getLogger(__name__)

ARM_DELAY = 10
STATUS_CACHE_TTL = 1.0


@dataclass(frozen=True)
class SecuritySnapshot:
    status: SecurityStatus
    transitioning: bool
    arm_pending_seconds: float | None
    members: dict[AuthorizedMembers, bool]


@dataclass(frozen=True)
class _Change:
    target: SecurityStatus
    on_success: Callable[[], None] | None = None


class SecurityManager:
    """Thread-safe owner of member presence, the arm countdown and arm/disarm requests.

    Called from the frame loop, Flask request threads and timer threads. `_lock` guards all
    state and is never held during a controller call, because those can take up to 30 seconds.
    """

    def __init__(self, controller, members_home=(), arm_delay: float = ARM_DELAY,
                 on_status: Callable[[SecurityStatus], None] | None = None):
        self._controller = controller
        self._on_status = on_status  # called with every status read from Ring, in order
        self._arm_delay = arm_delay
        self._lock = threading.RLock()
        self._home = {member: member in members_home for member in AuthorizedMembers}

        self._arm_timer: threading.Timer | None = None
        self._arm_deadline: float | None = None

        self._active: _Change | None = None  # change being applied right now
        self._queued: _Change | None = None  # latest change requested in the meantime

        self._cached_status: SecurityStatus | None = None
        self._cached_status_time: float | None = None  # None forces a refresh
        self._reads_started = 0
        self._last_read_reported = 0

    # --- events ---

    def set_member_home(self, member: AuthorizedMembers, is_home: bool):
        if is_home:
            self._member_arrived(member)
        else:
            self._member_left(member)

    def face_recognized(self, name: str):
        """Handle a known face on camera: hold off a pending arm, and disarm if armed away."""
        with self._lock:
            # Restart the countdown instead of cancelling it. The camera often sees people on
            # their way out, and nothing else would arm the house after they are gone.
            if self._arm_timer is not None:
                self._start_arm_timer()

        def mark_home():
            logger.info("Security disarmed")
            member = AuthorizedMembers.__members__.get(name)
            if member is not None:
                with self._lock:
                    self._home[member] = True

        status = self.get_status()
        with self._lock:
            if self._expected_status(status) == SecurityStatus.AWAY:
                logger.info("[ALERT]: Disarming security")
                self._request_change(_Change(SecurityStatus.DISARMED, mark_home))

    # --- state ---

    def get_status(self, force_refresh: bool = False) -> SecurityStatus | None:
        if self._controller.test_mode:
            return self._controller.get_security_status()

        with self._lock:
            if not force_refresh:
                if self._active is not None:
                    return self._cached_status
                if (
                    self._cached_status is not None
                    and self._cached_status_time is not None
                    and time.monotonic() - self._cached_status_time < STATUS_CACHE_TTL
                ):
                    return self._cached_status
            self._reads_started += 1
            read_id = self._reads_started

        status = self._controller.get_security_status()
        with self._lock:
            if status is not None:
                self._cached_status = status
                self._cached_status_time = time.monotonic()
                # Skip a slow read that a newer one has overtaken; its status may be outdated.
                if self._on_status and read_id > self._last_read_reported:
                    self._last_read_reported = read_id
                    self._on_status(status)
            elif self._cached_status is None:
                self._cached_status = SecurityStatus.UNKNOWN
            return self._cached_status

    def snapshot(self) -> SecuritySnapshot:
        status = self.get_status()
        with self._lock:
            return SecuritySnapshot(
                status=status if status is not None else SecurityStatus.UNKNOWN,
                transitioning=self._active is not None,
                arm_pending_seconds=(
                    max(0.0, round(self._arm_deadline - time.monotonic(), 1))
                    if self._arm_deadline is not None
                    else None
                ),
                members=dict(self._home),
            )

    # --- presence ---

    def _member_arrived(self, member: AuthorizedMembers):
        with self._lock:
            self._home[member] = True
            self._cancel_arm_timer()

        status = self.get_status()
        with self._lock:
            if self._anyone_home() and self._expected_status(status) == SecurityStatus.AWAY:
                logger.info("[ALERT]: Disarming security")
                self._request_change(_Change(SecurityStatus.DISARMED))

    def _member_left(self, member: AuthorizedMembers):
        with self._lock:
            self._home[member] = False
            if self._anyone_home():
                return

        status = self.get_status()
        with self._lock:
            if not self._anyone_home() and self._expected_status(status) != SecurityStatus.AWAY:
                self._start_arm_timer()

    def _anyone_home(self) -> bool:
        return any(self._home.values())

    # --- arm countdown (call with the lock held) ---

    def _start_arm_timer(self):
        self._cancel_arm_timer()
        timer = threading.Timer(self._arm_delay, lambda: self._arm_timer_fired(timer))
        timer.daemon = True
        self._arm_timer = timer
        self._arm_deadline = time.monotonic() + self._arm_delay
        timer.start()

    def _cancel_arm_timer(self):
        if self._arm_timer is not None:
            self._arm_timer.cancel()
        self._arm_timer = None
        self._arm_deadline = None

    def _arm_timer_fired(self, timer: threading.Timer):
        with self._lock:
            if self._arm_timer is not timer:
                return  # cancelled or restarted just as it fired
            self._arm_timer = None
            self._arm_deadline = None

        status = self.get_status(force_refresh=True)
        with self._lock:
            # Checked again here: someone may have arrived during the status request.
            if not self._anyone_home() and self._expected_status(status) != SecurityStatus.AWAY:
                logger.info("[ALERT]: Arming security")
                self._request_change(_Change(SecurityStatus.AWAY))

    # --- arm/disarm requests (call with the lock held) ---

    def _expected_status(self, current: SecurityStatus | None) -> SecurityStatus | None:
        """The status once any running and queued changes have finished."""
        change = self._queued or self._active
        return change.target if change is not None else current

    def _request_change(self, change: _Change):
        """Apply a change in the background. If one is running, queue it; the latest wins."""
        if self._active is not None:
            self._queued = change
            return
        self._active = change
        threading.Thread(target=self._run_changes, daemon=True).start()

    def _run_changes(self):
        while True:
            change = self._active
            success = False
            try:
                success = self._apply(change.target)
                if not success:
                    logger.error("Security state change failed")
                elif change.on_success:
                    change.on_success()
            except Exception:
                logger.exception("Security state change failed")

            with self._lock:
                self._cached_status_time = None
                queued, self._queued = self._queued, None
                if success and queued is not None and queued.target == change.target:
                    queued = None  # already there
                self._active = queued
                if queued is None:
                    return

    def _apply(self, target: SecurityStatus) -> bool:
        if target == SecurityStatus.AWAY:
            return self._controller.arm_security_away()
        return self._controller.disarm_security()
