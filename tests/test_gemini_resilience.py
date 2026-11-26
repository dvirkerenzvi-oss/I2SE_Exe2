"""GeminiClient resilience for the live demo (supports REQ-20 / NFR-02 / TC-06 / TC-13).

* Transient model overload (HTTP 503 / "high demand") → retry up to 3 times on
  ``gemini-3.8-flash`` with exponential backoff (1 s, 2 s, 4 s) → optional
  fallback model, **only** if ``GEMINI_FALLBACK_MODEL`` is explicitly configured
  → ``ExternalServiceError`` (503).
* Quota exhaustion (HTTP 429) → ``AIRateLimitError`` immediately, no retries.
* Vision calls always disable model thinking (``thinking_budget=0``).

The google-genai SDK client is replaced by a ``MagicMock`` and ``time.sleep``
is patched, so these tests are instant and use zero API quota.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import pytest
from fastapi.testclient import TestClient
from google.genai import errors as genai_errors

import clients.gemini_client as gemini_module
from clients.gemini_client import DEFAULT_MODEL, OVERLOAD_RETRY_DELAYS_SECONDS, GeminiClient
from helpers import make_faces_image_bytes, start_session
from main import create_app
from models.exceptions import AIConfigurationError, AIRateLimitError, ExternalServiceError

PRIMARY = "gemini-3.8-flash"
HIGH_DEMAND = "This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later."
HEAD_COUNT_JSON = '{"count": 2, "people": [{"box_2d": [100, 100, 400, 300]}, {"box_2d": [100, 500, 400, 700]}]}'
BACKOFF_CALLS = [call(1.0), call(2.0), call(4.0)]


def overloaded() -> genai_errors.ServerError:
    return genai_errors.ServerError(503, {"error": {"code": 503, "message": HIGH_DEMAND, "status": "UNAVAILABLE"}})


def quota_exhausted() -> genai_errors.ClientError:
    return genai_errors.ClientError(
        429, {"error": {"code": 429, "message": "Resource has been exhausted", "status": "RESOURCE_EXHAUSTED"}}
    )


def model_not_found(name: str) -> genai_errors.ClientError:
    message = f"models/{name} is not found for API version v1"
    return genai_errors.ClientError(404, {"error": {"code": 404, "message": message, "status": "NOT_FOUND"}})


def ok(text: str = HEAD_COUNT_JSON) -> SimpleNamespace:
    return SimpleNamespace(text=text, parsed=None)


@pytest.fixture(autouse=True)
def no_env_fallback(monkeypatch):
    """Ignore any GEMINI_FALLBACK_MODEL from the developer's real .env file."""
    monkeypatch.delenv("GEMINI_FALLBACK_MODEL", raising=False)


@pytest.fixture
def sleep():
    with patch("clients.gemini_client.time.sleep") as mocked:
        yield mocked


def make_client(fallback_model: str | None = None) -> tuple[GeminiClient, MagicMock]:
    """Real GeminiClient with a mocked google-genai SDK client underneath."""
    client = GeminiClient(api_key="test-key", fallback_model=fallback_model)
    client._client = MagicMock()
    return client, client._client


def models_called(sdk: MagicMock) -> list[str]:
    return [c.kwargs["model"] for c in sdk.models.generate_content.call_args_list]


# ------------------------------------------------------------------ defaults
def test_defaults_have_no_hardcoded_fallback():
    assert DEFAULT_MODEL == PRIMARY
    assert OVERLOAD_RETRY_DELAYS_SECONDS == (1.0, 2.0, 4.0)
    assert not hasattr(gemini_module, "FALLBACK_MODEL")
    assert "flash-lite" not in open(gemini_module.__file__, encoding="utf-8").read()
    assert GeminiClient(api_key="k").fallback_model is None


def test_fallback_only_when_explicitly_configured(monkeypatch):
    assert GeminiClient(api_key="k", fallback_model="param-model").fallback_model == "param-model"
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "  ")
    assert GeminiClient(api_key="k").fallback_model is None  # blank value = not configured
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "env-model")
    assert GeminiClient(api_key="k").fallback_model == "env-model"
    assert GeminiClient(api_key="k", fallback_model="param-wins").fallback_model == "param-wins"


