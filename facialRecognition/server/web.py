"""Flask app: dashboard, video stream, and the arrival/departure endpoints."""
import logging
from datetime import datetime, timedelta, timezone

from flask import Flask, Response, jsonify, make_response, render_template, request

from activity_log import parse_pacific_datetime, read_activity_logs
from config import PACIFIC_TZ
from event_log import ManualOverrideLog, RingStatusLog
from overlay import FrameStream
from security_manager import SecurityManager
from security_types import STATUS_DISPLAY, AuthorizedMembers

logger = logging.getLogger(__name__)


def find_member(name) -> AuthorizedMembers | None:
    if not isinstance(name, str):
        return None
    return AuthorizedMembers.__members__.get(name.strip().upper())


def json_body() -> dict:
    payload = request.get_json(silent=True)
    return payload if isinstance(payload, dict) else {}


def parse_log_range(args, now_utc: datetime) -> tuple[datetime | None, datetime | None]:
    """Turn the activity log filter into (start, end). Raises ValueError with a user-facing message."""
    mode = (args.get('mode') or 'hours').strip().lower()
    if mode == 'all':
        return None, None

    if mode in ('hours', 'days'):
        try:
            amount = float((args.get('value') or ('24' if mode == 'hours' else '7')).strip())
        except ValueError:
            amount = 0
        if not 0 < amount <= 100000:
            raise ValueError(f'Invalid {mode} value')
        return now_utc - timedelta(**{mode: amount}), None

    if mode == 'custom':
        raw_start = (args.get('start') or '').strip()
        raw_end = (args.get('end') or '').strip()
        try:
            start = parse_pacific_datetime(raw_start) if raw_start else None
            end = parse_pacific_datetime(raw_end, is_end=True) if raw_end else None
        except ValueError:
            raise ValueError('Invalid start or end date/time format') from None
        if start and end and start > end:
            raise ValueError('Start date/time must be before end date/time')
        return start, end

    raise ValueError('Invalid filter mode')


def create_app(
    security: SecurityManager,
    stream: FrameStream,
    ring_log: RingStatusLog,
    override_log: ManualOverrideLog,
) -> Flask:
    app = Flask(__name__)

    def dashboard_state() -> dict:
        snapshot = security.snapshot()
        return {
            "security_status": snapshot.status.value,
            "security_status_display": STATUS_DISPLAY[snapshot.status],
            "transitioning": snapshot.transitioning,
            "arm_pending_seconds": snapshot.arm_pending_seconds,
            "members": [
                {"id": member.name, "name": member.value.title(), "is_home": is_home}
                for member, is_home in snapshot.members.items()
            ],
        }

    def report_presence(is_home: bool):
        member = find_member(json_body().get('name'))
        if member is None:
            return 'error: unauthorized member', 401
        logger.info(f"[{member.name}] {'Arrived' if is_home else 'Left'}")
        security.set_member_home(member, is_home)
        resp = make_response("ok", 200)
        resp.headers["X-Ring-Member"] = member.value.title()  # nginx logs this for the activity log
        return resp

    @app.after_request
    def disable_caching(resp):
        if request.endpoint != 'static':
            resp.headers['Cache-Control'] = 'no-store'
        return resp

    @app.get('/')
    def index():
        return render_template('index.html', state=dashboard_state())

    @app.get('/api/state')
    def api_state():
        return jsonify(dashboard_state())

    @app.post('/api/member-state')
    def api_member_state():
        payload = json_body()
        name, is_home = payload.get('name'), payload.get('is_home')
        if not isinstance(name, str) or not isinstance(is_home, bool):
            return jsonify({'error': 'name (string) and is_home (boolean) are required'}), 400
        member = find_member(name)
        if member is None:
            return jsonify({'error': 'unauthorized member'}), 400

        logger.info(f"[{member.value}] Manually set to {'Home' if is_home else 'Away'}")
        override_log.record(member, is_home)  # first, so it's listed before any Ring change it causes
        security.set_member_home(member, is_home)
        return jsonify(dashboard_state())

    @app.get('/api/activity-logs')
    def api_activity_logs():
        now_utc = datetime.now(timezone.utc)
        try:
            start_utc, end_utc = parse_log_range(request.args, now_utc)
        except ValueError as e:
            return jsonify({'error': str(e)}), 400

        entries = (
            ring_log.read(start_utc, end_utc)
            + override_log.read(start_utc, end_utc)
            + read_activity_logs(start_utc, end_utc)
        )
        entries.sort(key=lambda entry: entry['epoch_ms'], reverse=True)
        day_ago = now_utc - timedelta(hours=24)
        return jsonify({
            'entries': entries,
            'count': len(entries),
            'server_now_pst': now_utc.astimezone(PACIFIC_TZ).strftime('%Y-%m-%dT%H:%M'),
            'server_day_ago_pst': day_ago.astimezone(PACIFIC_TZ).strftime('%Y-%m-%dT%H:%M'),
        })

    @app.get('/video_feed')
    def video_feed():
        return Response(stream.mjpeg(), mimetype='multipart/x-mixed-replace; boundary=frame')

    @app.post('/arrived')
    def arrived():
        return report_presence(True)

    @app.post('/left')
    def left():
        return report_presence(False)

    return app
