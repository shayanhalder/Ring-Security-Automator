"""Watches the Raspberry Pi camera, arms/disarms Ring, and serves the dashboard."""
import argparse
import logging
import socket
import threading
import time

from camera_client import PiCameraClient
from config import RingSettings, configure_logging, get_port
from overlay import FrameStream, Overlay
from presence import load_presence, save_presence
from ring.client import RingClient
from ring_log import RingStatusLog
from security_controller import SecurityController
from security_manager import SecurityManager
from security_types import AuthorizedMembers
from vision import FacePipeline
from web import create_app

logger = logging.getLogger(__name__)

FPS_LOG_INTERVAL = 10.0


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-p", "--people", nargs="*", metavar="NAME",
                        help="members who are home at startup (default: whoever was home last time)")
    parser.add_argument("-t", "--test", action="store_true",
                        help="don't actually arm or disarm security")
    parser.add_argument("-f", "--fps", action="store_true", help="log the effective frame rate")
    parser.add_argument("--force-test-otp", action="store_true",
                        help="ignore the saved Ring session, to test the login and one-time code")
    return parser.parse_args()


def get_lan_ip() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
        except OSError:
            return "localhost"


def parse_members(people: list[str]) -> list[AuthorizedMembers]:
    """Accepts names as separate arguments or as one quoted string."""
    members = []
    for name in " ".join(people).upper().split():
        if name in AuthorizedMembers.__members__:
            members.append(AuthorizedMembers[name])
        else:
            logger.warning(f"'{name}' is not an authorized member")
    return members


def process_frame(camera, pipeline, security, overlay, stream):
    frame = camera.get_frame()
    if frame is None:
        return
    faces = pipeline.process(frame)
    for face in faces:
        if face.name is not None:
            security.face_recognized(face.name)
    overlay.draw(frame, faces, security.snapshot())
    stream.update(frame)


def main():
    args = parse_args()
    configure_logging()
    port = get_port()

    members_home = load_presence() if args.people is None else parse_members(args.people)
    logger.info(f"Home at startup: {[member.name for member in members_home]}")
    ring_log = RingStatusLog()
    ring = None
    if not args.test:
        save_presence(members_home)
        ring = RingClient(RingSettings.from_env())
        ring.start(use_saved_session=not args.force_test_otp)
    security = SecurityManager(
        SecurityController(ring), members_home=members_home, on_status=ring_log.record,
        on_presence=None if args.test else save_presence
    )
    security.start_polling()

    logger.info("Loading computer vision models on server...")
    pipeline = FacePipeline()
    logger.info("Models loaded successfully")

    camera, overlay, stream = PiCameraClient(), Overlay(), FrameStream()
    app = create_app(security, stream, ring_log)
    threading.Thread(
        target=lambda: app.run(host='0.0.0.0', port=port, threaded=True), daemon=True
    ).start()
    logger.info(f"Live stream available at http://{get_lan_ip()}:{port}")

    frames, start = 0, time.perf_counter()
    while True:
        try:
            process_frame(camera, pipeline, security, overlay, stream)
        except Exception:
            logger.exception("Error processing frame")
        frames += 1
        elapsed = time.perf_counter() - start
        if args.fps and elapsed >= FPS_LOG_INTERVAL:
            logger.info(f"Effective FPS: {frames / elapsed:.2f}")
            frames, start = 0, time.perf_counter()


if __name__ == '__main__':
    main()
