"""Module 1 — Attendance tracking, dynamic QR and photo verification (TC-01 – TC-07).

Target classes: AttendanceRouter, AttendanceService, VisionDetector (mocked ONNX/YOLOX-s), DatabaseManager.
"""

from __future__ import annotations

import base64
import io
import os
import time
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PIL import Image

from clients.vision_detector import DEFAULT_PERSON_MODEL_PATH, VisionDetector
from database.db_manager import DatabaseManager
from helpers import check_in, make_image_bytes, start_session
from models.exceptions import ExpiredTokenError, SessionClosedError, VisionUnavailableError
from services.attendance_service import TOKEN_TTL_SECONDS, AttendanceService

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
REAL_HTTP_HANDLER = httpx.HTTPTransport.handle_request  # captured before the no-network fixture runs


def _records_in_db(db, session_id: int) -> list[dict]:
    return db.execute_query("SELECT * FROM attendance_records WHERE session_id = ?", (session_id,))


# ------------------------------------------------------------------- TC-01
def test_tc01_start_session_and_block_concurrent_sessions(client, db):
    """REQ-01 / UC-01: one active session; a second start is rejected while it is OPEN."""
    first = client.post("/api/attendance/start")
    assert first.status_code == 201
    body = first.json()
    assert body["session_id"] == body["session"]["id"]
    assert body["session"]["status"] == "OPEN"
    assert body["token"] and body["expires_in"] == TOKEN_TTL_SECONDS == 60
    assert body["checkin_url"] == f"https://classroom.example.com/student?token={body['token']}"
    assert base64.b64decode(body["qr_image_base64"]).startswith(b"\x89PNG")  # rendered QR code

    second = client.post("/api/attendance/start")
    assert second.status_code in (400, 409)
    assert "already active" in second.json()["detail"]
    assert len(db.execute_query("SELECT * FROM sessions WHERE status = 'OPEN'")) == 1


# ------------------------------------------------------------------- TC-02
def test_tc02_first_time_registration_and_localstorage_persistence(client, clock):
    """REQ-03 / UC-02 (E2E/UI level, automated portion).

    The browser flow itself (localStorage form → auto check-in, verified in a real
    browser during Phase 3) is covered here by (a) asserting the served Student View
    implements the one-time registration + localStorage persistence, and (b) replaying
    the requests the UI sends: first visit with the newly entered credentials, then a
    later session reusing the *stored* credentials without any server-side login.
    """
    page = client.get("/student")
    assert page.status_code == 200
    html = page.text
    assert 'id="register-form"' in html and 'id="reg-name"' in html and 'id="reg-email"' in html
    student_js = (STATIC_DIR / "js" / "student.js").read_text(encoding="utf-8")
    assert "classroomAssistant.student" in student_js
    assert "localStorage.setItem" in student_js and "localStorage.getItem" in student_js
    assert 'get("token")' in student_js  # auto check-in from the QR scan link

    stored_credentials = {"full_name": "Israel Israeli", "email": "israel@ariel.ac.il"}

    # 1–2. First visit: identification entered once, attendance recorded, confirmation returned.
    session1 = start_session(client)
    first = check_in(client, session1["token"], **stored_credentials)
    assert first.status_code == 200
    assert first.json()["message"] == "Your attendance has been recorded successfully."
    client.post(f"/api/attendance/{session1['session_id']}/stop")

    # 3. Subsequent lecture: the same stored credentials are reused — no login step exists server-side.
    clock.advance(3600)
    session2 = start_session(client)
    again = check_in(client, session2["token"], **stored_credentials)
    assert again.status_code == 200
    assert again.json()["record"]["session_id"] == session2["session_id"]


# ------------------------------------------------------------------- TC-03
def test_tc03_reject_expired_qr_token_after_60_seconds(clock):
    """REQ-02 / REQ-04 (Unit): a token older than 60 s is rejected; the refreshed one works."""
    db = DatabaseManager(":memory:")
    db.init_db()
    service = AttendanceService(db, MagicMock(spec=VisionDetector), clock=clock)
    try:
        session = service.start_session()
        token = service.generate_qr_token(session.id)["token"]

        clock.advance(59)  # still valid just before expiry
        service.validate_and_checkin(token, "Early Student", "early@ariel.ac.il")

        clock.advance(2)  # 61 seconds after generation
        with pytest.raises(ExpiredTokenError) as excinfo:
            service.validate_and_checkin(token, "Late Student", "late@ariel.ac.il")
        assert "QR code expired. Please scan the new code on the screen." in excinfo.value.message

        refreshed = service.get_active_qr()  # lecturer screen fetches the regenerated code
        assert refreshed["token"] != token and refreshed["expires_in"] == 60
        record = service.validate_and_checkin(refreshed["token"], "Late Student", "late@ariel.ac.il")
        assert record.email == "late@ariel.ac.il"
    finally:
        db.close()


