"""Run from server/: ../venv/bin/python -m unittest"""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from activity_log import read_activity_logs
from event_log import ManualOverrideLog, RingStatusLog
from overlay import FrameStream
from security_controller import SecurityController
from security_manager import SecurityManager
from security_types import AuthorizedMembers as M, SecurityStatus as S
from web import create_app


class WebTest(unittest.TestCase):
    def setUp(self):
        self.security = SecurityManager(SecurityController(test_mode=True), members_home=[M.SHAYAN])
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ring_log_path = Path(tmp.name) / "logs" / "ring.jsonl"
        self.ring_log = RingStatusLog(self.ring_log_path)
        self.override_log = ManualOverrideLog(Path(tmp.name) / "logs" / "overrides.jsonl")
        self.client = create_app(
            self.security, FrameStream(), self.ring_log, self.override_log
        ).test_client()

    def tearDown(self):
        with self.security._lock:
            self.security._cancel_arm_timer()

    def is_home(self, member):
        return self.security.snapshot().members[member]

    def test_left_and_arrived_need_only_a_name(self):
        resp = self.client.post('/left', json={'name': 'shayan'})
        self.assertEqual((resp.status_code, resp.text), (200, 'ok'))
        self.assertEqual(resp.headers['X-Ring-Member'], 'Shayan')
        self.assertFalse(self.is_home(M.SHAYAN))
        self.assertIsNotNone(self.client.get('/api/state').json['arm_pending_seconds'])

        # phones that still send a device_id keep working
        resp = self.client.post('/arrived', json={'name': 'Shayan ', 'device_id': 'old'})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(self.is_home(M.SHAYAN))
        self.assertIsNone(self.client.get('/api/state').json['arm_pending_seconds'])

    def test_unknown_or_malformed_members_are_rejected(self):
        for body in ({'name': 'nobody'}, {'name': 5}, {}, [], None):
            for path in ('/arrived', '/left'):
                self.assertEqual(self.client.post(path, json=body).status_code, 401)

    def test_member_state(self):
        resp = self.client.post('/api/member-state', json={'name': 'SOHINI', 'is_home': True})
        self.assertEqual(resp.status_code, 200)
        self.assertIn({'id': 'SOHINI', 'name': 'Sohini', 'is_home': True}, resp.json['members'])
        for body in ({'name': 'SOHINI'}, {'name': 'nobody', 'is_home': True}, {'is_home': True}):
            self.assertEqual(self.client.post('/api/member-state', json=body).status_code, 400)

    def test_dashboard_renders_uncached(self):
        resp = self.client.get('/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers['Cache-Control'], 'no-store')
        self.assertIn('Ring Status: Disarmed', resp.text)

    def test_activity_log_filters(self):
        for query in ('', 'mode=days&value=2', 'mode=all', 'mode=custom&start=2026-01-01T00:00'):
            self.assertEqual(self.client.get('/api/activity-logs?' + query).status_code, 200, query)
        for query in ('mode=x', 'mode=hours&value=0', 'mode=days&value=nan', 'mode=custom&start=x',
                      'mode=custom&start=2026-02-01T00:00&end=2026-01-01T00:00'):
            self.assertEqual(self.client.get('/api/activity-logs?' + query).status_code, 400, query)

    def test_ring_log_keeps_only_changes_across_restarts(self):
        for status in (S.DISARMED, S.DISARMED, S.UNKNOWN, S.DISARMED, S.AWAY):
            self.ring_log.record(status)
        with open(self.ring_log_path, "a") as f:
            f.write('{"epoch_ms": 17\n')  # damaged line
        restarted = RingStatusLog(self.ring_log_path)
        restarted.record(S.AWAY)
        restarted.record(S.HOME)
        self.assertEqual([e['action'] for e in restarted.read()], ['armed home', 'armed away', 'disarmed'])

    def test_activity_log_merges_ring_changes_by_time(self):
        def ms(hour):
            return int(datetime(2026, 12, 30, hour, tzinfo=timezone.utc).timestamp() * 1000)
        self.ring_log_path.parent.mkdir()
        self.ring_log_path.write_text(json.dumps({"epoch_ms": ms(19), "status": "Away"}) + "\n")
        members = [{"epoch_ms": ms(20), "name": "Shayan"}, {"epoch_ms": ms(18), "name": "Shayan"}]
        with patch('web.read_activity_logs', return_value=members):
            body = self.client.get('/api/activity-logs?mode=all').json
        self.assertEqual([e['name'] for e in body['entries']], ['Shayan', 'Ring', 'Shayan'])
        self.assertEqual(body['count'], 3)
        self.assertEqual(body['entries'][1]['formatted'], '[2026-12-30 11:00:00 AM PST] Ring armed away')

    def test_only_dashboard_changes_are_logged_as_manual_overrides(self):
        self.client.post('/api/member-state', json={'name': 'SOHINI', 'is_home': True})
        self.client.post('/api/member-state', json={'name': 'SOHINI', 'is_home': False})
        self.client.post('/api/member-state', json={'name': 'nobody', 'is_home': True})
        self.client.post('/arrived', json={'name': 'shayan'})
        with patch('web.read_activity_logs', return_value=[]):
            entries = self.client.get('/api/activity-logs').json['entries']
        self.assertEqual([e['formatted'].split('] ')[1] for e in entries],
                         ['Sohini left (manual override)', 'Sohini arrived (manual override)'])

    def test_activity_log_parsing(self):
        line = '1.1.1.1 - - [{}] "POST /{} HTTP/1.1" {} 2 "-" "-" member="{}"\n'
        with tempfile.NamedTemporaryFile('w', suffix='.log') as f:
            f.write(line.format('30/Dec/2026:10:00:00 -0800', 'left', 200, 'Shayan'))
            f.write(line.format('30/Dec/2026:11:00:00 -0800', 'arrived', 401, '-'))
            f.write(line.format('30/Dec/2026:12:00:00 -0800', 'arrived', 200, '-'))
            f.flush()
            entries = read_activity_logs(path=f.name)
            self.assertEqual([(e['name'], e['action']) for e in entries],
                             [('Unknown', 'arrived'), ('Shayan', 'left')])
            self.assertEqual(entries[1]['timestamp_pst'], '2026-12-30 10:00:00 AM PST')
            noon = datetime(2026, 12, 30, 19, tzinfo=timezone.utc)
            self.assertEqual(len(read_activity_logs(start_utc=noon, path=f.name)), 1)


if __name__ == "__main__":
    unittest.main()
