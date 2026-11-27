"""Lecture recording summarization (ARCHITECTURE.md §2.2 — LectureSummaryService; REQ-18 – REQ-20).

Pipeline: input → plain-text transcript → structured summary (Groq openai/gpt-oss-120b).

* Transcript uploads / URLs (``.vtt`` / ``.srt`` / ``.txt``, Zoom transcript tracks,
  HTML transcript pages) are parsed directly — no speech-to-text needed.
* Media uploads / URLs (``.mp4``, ``.webm``, ``.mp3`` ...) and Zoom MP4 streams:
  ffmpeg extracts compressed mono audio → Groq Whisper transcribes each segment.

Every temporary file (upload copy, downloaded media, audio segments) lives in one
per-request work directory that is deleted in a ``finally`` block — zero persistent
media storage (SOW §3 Out of Scope).
"""

from __future__ import annotations

import os
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO, Iterator, Optional
from urllib.parse import urlparse

from clients.audio_extractor import AudioExtractor
from clients.groq_client import GroqClient
from clients.recording_client import MEDIA_EXTENSIONS, TRANSCRIPT_EXTENSIONS, RecordingClient
from models.exceptions import ContentUnavailableError, InvalidInputError, UnsupportedMediaError
from services.transcript_parser import html_to_text, parse_transcript

MAX_TRANSCRIPT_UPLOAD_BYTES = 10 * 1024 * 1024
MIN_TRANSCRIPT_CHARS = 200
SUPPORTED_UPLOADS_MESSAGE = (
    "Unsupported file format. Upload a lecture video (MP4/WebM/MOV), an audio file "
    "(MP3/WAV/M4A/OGG/FLAC), or a transcript (.vtt/.srt/.txt)."
)


def default_temp_dir() -> str:
    return os.path.join(tempfile.gettempdir(), "classroom_assistant_uploads")


class LectureSummaryService:
    def __init__(
        self,
        groq_client: GroqClient,
        audio_extractor: AudioExtractor,
        recording_client: RecordingClient,
        temp_dir: Optional[str] = None,
    ) -> None:
        self.groq_client = groq_client
        self.audio_extractor = audio_extractor
        self.recording_client = recording_client
        self.temp_dir = temp_dir or default_temp_dir()

    # -------------------------------------------------------------- URL input
    def summarize_from_url(self, url: str) -> dict[str, Any]:
        """Zoom share link, transcript URL or media URL → structured summary."""
        url = (url or "").strip()
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc or "." not in parsed.netloc:
            raise InvalidInputError("Invalid lecture recording URL. Please provide a full http(s):// link.")

        with self._work_dir() as work_dir:
            fetched = self.recording_client.fetch(url, work_dir)
            if fetched.text is not None:
                transcript = html_to_text(fetched.text) if fetched.is_html else parse_transcript(fetched.text)
                kind = "transcript"
            else:
                assert fetched.media_path is not None
                transcript = self._transcribe_media(fetched.media_path, work_dir)
                kind = "audio"
            return self._result("url", kind, transcript)

    # ----------------------------------------------------------- file upload
    def summarize_upload(self, file_obj: BinaryIO, filename: Optional[str], content_type: Optional[str] = None) -> dict[str, Any]:
        """Transcript file or video/audio recording → structured summary (temp files always deleted)."""
        extension = Path(filename or "").suffix.lower()
        if extension in TRANSCRIPT_EXTENSIONS:
            data = file_obj.read(MAX_TRANSCRIPT_UPLOAD_BYTES + 1)
            if len(data) > MAX_TRANSCRIPT_UPLOAD_BYTES:
                raise UnsupportedMediaError("The transcript file is too large (limit 10 MB).")
            return self._result("upload", "transcript", parse_transcript(_decode(data)))
        if extension not in MEDIA_EXTENSIONS:
            raise UnsupportedMediaError(SUPPORTED_UPLOADS_MESSAGE)

        with self._work_dir() as work_dir:
            upload_path = work_dir / f"upload{extension}"
            with open(upload_path, "wb") as handle:
                shutil.copyfileobj(file_obj, handle, 1 << 20)
            if upload_path.stat().st_size == 0:
                raise UnsupportedMediaError("The uploaded recording is empty.")
            return self._result("upload", "audio", self._transcribe_media(upload_path, work_dir))

    # ------------------------------------------------------------- internals
    @contextmanager
    def _work_dir(self) -> Iterator[Path]:
        """Per-request scratch directory, removed with everything inside it in ``finally``."""
        os.makedirs(self.temp_dir, exist_ok=True)
        path = Path(tempfile.mkdtemp(prefix="lecture_", dir=self.temp_dir))
        try:
            yield path
        finally:
            shutil.rmtree(path, ignore_errors=True)

    def _transcribe_media(self, media_path: Path, work_dir: Path) -> str:
        """ffmpeg → mono MP3 segments → Groq Whisper, in playback order."""
        chunks = self.audio_extractor.extract_audio_chunks(media_path, work_dir / "audio")
        texts = [self.groq_client.transcribe_audio(str(chunk), "audio/mpeg") for chunk in chunks]
        transcript = "\n".join(text for text in texts if text)
        if not transcript.strip():
            raise ContentUnavailableError("No speech was detected in the recording.")
        return transcript

    def _result(self, source: str, input_kind: str, transcript: str) -> dict[str, Any]:
        transcript = transcript.strip()
        if len(transcript) < MIN_TRANSCRIPT_CHARS:
            raise ContentUnavailableError("The recording's transcript is too short to summarize.")
        summary = self.groq_client.summarize_transcript(transcript)
        return {"source": source, "input_kind": input_kind, "transcript_chars": len(transcript), "summary": summary}


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1255", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")
