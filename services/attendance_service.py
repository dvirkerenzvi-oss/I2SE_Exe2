"""Attendance business rules (ARCHITECTURE.md §2.2 — AttendanceService).

* REQ-01  single active (OPEN) session at a time
* REQ-02  QR token regenerated every 60 seconds
* REQ-04  reject expired tokens / closed sessions
* REQ-05  duplicate prevention by email against the session attendance list
          (covers both QR check-ins and manual lecturer entries)
* REQ-06/07 close and reopen sessions
* REQ-08/09 Gemini head-count + Pillow bounding-box preview + QR-vs-photo comparison
          (local OpenCV detector fallback when Gemini is overloaded / over quota)
* REQ-10  manual add / remove
* REQ-11  two-column (.xlsx) export via openpyxl
"""

from __future__ import annotations

import base64
import io
import logging
import os
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta
from typing import Any, Callable, Optional

import qrcode
from openpyxl import Workbook
from openpyxl.styles import Font
from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

from clients.gemini_client import GeminiClient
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
    AIConfigurationError,
    ConflictError,
    DuplicateCheckInError,
    ExpiredTokenError,
    ExternalServiceError,
    InvalidInputError,
    NotFoundError,
    SessionClosedError,
    UnsupportedMediaError,
)
from models.schemas import normalize_email

logger = logging.getLogger("classroom_assistant.attendance")

TOKEN_TTL_SECONDS = 60
SUPPORTED_IMAGE_FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png"}
MAX_IMAGE_SIDE = 2048  # downscale large phone photos for NFR-02 (< 10 s)
EXCEL_HEADERS = ("Full Name", "Email")
DETECTION_GEMINI = "gemini"
DETECTION_OPENCV = "opencv"
FALLBACK_NOTE = (
    "Gemini was temporarily unavailable ({reason}), so this count comes from the local OpenCV "
    "face/person detector, which is less accurate on dense or occluded classrooms. "
    "Upload the photo again later for a Gemini count."
)


class LocalPersonDetector:
    """Lightweight CPU fallback detector (OpenCV Haar cascades + HOG; no PyTorch/YOLO).

    1. Frontal + profile Haar face cascades (faces are the most visible part of
       seated students); overlapping detections are merged.
    2. If no face is found, the HOG full-body people detector is tried.

    Boxes are returned in Gemini's format — [ymin, xmin, ymax, xmax] on a 0–1000
    scale — so the existing Pillow annotation code is reused unchanged.
    Cascades are loaded from memory because OpenCV cannot open file paths with
    non-ASCII characters on Windows (e.g. a project folder with Hebrew names).
    """

    FACE_CASCADES = ("haarcascade_frontalface_default.xml", "haarcascade_profileface.xml")

    def __init__(self) -> None:
        self._cascades: Optional[list[Any]] = None
        self._lock = threading.Lock()

    def _load_cascades(self) -> list[Any]:
        import cv2

        with self._lock:
            if self._cascades is None:
                cascades = []
                for name in self.FACE_CASCADES:
                    with open(os.path.join(cv2.data.haarcascades, name), encoding="utf-8") as handle:
                        storage = cv2.FileStorage(handle.read(), cv2.FILE_STORAGE_READ | cv2.FILE_STORAGE_MEMORY)
                    cascade = cv2.CascadeClassifier()
                    if not cascade.read(storage.getFirstTopLevelNode()) or cascade.empty():
                        raise RuntimeError(f"Could not load OpenCV cascade {name}")
                    cascades.append(cascade)
                self._cascades = cascades
            return self._cascades

    def detect(self, image: Image.Image) -> list[list[int]]:
        import cv2
        import numpy as np

        rgb = np.asarray(image.convert("RGB"))
        height, width = rgb.shape[:2]
        gray = cv2.equalizeHist(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY))
        min_side = max(20, round(min(width, height) * 0.02))

        rects: list[tuple[int, int, int, int]] = []
        frontal, profile = self._load_cascades()
        rects += [tuple(r) for r in frontal.detectMultiScale(gray, 1.1, 5, minSize=(min_side, min_side))]
        rects += [tuple(r) for r in profile.detectMultiScale(gray, 1.1, 5, minSize=(min_side, min_side))]
        flipped = cv2.flip(gray, 1)  # profile cascade only detects one facing direction
        rects += [(width - x - w, y, w, h) for x, y, w, h in profile.detectMultiScale(flipped, 1.1, 5, minSize=(min_side, min_side))]
        rects = [self._expand(r, 0.15, width, height) for r in rects]  # face → head box

        if not rects:  # nobody facing the camera: try full-body people detection
            hog = cv2.HOGDescriptor()
            hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
            people, _ = hog.detectMultiScale(gray, winStride=(8, 8), padding=(8, 8), scale=1.05)
            rects = [tuple(r) for r in people]

        return [
            [round(y * 1000 / height), round(x * 1000 / width),
             round((y + h) * 1000 / height), round((x + w) * 1000 / width)]
            for x, y, w, h in self._merge(rects)
        ]

    @staticmethod
    def _expand(rect, ratio: float, width: int, height: int) -> tuple[int, int, int, int]:
        x, y, w, h = (int(v) for v in rect)
        dx, dy = int(w * ratio), int(h * ratio)
        x0, y0 = max(0, x - dx), max(0, y - dy)
        return x0, y0, min(width, x + w + dx) - x0, min(height, y + h + dy) - y0

    @staticmethod
    def _merge(rects, iou_threshold: float = 0.3) -> list[tuple[int, int, int, int]]:
        """Greedy non-maximum suppression (largest first) so one student = one box."""
        kept: list[tuple[int, int, int, int]] = []
        for rect in sorted(rects, key=lambda r: r[2] * r[3], reverse=True):
            x, y, w, h = rect
            overlaps = False
            for kx, ky, kw, kh in kept:
                ix = max(0, min(x + w, kx + kw) - max(x, kx))
                iy = max(0, min(y + h, ky + kh) - max(y, ky))
                inter = ix * iy
                union = w * h + kw * kh - inter
                center_inside = kx <= x + w / 2 <= kx + kw and ky <= y + h / 2 <= ky + kh
                if union and (inter / union > iou_threshold or center_inside):
                    overlaps = True
                    break
            if not overlaps:
                kept.append(rect)
        return kept


