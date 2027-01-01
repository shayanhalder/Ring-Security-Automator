"""Finds people in a frame, then detects and identifies their faces."""
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from insightface.app import FaceAnalysis
from ultralytics import YOLO

SERVER_DIR = Path(__file__).parent
MATCH_THRESHOLD = 0.4
FACE_PADDING = 0.55


@dataclass(frozen=True)
class Face:
    box: tuple[int, int, int, int]  # x1, y1, x2, y2 in frame coordinates
    name: str | None  # None if not recognized


def load_person_tracker():
    return YOLO(SERVER_DIR / "models/yolo11n_ncnn_model", task="detect")


def load_face_detector():
    return cv2.FaceDetectorYN.create(
        model=str(SERVER_DIR / "models/face_detection_yunet_2023mar_int8bq.onnx"),
        config="",
        input_size=(200, 200),
        score_threshold=0.6,
        nms_threshold=0.3,
        top_k=500,
        backend_id=cv2.dnn.DNN_BACKEND_OPENCV,
        target_id=cv2.dnn.DNN_TARGET_CPU,
    )


def load_face_identifier():
    buffalo = FaceAnalysis(name="buffalo_l", providers=['CPUExecutionProvider'])
    buffalo.prepare(ctx_id=0, det_size=(640, 640))
    return buffalo


def load_encodings():
    encodings = np.load(SERVER_DIR / "assets/face_encodings.npy", allow_pickle=True).item()
    names = [name.upper() for name in encodings]
    return np.array(list(encodings.values())), names


class FacePipeline:
    def __init__(self):
        self._person_tracker = load_person_tracker()
        self._face_detector = load_face_detector()
        self._face_identifier = load_face_identifier()
        self._embeddings, self._names = load_encodings()

    def process(self, frame: np.ndarray) -> list[Face]:
        results = self._person_tracker.track(
            frame, tracker="bytetrack.yaml", persist=True, classes=[0], verbose=False
        )
        boxes = results[0].boxes
        if boxes is None or boxes.id is None:
            return []

        faces = []
        for box in boxes.xyxy:
            x1, y1, x2, y2 = map(int, box)
            person_crop = frame[y1:y2, x1:x2]
            if person_crop.size == 0:
                continue
            for x, y, w, h in self._detect_faces(person_crop):
                face_crop = self._crop_with_padding(person_crop, x, y, w, h)
                if face_crop.size == 0:
                    continue
                face_box = (x1 + x, y1 + y, x1 + x + w, y1 + y + h)
                faces.append(Face(face_box, self._identify(face_crop)))
        return faces

    def _detect_faces(self, image):
        self._face_detector.setInputSize((image.shape[1], image.shape[0]))
        _, detections = self._face_detector.detect(image)
        if detections is None:
            return []
        return [tuple(int(v) for v in det[:4]) for det in detections]

    @staticmethod
    def _crop_with_padding(image, x, y, w, h):
        xpad, ypad = int(FACE_PADDING * w), int(FACE_PADDING * h)
        return image[
            max(0, y - ypad):min(image.shape[0], y + h + ypad),
            max(0, x - xpad):min(image.shape[1], x + w + xpad),
        ]

    def _identify(self, face_crop) -> str | None:
        results = self._face_identifier.get(face_crop)
        if len(results) == 0:
            return None
        emb = results[0].embedding
        sims = np.dot(self._embeddings, emb) / (
            np.linalg.norm(self._embeddings, axis=1) * np.linalg.norm(emb)
        )
        best = np.argmax(sims)
        return self._names[best] if sims[best] > MATCH_THRESHOLD else None
