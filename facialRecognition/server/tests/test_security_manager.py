"""Run from server/: ../venv/bin/python -m unittest"""
import threading
import time
import unittest

from security_manager import SecurityManager
from security_types import AuthorizedMembers as M, SecurityStatus as S

DELAY = 0.1


class FakeController:
    test_mode = False

    def __init__(self, status):
        self.status = status
        self.calls = []
        self.started = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.fail_next = False
        self.on_status = None

    def get_security_status(self):
        if self.on_status:
            hook, self.on_status = self.on_status, None
            hook()
        return self.status

    def _change(self, target):
        self.calls.append(target)
        self.started.set()
        self.release.wait(5)
        if self.fail_next:
            self.fail_next = False
            return False
        self.status = target
        return True

    def arm_security_away(self):
        return self._change(S.AWAY)

    def disarm_security(self):
        return self._change(S.DISARMED)


def wait_until(condition, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.005)
    return False


class SecurityManagerTest(unittest.TestCase):
    def make(self, status, home=()):
        self.ctl = FakeController(status)
        self.mgr = SecurityManager(self.ctl, members_home=home, arm_delay=DELAY)

    def assertSettles(self, status, calls):
        self.assertTrue(wait_until(lambda: self.ctl.calls == calls and self.mgr._active is None),
                        f"calls: {self.ctl.calls}")
        time.sleep(DELAY * 2)
        self.assertEqual(self.ctl.calls, calls)
        self.assertEqual(self.ctl.status, status)

    def start_blocked_arm(self):
        self.ctl.release.clear()
        self.mgr.set_member_home(M.SHAYAN, False)
        self.assertTrue(self.ctl.started.wait(3))

    def test_last_person_leaving_arms(self):
        self.make(S.DISARMED, [M.SHAYAN])
        self.mgr.set_member_home(M.SHAYAN, False)
        self.assertIsNotNone(self.mgr.snapshot().arm_pending_seconds)
        self.assertSettles(S.AWAY, [S.AWAY])

    def test_does_not_arm_while_someone_is_home(self):
        self.make(S.DISARMED, [M.SHAYAN, M.SOHINI])
        self.mgr.set_member_home(M.SHAYAN, False)
        self.assertSettles(S.DISARMED, [])

    def test_arrival_disarms(self):
        self.make(S.AWAY)
        self.mgr.set_member_home(M.SHAYAN, True)
        self.assertSettles(S.DISARMED, [S.DISARMED])

    def test_arrival_cancels_countdown(self):
        self.make(S.DISARMED, [M.SHAYAN])
        self.mgr.set_member_home(M.SHAYAN, False)
        self.mgr.set_member_home(M.SHAYAN, True)
        self.assertSettles(S.DISARMED, [])

    def test_arrival_while_arming_disarms_afterwards(self):  # bug 1
        self.make(S.DISARMED, [M.SHAYAN])
        self.start_blocked_arm()
        self.mgr.set_member_home(M.SHAYAN, True)
        self.ctl.release.set()
        self.assertSettles(S.DISARMED, [S.AWAY, S.DISARMED])

    def test_arrival_while_arming_disarms_even_if_arming_reports_failure(self):
        self.make(S.DISARMED, [M.SHAYAN])
        self.start_blocked_arm()
        self.ctl.fail_next = True
        self.mgr.set_member_home(M.SHAYAN, True)
        self.ctl.release.set()
        self.assertSettles(S.DISARMED, [S.AWAY, S.DISARMED])

    def test_leaving_while_disarming_arms_afterwards(self):
        self.make(S.AWAY)
        self.ctl.release.clear()
        self.mgr.set_member_home(M.SHAYAN, True)
        self.assertTrue(self.ctl.started.wait(3))
        self.mgr.set_member_home(M.SHAYAN, False)
        self.ctl.release.set()
        self.assertSettles(S.AWAY, [S.DISARMED, S.AWAY])

    def test_arrival_during_timer_status_check_does_not_arm(self):
        self.make(S.DISARMED, [M.SHAYAN])
        self.mgr.set_member_home(M.SHAYAN, False)
        self.ctl.on_status = lambda: self.mgr.set_member_home(M.SHAYAN, True)
        self.assertSettles(S.DISARMED, [])

    def test_face_during_countdown_delays_arming(self):  # bug 2
        self.make(S.DISARMED, [M.SHAYAN])
        self.mgr.set_member_home(M.SHAYAN, False)
        for _ in range(5):
            time.sleep(DELAY / 2)
            self.mgr.face_recognized("SHAYAN")
        self.assertEqual(self.ctl.calls, [])
        self.assertSettles(S.AWAY, [S.AWAY])

    def test_reports_status_reads_but_not_overtaken_ones(self):
        seen = []
        self.make(S.AWAY)
        self.mgr._on_status = seen.append

        def newer_read():
            self.ctl.status = S.DISARMED
            self.mgr.get_status()
            self.ctl.status = S.AWAY  # what the older, slower read returns

        self.ctl.on_status = newer_read
        self.mgr.get_status()
        self.assertEqual(seen, [S.DISARMED])

    def test_face_without_countdown_does_not_start_one(self):
        self.make(S.DISARMED)
        self.mgr.face_recognized("SHAYAN")
        self.assertSettles(S.DISARMED, [])

    def test_face_disarms_once_and_marks_that_person_home(self):
        self.make(S.AWAY)
        self.ctl.release.clear()
        self.mgr.face_recognized("SHAYAN")
        self.mgr.face_recognized("SOHINI")
        self.ctl.release.set()
        self.assertSettles(S.DISARMED, [S.DISARMED])
        self.assertEqual([m for m, home in self.mgr.snapshot().members.items() if home], [M.SHAYAN])


if __name__ == "__main__":
    unittest.main()
