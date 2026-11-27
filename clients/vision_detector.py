"""Local person detector for classroom photo verification (REQ-08 / REQ-09).

``VisionDetector`` runs the YOLOX-s COCO model (ONNX, Apache-2.0, from the official
OpenCV Zoo) with OpenCV's DNN module on the CPU — no cloud API calls, no API tokens,
no PyTorch / ultralytics / onnxruntime (onnxruntime has no Python 3.15 wheel).
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
from pathlib import Path
from typing import Any, Optional

import httpx
from PIL import Image

from models.exceptions import VisionUnavailableError

logger = logging.getLogger("classroom_assistant.vision")


YOLOX_MODEL_FILENAME = "object_detection_yolox_2022nov.onnx"
YOLOX_MODEL_URLS = (  # official OpenCV Zoo model (Apache-2.0); both sources serve identical bytes
    "https://github.com/opencv/opencv_zoo/raw/main/models/object_detection_yolox/" + YOLOX_MODEL_FILENAME,
    "https://huggingface.co/opencv/object_detection_yolox/resolve/main/" + YOLOX_MODEL_FILENAME,
)
YOLOX_MODEL_SHA256 = "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063"
DEFAULT_PERSON_MODEL_PATH = Path(__file__).resolve().parent.parent / ".cache" / "models" / YOLOX_MODEL_FILENAME


class VisionDetector:
    """Local CPU person detector: YOLOX-s (COCO) ONNX model run with OpenCV DNN.

    * No PyTorch / ultralytics / onnxruntime (onnxruntime has no Python 3.15 wheel);
      ``cv2.dnn`` executes the ONNX graph and OpenCV handles image preprocessing.
    * The model (35.9 MB) is downloaded once into ``.cache/models/`` (override the
      location with ``PERSON_DETECTOR_MODEL_PATH``) and verified against a pinned
      SHA-256 before use; it is loaded from memory because OpenCV cannot open file
      paths containing non-ASCII (e.g. Hebrew) characters on Windows.
    * Dense classrooms: besides the whole photo, overlapping tiles are analysed so
      distant students are seen at a higher resolution; duplicates across tiles are
      merged by non-maximum suppression plus containment suppression.

    Boxes are returned as [ymin, xmin, ymax, xmax] on a 0–1000 scale (resolution
    independent), the format consumed by AttendanceService's Pillow annotation.
    """

    INPUT_SIZE = 640
    STRIDES = (8, 16, 32)
    PERSON_CLASS = 0  # COCO class index for "person"
    TILE_OVERLAP = 0.2

    def __init__(
        self,
        model_path: Optional[str] = None,
        score_threshold: float = 0.30,
        nms_threshold: float = 0.45,
        download_timeout: float = 120.0,
    ) -> None:
        self.model_path = Path(model_path or os.getenv("PERSON_DETECTOR_MODEL_PATH") or DEFAULT_PERSON_MODEL_PATH)
        self.score_threshold = score_threshold
        self.nms_threshold = nms_threshold
        self.download_timeout = download_timeout
        self._net: Any = None
        self._load_lock = threading.Lock()
        self._forward_lock = threading.Lock()  # cv2.dnn.Net is not safe for concurrent forward()
        self._grids: Any = None
        self._grid_strides: Any = None

    # ------------------------------------------------------------- model files
    def ensure_model(self) -> Path:
        """Return the cached model path, downloading + verifying it first if missing."""
        if not self.model_path.is_file():
            self._download()
        return self.model_path

    def _download(self) -> None:
        self.model_path.parent.mkdir(parents=True, exist_ok=True)
        partial = self.model_path.with_name(self.model_path.name + ".part")
        last_error: Optional[Exception] = None
        for url in YOLOX_MODEL_URLS:
            try:
                digest = hashlib.sha256()
                with httpx.Client(follow_redirects=True, timeout=self.download_timeout) as http:
                    with http.stream("GET", url) as response:
                        response.raise_for_status()
                        with open(partial, "wb") as handle:
                            for chunk in response.iter_bytes(1 << 20):
                                handle.write(chunk)
                                digest.update(chunk)
                if digest.hexdigest() != YOLOX_MODEL_SHA256:
                    raise ValueError(f"checksum mismatch for {url}")
                os.replace(partial, self.model_path)
                logger.info("Downloaded person-detection model to %s", self.model_path)
                return
            except Exception as exc:  # try the mirror, never keep a partial/corrupt file
                last_error = exc
                logger.warning("Person-detection model download failed from %s: %s", url, exc)
                partial.unlink(missing_ok=True)
        raise RuntimeError(f"Could not download the person-detection model: {last_error}")

    def _get_net(self) -> Any:
        with self._load_lock:
            if self._net is None:
                import cv2
                import numpy as np

                data = self.ensure_model().read_bytes()
                if hashlib.sha256(data).hexdigest() != YOLOX_MODEL_SHA256:  # corrupted cache: fetch again
                    self.model_path.unlink(missing_ok=True)
                    data = self.ensure_model().read_bytes()
                self._net = cv2.dnn.readNetFromONNX(np.frombuffer(data, dtype=np.uint8))
            return self._net

    # --------------------------------------------------------------- inference
    def _forward(self, blob: Any) -> Any:
        """Raw network output for one 640x640 blob: (1, 8400, 85) = [cx, cy, w, h, obj, 80 classes]."""
        net = self._get_net()
        with self._forward_lock:
            net.setInput(blob)
            return net.forward()

    def _decode_grids(self) -> tuple[Any, Any]:
        import numpy as np

        if self._grids is None:
            grids, strides = [], []
            for stride in self.STRIDES:
                cells = self.INPUT_SIZE // stride
                xs, ys = np.meshgrid(np.arange(cells), np.arange(cells))
                grids.append(np.stack((xs, ys), axis=2).reshape(-1, 2))
                strides.append(np.full((cells * cells, 1), stride))
            self._grids = np.concatenate(grids).astype(np.float32)
            self._grid_strides = np.concatenate(strides).astype(np.float32)
        return self._grids, self._grid_strides

    def _infer(self, bgr: Any) -> list[tuple[float, float, float, float, float]]:
        """Detect persons in one image region; returns (x, y, w, h, score) in region pixels."""
        import cv2
        import numpy as np

        height, width = bgr.shape[:2]
        ratio = min(self.INPUT_SIZE / height, self.INPUT_SIZE / width)
        resized = cv2.resize(bgr, (max(1, int(width * ratio)), max(1, int(height * ratio))))
        padded = np.full((self.INPUT_SIZE, self.INPUT_SIZE, 3), 114.0, dtype=np.float32)  # YOLOX letterbox
        padded[: resized.shape[0], : resized.shape[1]] = resized
        blob = np.ascontiguousarray(padded.transpose(2, 0, 1)[np.newaxis])  # raw BGR 0-255, NCHW

        detections = np.array(self._forward(blob), dtype=np.float32).reshape(-1, 85).copy()
        grids, strides = self._decode_grids()
        detections[:, :2] = (detections[:, :2] + grids) * strides
        detections[:, 2:4] = np.exp(detections[:, 2:4]) * strides
        scores = detections[:, 4] * detections[:, 5 + self.PERSON_CLASS]
        keep = scores >= self.score_threshold

        results = []
        for (cx, cy, w, h), score in zip(detections[keep, :4] / ratio, scores[keep]):
            x0, y0 = max(0.0, cx - w / 2), max(0.0, cy - h / 2)
            x1, y1 = min(float(width), cx + w / 2), min(float(height), cy + h / 2)
            if x1 - x0 >= 2 and y1 - y0 >= 2:
                results.append((x0, y0, x1 - x0, y1 - y0, float(score)))
        return results

    def _tiles(self, width: int, height: int) -> list[tuple[int, int, int, int]]:
        """Whole image plus an overlapping grid for large photos: (x0, y0, x1, y1)."""
        tiles = [(0, 0, width, height)]
        longest = max(width, height)
        if longest >= 1600:
            cols, rows = (3, 2) if width >= height else (2, 3)
        elif longest >= 960:
            cols, rows = 2, 2
        else:
            return tiles
        tile_w = int(width / (cols - (cols - 1) * self.TILE_OVERLAP))
        tile_h = int(height / (rows - (rows - 1) * self.TILE_OVERLAP))
        for row in range(rows):
            for col in range(cols):
                # The last column/row is anchored to the image edge so rounding never leaves a gap.
                x0 = width - tile_w if col == cols - 1 else int(col * tile_w * (1 - self.TILE_OVERLAP))
                y0 = height - tile_h if row == rows - 1 else int(row * tile_h * (1 - self.TILE_OVERLAP))
                tiles.append((x0, y0, x0 + tile_w, y0 + tile_h))
        return tiles

    def _suppress(self, detections: list[tuple[float, ...]]) -> list[tuple[float, ...]]:
        """Greedy NMS over (x, y, w, h, score[, priority]) boxes.

        Boxes are visited by priority (0 = whole image before 1 = tiles), then by
        score; a box is dropped if it overlaps a kept box (IoU) or either box lies
        mostly inside the other, so tiles only *add* people the whole-image pass missed.
        """
        kept: list[tuple[float, ...]] = []
        for det in sorted(detections, key=lambda d: (d[5] if len(d) > 5 else 0, -d[4])):
            x, y, w, h = det[:4]
            duplicate = False
            for kx, ky, kw, kh, *_ in kept:
                ix = max(0.0, min(x + w, kx + kw) - max(x, kx))
                iy = max(0.0, min(y + h, ky + kh) - max(y, ky))
                inter = ix * iy
                union = w * h + kw * kh - inter
                if union > 0 and (inter / union > self.nms_threshold or inter / min(w * h, kw * kh) > 0.7):
                    duplicate = True
                    break
            if not duplicate:
                kept.append(det)
        return kept

    def detect(self, image: Image.Image) -> list[list[int]]:
        """Person boxes as [ymin, xmin, ymax, xmax] on a 0-1000 scale.

        Raises ``VisionUnavailableError`` (503) if the model cannot be downloaded/loaded
        or inference fails, so the API answers with a clear message instead of a crash.
        """
        try:
            return self._detect(image)
        except VisionUnavailableError:
            raise
        except Exception as exc:
            logger.exception("Local person detection failed")
            raise VisionUnavailableError(f"The local person-detection model is unavailable: {exc}") from exc

    def warm_up(self) -> None:
        """Download (if needed) and load the model ahead of the first photo upload."""
        try:
            self._get_net()
        except Exception as exc:  # never fatal: detect() reports a clear error later
            logger.warning("Person-detection model warm-up failed: %s", exc)

    def _detect(self, image: Image.Image) -> list[list[int]]:
        import cv2
        import numpy as np

        bgr = cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2BGR)
        height, width = bgr.shape[:2]
        detections = []
        for index, (x0, y0, x1, y1) in enumerate(self._tiles(width, height)):
            is_tile = index > 0
            for x, y, w, h, score in self._infer(bgr[y0:y1, x0:x1]):
                if is_tile and self._touches_inner_edge(x, y, w, h, (x0, y0, x1, y1), width, height):
                    continue  # person cut by the tile border: the overlapping tile / whole image covers it
                detections.append((x + x0, y + y0, w, h, score, 1 if is_tile else 0))
        return [
            [round(y * 1000 / height), round(x * 1000 / width),
             round((y + h) * 1000 / height), round((x + w) * 1000 / width)]
            for x, y, w, h, *_ in self._suppress(detections)
        ]

    @staticmethod
    def _touches_inner_edge(x: float, y: float, w: float, h: float,
                            tile: tuple[int, int, int, int], width: int, height: int, margin: float = 3.0) -> bool:
        """True if a box (in tile coordinates) touches a tile edge that is not also an image edge."""
        x0, y0, x1, y1 = tile
        return (
            (x <= margin and x0 > 0)
            or (y <= margin and y0 > 0)
            or (x + w >= (x1 - x0) - margin and x1 < width)
            or (y + h >= (y1 - y0) - margin and y1 < height)
        )