def test_tc03_expired_token_rejected_via_api(client, clock):
    session = start_session(client)
    clock.advance(61)
    response = check_in(client, session["token"], "late@ariel.ac.il")
    assert response.status_code == 400
    assert response.json()["detail"] == "QR code expired. Please scan the new code on the screen."


# ------------------------------------------------------------------- TC-04
def test_tc04_prevent_duplicate_checkin_by_email_including_other_ip(app, client, db):
    """REQ-05: duplicates are detected by email in the session list — not by IP address."""
    session = start_session(client)
    assert check_in(client, session["token"], "dani@ariel.ac.il", "Dani").status_code == 200

    with TestClient(app, client=("203.0.113.77", 40000)) as other_device:  # different IP address
        duplicate = check_in(other_device, session["token"], "DANI@ariel.ac.il ", "Dani")
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"] == "Your attendance has already been recorded for this lecture."
    assert len(_records_in_db(db, session["session_id"])) == 1


def test_tc04_manually_added_student_blocked_from_qr_checkin(client, db):
    """REQ-05 / UC-02 4c: an email added manually by the lecturer cannot check in again via QR."""
    session = start_session(client)
    session_id = session["session_id"]
    client.post(f"/api/attendance/{session_id}/stop")
    added = client.post(
        f"/api/attendance/{session_id}/students", json={"full_name": "Dani", "email": "dani@ariel.ac.il"}
    )
    assert added.status_code == 201

    reopened = client.post(f"/api/attendance/{session_id}/reopen").json()
    duplicate = check_in(client, reopened["token"], "dani@ariel.ac.il", "Dani")
    assert duplicate.status_code == 409
    assert "already been recorded" in duplicate.json()["detail"]
    assert len(_records_in_db(db, session_id)) == 1


# ------------------------------------------------------------------- TC-05
def test_tc05_close_session_lock_checkins_and_reopen(app, client):
    """REQ-04 / REQ-06 / REQ-07 / UC-01: stop locks check-ins, reopen issues a fresh token."""
    session = start_session(client)
    session_id = session["session_id"]
    last_token = session["token"]

    stopped = client.post(f"/api/attendance/{session_id}/stop")
    assert stopped.status_code == 200
    assert stopped.json()["session"]["status"] == "CLOSED"
    assert app.state.attendance_service.active_token is None  # UC-01 3a: token invalidated immediately

    rejected = check_in(client, last_token, "noa@ariel.ac.il")
    assert rejected.status_code == 403
    assert rejected.json()["detail"] == "The attendance session has been closed by the lecturer."

    reopened = client.post(f"/api/attendance/{session_id}/reopen")
    assert reopened.status_code == 200
    body = reopened.json()
    assert body["session"]["status"] == "OPEN"
    assert body["token"] and body["token"] != last_token and body["expires_in"] == 60
    assert check_in(client, body["token"], "noa@ariel.ac.il").status_code == 200


def test_tc05_reopen_blocked_while_another_session_is_active(client):
    first = start_session(client)
    client.post(f"/api/attendance/{first['session_id']}/stop")
    start_session(client)  # a new session is now active
    response = client.post(f"/api/attendance/{first['session_id']}/reopen")
    assert response.status_code == 409


def test_tc05_service_raises_session_closed(clock):
    db = DatabaseManager(":memory:")
    db.init_db()
    service = AttendanceService(db, MagicMock(spec=VisionDetector), clock=clock)
    try:
        session = service.start_session()
        token = service.active_token
        service.stop_session(session.id)
        with pytest.raises(SessionClosedError):
            service.validate_and_checkin(token, "Noa", "noa@ariel.ac.il")
    finally:
        db.close()


# ------------------------------------------------------------------- TC-06
def _register_students(client, token: str, count: int) -> None:
    for i in range(count):
        assert check_in(client, token, f"student{i:02d}@ariel.ac.il", f"Student {i}").status_code == 200


