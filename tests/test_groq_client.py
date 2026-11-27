"""``GroqClient`` (``clients/groq_client.py``) — the sole cloud LLM provider (REQ-19, REQ-20, REQ-22).

All HTTP traffic goes to an in-memory ``httpx.MockTransport``: the tests verify the
exact requests sent to Groq's OpenAI-compatible endpoints and the error policy
(429 fail-fast, 5xx backoff retries, configuration errors) with zero network calls.
"""

from __future__ import annotations

import json
from unittest.mock import call, patch

import httpx
import pytest

from clients.groq_client import (
    DEFAULT_TEXT_MODEL,
    DEFAULT_TRANSCRIPTION_MODEL,
    SINGLE_PASS_TRANSCRIPT_CHARS,
    GroqClient,
    split_text,
)
from helpers import SAMPLE_SUMMARY, make_review
from models.exceptions import AIConfigurationError, AIRateLimitError, ContentUnavailableError, ExternalServiceError


class FakeGroq:
    """Records requests and replays queued responses."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.responses: list[httpx.Response] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self.responses:
            raise AssertionError(f"Unexpected request: {request.method} {request.url}")
        return self.responses.pop(0)

    def chat_ok(self, content: str) -> None:
        self.responses.append(httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": content}}]}))

    def error(self, status: int, message: str = "error", headers: dict | None = None) -> None:
        self.responses.append(httpx.Response(status, json={"error": {"message": message}}, headers=headers or {}))

    def body(self, index: int = -1) -> dict:
        return json.loads(self.requests[index].content)


@pytest.fixture
def fake():
    return FakeGroq()


@pytest.fixture
def sleep():
    with patch("clients.groq_client.time.sleep") as mocked:
        yield mocked


@pytest.fixture
def groq(fake):
    client = GroqClient(api_key="gsk_test", transport=httpx.MockTransport(fake.handler))
    yield client
    client.close()


# ---------------------------------------------------------------- defaults
def test_defaults_and_env_configuration(monkeypatch):
    client = GroqClient(api_key="k")
    assert client.text_model == DEFAULT_TEXT_MODEL == "openai/gpt-oss-120b"
    assert client.transcription_model == DEFAULT_TRANSCRIPTION_MODEL == "whisper-large-v3-turbo"
    assert client.base_url == "https://api.groq.com/openai/v1"
    assert client.reasoning_effort == "low" and client.is_reasoning_model
    monkeypatch.setenv("GROQ_API_KEY", "gsk_from_env")
    monkeypatch.setenv("GROQ_CHAT_MODEL", "openai/gpt-oss-20b")  # legacy alias still honoured
    assert GroqClient().text_model == "openai/gpt-oss-20b"
    monkeypatch.setenv("GROQ_TEXT_MODEL", "qwen/qwen3.8-27b")  # GROQ_TEXT_MODEL takes precedence
    monkeypatch.setenv("GROQ_REASONING_EFFORT", "medium")
    from_env = GroqClient()
    assert from_env.api_key == "gsk_from_env" and from_env.text_model == "qwen/qwen3.8-27b"
    assert from_env.reasoning_effort == "medium" and not from_env.is_reasoning_model


@pytest.mark.parametrize("key", ["", "your_groq_api_key_here"])
def test_missing_api_key_is_a_configuration_error(key):
    with pytest.raises(AIConfigurationError) as excinfo:
        GroqClient(api_key=key).chat([{"role": "user", "content": "hi"}])
    assert "GROQ_API_KEY" in excinfo.value.message


# --------------------------------------------------------------- requests
def test_summarize_transcript_sends_chat_completion(groq, fake):
    fake.chat_ok(SAMPLE_SUMMARY)
    assert groq.summarize_transcript("A short lecture transcript about UML.") == SAMPLE_SUMMARY

    request = fake.requests[0]
    assert str(request.url) == "https://api.groq.com/openai/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer gsk_test"
    body = fake.body()
    assert body["model"] == "openai/gpt-oss-120b"
    assert body["messages"][0]["role"] == "system" and "## Main Topics" in body["messages"][0]["content"]
    assert body["messages"][1]["content"] == "A short lecture transcript about UML."
    assert "response_format" not in body
    # gpt-oss reasoning controls: low effort, no reasoning text, budget with reasoning headroom
    assert body["reasoning_effort"] == "low" and body["include_reasoning"] is False
    assert "reasoning_format" not in body  # not supported by gpt-oss
    assert body["max_completion_tokens"] == 2500 and "max_tokens" not in body


def test_non_reasoning_model_gets_no_reasoning_parameters(fake):
    fake.chat_ok("ok")
    client = GroqClient(api_key="k", text_model="qwen/qwen3.8-27b", transport=httpx.MockTransport(fake.handler))
    assert client.chat([{"role": "user", "content": "hi"}]) == "ok"
    body = fake.body()
    assert body["model"] == "qwen/qwen3.8-27b"
    assert "reasoning_effort" not in body and "include_reasoning" not in body


def test_reasoning_exhausting_the_budget_is_a_clear_error(groq, fake):
    fake.responses.append(httpx.Response(200, json={"choices": [
        {"message": {"role": "assistant", "content": ""}, "finish_reason": "length"}
    ]}))
    with pytest.raises(ExternalServiceError, match="whole output budget"):
        groq.summarize_transcript("A short lecture transcript about UML.")


def test_long_transcript_is_summarised_in_two_passes(groq, fake):
    transcript = ("Sentence about object oriented design. " * 2000).strip()  # ~80k chars
    parts = split_text(transcript, 14_000)
    assert len(transcript) > SINGLE_PASS_TRANSCRIPT_CHARS and len(parts) >= 4
    for index in range(len(parts)):
        fake.chat_ok(f"- notes for part {index + 1}")
    fake.chat_ok(SAMPLE_SUMMARY)

    assert groq.summarize_transcript(transcript) == SAMPLE_SUMMARY
    assert len(fake.requests) == len(parts) + 1
    assert all(len(json.dumps(fake.body(i))) < 18_000 for i in range(len(fake.requests)))  # fits 8K TPM
    assert all(fake.body(i)["max_completion_tokens"] == 1200 for i in range(len(parts)))  # notes budget
    final = fake.body(-1)["messages"][1]["content"]
    assert "- notes for part 1" in final and f"- notes for part {len(parts)}" in final


def test_summary_sentinel_means_no_lecture_content(groq, fake):
    fake.chat_ok("CONTENT_UNAVAILABLE")
    with pytest.raises(ContentUnavailableError):
        groq.summarize_transcript("music only, no speech")


def test_transcribe_audio_posts_multipart_to_whisper(groq, fake, tmp_path):
    audio = tmp_path / "audio_000.mp3"
    audio.write_bytes(b"ID3-fake-audio-bytes")
    fake.responses.append(httpx.Response(200, json={"text": "  Hello class.  "}))

    assert groq.transcribe_audio(str(audio), "audio/mpeg") == "Hello class."
    request = fake.requests[0]
    assert str(request.url) == "https://api.groq.com/openai/v1/audio/transcriptions"
    assert request.headers["content-type"].startswith("multipart/form-data")
    content = request.read()
    assert b'name="model"' in content and b"whisper-large-v3-turbo" in content
    assert b'filename="audio_000.mp3"' in content and b"ID3-fake-audio-bytes" in content
    assert b'name="language"' not in content  # auto-detect unless configured


def test_transcription_language_is_sent_when_configured(fake, tmp_path):
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"x")
    fake.responses.append(httpx.Response(200, json={"text": "שלום"}))
    client = GroqClient(api_key="k", transcription_language="he", transport=httpx.MockTransport(fake.handler))
    assert client.transcribe_audio(str(audio)) == "שלום"
    assert b'name="language"' in fake.requests[0].read()


def test_compare_assignments_uses_json_mode_and_validates(groq, fake):
    fake.chat_ok(json.dumps(make_review(relative_weaknesses=["README lacks run steps unlike peers"])))
    review = groq.compare_assignments("=== FILE: README.md ===\n# Demo", ["https://github.com/peer/one — good docs"])

    assert review["relative_weaknesses"] == ["README lacks run steps unlike peers"]
    body = fake.body()
    assert body["response_format"] == {"type": "json_object"}
    assert "JSON" in body["messages"][0]["content"]
    assert "[Peer submission 1] https://github.com/peer/one" in body["messages"][1]["content"]
    assert "=== FILE: README.md ===" in body["messages"][1]["content"]


def test_compare_assignments_rejects_invalid_json(groq, fake):
    fake.chat_ok('{"overall_summary": "missing the other fields"}')
    with pytest.raises(ExternalServiceError, match="invalid assignment review"):
        groq.compare_assignments("context", [])


# ------------------------------------------------------------ error policy
def test_429_fails_fast_without_retries(groq, fake, sleep):
    fake.error(429, "Rate limit reached for model openai/gpt-oss-120b", headers={"retry-after": "17"})
    with pytest.raises(AIRateLimitError) as excinfo:
        groq.summarize_transcript("transcript")
    assert excinfo.value.status_code == 429
    assert "17 seconds" in excinfo.value.message
    assert len(fake.requests) == 1
    sleep.assert_not_called()


def test_transient_5xx_retried_with_backoff_then_succeeds(groq, fake, sleep):
    fake.error(503, "over capacity")
    fake.error(500, "internal")
    fake.chat_ok(SAMPLE_SUMMARY)
    assert groq.summarize_transcript("transcript") == SAMPLE_SUMMARY
    assert len(fake.requests) == 3
    assert sleep.call_args_list == [call(1.0), call(2.0)]


def test_persistent_5xx_raises_external_service_error(groq, fake, sleep):
    for _ in range(4):
        fake.error(503, "over capacity")
    with pytest.raises(ExternalServiceError) as excinfo:
        groq.summarize_transcript("transcript")
    assert not isinstance(excinfo.value, AIRateLimitError)
    assert excinfo.value.status_code == 503
    assert len(fake.requests) == 4  # 1 attempt + 3 retries
    assert sleep.call_args_list == [call(1.0), call(2.0), call(4.0)]


def test_network_errors_are_retried(sleep):
    attempts = []

    def handler(request):
        attempts.append(request)
        if len(attempts) < 3:
            raise httpx.ConnectError("connection reset")
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    client = GroqClient(api_key="k", transport=httpx.MockTransport(handler))
    assert client.chat([{"role": "user", "content": "hi"}]) == "ok"
    assert len(attempts) == 3


@pytest.mark.parametrize(
    "status,error_type,text",
    [
        (401, AIConfigurationError, "GROQ_API_KEY"),
        (404, AIConfigurationError, "not available"),
        (413, ContentUnavailableError, "too large"),
        (400, ContentUnavailableError, "could not process"),
    ],
)
def test_client_errors_are_not_retried(groq, fake, sleep, status, error_type, text):
    fake.error(status, "details from groq")
    with pytest.raises(error_type) as excinfo:
        groq.chat([{"role": "user", "content": "hi"}])
    assert text in excinfo.value.message
    assert len(fake.requests) == 1
    sleep.assert_not_called()


def test_split_text_respects_limit_and_keeps_all_words():
    text = " ".join(f"word{i}" for i in range(5000))
    chunks = split_text(text, 1000)
    assert all(len(chunk) <= 1000 for chunk in chunks)
    assert " ".join(chunks).split() == text.split()
