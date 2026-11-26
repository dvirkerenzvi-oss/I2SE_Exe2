"""Request / response schemas (Pydantic) and Gemini structured-output schemas."""

from __future__ import annotations

import re
from typing import Optional

from pydantic import BaseModel, Field, field_validator

from models.exceptions import InvalidInputError

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

MIN_POLL_OPTIONS = 2
MAX_POLL_OPTIONS = 4
MAX_COMMENT_LENGTH = 2000


def normalize_email(value: str) -> str:
    email = (value or "").strip().lower()
    if not EMAIL_PATTERN.match(email):
        raise InvalidInputError("Invalid email address format.")
    return email


def _non_blank(value: str, field_name: str) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be empty.")
    return cleaned


# =============================================================== Attendance
class CheckInRequest(BaseModel):
    token: str = Field(..., min_length=1)
    full_name: str = Field(..., max_length=120)
    email: str = Field(..., max_length=254)

    @field_validator("full_name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _non_blank(value, "Full name")

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        return normalize_email(value)


class ManualStudentRequest(BaseModel):
    full_name: str = Field(..., max_length=120)
    email: str = Field(..., max_length=254)

    @field_validator("full_name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _non_blank(value, "Full name")

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        return normalize_email(value)


class QrTokenResponse(BaseModel):
    session_id: int
    token: str
    expires_in: int
    checkin_url: str
    qr_image_base64: Optional[str] = None
    registered_count: int = 0


class PhotoVerificationResponse(BaseModel):
    session_id: int
    qr_count: int
    photo_count: int
    discrepancy: int
    annotated_image_base64: str
    annotated_image_mime: str = "image/jpeg"
    fallback_used: bool = False  # True when the local OpenCV detector replaced Gemini
    detection_method: str = "gemini"  # "gemini" | "opencv"
    note: Optional[str] = None


# ==================================================================== Polls
class PollCreateRequest(BaseModel):
    question: str = Field(..., max_length=500)
    options: list[str]

    @field_validator("question")
    @classmethod
    def _validate_question(cls, value: str) -> str:
        return _non_blank(value, "Poll question")

    @field_validator("options")
    @classmethod
    def _validate_options(cls, value: list[str]) -> list[str]:
        cleaned = [(option or "").strip() for option in value]
        if any(not option for option in cleaned):
            raise ValueError("Poll options must not be empty.")
        if not MIN_POLL_OPTIONS <= len(cleaned) <= MAX_POLL_OPTIONS:
            raise ValueError(
                f"A poll must have between {MIN_POLL_OPTIONS} and {MAX_POLL_OPTIONS} options."
            )
        return cleaned


class VoteRequest(BaseModel):
    option_id: int
    student_email: str = Field(..., max_length=254)

    @field_validator("student_email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        return normalize_email(value)


# ================================================================= Feedback
class CommentCreateRequest(BaseModel):
    content: str = Field(..., max_length=MAX_COMMENT_LENGTH)

    @field_validator("content")
    @classmethod
    def _validate_content(cls, value: str) -> str:
        return _non_blank(value, "Comment")


# ============================================================== AI services
class AssignmentReviewRequest(BaseModel):
    repo_url: str = Field(..., max_length=500)

    @field_validator("repo_url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        return _non_blank(value, "Repository URL")


class LectureSummaryResponse(BaseModel):
    source: str  # "url" | "video"
    summary: str


# ===================================== Gemini structured-output (response_schema)
class DetectedPerson(BaseModel):
    """One detected student; ``box_2d`` = [ymin, xmin, ymax, xmax] normalized to 0-1000."""

    box_2d: list[int]


class HeadCountResult(BaseModel):
    count: int
    people: list[DetectedPerson]


class ReviewResult(BaseModel):
    overall_summary: str
    strengths: list[str]
    weaknesses: list[str]
    relative_weaknesses: list[str]
    recommendations: list[str]
    quality_score: int
