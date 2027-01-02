"""Run from server/: ../venv/bin/python -m unittest"""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from presence import load_presence, save_presence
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
        self.mgr.refresh_status()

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
        self.mgr._on_status = lambda status, by_server: seen.append(status)

        def newer_read():
            self.ctl.status = S.DISARMED
            self.mgr.refresh_status()
            self.ctl.status = S.AWAY  # what the older, slower read returns

        self.ctl.on_status = newer_read
        self.mgr.refresh_status()
        self.assertEqual(seen, [S.DISARMED])
        self.assertEqual(self.mgr.get_status(), S.DISARMED)

    def test_frame_loop_never_waits_for_a_slow_ring(self):
        self.make(S.DISARMED)
        reading, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        self.ctl.on_status = lambda: (reading.set(), release.wait(5))
        self.mgr.start_polling()
        self.assertTrue(reading.wait(3))
        start = time.monotonic()
        self.mgr.face_recognized("SHAYAN")
        self.assertEqual(self.mgr.snapshot().status, S.DISARMED)
        self.assertLess(time.monotonic() - start, 0.5)

    def test_polling_reports_outside_changes(self):
        seen = []
        self.make(S.DISARMED)
        self.mgr._on_status = lambda status, by_server: seen.append(status)
        with patch("security_manager.STATUS_POLL_INTERVAL", 0.01):
            self.mgr.start_polling()
            self.ctl.status = S.HOME
            self.assertTrue(wait_until(lambda: S.HOME in seen))
            self.assertEqual(self.mgr.get_status(), S.HOME)

    def record_changes(self):
        """Collect (status, by_server) each time the status differs from the last one, like the Ring log."""
        changes = []

        def on_status(status, by_server):
            if status != S.UNKNOWN and (not changes or changes[-1][0] != status):
                changes.append((status, by_server))

        self.mgr._on_status = on_status
        self.mgr.refresh_status()
        return changes

    def app_sets(self, status):
        self.ctl.status = status
        self.mgr.refresh_status()

    def test_tells_own_changes_from_ring_app_changes(self):
        self.make(S.DISARMED)
        changes = self.record_changes()
        self.app_sets(S.AWAY)
        self.mgr.set_member_home(M.SHAYAN, True)
        self.assertSettles(S.DISARMED, [S.DISARMED])
        self.app_sets(S.AWAY)
        self.app_sets(S.DISARMED)  # the same status we set just before, but not by us
        self.assertEqual(changes[1:], [(S.AWAY, False), (S.DISARMED, True), (S.AWAY, False), (S.DISARMED, False)])

    def test_own_change_that_ring_shows_late(self):
        self.make(S.DISARMED, [M.SHAYAN])
        changes = self.record_changes()
        self.start_blocked_arm()

        def exit_delay():
            self.ctl.status = S.UNKNOWN

        self.ctl.on_status = exit_delay
        self.ctl.release.set()
        self.assertTrue(wait_until(lambda: self.mgr._active is None))
        self.app_sets(S.AWAY)
        self.assertEqual(changes[1:], [(S.AWAY, True)])

    def test_failed_change_that_still_goes_through_is_our_own(self):
        self.make(S.AWAY)
        changes = self.record_changes()
        self.ctl.fail_next = True
        self.mgr.face_recognized("SHAYAN")
        self.assertTrue(wait_until(lambda: self.mgr._active is None))
        self.app_sets(S.DISARMED)
        self.assertEqual(changes[1:], [(S.DISARMED, True)])

    def test_old_failed_change_is_not_credited_for_a_later_app_change(self):
        self.make(S.AWAY)
        changes = self.record_changes()
        self.ctl.fail_next = True
        with patch("security_manager.OWN_CHANGE_WINDOW", 0.01):
            self.mgr.face_recognized("SHAYAN")
            self.assertTrue(wait_until(lambda: self.mgr._active is None))
        time.sleep(0.02)
        self.app_sets(S.DISARMED)
        self.assertEqual(changes[1:], [(S.DISARMED, False)])

    def test_arrival_uses_a_fresh_status(self):
        self.make(S.DISARMED)
        self.ctl.status = S.AWAY  # armed in the Ring app since the last poll
        self.mgr.set_member_home(M.SHAYAN, True)
        self.assertSettles(S.DISARMED, [S.DISARMED])

    def test_reports_who_is_home_when_it_changes(self):
        self.make(S.AWAY, [M.SOHINI])
        saved = []
        self.mgr._on_presence = saved.append
        self.mgr.face_recognized("SHAYAN")
        self.assertTrue(wait_until(lambda: saved))
        self.mgr.set_member_home(M.SHAYAN, True)  # no change
        self.mgr.set_member_home(M.SOHINI, False)
        self.assertEqual(saved, [[M.SHAYAN, M.SOHINI], [M.SHAYAN]])

    def test_presence_file(self):
        with tempfile.TemporaryDirectory() as folder, self.assertLogs("presence"):
            path = Path(folder) / "presence.json"
            self.assertEqual(load_presence(path), [])
            save_presence([M.SHAYAN, M.SOHINI], path)
            self.assertEqual(load_presence(path), [M.SHAYAN, M.SOHINI])
            path.write_text("{")
            self.assertEqual(load_presence(path), [])

    def test_face_right_after_a_disarm_does_not_disarm_again(self):
        self.make(S.AWAY)
        self.mgr.face_recognized("SHAYAN")
        for _ in range(100):
            time.sleep(0.001)
            self.mgr.face_recognized("SHAYAN")
        self.assertSettles(S.DISARMED, [S.DISARMED])

    def test_failed_disarm_is_retried_for_the_next_face(self):
        self.make(S.AWAY)
        self.ctl.fail_next = True
        self.mgr.face_recognized("SHAYAN")
        self.assertTrue(wait_until(lambda: self.mgr._active is None))
        self.mgr.face_recognized("SHAYAN")
        self.assertSettles(S.DISARMED, [S.DISARMED, S.DISARMED])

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
