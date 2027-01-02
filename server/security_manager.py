"""Decides when to arm and disarm, based on who is home and which faces are seen."""
import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable

from security_types import AuthorizedMembers, SecurityStatus

logger = logging.getLogger(__name__)

ARM_DELAY = 10
STATUS_POLL_INTERVAL = 1.0
OWN_CHANGE_WINDOW = 120.0  # how long Ring may take to show a change we made, e.g. after the exit delay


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

    Called from the frame loop, Flask request threads, timers and its own status polling thread. `_lock` guards all
    state and is never held during a controller call, because those can take up to 30 seconds.
    """

    def __init__(self, controller, members_home=(), arm_delay: float = ARM_DELAY,
                 on_status: Callable[[SecurityStatus, bool], None] | None = None,
                 on_presence: Callable[[list[AuthorizedMembers]], None] | None = None):
        self._controller = controller
        # Called with every status read from Ring, in order, and whether this server caused it (not in test mode)
        self._on_status = on_status
        self._on_presence = on_presence  # called with everyone who is home, when that changes
        self._arm_delay = arm_delay
        self._lock = threading.RLock()
        self._home = {member: member in members_home for member in AuthorizedMembers}

        self._arm_timer: threading.Timer | None = None
        self._arm_deadline: float | None = None

        self._active: _Change | None = None  # change being applied right now
        self._queued: _Change | None = None  # latest change requested in the meantime

        self._own_change: tuple[SecurityStatus, float] | None = None  # our change Ring hasn't shown yet, and its deadline

        self._status = SecurityStatus.UNKNOWN  # last known status
        self._reads_started = 0
        self._last_read_used = 0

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
                    self._set_home(member, True)

        with self._lock:
            if self._expected_status(self._status) == SecurityStatus.AWAY:
                logger.info("[ALERT]: Disarming security")
                self._request_change(_Change(SecurityStatus.DISARMED, mark_home))

    # --- state ---

    def start_polling(self):
        """Keep the status up to date from a background thread."""
        threading.Thread(target=self._poll_status, name="ring-status", daemon=True).start()

    def get_status(self) -> SecurityStatus:
        """The last known status. Never waits for Ring, so it's safe in the frame loop."""
        with self._lock:
            return self._status

    def refresh_status(self) -> SecurityStatus:
        """Read the status from Ring, which can take up to 30 seconds if it's slow."""
        with self._lock:
            if self._active is not None:
                return self._status  # Ring can't answer until the change is done
        return self._read_status()

    def snapshot(self) -> SecuritySnapshot:
        with self._lock:
            return SecuritySnapshot(
                status=self._status,
                transitioning=self._active is not None,
                arm_pending_seconds=(
                    max(0.0, round(self._arm_deadline - time.monotonic(), 1))
                    if self._arm_deadline is not None
                    else None
                ),
                members=dict(self._home),
            )

    def _poll_status(self):
        while True:
            try:
                self.refresh_status()
            except Exception:
                logger.exception("Error reading Ring status")
            time.sleep(STATUS_POLL_INTERVAL)

    def _read_status(self) -> SecurityStatus:
        with self._lock:
            self._reads_started += 1
            read_id = self._reads_started

        status = self._controller.get_security_status()
        with self._lock:
            # Ignore a slow read that a newer one has overtaken; its status may be outdated.
            if status is not None and read_id > self._last_read_used:
                self._last_read_used = read_id
                self._status = status
                by_server = self._is_own_change(status)
                if self._on_status and not self._controller.test_mode:
                    self._on_status(status, by_server)
            return self._status

    def _is_own_change(self, status: SecurityStatus) -> bool:
        """Whether this status is the result of our last change. Call with the lock held."""
        if self._own_change is None:
            return False
        target, deadline = self._own_change
        if time.monotonic() > deadline:
            self._own_change = None
            return False
        if status != target:
            return False
        self._own_change = None  # if Ring switches to it again later, that wasn't us
        return True

    # --- presence ---

    def _member_arrived(self, member: AuthorizedMembers):
        with self._lock:
            self._set_home(member, True)
            self._cancel_arm_timer()

        status = self.refresh_status()
        with self._lock:
            if self._anyone_home() and self._expected_status(status) == SecurityStatus.AWAY:
                logger.info("[ALERT]: Disarming security")
                self._request_change(_Change(SecurityStatus.DISARMED))

    def _member_left(self, member: AuthorizedMembers):
        with self._lock:
            self._set_home(member, False)
            if self._anyone_home():
                return

        status = self.refresh_status()
        with self._lock:
            if not self._anyone_home() and self._expected_status(status) != SecurityStatus.AWAY:
                self._start_arm_timer()

    def _set_home(self, member: AuthorizedMembers, is_home: bool):
        """Call with the lock held."""
        if self._home[member] != is_home:
            self._home[member] = is_home
            if self._on_presence:
                self._on_presence([m for m, home in self._home.items() if home])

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

        status = self.refresh_status()
        with self._lock:
            # Checked again here: someone may have arrived during the status request.
            if not self._anyone_home() and self._expected_status(status) != SecurityStatus.AWAY:
                logger.info("[ALERT]: Arming security")
                self._request_change(_Change(SecurityStatus.AWAY))

    # --- arm/disarm requests (call with the lock held) ---

    def _expected_status(self, current: SecurityStatus) -> SecurityStatus:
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
                self._last_read_used = self._reads_started  # reads begun before now are outdated
                # Even if it failed: a change that timed out can still go through.
                self._own_change = (change.target, time.monotonic() + OWN_CHANGE_WINDOW)
                if success:
                    self._status = change.target
                more_to_do = self._queued is not None
            if not more_to_do:
                # Confirm with Ring before finishing, so nothing acts on the old status.
                try:
                    self._read_status()
                except Exception:
                    logger.exception("Error reading Ring status")

            with self._lock:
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
