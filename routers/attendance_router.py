"""Attendance REST endpoints (ARCHITECTURE.md §2.1 — AttendanceRouter)."""

from __future__ import annotations

from typing import Any, Optional
from urllib.parse import quote

from fastapi import APIRouter, File, Query, Request, UploadFile
from fastapi.responses import Response

from models.schemas import CheckInRequest, ManualStudentRequest, PhotoVerificationResponse
from services.attendance_service import AttendanceService

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class AttendanceRouter:
    def __init__(self, attendance_service: AttendanceService, public_base_url: Optional[str] = None) -> None:
        self.attendance_service = attendance_service
        self.public_base_url = (public_base_url or "").strip().rstrip("/") or None
        self.router = APIRouter(prefix="/api/attendance", tags=["Attendance"])
        r = self.router
        # Static paths are registered before /{session_id} routes.
        r.add_api_route("/start", self.start_session, methods=["POST"], status_code=201)
        r.add_api_route("/qr", self.get_active_qr, methods=["GET"])
        r.add_api_route("/current", self.get_current_session, methods=["GET"])
        r.add_api_route("/sessions", self.list_sessions, methods=["GET"])
        r.add_api_route("/checkin", self.check_in, methods=["POST"])
        r.add_api_route("/{session_id}", self.get_session, methods=["GET"])
        r.add_api_route("/{session_id}/stop", self.stop_session, methods=["POST"])
        r.add_api_route("/{session_id}/reopen", self.reopen_session, methods=["POST"])
        r.add_api_route(
            "/{session_id}/verify-photo",
            self.verify_photo,
            methods=["POST"],
            response_model=PhotoVerificationResponse,
        )
        r.add_api_route("/{session_id}/students", self.add_manual_student, methods=["POST"], status_code=201)
        r.add_api_route("/{session_id}/students/{email}", self.remove_student, methods=["DELETE"])
        r.add_api_route("/{session_id}/export", self.export_excel, methods=["GET"])

    # -------------------------------------------------------------- helpers
    def _checkin_url(self, request: Request, base_url: Optional[str], token: str) -> str:
        base = self.public_base_url
        if not base and base_url and base_url.startswith(("http://", "https://")):
            base = base_url.rstrip("/")
        if not base:
            base = str(request.base_url).rstrip("/")
        return f"{base}/student?token={quote(token)}"

    def _qr_payload(self, request: Request, base_url: Optional[str], info: dict[str, Any]) -> dict[str, Any]:
        url = self._checkin_url(request, base_url, info["token"])
        return {
            **info,
            "checkin_url": url,
            "qr_image_base64": self.attendance_service.render_qr_base64(url),
        }

    def _session_payload(self, session_id: int) -> dict[str, Any]:
        session = self.attendance_service.get_session(session_id)
        records = self.attendance_service.list_records(session_id)
        return {
            "session": session.to_dict(),
            "records": [record.to_dict() for record in records],
            "registered_count": len(records),
        }

    # ------------------------------------------------------------ endpoints
    def start_session(self, request: Request, base_url: Optional[str] = Query(None)) -> dict:
        session = self.attendance_service.start_session()
        info = self.attendance_service.get_active_qr()
        return {"session": session.to_dict(), **self._qr_payload(request, base_url, info)}

    def get_active_qr(self, request: Request, base_url: Optional[str] = Query(None)) -> dict:
        info = self.attendance_service.get_active_qr()
        return self._qr_payload(request, base_url, info)

    def get_current_session(self) -> dict:
        """Latest session (open or closed) with its attendance list — used on dashboard load."""
        session = self.attendance_service.get_latest_session()
        if session is None:
            return {"session": None, "records": [], "registered_count": 0}
        return self._session_payload(session.id)

    def list_sessions(self) -> list[dict]:
        return [session.to_dict() for session in self.attendance_service.list_sessions()]

    def get_session(self, session_id: int) -> dict:
        return self._session_payload(session_id)

    def stop_session(self, session_id: int) -> dict:
        self.attendance_service.stop_session(session_id)
        return {
            "message": "Attendance session closed. Upload a classroom photo to verify attendance.",
            **self._session_payload(session_id),
        }

    def reopen_session(self, session_id: int, request: Request, base_url: Optional[str] = Query(None)) -> dict:
        session = self.attendance_service.reopen_session(session_id)
        info = self.attendance_service.get_active_qr()
        return {"session": session.to_dict(), **self._qr_payload(request, base_url, info)}

    def check_in(self, payload: CheckInRequest) -> dict:
        record = self.attendance_service.validate_and_checkin(payload.token, payload.full_name, payload.email)
        return {"message": "Your attendance has been recorded successfully.", "record": record.to_dict()}

    def verify_photo(self, session_id: int, file: UploadFile = File(...)) -> dict:
        image_bytes = file.file.read()
        return self.attendance_service.count_students_in_photo(session_id, image_bytes, file.content_type or "")

    def add_manual_student(self, session_id: int, payload: ManualStudentRequest) -> dict:
        record = self.attendance_service.add_student_manually(session_id, payload.full_name, payload.email)
        return {"message": "Student added to the attendance list.", "record": record.to_dict()}

    def remove_student(self, session_id: int, email: str) -> dict:
        self.attendance_service.remove_student(session_id, email)
        return {"message": "Student removed from the attendance list.", "email": email.strip().lower()}

    def export_excel(self, session_id: int) -> Response:
        buffer = self.attendance_service.generate_excel_report(session_id)
        return Response(
            content=buffer.getvalue(),
            media_type=XLSX_MEDIA_TYPE,
            headers={"Content-Disposition": f'attachment; filename="attendance_session_{session_id}.xlsx"'},
        )
