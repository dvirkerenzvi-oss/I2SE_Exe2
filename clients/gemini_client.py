"""Google Gemini API wrapper (ARCHITECTURE.md §2.3 — GeminiClient).

All AI work goes through ``gemini-3.8-flash`` via the official ``google-genai``
SDK: classroom head-counting with bounding boxes (REQ-08), lecture recording /
video summarization (REQ-19) and assignment comparison (REQ-22).  API quota
errors (HTTP 429) and other failures are translated into domain errors so the
application never crashes on them (REQ-20).

Resilience for the live classroom demo: transient "model overloaded" errors
(HTTP 503 / "high demand") are retried up to 3 times on ``gemini-3.8-flash``
with exponential backoff (1 s, 2 s, 4 s).  Only if ``GEMINI_FALLBACK_MODEL`` is
explicitly configured is that model tried once as a final fallback.  Quota
errors (HTTP 429) fail fast without retries.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any, Callable, Optional, TypeVar

from models.exceptions import (
    AIConfigurationError,
    AIRateLimitError,
    ContentUnavailableError,
    ExternalServiceError,
)
from models.schemas import HeadCountResult, ReviewResult

T = TypeVar("T")

logger = logging.getLogger("classroom_assistant.gemini")

DEFAULT_MODEL = "gemini-3.8-flash"
OVERLOAD_RETRY_DELAYS_SECONDS: tuple[float, ...] = (1.0, 2.0, 4.0)  # exponential backoff, 3 retries
OVERLOADED_MESSAGE = "The AI model is currently experiencing high demand. Please try again in a moment."
CONTENT_UNAVAILABLE_SENTINEL = "CONTENT_UNAVAILABLE"
YOUTUBE_URL_PATTERN = re.compile(r"^https?://(www\.|m\.)?(youtube\.com|youtu\.be)/", re.IGNORECASE)

HEAD_COUNT_PROMPT = (
    "You are an attendance verification assistant. Detect every person (student) visible in "
    "this classroom photo, including partially occluded people and people in the back rows. "
    "Do not count people shown on screens, posters or reflections. Return JSON with `count` "
    "(the number of people detected) and `people`: one entry per detected person with `box_2d` "
    "= [ymin, xmin, ymax, xmax] normalized to a 0-1000 scale, tightly bounding the person's "
    "head and upper body."
)

SUMMARY_INSTRUCTIONS = (
    "Produce a structured lecture summary in Markdown with exactly these three sections:\n"
    "## Main Topics\n- bullet list of the main topics covered\n"
    "## Key Takeaways\n- bullet list of the most important insights and conclusions\n"
    "## Follow-up Tasks\n- bullet list of assignments, readings, or action items for students "
    "(write '- None mentioned' if there are none)\n"
    "Be concise and faithful to the content; do not invent material. "
    f"If the recording cannot be accessed or contains no readable lecture content, reply with "
    f"exactly `{CONTENT_UNAVAILABLE_SENTINEL}` and nothing else."
)

REVIEW_INSTRUCTIONS = (
    "You are a strict but constructive software-engineering teaching assistant reviewing a "
    "student's code assignment repository before final submission. Evaluate documentation "
    "(README setup and execution instructions, project description), code quality, structure, "
    "testing, and completeness. Return JSON with:\n"
    "- overall_summary: 3-5 sentences summarizing the repository (this summary is stored and "
    "used for future peer comparisons, so describe what the project contains and its quality).\n"
    "- strengths: concrete strengths.\n"
    "- weaknesses: concrete absolute weaknesses.\n"
    "- relative_weaknesses: gaps of THIS repository compared to the peer submissions listed "
    "below (e.g. 'README lacks setup/execution instructions that most peers include'). "
    "Leave empty if no peer submissions are provided.\n"
    "- recommendations: actionable improvements to make before submission.\n"
    "- quality_score: integer 0-100."
)


class GeminiClient:
    """Encapsulates all communication with ``gemini-3.8-flash``."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model_name: str = DEFAULT_MODEL,
        file_processing_timeout: float = 300.0,
        fallback_model: Optional[str] = None,
        retry_delays: tuple[float, ...] = OVERLOAD_RETRY_DELAYS_SECONDS,
    ) -> None:
        self.api_key = api_key if api_key is not None else os.getenv("GEMINI_API_KEY", "")
        self.model_name = model_name
        # No built-in fallback: only an explicitly configured model is ever tried.
        configured = fallback_model or os.getenv("GEMINI_FALLBACK_MODEL") or ""
        self.fallback_model: Optional[str] = configured.strip() or None
        self.retry_delays = tuple(retry_delays)
        self.file_processing_timeout = file_processing_timeout
        self._client: Any = None  # created lazily so the app can start without a key

    # ------------------------------------------------------------- internals
    def _get_client(self) -> Any:
        if not self.api_key or self.api_key == "your_api_key_here":
            raise AIConfigurationError()
        if self._client is None:
            from google import genai

            self._client = genai.Client(api_key=self.api_key)
        return self._client

    def _call(self, operation: Callable[[], T]) -> T:
        """Run an operation, translating SDK / network errors into domain errors.

        HTTP 429 quota errors fail fast as ``AIRateLimitError`` (no retries).
        Model-overload retries happen inside :meth:`_generate`, around each
        ``generate_content`` call, so e.g. an uploaded video is never re-uploaded.
        """
        from google.genai import errors as genai_errors

        try:
            return operation()
        except (AIConfigurationError, AIRateLimitError, ContentUnavailableError, ExternalServiceError):
            raise
        except genai_errors.APIError as exc:
            code = getattr(exc, "code", None)
            detail = getattr(exc, "message", None) or str(exc)
            if code == 429:
                raise AIRateLimitError() from exc
            if code in (401, 403) and "API key" in detail:
                raise AIConfigurationError("The Gemini API key is invalid or not authorized.") from exc
            if code == 404 and "models/" in detail:  # misconfigured / unavailable model name
                raise AIConfigurationError(f"The configured Gemini model is not available: {detail}") from exc
            if code is not None and 400 <= code < 500:
                raise ContentUnavailableError(
                    f"The AI service could not process the provided content: {detail}"
                ) from exc
            raise ExternalServiceError(f"The AI service failed: {detail}") from exc
        except Exception as exc:  # network errors, timeouts, malformed responses
            raise ExternalServiceError(f"The AI service request failed: {exc}") from exc

    def _generate(self, **request: Any) -> Any:
        """``models.generate_content`` with overload resilience (HTTP 503 / "high demand").

        1. ``model_name`` is tried, then retried up to ``len(retry_delays)`` times
           after each backoff delay (default 1 s, 2 s, 4 s).
        2. Only if a fallback model is explicitly configured (``fallback_model=``
           or ``GEMINI_FALLBACK_MODEL``) is it tried once as a final attempt.
        3. If still overloaded, raise ``ExternalServiceError`` (503).

        Any non-overload error from the primary model (including 429 quota
        errors) is re-raised immediately for :meth:`_call` to translate.
        """
        client = self._get_client()
        last_error: Optional[Exception] = None

        for attempt, delay in enumerate((0.0, *self.retry_delays)):
            if delay:
                time.sleep(delay)
            try:
                return client.models.generate_content(model=self.model_name, **request)
            except Exception as exc:
                if not _is_overloaded(exc):
                    raise
                last_error = exc
                logger.warning(
                    "Gemini model %s overloaded (attempt %d/%d): %s",
                    self.model_name, attempt + 1, len(self.retry_delays) + 1, getattr(exc, "message", exc),
                )

        if self.fallback_model and self.fallback_model != self.model_name:
            try:
                return client.models.generate_content(model=self.fallback_model, **request)
            except Exception as exc:
                if _is_quota_error(exc):
                    raise
                # Overloaded or misconfigured (e.g. model not found): report the original overload.
                logger.warning("Fallback Gemini model %s failed: %s", self.fallback_model,
                               getattr(exc, "message", exc))
                last_error = exc

        raise ExternalServiceError(OVERLOADED_MESSAGE, status_code=503) from last_error

    @staticmethod
    def _parse_json(response: Any, schema: type[T]) -> T:
        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, schema):
            return parsed
        text = (getattr(response, "text", None) or "").strip()
        if not text:
            raise ExternalServiceError("The AI service returned an empty response.")
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
        return schema.model_validate(json.loads(text))  # type: ignore[attr-defined]

    @staticmethod
    def _extract_text(response: Any) -> str:
        text = (getattr(response, "text", None) or "").strip()
        if not text or CONTENT_UNAVAILABLE_SENTINEL in text:
            raise ContentUnavailableError()
        return text

    # ------------------------------------------------------ vision (REQ-08)
    def count_people_in_image(self, image_bytes: bytes, mime_type: str) -> tuple[int, list[list[int]]]:
        """Return ``(detected_count, bounding_boxes)``; boxes are [ymin, xmin, ymax, xmax] on 0-1000."""
        from google.genai import types

        def operation() -> tuple[int, list[list[int]]]:
            response = self._generate(
                contents=[types.Part.from_bytes(data=image_bytes, mime_type=mime_type), HEAD_COUNT_PROMPT],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=HeadCountResult,
                    temperature=0.0,
                    # No thinking: keeps dense-photo head-counts well under NFR-02's 10 s
                    # (and under the Cloudflare tunnel's 100 s / HTTP 524 limit).
                    thinking_config=types.ThinkingConfig(thinking_budget=0),
                ),
            )
            result = self._parse_json(response, HeadCountResult)
            boxes = [
                [int(v) for v in person.box_2d]
                for person in result.people
                if len(person.box_2d) == 4
            ]
            count = len(boxes) if boxes else max(int(result.count), 0)
            return count, boxes

        return self._call(operation)

    # --------------------------------------------- lecture summary (REQ-19)
    def summarize_lecture_content(self, text_or_url: str) -> str:
        """Summarize a lecture recording URL (YouTube or web page) or a raw transcript."""
        from google.genai import types

        source = text_or_url.strip()

        def operation() -> str:
            if YOUTUBE_URL_PATTERN.match(source):
                response = self._generate(
                    contents=[
                        types.Part(file_data=types.FileData(file_uri=source)),
                        "Summarize this lecture recording.\n" + SUMMARY_INSTRUCTIONS,
                    ],
                )
                return self._extract_text(response)

            if re.match(r"^https?://", source, re.IGNORECASE):
                response = self._generate(
                    contents=(
                        f"Read the lecture recording / transcript available at {source} and "
                        "summarize it.\n" + SUMMARY_INSTRUCTIONS
                    ),
                    config=types.GenerateContentConfig(tools=[types.Tool(url_context=types.UrlContext())]),
                )
                self._ensure_url_retrieved(response)
                return self._extract_text(response)

            response = self._generate(
                contents="Summarize this lecture transcript.\n" + SUMMARY_INSTRUCTIONS + "\n\n" + source,
            )
            return self._extract_text(response)

        return self._call(operation)

    @staticmethod
    def _ensure_url_retrieved(response: Any) -> None:
        """Fail clearly when the URL-context tool could not fetch the page (REQ-20)."""
        candidates = getattr(response, "candidates", None) or []
        if not candidates:
            return
        metadata = getattr(candidates[0], "url_context_metadata", None)
        url_entries = getattr(metadata, "url_metadata", None) or []
        if not url_entries:
            return
        statuses = [str(getattr(entry, "url_retrieval_status", "")) for entry in url_entries]
        if not any("SUCCESS" in status for status in statuses):
            raise ContentUnavailableError(
                "The lecture recording URL is inaccessible (private, broken, or not readable)."
            )

    def summarize_video_file(self, file_path: str, mime_type: str) -> str:
        """Upload a temporary video to the Gemini Files API, summarize it, then delete it remotely."""

        def operation() -> str:
            from google.genai import types

            client = self._get_client()
            uploaded = client.files.upload(file=file_path, config=types.UploadFileConfig(mime_type=mime_type))
            try:
                deadline = time.monotonic() + self.file_processing_timeout
                while _state_name(uploaded) == "PROCESSING":
                    if time.monotonic() > deadline:
                        raise ExternalServiceError("Timed out while the AI service processed the video.")
                    time.sleep(2)
                    uploaded = client.files.get(name=uploaded.name)
                if _state_name(uploaded) == "FAILED":
                    raise ContentUnavailableError("The AI service could not process the uploaded video file.")
                response = self._generate(  # retries reuse the single uploaded file
                    contents=[uploaded, "Summarize this lecture recording.\n" + SUMMARY_INSTRUCTIONS],
                )
                return self._extract_text(response)
            finally:
                try:  # zero persistent video storage — also on Gemini's side
                    client.files.delete(name=uploaded.name)
                except Exception:
                    pass

        return self._call(operation)

    # -------------------------------------------- assignment review (REQ-22)
    def compare_assignments(self, target_files: dict[str, str], peer_summaries: list[str]) -> dict:
        """Review a repository's files, cross-comparing against stored peer summaries."""
        from google.genai import types

        files_block = "\n\n".join(
            f"=== FILE: {path} ===\n{content}" for path, content in target_files.items()
        )
        if peer_summaries:
            peers_block = "\n".join(
                f"[Peer submission {index}] {summary}" for index, summary in enumerate(peer_summaries, 1)
            )
        else:
            peers_block = (
                "No prior submissions exist for comparison. Perform an independent quality analysis "
                "and leave relative_weaknesses empty."
            )
        prompt = (
            f"{REVIEW_INSTRUCTIONS}\n\n"
            f"--- PEER SUBMISSIONS (previously evaluated) ---\n{peers_block}\n\n"
            f"--- TARGET REPOSITORY FILES ---\n{files_block}"
        )

        def operation() -> dict:
            response = self._generate(
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=ReviewResult,
                    temperature=0.2,
                ),
            )
            return self._parse_json(response, ReviewResult).model_dump()

        return self._call(operation)


def _is_quota_error(exc: Exception) -> bool:
    from google.genai import errors as genai_errors

    return isinstance(exc, genai_errors.APIError) and getattr(exc, "code", None) == 429


def _is_overloaded(exc: Exception) -> bool:
    """True for transient model-capacity errors (HTTP 503 / UNAVAILABLE / "high demand").

    HTTP 429 (quota exhausted) is deliberately *not* treated as overload.
    """
    from google.genai import errors as genai_errors

    if not isinstance(exc, genai_errors.APIError):
        return False
    code = getattr(exc, "code", None)
    if code == 429:
        return False
    if code == 503:
        return True
    status = str(getattr(exc, "status", "") or "").upper()
    message = str(getattr(exc, "message", "") or exc).lower()
    return status == "UNAVAILABLE" or "high demand" in message or "overloaded" in message


def _state_name(file_obj: Any) -> str:
    state = getattr(file_obj, "state", None)
    name = getattr(state, "name", None) or str(state or "")
    return name.split(".")[-1].upper()
