"""GeminiClient resilience for the live demo (supports REQ-20 / NFR-02 / TC-06 / TC-13).

* Transient model overload (HTTP 503 / "high demand") → retry once on
  ``gemini-3.8-flash`` after 1.5 s → retry once on ``gemini-3.8-flash-lite`` →
  ``ExternalServiceError`` (503).
* Quota exhaustion (HTTP 429) → ``AIRateLimitError`` immediately, no retries.
* Vision calls always disable model thinking (``thinking_budget=0``).

The google-genai SDK client is replaced by a ``MagicMock`` and ``time.sleep``
is patched, so these tests are instant and use zero API quota.
"""

from __future__ import annotations

import io
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from google.genai import errors as genai_errors

from clients.gemini_client import DEFAULT_MODEL, FALLBACK_MODEL, OVERLOAD_RETRY_DELAY_SECONDS, GeminiClient
from helpers import make_image_bytes, start_session
from main import create_app
from models.exceptions import AIRateLimitError, ExternalServiceError

HIGH_DEMAND = "This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later."
HEAD_COUNT_JSON = '{"count": 2, "people": [{"box_2d": [100, 100, 400, 300]}, {"box_2d": [100, 500, 400, 700]}]}'


def overloaded() -> genai_errors.ServerError:
    return genai_errors.ServerError(503, {"error": {"code": 503, "message": HIGH_DEMAND, "status": "UNAVAILABLE"}})


def quota_exhausted() -> genai_errors.ClientError:
    return genai_errors.ClientError(
        429, {"error": {"code": 429, "message": "Resource has been exhausted", "status": "RESOURCE_EXHAUSTED"}}
    )


def ok(text: str = HEAD_COUNT_JSON) -> SimpleNamespace:
    return SimpleNamespace(text=text, parsed=None)


@pytest.fixture
def gemini():
    """Real GeminiClient with a mocked SDK; ``time.sleep`` is recorded instead of slept."""
    client = GeminiClient(api_key="test-key")
    client._client = MagicMock()
    with patch("clients.gemini_client.time.sleep") as sleep:
        yield client, client._client, sleep


def models_called(sdk: MagicMock) -> list[str]:
    return [call.kwargs["model"] for call in sdk.models.generate_content.call_args_list]


def test_defaults():
    assert DEFAULT_MODEL == "gemini-3.8-flash"
    assert FALLBACK_MODEL == "gemini-3.8-flash-lite"
    assert OVERLOAD_RETRY_DELAY_SECONDS == 1.5


def test_503_retries_once_on_primary_model_after_delay(gemini):
    client, sdk, sleep = gemini
    sdk.models.generate_content.side_effect = [overloaded(), ok()]

    count, boxes = client.count_people_in_image(b"img", "image/jpeg")

    assert count == 2 and len(boxes) == 2
    assert models_called(sdk) == ["gemini-3.8-flash", "gemini-3.8-flash"]
    sleep.assert_called_once_with(1.5)


def test_503_twice_falls_back_to_lite_model(gemini):
    client, sdk, sleep = gemini
    sdk.models.generate_content.side_effect = [overloaded(), overloaded(), ok("## Main Topics\n- UML")]

    summary = client.summarize_lecture_content("Transcript: today we covered UML class diagrams.")

    assert summary == "## Main Topics\n- UML"
    assert models_called(sdk) == ["gemini-3.8-flash", "gemini-3.8-flash", "gemini-3.8-flash-lite"]
    sleep.assert_called_once_with(1.5)


def test_503_on_all_attempts_raises_external_service_error(gemini):
    client, sdk, _ = gemini
    sdk.models.generate_content.side_effect = [overloaded(), overloaded(), overloaded()]

    with pytest.raises(ExternalServiceError) as excinfo:
        client.compare_assignments({"README.md": "# Demo"}, [])

    assert not isinstance(excinfo.value, AIRateLimitError)
    assert excinfo.value.status_code == 503
    assert "high demand" in excinfo.value.message
    assert sdk.models.generate_content.call_count == 3  # primary, primary retry, fallback — no more


def test_429_fails_fast_without_retry_or_fallback(gemini):
    client, sdk, sleep = gemini
    sdk.models.generate_content.side_effect = quota_exhausted()

    with pytest.raises(AIRateLimitError) as excinfo:
        client.count_people_in_image(b"img", "image/jpeg")

    assert excinfo.value.status_code == 429
    assert sdk.models.generate_content.call_count == 1
    sleep.assert_not_called()


