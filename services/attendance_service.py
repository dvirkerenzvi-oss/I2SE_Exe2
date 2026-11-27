"""Attendance business rules (ARCHITECTURE.md §2.2 — AttendanceService).

* REQ-01  single active (OPEN) session at a time
* REQ-02  QR token regenerated every 60 seconds
* REQ-04  reject expired tokens / closed sessions
* REQ-05  duplicate prevention by email against the session attendance list
          (covers both QR check-ins and manual lecturer entries)
* REQ-06/07 close and reopen sessions
* REQ-08/09 local YOLOX-s head-count (injected VisionDetector) + Pillow bounding-box
          preview + QR-vs-photo comparison — no cloud AI calls
* REQ-10  manual add / remove
* REQ-11  two-column (.xlsx) export via openpyxl
"""

from __future__ import annotations

import base64
import io
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta
from typing import Any, Callable, Optional

import qrcode
from openpyxl import Workbook
from openpyxl.styles import Font
from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

from clients.vision_detector import VisionDetector
from database.db_manager import DatabaseManager
from models.entities import (
    SESSION_CLOSED,
    SESSION_OPEN,
    AttendanceRecord,
    AttendanceSession,
    to_iso,
    utc_now,
)
from models.exceptions import (
    ActiveSessionExistsError,
    ConflictError,
    DuplicateCheckInError,
    ExpiredTokenError,
    InvalidInputError,
    NotFoundError,
    SessionClosedError,
    UnsupportedMediaError,
)
from models.schemas import normalize_email

TOKEN_TTL_SECONDS = 60
SUPPORTED_IMAGE_FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png"}
MAX_IMAGE_SIDE = 2048  # downscale large phone photos for NFR-02 (< 10 s)
EXCEL_HEADERS = ("Full Name", "Email")
DETECTION_METHOD = "yolox-s"  # local OpenCV DNN person detector