# ------------------------------------------------------- 503 retry & backoff
def test_single_503_retries_after_1s(sleep):
    client, sdk = make_client()
    sdk.models.generate_content.side_effect = [overloaded(), ok()]

    count, boxes = client.count_people_in_image(b"img", "image/jpeg")

    assert count == 2 and len(boxes) == 2
    assert models_called(sdk) == [PRIMARY, PRIMARY]
    assert sleep.call_args_list == [call(1.0)]


def test_503_uses_exponential_backoff_1_2_4_seconds(sleep):
    client, sdk = make_client()
    sdk.models.generate_content.side_effect = [overloaded(), overloaded(), overloaded(), ok("## Main Topics\n- UML")]

    assert client.summarize_lecture_content("Transcript: UML class diagrams.") == "## Main Topics\n- UML"
    assert models_called(sdk) == [PRIMARY] * 4  # 1 attempt + 3 retries, all on DEFAULT_MODEL
    assert sleep.call_args_list == BACKOFF_CALLS


def test_503_exhausted_without_fallback_raises_external_service_error(sleep):
    client, sdk = make_client()
    sdk.models.generate_content.side_effect = [overloaded()] * 4

    with pytest.raises(ExternalServiceError) as excinfo:
        client.compare_assignments({"README.md": "# Demo"}, [])

    assert not isinstance(excinfo.value, AIRateLimitError)
    assert excinfo.value.status_code == 503
    assert "high demand" in excinfo.value.message
    assert models_called(sdk) == [PRIMARY] * 4  # never any other model
    assert sleep.call_args_list == BACKOFF_CALLS


def test_configured_fallback_tried_once_after_retries(sleep):
    client, sdk = make_client(fallback_model="my-configured-model")
    sdk.models.generate_content.side_effect = [overloaded()] * 4 + [ok()]

    assert client.count_people_in_image(b"img", "image/jpeg")[0] == 2
    assert models_called(sdk) == [PRIMARY] * 4 + ["my-configured-model"]
    assert sleep.call_args_list == BACKOFF_CALLS


def test_env_configured_fallback_is_used(monkeypatch, sleep):
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "env-fallback-model")
    client, sdk = make_client()
    sdk.models.generate_content.side_effect = [overloaded()] * 4 + [ok()]
    client.count_people_in_image(b"img", "image/jpeg")
    assert models_called(sdk)[-1] == "env-fallback-model"


def test_missing_fallback_model_reports_overload_not_404(sleep):
    """A misconfigured fallback ('not found') must not mask the real cause (overload)."""
    client, sdk = make_client(fallback_model="gemini-does-not-exist")
    sdk.models.generate_content.side_effect = [overloaded()] * 4 + [model_not_found("gemini-does-not-exist")]

    with pytest.raises(ExternalServiceError) as excinfo:
        client.summarize_lecture_content("transcript")
    assert excinfo.value.status_code == 503
    assert "high demand" in excinfo.value.message
    assert sdk.models.generate_content.call_count == 5


def test_fallback_identical_to_primary_is_skipped(sleep):
    client, sdk = make_client(fallback_model=PRIMARY)
    sdk.models.generate_content.side_effect = [overloaded()] * 4
    with pytest.raises(ExternalServiceError):
        client.summarize_lecture_content("transcript")
    assert sdk.models.generate_content.call_count == 4


def test_high_demand_message_without_503_code_is_treated_as_overload(sleep):
    client, sdk = make_client()
    error = genai_errors.ServerError(500, {"error": {"code": 500, "message": HIGH_DEMAND, "status": "INTERNAL"}})
    sdk.models.generate_content.side_effect = [error, ok()]
    assert client.count_people_in_image(b"img", "image/png")[0] == 2
    assert sdk.models.generate_content.call_count == 2


# ------------------------------------------------------- non-retried errors
def test_429_fails_fast_without_retry(sleep):
    client, sdk = make_client(fallback_model="configured-model")
    sdk.models.generate_content.side_effect = quota_exhausted()

    with pytest.raises(AIRateLimitError) as excinfo:
        client.count_people_in_image(b"img", "image/jpeg")

    assert excinfo.value.status_code == 429
    assert sdk.models.generate_content.call_count == 1
    sleep.assert_not_called()


