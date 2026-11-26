"""Module 4 — Lecture recording summary (TC-12, TC-13).

Target classes: AIServicesRouter, LectureSummaryService, GeminiClient.
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from google.genai import errors as genai_errors

from clients.gemini_client import GeminiClient
from main import create_app
from models.exceptions import AIRateLimitError
from services.lecture_summary_service import LectureSummaryService

FAKE_MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 4096
SUMMARY_SECTIONS = ("## Main Topics", "## Key Takeaways", "## Follow-up Tasks")


def _quota_error() -> genai_errors.ClientError:
    return genai_errors.ClientError(
        429, {"error": {"code": 429, "message": "Resource has been exhausted", "status": "RESOURCE_EXHAUSTED"}}
    )


def _real_gemini_with_fake_sdk() -> tuple[GeminiClient, MagicMock]:
    """A real GeminiClient whose underlying google-genai SDK client is a mock."""
    gemini = GeminiClient(api_key="test-key")
    sdk = MagicMock()
    gemini._client = sdk
    return gemini, sdk


@pytest.fixture
def real_gemini_client(upload_dir, clock):
    """App wired with a real GeminiClient (fake SDK underneath) for end-to-end error mapping."""
    gemini, sdk = _real_gemini_with_fake_sdk()
    application = create_app(db_path=":memory:", gemini_client=gemini, github_client=MagicMock(),
                             temp_dir=upload_dir, clock=clock)
    with TestClient(application) as test_client:
        yield test_client, sdk
    application.state.db.close()


# ------------------------------------------------------------------- TC-12
def test_tc12_summarize_uploaded_mp4_and_delete_temp_file(client, gemini_mock, upload_dir):
    """REQ-18 / REQ-19 / UC-06: structured summary returned; temp file removed (os.remove in finally)."""
    observed = {}

    def fake_summarize(path: str, mime_type: str) -> str:
        observed["path"] = path
        observed["mime"] = mime_type
        observed["exists_during_processing"] = os.path.exists(path)
        with open(path, "rb") as handle:
            observed["content"] = handle.read()
        return "\n".join(f"{section}\n- item" for section in SUMMARY_SECTIONS)

    gemini_mock.summarize_video_file.side_effect = fake_summarize
    response = client.post("/api/ai/summarize-lecture", files={"video_file": ("lecture.mp4", FAKE_MP4, "video/mp4")})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"] == "video"
    assert all(section in body["summary"] for section in SUMMARY_SECTIONS)
    assert observed["exists_during_processing"] and observed["content"] == FAKE_MP4
    assert observed["mime"] == "video/mp4"
    assert os.path.dirname(observed["path"]) == upload_dir
    assert not os.path.exists(observed["path"])  # deleted immediately after the response
    assert os.listdir(upload_dir) == []


def test_tc12_webm_upload_supported(client, gemini_mock, upload_dir):
    response = client.post("/api/ai/summarize-lecture", files={"video_file": ("talk.webm", b"\x1aE\xdf\xa3" * 64, "video/webm")})
    assert response.status_code == 200
    assert gemini_mock.summarize_video_file.call_args.args[1] == "video/webm"
    assert os.listdir(upload_dir) == []


def test_tc12_temp_file_deleted_even_when_gemini_fails(client, gemini_mock, upload_dir):
    gemini_mock.summarize_video_file.side_effect = RuntimeError("unexpected SDK failure")
    with TestClient(client.app, raise_server_exceptions=False) as lenient:
        response = lenient.post("/api/ai/summarize-lecture", files={"video_file": ("lecture.mp4", FAKE_MP4, "video/mp4")})
    assert response.status_code == 500
    assert response.json()["detail"] == "An unexpected server error occurred."
    assert os.listdir(upload_dir) == []


def test_tc12_service_finally_block_removes_file(tmp_path):
    """Unit: summarize_from_video deletes the file in its finally block, on success and on error."""
    gemini = MagicMock(spec=GeminiClient)
    service = LectureSummaryService(gemini, temp_dir=str(tmp_path))
    ok_file, failing_file = tmp_path / "ok.mp4", tmp_path / "fail.mp4"
    ok_file.write_bytes(FAKE_MP4)
    failing_file.write_bytes(FAKE_MP4)

    gemini.summarize_video_file.return_value = "## Main Topics\n- x"
    assert service.summarize_from_video(str(ok_file), "video/mp4").startswith("## Main Topics")
    assert not ok_file.exists()

    gemini.summarize_video_file.side_effect = AIRateLimitError()
    with pytest.raises(AIRateLimitError):
        service.summarize_from_video(str(failing_file), "video/mp4")
    assert not failing_file.exists()


def test_tc12_gemini_client_uploads_summarizes_and_deletes_remote_file(tmp_path):
    """GeminiClient: video goes through the Files API and is deleted from Gemini afterwards."""
    gemini, sdk = _real_gemini_with_fake_sdk()
    video = tmp_path / "lecture.mp4"
    video.write_bytes(FAKE_MP4)
    sdk.files.upload.return_value = SimpleNamespace(name="files/abc123", state=SimpleNamespace(name="ACTIVE"))
    sdk.models.generate_content.return_value = SimpleNamespace(text="## Main Topics\n- Polymorphism")

    summary = gemini.summarize_video_file(str(video), "video/mp4")

    assert summary == "## Main Topics\n- Polymorphism"
    assert sdk.files.upload.call_args.kwargs["file"] == str(video)
    assert sdk.models.generate_content.call_args.kwargs["model"] == "gemini-3.8-flash"
    sdk.files.delete.assert_called_once_with(name="files/abc123")


# ------------------------------------------------------------------- TC-13
def test_tc13_summarize_valid_lecture_url(client, gemini_mock):
    """REQ-18 / REQ-19: a valid recording URL yields a structured summary."""
    url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    response = client.post("/api/ai/summarize-lecture", data={"url": url})
    assert response.status_code == 200
    assert response.json()["source"] == "url"
    assert "## Main Topics" in response.json()["summary"]
    gemini_mock.summarize_lecture_content.assert_called_once_with(url)


@pytest.mark.parametrize("bad_url", ["not-a-url", "ftp://example.com/lecture.mp4", "https://", "http://localhost"])
def test_tc13_invalid_url_rejected_without_calling_gemini(client, gemini_mock, bad_url):
    response = client.post("/api/ai/summarize-lecture", data={"url": bad_url})
    assert response.status_code == 400
    assert "Invalid lecture recording URL" in response.json()["detail"]
    gemini_mock.summarize_lecture_content.assert_not_called()


def test_tc13_unsupported_txt_file_rejected_with_zero_temp_files(client, gemini_mock, upload_dir):
    response = client.post("/api/ai/summarize-lecture", files={"video_file": ("notes.txt", b"lecture notes", "text/plain")})
    assert response.status_code == 415
    assert "Unsupported file format" in response.json()["detail"]
    gemini_mock.summarize_video_file.assert_not_called()
    assert os.listdir(upload_dir) == []


@pytest.mark.parametrize("payload", [{}, {"data": {"url": "https://youtu.be/x"}, "files": {"video_file": ("a.mp4", FAKE_MP4, "video/mp4")}}])
def test_tc13_requires_exactly_one_input(client, upload_dir, payload):
    response = client.post("/api/ai/summarize-lecture", **payload)
    assert response.status_code == 400
    assert "either a lecture recording URL or a video file" in response.json()["detail"]
    assert os.listdir(upload_dir) == []


def test_tc13_gemini_quota_429_on_url_is_handled(real_gemini_client):
    """REQ-20: a real HTTP 429 from the Gemini SDK becomes a clear, non-crashing 429 response."""
    test_client, sdk = real_gemini_client
    sdk.models.generate_content.side_effect = _quota_error()
    response = test_client.post("/api/ai/summarize-lecture", data={"url": "https://www.youtube.com/watch?v=abc"})
    assert response.status_code == 429
    assert "quota" in response.json()["detail"].lower()


def test_tc13_gemini_quota_429_on_video_leaves_zero_temp_files(real_gemini_client, upload_dir):
    test_client, sdk = real_gemini_client
    sdk.files.upload.side_effect = _quota_error()
    response = test_client.post("/api/ai/summarize-lecture", files={"video_file": ("lecture.mp4", FAKE_MP4, "video/mp4")})
    assert response.status_code == 429
    assert "quota" in response.json()["detail"].lower()
    assert os.listdir(upload_dir) == []


def test_tc13_inaccessible_url_reported_clearly(real_gemini_client):
    """UC-06 2a: the URL-context tool could not retrieve the page → clear 422 message."""
    test_client, sdk = real_gemini_client
    failed = SimpleNamespace(url_retrieval_status="URL_RETRIEVAL_STATUS_ERROR")
    sdk.models.generate_content.return_value = SimpleNamespace(
        text="Some hallucinated text",
        candidates=[SimpleNamespace(url_context_metadata=SimpleNamespace(url_metadata=[failed]))],
    )
    response = test_client.post("/api/ai/summarize-lecture", data={"url": "https://example.com/private-recording"})
    assert response.status_code == 422
    assert "inaccessible" in response.json()["detail"]


def test_tc13_missing_api_key_is_a_clear_error(upload_dir, clock):
    application = create_app(db_path=":memory:", gemini_client=GeminiClient(api_key=""),
                             github_client=MagicMock(), temp_dir=upload_dir, clock=clock)
    with TestClient(application) as test_client:
        response = test_client.post("/api/ai/summarize-lecture", data={"url": "https://youtu.be/abc"})
    application.state.db.close()
    assert response.status_code == 503
    assert "GEMINI_API_KEY" in response.json()["detail"]
