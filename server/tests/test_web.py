"""Run from server/: ../venv/bin/python -m unittest"""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from activity_log import read_activity_logs
from overlay import FrameStream
from ring_log import RingStatusLog
from security_controller import SecurityController
from security_manager import SecurityManager
from security_types import AuthorizedMembers as M, SecurityStatus as S
from web import create_app


class WebTest(unittest.TestCase):
    def setUp(self):
        self.security = SecurityManager(SecurityController(), members_home=[M.SHAYAN])
        self.security.refresh_status()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ring_log_path = Path(tmp.name) / "logs" / "ring.jsonl"
        self.ring_log = RingStatusLog(self.ring_log_path)
        self.client = create_app(self.security, FrameStream(), self.ring_log).test_client()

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
            for path in ('/arrived', '/left', '/api/member-state/arrived'):
                self.assertEqual(self.client.post(path, json=body).status_code, 401)

    def test_manual_override(self):
        resp = self.client.post('/api/member-state/arrived', json={'name': 'SOHINI'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers['X-Ring-Member'], 'Sohini')
        self.assertIn({'id': 'SOHINI', 'name': 'Sohini', 'is_home': True}, resp.json['members'])
        self.client.post('/api/member-state/left', json={'name': 'SOHINI'})
        self.assertFalse(self.is_home(M.SOHINI))
        self.assertEqual(self.client.post('/api/member-state/x', json={'name': 'SOHINI'}).status_code, 404)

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
            self.ring_log.record(status, by_server=True)
        with open(self.ring_log_path, "a") as f:
            f.write('{"epoch_ms": 17\n')  # damaged line
        restarted = RingStatusLog(self.ring_log_path)
        restarted.record(S.AWAY, by_server=False)
        restarted.record(S.HOME, by_server=True)
        self.assertEqual([e['action'] for e in restarted.read()], ['armed home', 'armed away', 'disarmed'])

    def test_ring_log_marks_changes_made_outside_the_server(self):
        self.ring_log_path.parent.mkdir()
        self.ring_log_path.write_text('{"epoch_ms": 1798844970180, "status": "Away"}\n')  # from before by_server
        log = RingStatusLog(self.ring_log_path)
        log.record(S.DISARMED, by_server=True)
        log.record(S.AWAY, by_server=False)
        self.assertEqual([e['note'] for e in log.read()], ['manual override', '', ''])
        self.assertTrue(log.read()[0]['formatted'].endswith('Ring armed away (manual override)'))

    def test_first_status_in_a_new_ring_log_is_not_marked(self):
        self.ring_log.record(S.DISARMED, by_server=False)
        self.assertEqual(self.ring_log.read()[0]['note'], '')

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

    def test_activity_log_parsing(self):
        line = '1.1.1.1 - - [{}] "POST /{} HTTP/1.1" {} 2 "-" "-" member="{}"\n'
        with tempfile.NamedTemporaryFile('w', suffix='.log') as f:
            f.write(line.format('30/Dec/2026:10:00:00 -0800', 'left', 200, 'Shayan'))
            f.write(line.format('30/Dec/2026:11:00:00 -0800', 'arrived', 401, '-'))
            f.write(line.format('30/Dec/2026:12:00:00 -0800', 'arrived', 200, '-'))
            f.write(line.format('30/Dec/2026:13:00:00 -0800', 'api/member-state/left', 200, 'Sohini'))
            f.write(line.format('30/Dec/2026:14:00:00 -0800', 'api/member-state', 200, '-'))  # old URL
            f.flush()
            entries = read_activity_logs(path=f.name)
            self.assertEqual([(e['name'], e['action']) for e in entries],
                             [('Sohini', 'left'), ('Unknown', 'arrived'), ('Shayan', 'left')])
            self.assertEqual(entries[0]['formatted'],
                             '[2026-12-30 01:00:00 PM PST] Sohini left (manual override)')
            self.assertEqual(entries[2]['formatted'], '[2026-12-30 10:00:00 AM PST] Shayan left')
            noon = datetime(2026, 12, 30, 19, tzinfo=timezone.utc)
            self.assertEqual(len(read_activity_logs(start_utc=noon, path=f.name)), 2)

    def test_activity_log_drops_duplicate_arrivals(self):
        line = '1.1.1.1 - - [30/Dec/2026:{} -0800] "POST /{} HTTP/1.1" 200 2 "-" "-" member="{}"\n'
        manual = 'api/member-state/arrived'
        cases = [
            ('within 5 minutes', [('10:00:00', 'arrived', 'Shayan'), ('10:05:00', 'arrived', 'Shayan')], ['10:00:00']),
            ('too far apart', [('10:00:00', 'arrived', 'Shayan'), ('10:05:01', 'arrived', 'Shayan')],
             ['10:05:01', '10:00:00']),
            ('someone else in between',
             [('10:00:00', 'arrived', 'Shayan'), ('10:01:00', 'arrived', 'Sohini'), ('10:02:00', 'arrived', 'Shayan')],
             ['10:01:00', '10:00:00']),
            ('left in between',
             [('10:00:00', 'arrived', 'Shayan'), ('10:01:00', 'left', 'Shayan'), ('10:02:00', 'arrived', 'Shayan')],
             ['10:02:00', '10:01:00', '10:00:00']),
            ('manual override', [('10:00:00', 'arrived', 'Shayan'), ('10:01:00', manual, 'Shayan')],
             ['10:01:00', '10:00:00']),
            ('unknown member', [('10:00:00', 'arrived', '-'), ('10:01:00', 'arrived', '-')],
             ['10:01:00', '10:00:00']),
        ]
        for label, requests, expected in cases:
            with self.subTest(label), tempfile.NamedTemporaryFile('w', suffix='.log') as f:
                f.writelines(line.format(*r) for r in requests)
                f.flush()
                times = [e['timestamp_pst'].split()[1] for e in read_activity_logs(path=f.name)]
                self.assertEqual(times, expected)

        # the first arrival is just before the range: its duplicate must not show up in its place
        with tempfile.NamedTemporaryFile('w', suffix='.log') as f:
            f.writelines(line.format(t, 'arrived', 'Shayan') for t in ('10:00:00', '10:02:00'))
            f.flush()
            start = datetime(2026, 12, 30, 18, 1, tzinfo=timezone.utc)
            self.assertEqual(read_activity_logs(start_utc=start, path=f.name), [])


if __name__ == "__main__":
    unittest.main()
