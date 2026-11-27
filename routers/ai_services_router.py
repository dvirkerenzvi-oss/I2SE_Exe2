"""LLM-powered REST endpoints (ARCHITECTURE.md §2.1 — AIServicesRouter)."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, File, Form, UploadFile

from models.exceptions import InvalidInputError
from models.schemas import AssignmentReviewRequest, LectureSummaryResponse
from services.assignment_service import AssignmentReviewService
from services.lecture_service import LectureSummaryService


class AIServicesRouter:
    def __init__(
        self, summary_service: LectureSummaryService, review_service: AssignmentReviewService
    ) -> None:
        self.summary_service = summary_service
        self.review_service = review_service
        self.router = APIRouter(prefix="/api/ai", tags=["AI Services"])
        self.router.add_api_route(
            "/summarize-lecture",
            self.summarize_lecture,
            methods=["POST"],
            response_model=LectureSummaryResponse,
        )
        self.router.add_api_route("/review-assignment", self.review_assignment, methods=["POST"])

    def summarize_lecture(
        self,
        url: Optional[str] = Form(None),
        file: Optional[UploadFile] = File(None),
        video_file: Optional[UploadFile] = File(None, description="Deprecated alias of `file`."),
    ) -> dict:
        """Summarize a recording URL (Zoom share link, transcript or media URL) *or* an uploaded
        video / audio / transcript file (REQ-18, REQ-19)."""
        upload = next((f for f in (file, video_file) if f is not None and f.filename), None)
        has_url = bool(url and url.strip())
        if has_url == (upload is not None):
            raise InvalidInputError("Provide either a lecture recording URL or a file (not both).")

        if upload is not None:
            return self.summary_service.summarize_upload(upload.file, upload.filename, upload.content_type)
        return self.summary_service.summarize_from_url(url or "")

    def review_assignment(self, payload: AssignmentReviewRequest) -> dict:
        """Deep review & cross-comparison of a public GitHub repository (REQ-21 – REQ-24)."""
        review = self.review_service.evaluate_repository(payload.repo_url)
        return self.review_service.to_response(review)
