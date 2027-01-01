"""Requests frames from the Raspberry Pi camera over ZeroMQ."""
import logging
import socket
import time

import cv2
import numpy as np
import zmq

logger = logging.getLogger(__name__)

PI_HOST = "raspberrypi.local"
PI_PORT = 5555
TIMEOUT_MS = 3000
RETRY_DELAY = 0.5


class PiCameraClient:
    def __init__(self, host: str = PI_HOST, port: int = PI_PORT, timeout_ms: int = TIMEOUT_MS):
        self._host = host
        self._port = port
        self._timeout_ms = timeout_ms
        self._context = zmq.Context()
        self._socket = self._create_socket()
        self._connected = True

    def get_frame(self) -> np.ndarray | None:
        """Return the latest frame as RGB, or None if the Pi is unreachable or the frame is bad."""
        try:
            self._socket.send(b"frame")
            jpeg_bytes = self._socket.recv()
        except zmq.ZMQError as e:
            if self._connected:
                logger.warning(f"Raspberry Pi camera unreachable/timed out ({e}); retrying...")
                self._connected = False
            # a REQ socket can't be reused after a missed reply
            self._socket.close()
            self._socket = self._create_socket()
            time.sleep(RETRY_DELAY)
            return None

        if not self._connected:
            logger.info("Reconnected to Raspberry Pi camera feed")
            self._connected = True

        frame = cv2.imdecode(np.frombuffer(jpeg_bytes, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            logger.error("Failed to decode frame")
            return None
        return cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)

    def _create_socket(self):
        sock = self._context.socket(zmq.REQ)
        sock.setsockopt(zmq.IPV6, 1)
        sock.setsockopt(zmq.LINGER, 0)
        sock.setsockopt(zmq.RCVTIMEO, self._timeout_ms)
        sock.setsockopt(zmq.SNDTIMEO, self._timeout_ms)
        sock.connect(self._resolve_endpoint())
        return sock

    def _resolve_endpoint(self) -> str:
        try:
            infos = socket.getaddrinfo(self._host, self._port, socket.AF_UNSPEC, socket.SOCK_STREAM)
        except OSError:
            return f"tcp://{self._host}:{self._port}"
        # Prefer IPv4 if available, otherwise use IPv6 literal (libzmq stalls on IPv6 mDNS hostnames)
        infos.sort(key=lambda item: 0 if item[0] == socket.AF_INET else 1)
        family, _, _, _, sockaddr = infos[0]
        ip = f"[{sockaddr[0]}]" if family == socket.AF_INET6 else sockaddr[0]
        return f"tcp://{ip}:{self._port}"
