"""Local YOLOX-s person detector (``clients/vision_detector.py``) — supports TC-06 (REQ-08 / REQ-09).

ONNX inference is mocked: ``_forward`` returns hand-built raw YOLOX output tensors, so
the real decoding / letterbox scaling / tiling / NMS code runs without the 36 MB model.
Model downloads use ``httpx.MockTransport`` — no network access in any test.
"""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import numpy as np
import pytest
from PIL import Image

import clients.vision_detector as vision_module
from clients.vision_detector import VisionDetector
from models.exceptions import VisionUnavailableError

IMAGE_W, IMAGE_H = 900, 500  # below the tiling threshold → exactly one inference
RATIO = min(640 / IMAGE_H, 640 / IMAGE_W)  # YOLOX letterbox scale for this image


def raw_yolox_output(persons=(), other_class_boxes=()) -> np.ndarray:
    """Encode boxes (cx, cy, w, h, score in 640x640 input pixels) as raw YOLOX-s output (1, 8400, 85).

    Inverse of the YOLOX decoding: xy = (raw + grid) * stride, wh = exp(raw) * stride (stride-8 grid).
    """
    out = np.zeros((1, 8400, 85), dtype=np.float32)

    def put(cx, cy, w, h, score, class_index):
        gx, gy = int(cx // 8), int(cy // 8)
        row = out[0, gy * 80 + gx]
        row[0], row[1] = cx / 8 - gx, cy / 8 - gy
        row[2], row[3] = np.log(w / 8), np.log(h / 8)
        row[4] = 1.0  # objectness
        row[5 + class_index] = score

    for box in persons:
        put(*box, class_index=0)
    for box in other_class_boxes:
        put(*box, class_index=2)  # COCO "car" — must be ignored
    return out


def fake_detector(raw: np.ndarray) -> VisionDetector:
    detector = VisionDetector()

    def forward(blob):
        assert blob.shape == (1, 3, 640, 640) and blob.dtype == np.float32
        return raw

    detector._forward = forward
    return detector


# ------------------------------------------------------------------ decoding
def test_detects_people_and_maps_boxes_back_to_image_coordinates():
    detector = fake_detector(raw_yolox_output([(320, 160, 64, 128, 0.9), (100, 150, 60, 120, 0.8)]))
    boxes = detector.detect(Image.new("RGB", (IMAGE_W, IMAGE_H)))
    assert len(boxes) == 2
    expected = [  # first person, [ymin, xmin, ymax, xmax] on the 0-1000 scale
        (160 - 64) / RATIO / IMAGE_H * 1000, (320 - 32) / RATIO / IMAGE_W * 1000,
        (160 + 64) / RATIO / IMAGE_H * 1000, (320 + 32) / RATIO / IMAGE_W * 1000,
    ]
    assert boxes[0] == pytest.approx(expected, abs=2)


def test_ignores_low_scores_and_non_person_classes():
    raw = raw_yolox_output(persons=[(100, 100, 50, 100, 0.10)], other_class_boxes=[(400, 300, 80, 80, 0.95)])
    assert fake_detector(raw).detect(Image.new("RGB", (IMAGE_W, IMAGE_H))) == []


def test_preprocessing_letterboxes_raw_bgr_pixels():
    """YOLOX-s (OpenCV Zoo) expects raw BGR 0-255 input padded with 114 — no normalisation."""
    captured = {}

    def forward(blob):
        captured["blob"] = blob
        return raw_yolox_output()

    detector = VisionDetector()
    detector._forward = forward
    detector.detect(Image.new("RGB", (IMAGE_W, IMAGE_H), (255, 0, 0)))  # pure red
    blob = captured["blob"]
    assert blob[0, :, 10, 10].tolist() == [0.0, 0.0, 255.0]  # BGR order, unscaled
    assert blob[0, :, 639, 10].tolist() == [114.0, 114.0, 114.0]  # bottom letterbox padding


# --------------------------------------------------- tiling & suppression
@pytest.mark.parametrize("size,expected_tiles", [((900, 500), 1), ((1280, 960), 5), ((2048, 1536), 7), ((1536, 2048), 7)])
def test_tiles_cover_large_photos(size, expected_tiles):
    width, height = size
    tiles = VisionDetector()._tiles(width, height)
    assert len(tiles) == expected_tiles
    assert tiles[0] == (0, 0, width, height)  # whole image is always analysed first
    for x0, y0, x1, y1 in tiles:
        assert 0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height
    if expected_tiles > 1:  # the grid tiles alone cover every pixel
        covered = np.zeros((height, width), dtype=bool)
        for x0, y0, x1, y1 in tiles[1:]:
            covered[y0:y1, x0:x1] = True
        assert covered.all()


def test_suppression_prefers_whole_image_and_merges_duplicates():
    whole = (100, 100, 50, 150, 0.80, 0)
    tile_half = (100, 100, 50, 70, 0.95, 1)  # upper half of the same person from a tile, higher score
    duplicate = (102, 98, 50, 150, 0.70, 1)
    other_person = (400, 100, 50, 150, 0.60, 1)
    assert VisionDetector()._suppress([tile_half, duplicate, whole, other_person]) == [whole, other_person]


def test_tile_detections_cut_by_inner_edges_are_dropped():
    touches = VisionDetector._touches_inner_edge
    tile = (500, 0, 1000, 600)  # right half of a 1000x1200 image
    assert touches(0, 100, 50, 100, tile, 1000, 1200)  # on the tile's left edge (internal)
    assert touches(100, 520, 50, 80, tile, 1000, 1200)  # on the tile's bottom edge (internal)
    assert not touches(450, 0, 50, 100, tile, 1000, 1200)  # top/right are image borders → kept
    assert not touches(100, 100, 50, 100, tile, 1000, 1200)  # fully inside


def test_large_photo_runs_whole_image_plus_tiles():
    calls = []

    def forward(blob):
        calls.append(blob.shape)
        return raw_yolox_output([(320, 320, 60, 120, 0.9)])  # same person in every view

    detector = VisionDetector()
    detector._forward = forward
    boxes = detector.detect(Image.new("RGB", (2048, 1536)))
    assert len(calls) == 7  # whole image + 3x2 tiles
    assert len(boxes) >= 1


# ------------------------------------------------- failures are clear 503s
def test_unavailable_model_raises_vision_unavailable_error():
    """Default model path (tmp) + blocked network: detect() raises a clear 503 domain error."""
    with pytest.raises(VisionUnavailableError) as excinfo:
        VisionDetector().detect(Image.new("RGB", (100, 100)))
    assert excinfo.value.status_code == 503
    assert "person-detection model is unavailable" in excinfo.value.message


def test_warm_up_never_raises():
    VisionDetector().warm_up()  # download blocked → logged warning only


# ---------------------------------------------- model download (no network)
MODEL_BYTES = b"fake-onnx-model-bytes"


@pytest.fixture
def model_server(monkeypatch):
    """Serve the model URLs from an in-memory MockTransport; responses are configurable per URL."""
    responses: dict[str, httpx.Response] = {}
    requested: list[str] = []
    monkeypatch.setattr(vision_module, "YOLOX_MODEL_SHA256", hashlib.sha256(MODEL_BYTES).hexdigest())

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return responses.get(str(request.url), httpx.Response(404))

    def client_factory(**kwargs):
        return httpx.Client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(vision_module, "httpx", SimpleNamespace(Client=client_factory))
    return SimpleNamespace(responses=responses, requested=requested)


def test_model_downloaded_once_and_verified(tmp_path, model_server):
    primary, _ = vision_module.YOLOX_MODEL_URLS
    model_server.responses[primary] = httpx.Response(200, content=MODEL_BYTES)
    target = tmp_path / "cache" / "yolox.onnx"
    detector = VisionDetector(model_path=str(target))

    assert detector.ensure_model() == target
    assert target.read_bytes() == MODEL_BYTES
    assert not (tmp_path / "cache" / "yolox.onnx.part").exists()
    detector.ensure_model()  # cached: no second request
    assert model_server.requested == [primary]


def test_checksum_mismatch_falls_back_to_mirror(tmp_path, model_server):
    primary, mirror = vision_module.YOLOX_MODEL_URLS
    model_server.responses[primary] = httpx.Response(200, content=b"tampered or truncated")
    model_server.responses[mirror] = httpx.Response(200, content=MODEL_BYTES)
    target = tmp_path / "yolox.onnx"
    VisionDetector(model_path=str(target)).ensure_model()
    assert target.read_bytes() == MODEL_BYTES
    assert model_server.requested == [primary, mirror]


def test_failed_download_leaves_no_file(tmp_path, model_server):
    target = tmp_path / "yolox.onnx"
    with pytest.raises(RuntimeError, match="Could not download"):
        VisionDetector(model_path=str(target)).ensure_model()
    assert list(tmp_path.iterdir()) == []


def test_corrupted_cache_is_redownloaded_and_loaded_from_memory(tmp_path, model_server):
    primary, _ = vision_module.YOLOX_MODEL_URLS
    model_server.responses[primary] = httpx.Response(200, content=MODEL_BYTES)
    target = tmp_path / "yolox.onnx"
    target.write_bytes(b"corrupted")
    with patch("cv2.dnn.readNetFromONNX", return_value="net") as read_net:
        assert VisionDetector(model_path=str(target))._get_net() == "net"
    assert target.read_bytes() == MODEL_BYTES
    loaded = read_net.call_args.args[0]
    assert isinstance(loaded, np.ndarray) and loaded.tobytes() == MODEL_BYTES  # bytes, not a (Hebrew) path
