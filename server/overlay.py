"""Draws faces and security status onto frames, and serves them as an MJPEG stream."""
import threading
import time

import cv2
import numpy as np

from security_manager import SecuritySnapshot
from security_types import STATUS_DISPLAY, SecurityStatus

STREAM_MAX_WIDTH = 1152

COLOR_DISARMED = (255, 120, 0)   # blue on stream (drawn on RGB buffer, encoded as BGR)
COLOR_ARMED = (0, 0, 255)        # red on stream
COLOR_FACE = (0, 255, 0)

FONT = cv2.FONT_HERSHEY_SIMPLEX
FONT_SCALE = 0.7
FONT_THICKNESS = 2
MARGIN = 12
SPINNER_RADIUS = 10


class Overlay:
    def __init__(self):
        self._spinner_angle = 0

    def draw(self, display: np.ndarray, faces, security: SecuritySnapshot):
        """Draw onto `display` in place."""
        self._draw_faces(display, faces)

        width = display.shape[1]
        color = COLOR_DISARMED if security.status == SecurityStatus.DISARMED else COLOR_ARMED
        self._draw_fuzzy_border(display, color)

        label = f"Status: {STATUS_DISPLAY[security.status]}"
        (_, text_h), _ = cv2.getTextSize(label, FONT, FONT_SCALE, FONT_THICKNESS)
        right = width - MARGIN
        if security.transitioning:
            self._draw_spinner(display, right - SPINNER_RADIUS, MARGIN + SPINNER_RADIUS, color)
            right -= 2 * SPINNER_RADIUS + MARGIN

        y = MARGIN + text_h
        self._draw_right_aligned(display, label, right, y, color)
        for member, is_home in security.members.items():
            y += int(text_h * 1.4)
            text = f"{member.value.title()}: {'Home' if is_home else 'Away'}"
            self._draw_right_aligned(display, text, width - MARGIN, y, color)

    @staticmethod
    def _draw_faces(display, faces):
        for face in faces:
            x1, y1, x2, y2 = face.box
            cv2.rectangle(display, (x1, y1), (x2, y2), COLOR_FACE, 2)
            cv2.putText(display, face.name or "Unknown", (x1, max(y1 - 10, 0)), FONT, 0.6, COLOR_FACE, 2)

    @staticmethod
    def _draw_fuzzy_border(display, color, thickness=14, blur_size=31):
        h, w = display.shape[:2]
        border = np.zeros_like(display)
        cv2.rectangle(border, (0, 0), (w - 1, h - 1), color, thickness)
        soft = cv2.GaussianBlur(border, (blur_size, blur_size), 0)
        cv2.addWeighted(display, 1.0, soft, 0.65, 0, display)

    def _draw_spinner(self, display, cx, cy, color):
        self._spinner_angle = (self._spinner_angle + 12) % 360
        cv2.ellipse(
            display, (cx, cy), (SPINNER_RADIUS, SPINNER_RADIUS), self._spinner_angle,
            0, 270, color, 2, cv2.LINE_AA,
        )

    @staticmethod
    def _draw_right_aligned(display, text, right, y, color):
        (text_w, _), _ = cv2.getTextSize(text, FONT, FONT_SCALE, FONT_THICKNESS)
        cv2.putText(display, text, (right - text_w, y), FONT, FONT_SCALE, color, FONT_THICKNESS, cv2.LINE_AA)


class FrameStream:
    """Holds the latest encoded frame for any number of stream viewers."""

    def __init__(self):
        self._lock = threading.Lock()
        self._jpeg: bytes | None = None

    def update(self, frame: np.ndarray):
        h, w = frame.shape[:2]
        if w > STREAM_MAX_WIDTH:
            frame = cv2.resize(frame, (STREAM_MAX_WIDTH, int(h * STREAM_MAX_WIDTH / w)))
        ok, jpeg = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if ok:
            with self._lock:
                self._jpeg = jpeg.tobytes()

    def mjpeg(self):
        while True:
            with self._lock:
                jpeg = self._jpeg
            if jpeg is not None:
                yield b'--frame\r\nContent-Type: image/jpeg\r\n\r\n' + jpeg + b'\r\n'
            time.sleep(0.05)
