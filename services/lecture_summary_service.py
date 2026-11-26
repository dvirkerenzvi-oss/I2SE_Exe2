"""Lecture recording summarization (ARCHITECTURE.md §2.2 — LectureSummaryService; REQ-18 – REQ-20).

Uploaded videos are written to a temporary file only for the duration of the
Gemini call and are removed in a ``try ... finally`` block — zero permanent
video storage on the server (SOW §3 Out of Scope).
"""

from __future__ import annotations

import os
import shutil
import tempfile
from typing import BinaryIO, Optional
from urllib.parse import urlparse

from clients.gemini_client import GeminiClient
from models.exceptions import InvalidInputError, UnsupportedMediaError

SUPPORTED_MEDIA = {
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".mpeg": "video/mpeg",
    ".mpg": "video/mpeg",
    ".avi": "video/x-msvideo",
    ".3gp": "video/3gpp",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
}
SUPPORTED_MIME_TYPES = set(SUPPORTED_MEDIA.values()) | {"audio/x-wav", "audio/mp3", "video/avi"}


def default_temp_dir() -> str:
    return os.path.join(tempfile.gettempdir(), "classroom_assistant_uploads")


class LectureSummaryService:
    def __init__(self, gemini_client: GeminiClient, temp_dir: Optional[str] = None) -> None:
        self.gemini_client = gemini_client
        self.temp_dir = temp_dir or default_temp_dir()

    # -------------------------------------------------------------- URL input
    def summarize_from_url(self, url: str) -> str:
        url = (url or "").strip()
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc or "." not in parsed.netloc:
            raise InvalidInputError(
                "Invalid lecture recording URL. Please provide a full http(s):// link."
            )
        return self.gemini_client.summarize_lecture_content(url)

    # ------------------------------------------------------------ video input
    @staticmethod
    def resolve_media_type(filename: Optional[str], content_type: Optional[str]) -> str:
        """Return the MIME type of a supported video/audio upload, or raise (REQ-20)."""
        extension = os.path.splitext(filename or "")[1].lower()
        content_type = (content_type or "").split(";")[0].strip().lower()
        if extension in SUPPORTED_MEDIA:
            if content_type and content_type not in SUPPORTED_MIME_TYPES and content_type != "application/octet-stream":
                raise UnsupportedMediaError(
                    "Unsupported file format. Please upload a lecture video (MP4/WebM) or audio file."
                )
            return SUPPORTED_MEDIA[extension]
        raise UnsupportedMediaError(
            "Unsupported file format. Please upload a lecture video (MP4/WebM) or audio file."
        )

    def summarize_upload(self, file_obj: BinaryIO, filename: Optional[str], content_type: Optional[str]) -> str:
        """Validate, store temporarily, summarize, and always delete the upload."""
        mime_type = self.resolve_media_type(filename, content_type)  # rejected before touching disk
        extension = os.path.splitext(filename or "")[1].lower()
        os.makedirs(self.temp_dir, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(prefix="lecture_", suffix=extension, dir=self.temp_dir)
        try:
            with os.fdopen(fd, "wb") as temp_file:
                shutil.copyfileobj(file_obj, temp_file)
            if os.path.getsize(temp_path) == 0:
                raise UnsupportedMediaError("The uploaded video file is empty.")
            return self.summarize_from_video(temp_path, mime_type)
        finally:
            _remove_quietly(temp_path)  # covers failures before summarize_from_video runs

    def summarize_from_video(self, temp_file_path: str, mime_type: str) -> str:
        """Summarize a temporary video file and delete it immediately afterwards (REQ-18)."""
        try:
            return self.gemini_client.summarize_video_file(temp_file_path, mime_type)
        finally:
            _remove_quietly(temp_file_path)


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