def test_tc06_photo_headcount_comparison_and_bounding_box_preview(client, db, vision_mock):
    """REQ-08 / REQ-09 / NFR-02 / NFR-03 (local YOLOX-s detector, inference mocked).

    36 students are registered; the detector finds 37 of the 38 visible students —
    within the 34–38 (≥ 90 %) acceptance band.  The real-model accuracy run is the
    opt-in ``test_tc06_live_reference_photo`` below.  No cloud API is involved.
    """
    session = start_session(client)
    _register_students(client, session["token"], 36)
    client.post(f"/api/attendance/{session['session_id']}/stop")

    # 37 boxes laid out on a grid: [ymin, xmin, ymax, xmax] on a 0-1000 scale
    boxes = [[100 + (i // 10) * 200, 50 + (i % 10) * 90, 250 + (i // 10) * 200, 120 + (i % 10) * 90] for i in range(37)]
    vision_mock.detect.return_value = boxes
    image_bytes = make_image_bytes(1000, 1000, "JPEG")

    started = time.perf_counter()
    response = client.post(
        f"/api/attendance/{session['session_id']}/verify-photo",
        files={"file": ("classroom.jpg", image_bytes, "image/jpeg")},
    )
    elapsed = time.perf_counter() - started

    assert response.status_code == 200, response.text
    assert elapsed < 10  # NFR-02
    body = response.json()
    assert 34 <= body["photo_count"] <= 38  # NFR-03 acceptance band
    assert body["qr_count"] == 36
    assert body["discrepancy"] == 36 - 37
    assert body["detection_method"] == "yolox-s"
    analysed = vision_mock.detect.call_args.args[0]
    assert isinstance(analysed, Image.Image) and analysed.size == (1000, 1000) and analysed.mode == "RGB"

    annotated = Image.open(io.BytesIO(base64.b64decode(body["annotated_image_base64"])))
    assert annotated.size == (1000, 1000)
    # Left edge of the first box (xmin=50 → x=50px, y between 100 and 250px) is drawn in green.
    r, g, b = annotated.convert("RGB").getpixel((51, 175))
    assert g > 150 and r < 100 and b < 160
    stored = db.execute_query("SELECT photo_detected_count FROM sessions WHERE id = ?", (session["session_id"],))
    assert stored[0]["photo_detected_count"] == 37


def test_tc06_additional_photo_recalculates_count(client, vision_mock):
    """UC-03 3a: uploading another photo recalculates the head count."""
    session = start_session(client)
    client.post(f"/api/attendance/{session['session_id']}/stop")
    url = f"/api/attendance/{session['session_id']}/verify-photo"
    vision_mock.detect.return_value = [[0, 0, 10, 10]] * 30
    assert client.post(url, files={"file": ("a.png", make_image_bytes(), "image/png")}).json()["photo_count"] == 30
    vision_mock.detect.return_value = [[0, 0, 10, 10]] * 35
    assert client.post(url, files={"file": ("b.png", make_image_bytes(), "image/png")}).json()["photo_count"] == 35


def test_tc06_large_phone_photo_is_rotated_and_downscaled_before_detection(client, vision_mock):
    """EXIF orientation is honoured and photos are capped at 2048 px before local inference (NFR-02)."""
    session = start_session(client)
    image = Image.new("RGB", (4000, 3000), (200, 200, 200))
    exif = image.getexif()
    exif[0x0112] = 6  # "rotate 90° CW" orientation tag, as written by phone cameras
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", exif=exif)
    response = client.post(
        f"/api/attendance/{session['session_id']}/verify-photo", files={"file": ("phone.jpg", buffer.getvalue(), "image/jpeg")}
    )
    assert response.status_code == 200
    assert vision_mock.detect.call_args.args[0].size == (1536, 2048)  # portrait after rotation, longest side 2048


def test_tc06_unavailable_vision_model_returns_clear_503(client, vision_mock):
    session = start_session(client)
    vision_mock.detect.side_effect = VisionUnavailableError("The local person-detection model is unavailable: offline")
    response = client.post(
        f"/api/attendance/{session['session_id']}/verify-photo", files={"file": ("a.png", make_image_bytes(), "image/png")}
    )
    assert response.status_code == 503
    assert "person-detection model is unavailable" in response.json()["detail"]


@pytest.mark.parametrize(
    "filename,content,mime",
    [("notes.txt", b"not an image", "text/plain"), ("fake.png", b"definitely not a png", "image/png")],
)
def test_tc06_rejects_unsupported_photo_format(client, vision_mock, filename, content, mime):
    """UC-03 1a: non-image uploads are rejected before the detector runs."""
    session = start_session(client)
    response = client.post(
        f"/api/attendance/{session['session_id']}/verify-photo", files={"file": (filename, content, mime)}
    )
    assert response.status_code == 415
    assert "JPG or PNG" in response.json()["detail"]
    vision_mock.detect.assert_not_called()


@pytest.mark.live
@pytest.mark.skipif(
    not (os.getenv("RUN_LIVE_TESTS") == "1" and os.getenv("CLASSROOM_PHOTO_PATH")),
    reason="Live acceptance: set RUN_LIVE_TESTS=1 and CLASSROOM_PHOTO_PATH "
           "(+ CLASSROOM_PHOTO_STUDENTS, default 46 visible students)",
)
def test_tc06_live_reference_photo(monkeypatch):
    """TC-06 acceptance with the real local YOLOX-s model on the classroom benchmark photo (≥ 90 %)."""
    visible = int(os.getenv("CLASSROOM_PHOTO_STUDENTS", "46"))  # manually counted students in the photo
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", REAL_HTTP_HANDLER)  # may download the model once
    db = DatabaseManager(":memory:")
    db.init_db()
    service = AttendanceService(db, VisionDetector(model_path=str(DEFAULT_PERSON_MODEL_PATH)))
    try:
        session = service.start_session()
        service.stop_session(session.id)
        image_bytes = Path(os.environ["CLASSROOM_PHOTO_PATH"]).read_bytes()
        started = time.perf_counter()
        result = service.count_students_in_photo(session.id, image_bytes, "image/jpeg")
        assert time.perf_counter() - started < 10  # NFR-02
        accuracy = 1 - abs(result["photo_count"] - visible) / visible  # misses and false positives both count
        assert accuracy >= 0.90, f"{result['photo_count']}/{visible} detected ({accuracy:.1%})"  # NFR-03
    finally:
        db.close()


# ------------------------------------------------------------------- TC-07
def _export(client, session_id: int):
    response = client.get(f"/api/attendance/{session_id}/export")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    assert f"attendance_session_{session_id}.xlsx" in response.headers["content-disposition"]
    return load_workbook(io.BytesIO(response.content)).active


def test_tc07_manual_editing_and_excel_export(client):
    """REQ-10 / REQ-11 / UC-03: manual add/remove, then a valid two-column .xlsx."""
    session = start_session(client)
    session_id = session["session_id"]
    check_in(client, session["token"], "noa@ariel.ac.il", "Noa Levi")
    check_in(client, session["token"], "wrong@ariel.ac.il", "Wrong Entry")
    client.post(f"/api/attendance/{session_id}/stop")

    added = client.post(
        f"/api/attendance/{session_id}/students", json={"full_name": "Dani Cohen", "email": "dani@ariel.ac.il"}
    )
    assert added.status_code == 201
    removed = client.delete(f"/api/attendance/{session_id}/students/wrong@ariel.ac.il")
    assert removed.status_code == 200
    assert client.delete(f"/api/attendance/{session_id}/students/wrong@ariel.ac.il").status_code == 404

    listed = client.get(f"/api/attendance/{session_id}").json()
    assert [r["email"] for r in listed["records"]] == ["noa@ariel.ac.il", "dani@ariel.ac.il"]

    sheet = _export(client, session_id)
    rows = [tuple(cell.value for cell in row) for row in sheet.iter_rows()]
    assert rows == [("Full Name", "Email"), ("Noa Levi", "noa@ariel.ac.il"), ("Dani Cohen", "dani@ariel.ac.il")]
    assert sheet.max_column == 2


def test_tc07_empty_session_exports_header_only(client):
    """UC-03 4a: an empty attendance list still yields a valid .xlsx with the header row."""
    session = start_session(client)
    client.post(f"/api/attendance/{session['session_id']}/stop")
    sheet = _export(client, session["session_id"])
    assert [tuple(c.value for c in row) for row in sheet.iter_rows()] == [("Full Name", "Email")]


def test_tc07_manual_add_validates_email(client):
    session = start_session(client)
    client.post(f"/api/attendance/{session['session_id']}/stop")
    response = client.post(
        f"/api/attendance/{session['session_id']}/students", json={"full_name": "X", "email": "not-an-email"}
    )
    assert response.status_code == 422
