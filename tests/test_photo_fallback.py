"""Local OpenCV head-count fallback for photo verification (REQ-08 / REQ-09 / TC-06 resilience).

When Gemini raises ``ExternalServiceError`` (HTTP 503 overload after retries,
network failure) or ``AIRateLimitError`` (HTTP 429), ``AttendanceService`` falls
back to the local OpenCV Haar/HOG detector, so the verify-photo endpoint still
returns HTTP 200 with a count, a bounding-box preview and ``fallback_used: true``.

These tests run the *real* OpenCV detector on a synthetic image with 3 drawn faces.
"""

from __future__ import annotations

import base64
import io
from unittest.mock import patch

from PIL import Image

from clients.gemini_client import OVERLOADED_MESSAGE
from helpers import FACE_CENTERS, FACES_IMAGE_SIZE, make_faces_image_bytes, make_image_bytes, start_session
from models.exceptions import AIConfigurationError, AIRateLimitError, ExternalServiceError
from services.attendance_service import LocalPersonDetector

def _closed_session(client) -> int:
    session = start_session(client)
    client.post(f"/api/attendance/{session['session_id']}/stop")
    return session["session_id"]


def _verify(client, session_id: int, image_bytes: bytes, filename: str = "class.jpg", mime: str = "image/jpeg"):
    return client.post(f"/api/attendance/{session_id}/verify-photo", files={"file": (filename, image_bytes, mime)})


def _box_contains(box: list[int], center: tuple[int, int]) -> bool:
    width, height = FACES_IMAGE_SIZE
    ymin, xmin, ymax, xmax = box
    cx, cy = center[0] * 1000 / width, center[1] * 1000 / height
    return xmin <= cx <= xmax and ymin <= cy <= ymax


# --------------------------------------------------------------- endpoint
def test_gemini_503_falls_back_to_opencv_and_returns_200_with_boxes(client, db, gemini_mock):
    """Core requirement: Gemini ExternalServiceError (503) → HTTP 200 with real OpenCV bounding boxes."""
    session_id = _closed_session(client)
    gemini_mock.count_people_in_image.side_effect = ExternalServiceError(OVERLOADED_MESSAGE, status_code=503)

    response = _verify(client, session_id, make_faces_image_bytes())

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["fallback_used"] is True
    assert body["detection_method"] == "opencv"
    assert body["photo_count"] == 3  # all three synthetic faces detected by the Haar cascade
    assert body["qr_count"] == 0 and body["discrepancy"] == -3
    assert "Gemini was temporarily unavailable" in body["note"] and "high demand" in body["note"]
    gemini_mock.count_people_in_image.assert_called_once()

    annotated = Image.open(io.BytesIO(base64.b64decode(body["annotated_image_base64"])))
    assert annotated.size == FACES_IMAGE_SIZE
    # Each face is boxed: green pixels on the left edge of a box around every face centre.
    green_columns = [
        x for x in range(annotated.size[0])
        if _is_green(annotated.convert("RGB").getpixel((x, FACE_CENTERS[0][1])))
    ]
    for cx, _ in FACE_CENTERS:  # face ~200 px wide, box expanded 15% per side → left edge within 160 px
        assert any(cx - 160 < x < cx for x in green_columns), f"no box edge left of face at x={cx}"
    stored = db.execute_query("SELECT photo_detected_count FROM sessions WHERE id = ?", (session_id,))
    assert stored[0]["photo_detected_count"] == 3


def _is_green(pixel) -> bool:
    r, g, b = pixel
    return g > 150 and r < 100


def test_gemini_429_quota_also_falls_back(client, gemini_mock):
    session_id = _closed_session(client)
    gemini_mock.count_people_in_image.side_effect = AIRateLimitError()
    response = _verify(client, session_id, make_faces_image_bytes("PNG"), "class.png", "image/png")
    assert response.status_code == 200
    assert response.json()["fallback_used"] is True and response.json()["photo_count"] == 3
    assert "quota" in response.json()["note"]


def test_successful_gemini_call_does_not_use_fallback(client, gemini_mock):
    session_id = _closed_session(client)
    gemini_mock.count_people_in_image.return_value = (2, [[100, 100, 400, 300], [100, 500, 400, 700]])
    with patch.object(LocalPersonDetector, "detect") as local_detect:
        body = _verify(client, session_id, make_faces_image_bytes()).json()
    local_detect.assert_not_called()
    assert body["fallback_used"] is False
    assert body["detection_method"] == "gemini" and body["note"] is None and body["photo_count"] == 2


def test_missing_api_key_is_not_masked_by_fallback(client, gemini_mock):
    """A configuration problem must be fixed — it is reported (503), not hidden behind an approximate count."""
    session_id = _closed_session(client)
    gemini_mock.count_people_in_image.side_effect = AIConfigurationError()
    with patch.object(LocalPersonDetector, "detect") as local_detect:
        response = _verify(client, session_id, make_faces_image_bytes())
    assert response.status_code == 503
    assert "GEMINI_API_KEY" in response.json()["detail"]
    local_detect.assert_not_called()


def test_fallback_failure_reports_original_gemini_error(client, gemini_mock):
    session_id = _closed_session(client)
    gemini_mock.count_people_in_image.side_effect = ExternalServiceError(OVERLOADED_MESSAGE, status_code=503)
    with patch.object(LocalPersonDetector, "detect", side_effect=RuntimeError("OpenCV unavailable")):
        response = _verify(client, session_id, make_faces_image_bytes())
    assert response.status_code == 503
    assert response.json() == {"detail": OVERLOADED_MESSAGE}


def test_no_faces_returns_zero_count_not_an_error(client, gemini_mock):
    session_id = _closed_session(client)
    gemini_mock.count_people_in_image.side_effect = ExternalServiceError(OVERLOADED_MESSAGE, status_code=503)
    response = _verify(client, session_id, make_image_bytes(fmt="JPEG"))
    assert response.status_code == 200
    assert response.json()["fallback_used"] is True and response.json()["photo_count"] == 0


# --------------------------------------------------------- detector (unit)
def test_local_detector_finds_each_synthetic_face_once():
    image = Image.open(io.BytesIO(make_faces_image_bytes()))
    boxes = LocalPersonDetector().detect(image)

    assert len(boxes) == 3
    for box in boxes:
        assert len(box) == 4 and all(0 <= v <= 1000 for v in box)
        ymin, xmin, ymax, xmax = box
        assert ymin < ymax and xmin < xmax
    for center in FACE_CENTERS:
        assert sum(_box_contains(box, center) for box in boxes) == 1  # one box per face, no duplicates


def test_local_detector_has_no_false_positives_on_blank_image():
    assert LocalPersonDetector().detect(Image.new("RGB", (800, 600), (235, 235, 235))) == []


def test_merge_suppresses_overlapping_boxes():
    merged = LocalPersonDetector._merge([(100, 100, 100, 100), (110, 105, 90, 90), (400, 100, 80, 80)])
    assert merged == [(100, 100, 100, 100), (400, 100, 80, 80)]