def test_429_during_retries_stops_immediately(sleep):
    client, sdk = make_client(fallback_model="configured-model")
    sdk.models.generate_content.side_effect = [overloaded(), quota_exhausted()]
    with pytest.raises(AIRateLimitError):
        client.summarize_lecture_content("transcript")
    assert models_called(sdk) == [PRIMARY, PRIMARY]
    assert sleep.call_args_list == [call(1.0)]


def test_429_on_fallback_is_reported_as_quota_error(sleep):
    client, sdk = make_client(fallback_model="configured-model")
    sdk.models.generate_content.side_effect = [overloaded()] * 4 + [quota_exhausted()]
    with pytest.raises(AIRateLimitError):
        client.summarize_lecture_content("transcript")


def test_other_server_errors_are_not_retried(sleep):
    client, sdk = make_client()
    sdk.models.generate_content.side_effect = genai_errors.ServerError(
        500, {"error": {"code": 500, "message": "Internal error", "status": "INTERNAL"}}
    )
    with pytest.raises(ExternalServiceError) as excinfo:
        client.count_people_in_image(b"img", "image/png")
    assert excinfo.value.status_code == 502
    assert sdk.models.generate_content.call_count == 1
    sleep.assert_not_called()


def test_unknown_primary_model_is_a_clear_configuration_error(sleep):
    client, sdk = make_client()
    sdk.models.generate_content.side_effect = model_not_found(PRIMARY)
    with pytest.raises(AIConfigurationError) as excinfo:
        client.count_people_in_image(b"img", "image/png")
    assert "not available" in excinfo.value.message and "is not found" in excinfo.value.message
    assert sdk.models.generate_content.call_count == 1


# ------------------------------------------------ vision / video specifics
def test_vision_calls_disable_thinking_on_every_attempt(sleep):
    """NFR-02 / Cloudflare 524: every head-count attempt is sent with thinking_budget=0."""
    client, sdk = make_client(fallback_model="configured-model")
    sdk.models.generate_content.side_effect = [overloaded()] * 4 + [ok()]

    client.count_people_in_image(b"img", "image/jpeg")

    assert sdk.models.generate_content.call_count == 5
    for attempt in sdk.models.generate_content.call_args_list:
        assert attempt.kwargs["config"].thinking_config.thinking_budget == 0


def test_video_retries_reuse_single_upload(sleep, tmp_path):
    """Retries wrap generate_content only: the video is uploaded once and deleted once."""
    client, sdk = make_client()
    video = tmp_path / "lecture.mp4"
    video.write_bytes(b"\x00" * 128)
    sdk.files.upload.return_value = SimpleNamespace(name="files/v1", state=SimpleNamespace(name="ACTIVE"))
    sdk.models.generate_content.side_effect = [overloaded(), overloaded(), ok("## Main Topics\n- OOP")]

    assert client.summarize_video_file(str(video), "video/mp4") == "## Main Topics\n- OOP"
    sdk.files.upload.assert_called_once()
    sdk.files.delete.assert_called_once_with(name="files/v1")
    assert models_called(sdk) == [PRIMARY] * 3


def test_verify_photo_endpoint_falls_back_to_opencv_when_overloaded(clock, upload_dir, sleep):
    """End to end with the real GeminiClient: 4 overloaded attempts (1 s/2 s/4 s backoff), then the
    service's local OpenCV fallback still answers HTTP 200 — the live demo never fails."""
    client, sdk = make_client()
    sdk.models.generate_content.side_effect = [overloaded()] * 4
    application = create_app(db_path=":memory:", gemini_client=client, github_client=MagicMock(),
                             temp_dir=upload_dir, clock=clock)
    try:
        with TestClient(application) as http:
            session = start_session(http)
            response = http.post(
                f"/api/attendance/{session['session_id']}/verify-photo",
                files={"file": ("class.jpg", make_faces_image_bytes(), "image/jpeg")},
            )
    finally:
        application.state.db.close()
    assert models_called(sdk) == [PRIMARY] * 4
    assert sleep.call_args_list == BACKOFF_CALLS
    assert response.status_code == 200
    body = response.json()
    assert body["fallback_used"] is True and body["detection_method"] == "opencv"
    assert body["photo_count"] == 3
    assert "high demand" in body["note"]