class AttendanceService:
    def __init__(
        self,
        db: DatabaseManager,
        vision_detector: VisionDetector,
        clock: Optional[Callable[[], datetime]] = None,
        token_ttl_seconds: int = TOKEN_TTL_SECONDS,
    ) -> None:
        self.db = db
        self.vision_detector = vision_detector
        self.token_ttl_seconds = token_ttl_seconds
        self.active_token: Optional[str] = None
        self.token_expires_at: Optional[datetime] = None
        self._token_session_id: Optional[int] = None
        self._clock = clock or utc_now
        self._lock = threading.RLock()

    # ============================================================ sessions
    def get_session(self, session_id: int) -> AttendanceSession:
        rows = self.db.execute_query("SELECT * FROM sessions WHERE id = ?", (session_id,))
        if not rows:
            raise NotFoundError(f"Attendance session {session_id} was not found.")
        return AttendanceSession.from_row(rows[0])

    def get_open_session(self) -> Optional[AttendanceSession]:
        rows = self.db.execute_query(
            "SELECT * FROM sessions WHERE status = ? ORDER BY id DESC LIMIT 1", (SESSION_OPEN,)
        )
        return AttendanceSession.from_row(rows[0]) if rows else None

    def get_latest_session(self) -> Optional[AttendanceSession]:
        rows = self.db.execute_query("SELECT * FROM sessions ORDER BY id DESC LIMIT 1")
        return AttendanceSession.from_row(rows[0]) if rows else None

    def list_sessions(self) -> list[AttendanceSession]:
        rows = self.db.execute_query("SELECT * FROM sessions ORDER BY id DESC")
        return [AttendanceSession.from_row(row) for row in rows]

    def start_session(self) -> AttendanceSession:
        """Create the single active session (REQ-01) and issue its first QR token."""
        with self._lock:
            if self.get_open_session() is not None:
                raise ActiveSessionExistsError()
            session_id = self.db.execute_write(
                "INSERT INTO sessions (status, created_at) VALUES (?, ?)",
                (SESSION_OPEN, to_iso(self._clock())),
            )
            self.generate_qr_token(session_id)
            return self.get_session(session_id)

    def stop_session(self, session_id: int) -> AttendanceSession:
        """Close the session and immediately invalidate its token (REQ-06, UC-01 3a)."""
        with self._lock:
            session = self.get_session(session_id)
            if not session.is_open:
                raise ConflictError(f"Attendance session {session_id} is already closed.")
            self.db.execute_write("UPDATE sessions SET status = ? WHERE id = ?", (SESSION_CLOSED, session_id))
            if self._token_session_id == session_id:
                self._invalidate_token()
            return self.get_session(session_id)

    def reopen_session(self, session_id: int) -> AttendanceSession:
        """Reopen a closed session if no other session is active (REQ-07)."""
        with self._lock:
            session = self.get_session(session_id)
            if session.is_open:
                raise ConflictError(f"Attendance session {session_id} is already open.")
            if self.get_open_session() is not None:
                raise ActiveSessionExistsError(
                    "Another attendance session is currently active. Close it before reopening this one."
                )
            self.db.execute_write("UPDATE sessions SET status = ? WHERE id = ?", (SESSION_OPEN, session_id))
            self.generate_qr_token(session_id)
            return self.get_session(session_id)

    # ============================================================ QR tokens
    def generate_qr_token(self, session_id: int) -> dict[str, Any]:
        """Issue a fresh unique token valid for 60 seconds (REQ-02)."""
        with self._lock:
            now = self._clock()
            self.active_token = secrets.token_urlsafe(16)
            self.token_expires_at = now + timedelta(seconds=self.token_ttl_seconds)
            self._token_session_id = session_id
            return self._token_info(now)

    def get_active_qr(self) -> dict[str, Any]:
        """Return the active token, rotating it once it has expired (REQ-02)."""
        with self._lock:
            session = self.get_open_session()
            if session is None:
                raise NotFoundError("No attendance session is currently active.")
            now = self._clock()
            if (
                self.active_token is None
                or self._token_session_id != session.id
                or self.token_expires_at is None
                or now >= self.token_expires_at
            ):
                self.generate_qr_token(session.id)
                now = self._clock()
            info = self._token_info(now)
            info["registered_count"] = self.count_records(session.id)
            return info

    def _token_info(self, now: datetime) -> dict[str, Any]:
        assert self.token_expires_at is not None
        remaining = max(0, int((self.token_expires_at - now).total_seconds() + 0.999))
        return {
            "session_id": self._token_session_id,
            "token": self.active_token,
            "expires_at": to_iso(self.token_expires_at),
            "expires_in": remaining,
        }

    def _invalidate_token(self) -> None:
        self.active_token = None
        self.token_expires_at = None
        self._token_session_id = None

    @staticmethod
    def render_qr_base64(data: str) -> str:
        """Render a QR code PNG (base64) for the lecturer's screen."""
        qr = qrcode.QRCode(box_size=10, border=2, error_correction=qrcode.constants.ERROR_CORRECT_M)
        qr.add_data(data)
        qr.make(fit=True)
        image = qr.make_image(fill_color="black", back_color="white")
        buffer = io.BytesIO()
        image.save(buffer)
        return base64.b64encode(buffer.getvalue()).decode("ascii")

    # ============================================================ check-ins
    def validate_and_checkin(self, token: str, full_name: str, email: str) -> AttendanceRecord:
        """Validate the QR token and record attendance (REQ-03, REQ-04, REQ-05)."""
        email = normalize_email(email)
        full_name = (full_name or "").strip()
        if not full_name:
            raise InvalidInputError("Full name must not be empty.")

        with self._lock:
            session = self.get_open_session()
            if session is None:
                raise SessionClosedError()
            now = self._clock()
            if (
                not token
                or token != self.active_token
                or self._token_session_id != session.id
                or self.token_expires_at is None
                or now >= self.token_expires_at
            ):
                raise ExpiredTokenError()
            session_id = session.id

        return self._insert_record(session_id, full_name, email, DuplicateCheckInError())

    def _insert_record(
        self, session_id: int, full_name: str, email: str, duplicate_error: Exception
    ) -> AttendanceRecord:
        existing = self.db.execute_query(
            "SELECT 1 FROM attendance_records WHERE session_id = ? AND email = ?", (session_id, email)
        )
        if existing:
            raise duplicate_error
        try:
            record_id = self.db.execute_write(
                "INSERT INTO attendance_records (session_id, full_name, email, checked_in_at) "
                "VALUES (?, ?, ?, ?)",
                (session_id, full_name, email, to_iso(self._clock())),
            )
        except sqlite3.IntegrityError as exc:  # concurrent duplicate (UNIQUE(session_id, email))
            raise duplicate_error from exc
        rows = self.db.execute_query("SELECT * FROM attendance_records WHERE id = ?", (record_id,))
        return AttendanceRecord.from_row(rows[0])

    def list_records(self, session_id: int) -> list[AttendanceRecord]:
        self.get_session(session_id)
        rows = self.db.execute_query(
            "SELECT * FROM attendance_records WHERE session_id = ? ORDER BY checked_in_at, id", (session_id,)
        )
        return [AttendanceRecord.from_row(row) for row in rows]

    def count_records(self, session_id: int) -> int:
        rows = self.db.execute_query(
            "SELECT COUNT(*) AS total FROM attendance_records WHERE session_id = ?", (session_id,)
        )
        return int(rows[0]["total"])

    # ======================================================= manual editing
    def add_student_manually(self, session_id: int, full_name: str, email: str) -> AttendanceRecord:
        """Lecturer adds a student who could not scan (REQ-10); blocks later QR duplicates (REQ-05)."""
        self.get_session(session_id)
        email = normalize_email(email)
        full_name = (full_name or "").strip()
        if not full_name:
            raise InvalidInputError("Full name must not be empty.")
        return self._insert_record(
            session_id,
            full_name,
            email,
            DuplicateCheckInError(f"{email} is already in this session's attendance list."),
        )

    def remove_student(self, session_id: int, email: str) -> bool:
        self.get_session(session_id)
        removed = self.db.execute_write(
            "DELETE FROM attendance_records WHERE session_id = ? AND email = ?",
            (session_id, (email or "").strip().lower()),
        )
        if not removed:
            raise NotFoundError(f"{email} is not in this session's attendance list.")
        return True

    # ===================================================== photo verification
    def count_students_in_photo(self, session_id: int, image_bytes: bytes, mime_type: str) -> dict[str, Any]:
        """Local YOLOX-s head-count, Pillow bounding-box preview, QR-vs-photo comparison (REQ-08, REQ-09).

        Runs entirely on the server's CPU through the injected ``VisionDetector``:
        no cloud API calls and no API quota are consumed.
        """
        self.get_session(session_id)
        image = self._load_image(image_bytes, mime_type)

        boxes = self.vision_detector.detect(image)
        photo_count = len(boxes)
        annotated = self._draw_bounding_boxes(image, boxes)

        self.db.execute_write(
            "UPDATE sessions SET photo_detected_count = ? WHERE id = ?", (photo_count, session_id)
        )
        qr_count = self.count_records(session_id)
        buffer = io.BytesIO()
        annotated.save(buffer, format="JPEG", quality=85)
        return {
            "session_id": session_id,
            "qr_count": qr_count,
            "photo_count": photo_count,
            "discrepancy": qr_count - photo_count,
            "annotated_image_base64": base64.b64encode(buffer.getvalue()).decode("ascii"),
            "annotated_image_mime": "image/jpeg",
            "detection_method": DETECTION_METHOD,
        }

    @staticmethod
    def _load_image(image_bytes: bytes, mime_type: str) -> Image.Image:
        """Validate a JPG/PNG upload, apply EXIF rotation and downscale (UC-03 1a)."""
        if not image_bytes:
            raise UnsupportedMediaError("The uploaded file is empty. Please upload a JPG or PNG photo.")
        if mime_type and mime_type not in ("image/jpeg", "image/jpg", "image/png", "application/octet-stream"):
            raise UnsupportedMediaError("Unsupported file format. Please upload a JPG or PNG classroom photo.")
        try:
            image = Image.open(io.BytesIO(image_bytes))
            image_format = image.format
            image.load()
        except (UnidentifiedImageError, OSError) as exc:
            raise UnsupportedMediaError(
                "The uploaded file is not a valid image. Please upload a JPG or PNG classroom photo."
            ) from exc
        if image_format not in SUPPORTED_IMAGE_FORMATS:
            raise UnsupportedMediaError("Unsupported image format. Please upload a JPG or PNG classroom photo.")

        image = ImageOps.exif_transpose(image).convert("RGB")  # phone photos: honour EXIF rotation
        image.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
        return image

    @staticmethod
    def _draw_bounding_boxes(image: Image.Image, boxes: list[list[int]]) -> Image.Image:
        """Draw numbered boxes; boxes are [ymin, xmin, ymax, xmax] on a 0-1000 scale."""
        annotated = image.copy()
        draw = ImageDraw.Draw(annotated)
        width, height = annotated.size
        line_width = max(2, round(min(width, height) / 300))
        try:
            font = ImageFont.load_default(size=max(12, round(min(width, height) / 45)))
        except TypeError:  # older Pillow without sized default font
            font = ImageFont.load_default()
        for index, box in enumerate(boxes, start=1):
            ymin, xmin, ymax, xmax = (max(0, min(1000, int(v))) for v in box)
            if xmax <= xmin or ymax <= ymin:
                continue
            left, top = xmin * width / 1000, ymin * height / 1000
            right, bottom = xmax * width / 1000, ymax * height / 1000
            draw.rectangle((left, top, right, bottom), outline=(0, 230, 118), width=line_width)
            label = str(index)
            text_box = draw.textbbox((left, top), label, font=font)
            draw.rectangle(text_box, fill=(0, 230, 118))
            draw.text((left, top), label, fill=(0, 0, 0), font=font)
        return annotated

    # ============================================================== export
    def generate_excel_report(self, session_id: int) -> io.BytesIO:
        """Two-column (Full Name, Email) attendance report; header-only when empty (REQ-11, UC-03 4a)."""
        records = self.list_records(session_id)
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Attendance"
        sheet.append(EXCEL_HEADERS)
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        for record in records:
            sheet.append((record.full_name, record.email))
        sheet.column_dimensions["A"].width = 30
        sheet.column_dimensions["B"].width = 40
        buffer = io.BytesIO()
        workbook.save(buffer)
        buffer.seek(0)
        return buffer
