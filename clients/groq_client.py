"""Groq API client — the application's sole cloud LLM provider.

Uses Groq's OpenAI-compatible REST API through ``httpx``:

* Chat Completions (``openai/gpt-oss-120b``, a reasoning model run with low reasoning
  effort) — lecture transcript summaries (REQ-19) and structured GitHub assignment
  comparison (REQ-22, JSON mode).
* Audio Transcriptions (``whisper-large-v3-turbo``) — speech-to-text for audio
  extracted from uploaded lecture recordings (REQ-18).

Error policy (REQ-20): HTTP 429 fails fast with ``AIRateLimitError`` (no retries
that would burn quota); transient 5xx / network errors are retried with
exponential backoff (1 s, 2 s, 4 s) and then reported as ``ExternalServiceError``;
key/model problems become ``AIConfigurationError``.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any, Optional

import httpx
from pydantic import ValidationError

from models.exceptions import (
    AIConfigurationError,
    AIRateLimitError,
    AppError,
    ContentUnavailableError,
    ExternalServiceError,
)
from models.schemas import ReviewResult

logger = logging.getLogger("classroom_assistant.groq")

DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_TEXT_MODEL = "openai/gpt-oss-120b"
DEFAULT_REASONING_EFFORT = "low"  # gpt-oss: "low" | "medium" | "high"
DEFAULT_TRANSCRIPTION_MODEL = "whisper-large-v3-turbo"
RETRY_DELAYS_SECONDS: tuple[float, ...] = (1.0, 2.0, 4.0)
TRANSIENT_STATUS_CODES = frozenset({500, 502, 503, 504})
OVERLOADED_MESSAGE = "The AI service is temporarily unavailable (high demand). Please try again in a moment."
PLACEHOLDER_KEYS = frozenset({"", "your_api_key_here", "your_groq_api_key_here"})

# Long transcripts are summarised in two passes so that no single request (input +
# completion budget) exceeds gpt-oss-120b's free-tier 8K tokens/minute (~4 chars/token).
SINGLE_PASS_TRANSCRIPT_CHARS = 16_000
TRANSCRIPT_CHUNK_CHARS = 14_000
# Completion budgets (max_completion_tokens) include headroom for gpt-oss reasoning tokens.
NOTES_COMPLETION_TOKENS = 1200
SUMMARY_COMPLETION_TOKENS = 2500
REVIEW_COMPLETION_TOKENS = 2500
CONTENT_UNAVAILABLE_SENTINEL = "CONTENT_UNAVAILABLE"

SUMMARY_INSTRUCTIONS = (
    "You summarize university lecture transcripts for students. Produce a structured summary in "
    "Markdown with exactly these three sections and headings:\n"
    "## Main Topics\n- bullet list of the main topics covered\n"
    "## Key Takeaways\n- bullet list of the most important insights and conclusions\n"
    "## Follow-up Tasks\n- bullet list of assignments, readings, or action items for students "
    "(write '- None mentioned' if there are none)\n"
    "Keep the headings in English; write the bullet text in the transcript's language. "
    "Be concise and faithful to the transcript; do not invent material. "
    f"If the text contains no lecture content at all, reply with exactly `{CONTENT_UNAVAILABLE_SENTINEL}`."
)

CHUNK_NOTES_INSTRUCTIONS = (
    "You are condensing one part of a long university lecture transcript. Write concise bullet-point "
    "notes (at most 15 bullets) capturing the topics, key explanations, examples, and any assignments, "
    "readings or deadlines mentioned. Use the transcript's language. Do not add an introduction."
)

REVIEW_INSTRUCTIONS = (
    "You are a strict but constructive software-engineering teaching assistant reviewing a student's "
    "code assignment repository before final submission. Evaluate documentation (README setup and "
    "execution instructions, project description), code quality, structure, testing and completeness. "
    "Respond with a single JSON object with exactly these keys:\n"
    '- "overall_summary": 3-5 sentences describing what the repository contains and its quality '
    "(stored and used for future peer comparisons).\n"
    '- "strengths": array of concrete strengths.\n'
    '- "weaknesses": array of concrete absolute weaknesses.\n'
    '- "relative_weaknesses": array of gaps of THIS repository compared to the peer submissions '
    "(e.g. 'README lacks setup/execution instructions that most peers include'); an empty array if "
    "no peer submissions are provided.\n"
    '- "recommendations": array of actionable improvements to make before submission.\n'
    '- "quality_score": integer from 0 to 100.'
)


class GroqClient:
    """Thin, dependency-injectable wrapper around Groq's OpenAI-compatible endpoints."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        text_model: Optional[str] = None,
        transcription_model: Optional[str] = None,
        transcription_language: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout: float = 120.0,
        retry_delays: tuple[float, ...] = RETRY_DELAYS_SECONDS,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self.api_key = (api_key if api_key is not None else os.getenv("GROQ_API_KEY", "")).strip()
        self.text_model = (  # GROQ_CHAT_MODEL kept as a backwards-compatible alias
            text_model or os.getenv("GROQ_TEXT_MODEL") or os.getenv("GROQ_CHAT_MODEL") or DEFAULT_TEXT_MODEL
        )
        self.reasoning_effort = reasoning_effort or os.getenv("GROQ_REASONING_EFFORT") or DEFAULT_REASONING_EFFORT
        self.transcription_model = (
            transcription_model or os.getenv("GROQ_TRANSCRIPTION_MODEL") or DEFAULT_TRANSCRIPTION_MODEL
        )
        self.transcription_language = transcription_language or os.getenv("GROQ_TRANSCRIPTION_LANGUAGE") or None
        self.base_url = (base_url or os.getenv("GROQ_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout
        self.retry_delays = tuple(retry_delays)
        self._transport = transport
        self._http: Optional[httpx.Client] = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------ transport
    def _client(self) -> httpx.Client:
        if self.api_key in PLACEHOLDER_KEYS:
            raise AIConfigurationError()
        with self._lock:
            if self._http is None:
                self._http = httpx.Client(
                    base_url=self.base_url,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    timeout=self.timeout,
                    transport=self._transport,
                )
            return self._http

    def close(self) -> None:
        with self._lock:
            if self._http is not None:
                self._http.close()
                self._http = None

    def _post(
        self,
        path: str,
        *,
        json_body: Optional[dict] = None,
        form: Optional[dict] = None,
        file_path: Optional[str] = None,
        file_mime: Optional[str] = None,
    ) -> dict:
        """POST with fail-fast 429 handling and backoff retries for transient failures."""
        client = self._client()
        last_failure: Any = None
        for attempt, delay in enumerate((0.0, *self.retry_delays)):
            if delay:
                time.sleep(delay)
            try:
                if file_path is not None:
                    with open(file_path, "rb") as handle:  # reopened on every attempt
                        files = {"file": (os.path.basename(file_path), handle, file_mime or "application/octet-stream")}
                        response = client.post(path, data=form, files=files)
                else:
                    response = client.post(path, json=json_body)
            except httpx.TransportError as exc:  # connection reset, DNS, timeout ...
                last_failure = exc
                logger.warning("Groq request %s failed (attempt %d): %s", path, attempt + 1, exc)
                continue

            if response.status_code < 400:
                try:
                    return response.json()
                except ValueError as exc:
                    raise ExternalServiceError("The AI service returned an invalid response.") from exc
            if response.status_code in TRANSIENT_STATUS_CODES:
                last_failure = response
                logger.warning("Groq %s returned HTTP %d (attempt %d)", path, response.status_code, attempt + 1)
                continue
            raise _error_for(response)  # 429 and other client errors: no retries

        if isinstance(last_failure, httpx.Response):
            raise ExternalServiceError(OVERLOADED_MESSAGE, status_code=503)
        raise ExternalServiceError(f"Could not reach the AI service: {last_failure}")

    # ----------------------------------------------------------------- chat
    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        json_mode: bool = False,
        temperature: float = 0.2,
        max_completion_tokens: int = SUMMARY_COMPLETION_TOKENS,
    ) -> str:
        payload: dict[str, Any] = {
            "model": self.text_model,
            "messages": messages,
            "temperature": temperature,
            "max_completion_tokens": max_completion_tokens,
        }
        if self.is_reasoning_model:
            # gpt-oss: few reasoning tokens (fast, fits the free-tier TPM) and no reasoning text in the
            # response. reasoning_format is NOT supported by gpt-oss, so it is never sent.
            payload["reasoning_effort"] = self.reasoning_effort
            payload["include_reasoning"] = False
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        data = self._post("/chat/completions", json_body=payload)
        try:
            choice = data["choices"][0]
            content = choice["message"].get("content")
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ExternalServiceError("The AI service returned an unexpected response.") from exc
        if not content or not str(content).strip():
            if choice.get("finish_reason") == "length":
                raise ExternalServiceError(
                    "The AI model used its whole output budget before answering. Please try again "
                    "(or set GROQ_REASONING_EFFORT=low)."
                )
            raise ExternalServiceError("The AI service returned an empty response.")
        return str(content).strip()

    @property
    def is_reasoning_model(self) -> bool:
        """gpt-oss models accept ``reasoning_effort`` / ``include_reasoning``."""
        return "gpt-oss" in self.text_model.lower()

    # ------------------------------------------------- lecture summary (REQ-19)
    def summarize_transcript(self, transcript: str) -> str:
        """Structured Markdown summary (topics / takeaways / follow-up tasks) of a transcript."""
        text = (transcript or "").strip()
        if not text:
            raise ContentUnavailableError("The lecture transcript is empty.")
        if len(text) > SINGLE_PASS_TRANSCRIPT_CHARS:  # pass 1: condense each part into notes
            parts = split_text(text, TRANSCRIPT_CHUNK_CHARS)
            notes = []
            for index, part in enumerate(parts, start=1):
                notes.append(self.chat(
                    [
                        {"role": "system", "content": CHUNK_NOTES_INSTRUCTIONS},
                        {"role": "user", "content": f"Transcript part {index}/{len(parts)}:\n\n{part}"},
                    ],
                    max_completion_tokens=NOTES_COMPLETION_TOKENS,
                ))
            text = "Notes taken from consecutive parts of one lecture:\n\n" + "\n\n".join(notes)
        # pass 2 (or the only pass): structured summary
        summary = self.chat(
            [{"role": "system", "content": SUMMARY_INSTRUCTIONS}, {"role": "user", "content": text}],
            max_completion_tokens=SUMMARY_COMPLETION_TOKENS,
        )
        if CONTENT_UNAVAILABLE_SENTINEL in summary:
            raise ContentUnavailableError("The recording does not contain readable lecture content.")
        return summary

    # ------------------------------------------- speech-to-text (Whisper)
    def transcribe_audio(self, file_path: str, mime_type: Optional[str] = None) -> str:
        """Transcribe one audio file (≤ 25 MB) with Groq Whisper; returns plain text."""
        form = {"model": self.transcription_model, "response_format": "json", "temperature": "0"}
        if self.transcription_language:
            form["language"] = self.transcription_language
        data = self._post("/audio/transcriptions", form=form, file_path=file_path, file_mime=mime_type)
        text = data.get("text") if isinstance(data, dict) else None
        if not isinstance(text, str):
            raise ExternalServiceError("The transcription service returned an unexpected response.")
        return text.strip()

    # -------------------------------------------- assignment review (REQ-22)
    def compare_assignments(self, repository_context: str, peer_summaries: list[str]) -> dict:
        """Structured review of one repository, cross-compared with stored peer summaries."""
        if peer_summaries:
            peers = "\n".join(f"[Peer submission {i}] {summary}" for i, summary in enumerate(peer_summaries, 1))
        else:
            peers = (
                "No prior submissions exist for comparison. Perform an independent quality analysis "
                "and return an empty relative_weaknesses array."
            )
        content = self.chat(
            [
                {"role": "system", "content": REVIEW_INSTRUCTIONS},
                {
                    "role": "user",
                    "content": f"--- PEER SUBMISSIONS ---\n{peers}\n\n--- TARGET REPOSITORY ---\n{repository_context}",
                },
            ],
            json_mode=True,
            temperature=0.2,
            max_completion_tokens=REVIEW_COMPLETION_TOKENS,
        )
        try:
            return ReviewResult.model_validate(json.loads(content)).model_dump()
        except (ValueError, ValidationError) as exc:
            raise ExternalServiceError("The AI service returned an invalid assignment review.") from exc


# ------------------------------------------------------------------ helpers
def split_text(text: str, max_chars: int) -> list[str]:
    """Split text into chunks of at most ``max_chars``, preferring paragraph/sentence/word boundaries."""
    chunks: list[str] = []
    remaining = text.strip()
    while len(remaining) > max_chars:
        window = remaining[:max_chars]
        cut = max(window.rfind("\n"), window.rfind(". "), window.rfind(" "))
        if cut < max_chars // 2:
            cut = max_chars
        chunks.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    if remaining:
        chunks.append(remaining)
    return chunks


def _error_detail(response: httpx.Response) -> str:
    try:
        body = response.json()
        error = body.get("error") if isinstance(body, dict) else None
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])
    except ValueError:
        pass
    return (response.text or f"HTTP {response.status_code}").strip()[:300]


def _error_for(response: httpx.Response) -> AppError:
    status = response.status_code
    detail = _error_detail(response)
    if status == 429:
        retry_after = response.headers.get("retry-after")
        wait = f" Try again in about {retry_after} seconds." if retry_after else " Please try again in a minute."
        return AIRateLimitError("The AI service rate limit (Groq free tier) has been reached." + wait)
    if status in (401, 403):
        return AIConfigurationError("The Groq API key is invalid or not authorized. Check GROQ_API_KEY in the .env file.")
    if status == 404:
        return AIConfigurationError(f"The configured Groq model or endpoint is not available: {detail}")
    if status == 413:
        return ContentUnavailableError(f"The content is too large for the AI service: {detail}")
    if 400 <= status < 500:
        return ContentUnavailableError(f"The AI service could not process the content: {detail}")
    return ExternalServiceError(f"The AI service failed (HTTP {status}): {detail}")
