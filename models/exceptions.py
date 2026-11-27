"""Domain and integration errors.

Every error carries a user-facing ``message`` and an HTTP ``status_code`` so
that a single FastAPI exception handler can return a clear, non-crashing
response (REQ-20, TESTING_STRATEGY.md exit criteria: zero unhandled HTTP 500s).
"""

from __future__ import annotations


class AppError(Exception):
    status_code: int = 400
    default_message: str = "The request could not be processed."

    def __init__(self, message: str | None = None, status_code: int | None = None) -> None:
        self.message = message or self.default_message
        if status_code is not None:
            self.status_code = status_code
        super().__init__(self.message)


# --------------------------------------------------------------- generic
class InvalidInputError(AppError, ValueError):
    """Also a ``ValueError`` so Pydantic field validators turn it into a 422."""

    status_code = 400
    default_message = "Invalid input."


class NotFoundError(AppError):
    status_code = 404
    default_message = "The requested resource was not found."


class ConflictError(AppError):
    status_code = 409
    default_message = "The request conflicts with the current state."


class UnsupportedMediaError(AppError):
    status_code = 415
    default_message = "Unsupported file format."


# ------------------------------------------------------------ attendance
class ActiveSessionExistsError(ConflictError):
    default_message = "An attendance session is already active. Close it before starting a new one."


class SessionClosedError(AppError):
    status_code = 403
    default_message = "The attendance session has been closed by the lecturer."


class ExpiredTokenError(AppError):
    status_code = 400
    default_message = "QR code expired. Please scan the new code on the screen."


class DuplicateCheckInError(ConflictError):
    default_message = "Your attendance has already been recorded for this lecture."


# ------------------------------------------------------------------ polls
class PollClosedError(AppError):
    status_code = 403
    default_message = "This poll has been closed."


class DuplicateVoteError(ConflictError):
    default_message = "You have already voted in this poll."


# ---------------------------------------------------- external services
class ExternalServiceError(AppError):
    status_code = 502
    default_message = "An external service failed to process the request. Please try again."


class AIRateLimitError(ExternalServiceError):
    status_code = 429
    default_message = "The AI service quota has been temporarily exhausted. Please try again in a minute."


class AIConfigurationError(ExternalServiceError):
    status_code = 503
    default_message = "The AI service is not configured. Set GROQ_API_KEY in the .env file."


class VisionUnavailableError(ExternalServiceError):
    """The local YOLOX-s person-detection model could not be downloaded, loaded or run."""

    status_code = 503
    default_message = "The local person-detection model is unavailable. Please try again shortly."


class MediaProcessingError(ExternalServiceError):
    """Audio could not be extracted from an uploaded recording (e.g. ffmpeg missing)."""

    status_code = 503
    default_message = "The recording's audio could not be processed on the server."


class ContentUnavailableError(AppError):
    status_code = 422
    default_message = "The lecture recording could not be accessed or contains no readable content."


class InvalidRepositoryUrlError(InvalidInputError):
    default_message = (
        "Invalid GitHub repository URL. Use the format https://github.com/<owner>/<repository>."
    )


class RepositoryNotFoundError(NotFoundError):
    default_message = (
        "The GitHub repository could not be found. Please verify that the link is valid and public."
    )


class GitHubRateLimitError(ExternalServiceError):
    status_code = 429
    default_message = "The GitHub API rate limit has been reached. Please try again later."
