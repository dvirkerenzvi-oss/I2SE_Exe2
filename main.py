"""Classroom Assistant — FastAPI application entry point.

Run:  uvicorn main:app --host 0.0.0.0 --port 8000 --reload

* Initializes the SQLite database (``classroom_assistant.db``) on startup and warms up
  the local YOLOX-s person-detection model in the background.
* Wires the 4 architectural layers: routers → services → clients / DatabaseManager.
  Clients (dependency-injected): VisionDetector (local OpenCV DNN), GroqClient (sole
  cloud LLM: gpt-oss-120b + Whisper), AudioExtractor (ffmpeg), RecordingClient, GitHubClient.
* Serves the static Lecturer Dashboard (``/``) and Student Mobile View (``/student``).
* Maps domain exceptions (``models/exceptions.py``) to clean JSON error responses.
"""

from __future__ import annotations

import logging
import os
import threading
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Callable, Optional

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from clients.audio_extractor import AudioExtractor
from clients.github_client import GitHubClient
from clients.groq_client import GroqClient
from clients.recording_client import RecordingClient
from clients.vision_detector import VisionDetector
from database.db_manager import DatabaseManager
from models.exceptions import AppError, NotFoundError
from routers.ai_services_router import AIServicesRouter
from routers.attendance_router import AttendanceRouter
from routers.engagement_router import EngagementRouter
from services.assignment_service import AssignmentReviewService
from services.attendance_service import AttendanceService
from services.feedback_service import FeedbackService
from services.lecture_service import LectureSummaryService
from services.poll_service import PollService

load_dotenv()

logger = logging.getLogger("classroom_assistant")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
DEFAULT_DB_PATH = "classroom_assistant.db"


def create_app(
    db_path: Optional[str] = None,
    groq_client: Optional[GroqClient] = None,
    github_client: Optional[GitHubClient] = None,
    vision_detector: Optional[VisionDetector] = None,
    audio_extractor: Optional[AudioExtractor] = None,
    recording_client: Optional[RecordingClient] = None,
    temp_dir: Optional[str] = None,
    clock: Optional[Callable[[], datetime]] = None,
    public_base_url: Optional[str] = None,
    prefetch_vision_model: Optional[bool] = None,
) -> FastAPI:
    """Application factory (composition root); tests inject an in-memory DB and mocked clients."""
    db = DatabaseManager(db_path or os.getenv("DATABASE_PATH") or DEFAULT_DB_PATH)
    db.init_db()

    groq = groq_client or GroqClient()
    github = github_client or GitHubClient()
    vision = vision_detector or VisionDetector()
    if prefetch_vision_model is None:
        prefetch_vision_model = os.getenv("VISION_PREFETCH_MODEL", "1").strip().lower() not in ("0", "false", "no")

    attendance_service = AttendanceService(db, vision, clock=clock)
    poll_service = PollService(db, clock=clock)
    feedback_service = FeedbackService(db, clock=clock)
    summary_service = LectureSummaryService(
        groq,
        audio_extractor or AudioExtractor(),
        recording_client or RecordingClient(),
        temp_dir=temp_dir or os.getenv("TEMP_UPLOAD_DIR"),
    )
    review_service = AssignmentReviewService(db, github, groq, clock=clock)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        db.init_db()  # idempotent: CREATE TABLE IF NOT EXISTS
        if prefetch_vision_model:  # download/load YOLOX-s off the request path (never blocks startup)
            threading.Thread(target=vision.warm_up, name="vision-warm-up", daemon=True).start()
        yield

    app = FastAPI(
        title="Classroom Assistant",
        description="Hybrid attendance, live polls, feedback, lecture summaries and assignment deep review.",
        version="1.0.0",
        lifespan=lifespan,
    )

    # Exposed for tests and diagnostics.
    app.state.db = db
    app.state.vision_detector = vision
    app.state.groq_client = groq
    app.state.attendance_service = attendance_service
    app.state.poll_service = poll_service
    app.state.feedback_service = feedback_service
    app.state.summary_service = summary_service
    app.state.review_service = review_service

    # ---------------------------------------------------------------- routers
    app.include_router(
        AttendanceRouter(
            attendance_service, public_base_url=public_base_url or os.getenv("PUBLIC_BASE_URL")
        ).router
    )
    app.include_router(EngagementRouter(poll_service, feedback_service).router)
    app.include_router(AIServicesRouter(summary_service, review_service).router)

    # ------------------------------------------------------ exception mapping
    @app.exception_handler(AppError)
    async def handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        errors = exc.errors()
        messages = []
        for error in errors:
            message = str(error.get("msg", "Invalid input."))
            message = message.removeprefix("Value error, ")
            location = [str(part) for part in error.get("loc", ()) if part not in ("body", "query", "path")]
            if error.get("type") in ("missing", "json_invalid") and location:
                message = f"{location[-1]}: {message}"
            messages.append(message)
        return JSONResponse(
            status_code=422,
            content={"detail": " ".join(dict.fromkeys(messages)) or "Invalid input.", "errors": _jsonable(errors)},
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error", exc_info=exc)
        return JSONResponse(status_code=500, content={"detail": "An unexpected server error occurred."})

    # ---------------------------------------------------------- static pages
    app.mount("/static", StaticFiles(directory=STATIC_DIR, check_dir=False), name="static")

    def _page(filename: str) -> FileResponse:
        path = os.path.join(STATIC_DIR, filename)
        if not os.path.isfile(path):
            raise NotFoundError(f"{filename} has not been built yet.")
        return FileResponse(path, media_type="text/html")

    @app.get("/", include_in_schema=False)
    def lecturer_dashboard() -> FileResponse:
        return _page("index.html")

    @app.get("/student", include_in_schema=False)
    def student_view() -> FileResponse:
        return _page("student.html")

    @app.get("/api/health", tags=["Health"])
    def health() -> dict:
        return {"status": "ok"}

    return app


def _jsonable(errors: list[dict]) -> list[dict]:
    """Keep only JSON-safe fields of validation errors (ctx may hold exception objects)."""
    return [
        {"loc": [str(part) for part in error.get("loc", ())], "msg": str(error.get("msg", "")), "type": error.get("type")}
        for error in errors
    ]


app = create_app()