def test_429_on_retry_attempt_stops_immediately(gemini):
    """If the retry itself hits the quota, fail with 429 instead of trying the fallback."""
    client, sdk, _ = gemini
    sdk.models.generate_content.side_effect = [overloaded(), quota_exhausted()]
    with pytest.raises(AIRateLimitError):
        client.summarize_lecture_content("transcript text")
    assert models_called(sdk) == ["gemini-3.8-flash", "gemini-3.8-flash"]


def test_high_demand_message_without_503_code_is_treated_as_overload(gemini):
    client, sdk, _ = gemini
    error = genai_errors.ServerError(500, {"error": {"code": 500, "message": HIGH_DEMAND, "status": "INTERNAL"}})
    sdk.models.generate_content.side_effect = [error, ok()]
    assert client.count_people_in_image(b"img", "image/png")[0] == 2
    assert sdk.models.generate_content.call_count == 2


def test_other_server_errors_are_not_retried(gemini):
    client, sdk, sleep = gemini
    sdk.models.generate_content.side_effect = genai_errors.ServerError(
        500, {"error": {"code": 500, "message": "Internal error", "status": "INTERNAL"}}
    )
    with pytest.raises(ExternalServiceError) as excinfo:
        client.count_people_in_image(b"img", "image/png")
    assert excinfo.value.status_code == 502
    assert sdk.models.generate_content.call_count == 1
    sleep.assert_not_called()


def test_vision_calls_disable_thinking_on_primary_and_fallback(gemini):
    """NFR-02 / Cloudflare 524: every head-count attempt is sent with thinking_budget=0."""
    client, sdk, _ = gemini
    sdk.models.generate_content.side_effect = [overloaded(), overloaded(), ok()]

    client.count_people_in_image(b"img", "image/jpeg")

    assert models_called(sdk)[-1] == "gemini-3.8-flash-lite"
    for call in sdk.models.generate_content.call_args_list:
        assert call.kwargs["config"].thinking_config.thinking_budget == 0


def test_video_retry_reuses_single_upload(gemini, tmp_path):
    """Overload retries wrap generate_content only: the video is uploaded once and deleted once."""
    client, sdk, _ = gemini
    video = tmp_path / "lecture.mp4"
    video.write_bytes(b"\x00" * 128)
    sdk.files.upload.return_value = SimpleNamespace(name="files/v1", state=SimpleNamespace(name="ACTIVE"))
    sdk.models.generate_content.side_effect = [overloaded(), overloaded(), ok("## Main Topics\n- OOP")]

    assert client.summarize_video_file(str(video), "video/mp4") == "## Main Topics\n- OOP"
    sdk.files.upload.assert_called_once()
    sdk.files.delete.assert_called_once_with(name="files/v1")
    assert models_called(sdk)[-1] == "gemini-3.8-flash-lite"


def test_fallback_model_configurable_by_parameter_and_env(monkeypatch):
    assert GeminiClient(api_key="k").fallback_model == "gemini-3.8-flash-lite"
    assert GeminiClient(api_key="k", fallback_model="custom-lite").fallback_model == "custom-lite"
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "env-lite")
    assert GeminiClient(api_key="k").fallback_model == "env-lite"
    assert GeminiClient(api_key="k", fallback_model="param-wins").fallback_model == "param-wins"


def test_fallback_skipped_when_same_as_primary(gemini):
    client, sdk, _ = gemini
    client.fallback_model = client.model_name
    sdk.models.generate_content.side_effect = [overloaded(), overloaded()]
    with pytest.raises(ExternalServiceError):
        client.summarize_lecture_content("transcript")
    assert sdk.models.generate_content.call_count == 2


def test_verify_photo_endpoint_returns_clear_503_when_all_models_overloaded(clock, upload_dir):
    """End to end: the lecturer gets a clean JSON 503 message, never a crash or hang."""
    client = GeminiClient(api_key="test-key")
    client._client = MagicMock()
    client._client.models.generate_content.side_effect = [overloaded(), overloaded(), overloaded()]
    application = create_app(db_path=":memory:", gemini_client=client, github_client=MagicMock(),
                             temp_dir=upload_dir, clock=clock)
    try:
        with patch("clients.gemini_client.time.sleep"), TestClient(application) as http:
            session = start_session(http)
            response = http.post(
                f"/api/attendance/{session['session_id']}/verify-photo",
                files={"file": ("class.jpg", make_image_bytes(fmt="JPEG"), "image/jpeg")},
            )
    finally:
        application.state.db.close()
    assert response.status_code == 503
    assert response.json() == {"detail": "The AI model is currently experiencing high demand. Please try again in a moment."}
