"""LLM-powered REST endpoints (ARCHITECTURE.md §2.1 — AIServicesRouter)."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, File, Form, UploadFile

from models.exceptions import InvalidInputError
from models.schemas import AssignmentReviewRequest, LectureSummaryResponse
from services.assignment_review_service import AssignmentReviewService
from services.lecture_summary_service import LectureSummaryService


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
        video_file: Optional[UploadFile] = File(None),
    ) -> dict:
        """Summarize from a recording URL *or* a temporary video upload (REQ-18, REQ-19)."""
        has_url = bool(url and url.strip())
        has_file = video_file is not None and bool(video_file.filename)
        if has_url == has_file:
            raise InvalidInputError("Provide either a lecture recording URL or a video file (not both).")

        if has_file:
            assert video_file is not None
            summary = self.summary_service.summarize_upload(
                video_file.file, video_file.filename, video_file.content_type
            )
            return {"source": "video", "summary": summary}

        summary = self.summary_service.summarize_from_url(url or "")
        return {"source": "url", "summary": summary}

    def review_assignment(self, payload: AssignmentReviewRequest) -> dict:
        """Deep review & cross-comparison of a public GitHub repository (REQ-21 – REQ-24)."""
        review = self.review_service.evaluate_repository(payload.repo_url)
        return self.review_service.to_response(review)
