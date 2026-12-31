"""Watches the Raspberry Pi camera, arms/disarms Ring, and serves the dashboard."""
import argparse
import logging
import socket
import threading
import time

from camera_client import PiCameraClient
from config import configure_logging, get_port
from event_log import ManualOverrideLog, RingStatusLog
from overlay import FrameStream, Overlay
from security_controller import SecurityController
from security_manager import SecurityManager
from security_types import AuthorizedMembers
from vision import FacePipeline
from web import create_app

logger = logging.getLogger(__name__)

FPS_LOG_INTERVAL = 10.0


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-p", "--people", nargs="*", default=[], metavar="NAME",
                        help="members who are home at startup")
    parser.add_argument("-t", "--test", action="store_true",
                        help="don't actually arm or disarm security")
    parser.add_argument("-f", "--fps", action="store_true", help="log the effective frame rate")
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
        security.get_status()  # keep logging Ring changes while the camera is down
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

    members_home = parse_members(args.people)
    logger.info(f"Home at startup: {[member.name for member in members_home]}")
    ring_log = RingStatusLog()
    security = SecurityManager(
        SecurityController(test_mode=args.test), members_home=members_home, on_status=ring_log.record
    )

    logger.info("Loading computer vision models on server...")
    pipeline = FacePipeline()
    logger.info("Models loaded successfully")

    camera, overlay, stream = PiCameraClient(), Overlay(), FrameStream()
    app = create_app(security, stream, ring_log, ManualOverrideLog())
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