class AttendanceService:
    def __init__(
        self,
        db: DatabaseManager,
        gemini_client: GeminiClient,
        clock: Optional[Callable[[], datetime]] = None,
        token_ttl_seconds: int = TOKEN_TTL_SECONDS,
        local_detector: Optional[LocalPersonDetector] = None,
    ) -> None:
        self.db = db
        self.gemini_client = gemini_client
        self.local_detector = local_detector or LocalPersonDetector()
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
        """Head-count via Gemini, draw bounding boxes with Pillow, compare to QR count (REQ-08, REQ-09).

        If Gemini is unavailable (overloaded after retries, quota exhausted, network
        failure) the local OpenCV detector is used instead, and the response says so
        (``fallback_used`` / ``note``).  A missing or invalid API key is *not* masked.
        """
        self.get_session(session_id)
        image, normalized_bytes, normalized_mime = self._load_image(image_bytes, mime_type)

        detection_method, note = DETECTION_GEMINI, None
        try:
            photo_count, boxes = self.gemini_client.count_people_in_image(normalized_bytes, normalized_mime)
        except AIConfigurationError:
            raise  # misconfiguration must be fixed, not hidden behind a less accurate count
        except ExternalServiceError as gemini_error:  # includes AIRateLimitError (429) and overload (503)
            logger.warning("Gemini head-count failed (%s); using local OpenCV fallback", gemini_error.message)
            try:
                boxes = self.local_detector.detect(image)
            except Exception as local_error:  # fallback unavailable → report the original Gemini error
                logger.exception("Local OpenCV fallback failed", exc_info=local_error)
                raise gemini_error from local_error
            photo_count = len(boxes)
            detection_method = DETECTION_OPENCV
            note = FALLBACK_NOTE.format(reason=gemini_error.message.rstrip("."))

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
            "fallback_used": detection_method == DETECTION_OPENCV,
            "detection_method": detection_method,
            "note": note,
        }

    @staticmethod
    def _load_image(image_bytes: bytes, mime_type: str) -> tuple[Image.Image, bytes, str]:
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

        image = ImageOps.exif_transpose(image).convert("RGB")
        image.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=90)
        return image, buffer.getvalue(), "image/jpeg"

    @staticmethod
    def _draw_bounding_boxes(image: Image.Image, boxes: list[list[int]]) -> Image.Image:
        """Draw numbered boxes; Gemini boxes are [ymin, xmin, ymax, xmax] on a 0-1000 scale."""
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
