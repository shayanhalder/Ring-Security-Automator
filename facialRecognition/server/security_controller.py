"""Arms and disarms the alarm, either on Ring or as a simulation in test mode."""
import logging

from ring.client import RingClient, RingUnavailable
from security_types import SecurityStatus

logger = logging.getLogger(__name__)


class SecurityController:
    def __init__(self, ring: RingClient | None = None, initial_status=SecurityStatus.DISARMED):
        """Without a Ring client this is test mode: changes only affect a simulated status."""
        self._ring = ring
        self._test_status = initial_status
        self._read_failing = False  # the status is polled every second, so only log the first failure

    @property
    def test_mode(self) -> bool:
        return self._ring is None

    def get_security_status(self) -> SecurityStatus | None:
        """The alarm mode, or None if Ring can't be read right now."""
        if self._ring is None:
            return self._test_status
        try:
            status = self._ring.get_status()
        except Exception as e:
            if not self._read_failing:
                self._read_failing = True
                logger.error(f"Could not read the Ring status: {e}", exc_info=not isinstance(e, RingUnavailable))
            return None
        if self._read_failing and status is not None:
            self._read_failing = False
            logger.info("Reading the Ring status works again")
        return status

    def arm_security_away(self) -> bool:
        return self._set_mode(SecurityStatus.AWAY)

    def arm_security_home(self) -> bool:
        return self._set_mode(SecurityStatus.HOME)

    def disarm_security(self) -> bool:
        return self._set_mode(SecurityStatus.DISARMED)

    def _set_mode(self, target: SecurityStatus) -> bool:
        logger.info(f"Setting security to {target.value}...")
        if self._ring is None:
            self._test_status = target
            return True
        try:
            success = self._ring.set_mode(target)
        except RingUnavailable as e:
            logger.error(f"Could not set security to {target.value}: {e}")
            return False
        except Exception:
            logger.exception(f"Could not set security to {target.value}")
            return False
        if success:
            logger.info(f"Security set to {target.value}")
        else:
            logger.error(f"Ring did not switch to {target.value}")
        return success
