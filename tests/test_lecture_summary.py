"""Module 4 — Lecture recording summary (TC-12, TC-13).

Target classes: AIServicesRouter, LectureSummaryService, GroqClient (gpt-oss-120b + Whisper),
AudioExtractor (ffmpeg), RecordingClient (Zoom / URLs), transcript parser.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from clients.groq_client import GroqClient
from clients.recording_client import FetchedRecording, RecordingClient
from helpers import LONG_TRANSCRIPT, SAMPLE_SUMMARY, ZOOM_VTT
from main import create_app
from models.exceptions import AIRateLimitError, ContentUnavailableError, UnsupportedMediaError

FAKE_MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 4096
URL = "/api/ai/summarize-lecture"


def upload(client, filename: str, content: bytes, mime: str, field: str = "file"):
    return client.post(URL, files={field: (filename, content, mime)})


# ------------------------------------------------------------------- TC-12
def test_tc12_mp4_upload_is_transcribed_summarized_and_deleted(client, groq_mock, audio_mock, upload_dir):
    """REQ-18 / REQ-19 / UC-06: mp4 → ffmpeg mono audio → Whisper per segment → gpt-oss summary → temp files removed."""
    seen = {}
    original_extract = audio_mock.extract_audio_chunks.side_effect

    def extract(source: Path, output_dir: Path):
        seen["source"] = source
        seen["bytes"] = source.read_bytes()
        seen["work_dir"] = source.parent
        return original_extract(source, output_dir)

    audio_mock.extract_audio_chunks.side_effect = extract

    response = upload(client, "lecture.mp4", FAKE_MP4, "video/mp4")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {
        "source": "upload",
        "input_kind": "audio",
        "transcript_chars": body["transcript_chars"],
        "summary": SAMPLE_SUMMARY,
    }
    assert seen["bytes"] == FAKE_MP4 and seen["source"].suffix == ".mp4"
    assert Path(seen["work_dir"]).parent == Path(upload_dir)  # temp work dir inside the upload dir
    # Whisper was called once per audio segment, in order, with MP3 audio
    assert [Path(c.args[0]).name for c in groq_mock.transcribe_audio.call_args_list] == ["audio_000.mp3", "audio_001.mp3"]
    assert all(c.args[1] == "audio/mpeg" for c in groq_mock.transcribe_audio.call_args_list)
    transcript = groq_mock.summarize_transcript.call_args.args[0]
    assert transcript.index("[audio_000.mp3]") < transcript.index("[audio_001.mp3]")
    assert not Path(seen["work_dir"]).exists()
    assert os.listdir(upload_dir) == []


@pytest.mark.parametrize("filename,mime", [("talk.webm", "video/webm"), ("talk.mp3", "audio/mpeg"), ("talk.m4a", "audio/mp4")])
def test_tc12_other_video_and_audio_formats(client, audio_mock, filename, mime, upload_dir):
    assert upload(client, filename, b"\x1aE\xdf\xa3" * 64, mime).status_code == 200
    assert audio_mock.extract_audio_chunks.call_args.args[0].suffix == Path(filename).suffix
    assert os.listdir(upload_dir) == []


def test_tc12_legacy_video_file_field_is_accepted(client, upload_dir):
    assert upload(client, "lecture.mp4", FAKE_MP4, "video/mp4", field="video_file").status_code == 200


@pytest.mark.parametrize(
    "failure,status",
    [(AIRateLimitError(), 429), (RuntimeError("unexpected crash"), 500)],
    ids=["whisper-429", "unexpected-error"],
)
def test_tc12_temp_files_deleted_when_transcription_fails(app, groq_mock, upload_dir, failure, status):
    groq_mock.transcribe_audio.side_effect = failure
    with TestClient(app, raise_server_exceptions=False) as lenient:
        response = upload(lenient, "lecture.mp4", FAKE_MP4, "video/mp4")
    assert response.status_code == status
    assert os.listdir(upload_dir) == []


def test_tc12_temp_files_deleted_when_audio_extraction_fails(client, audio_mock, groq_mock, upload_dir):
    audio_mock.extract_audio_chunks.side_effect = UnsupportedMediaError("The uploaded recording has no audio track to transcribe.")
    response = upload(client, "screen.mp4", FAKE_MP4, "video/mp4")
    assert response.status_code == 415 and "no audio track" in response.json()["detail"]
    groq_mock.transcribe_audio.assert_not_called()
    assert os.listdir(upload_dir) == []


@pytest.mark.parametrize("filename", ["zoom_transcript.vtt", "lecture.srt", "notes.txt"])
def test_tc12_transcript_upload_skips_speech_to_text(client, groq_mock, audio_mock, filename):
    content = ZOOM_VTT if filename.endswith(".vtt") else (
        "1\n00:00:01,000 --> 00:00:05,000\n" + LONG_TRANSCRIPT if filename.endswith(".srt") else LONG_TRANSCRIPT
    )
    response = upload(client, filename, content.encode("utf-8"), "text/plain")
    assert response.status_code == 200
    assert response.json()["input_kind"] == "transcript"
    audio_mock.extract_audio_chunks.assert_not_called()
    groq_mock.transcribe_audio.assert_not_called()
    sent = groq_mock.summarize_transcript.call_args.args[0]
    assert "-->" not in sent and "WEBVTT" not in sent


def test_tc12_hebrew_windows_encoded_transcript(client, groq_mock):
    text = ("שיעור על תרשימי רצף ומחזור החיים של אובייקטים. " * 8).encode("cp1255")
    assert upload(client, "lecture.txt", text, "text/plain").status_code == 200
    assert "תרשימי רצף" in groq_mock.summarize_transcript.call_args.args[0]


# ------------------------------------------------------------------- TC-13
def test_tc13_zoom_or_transcript_url_is_parsed_and_summarized(client, groq_mock, recording_mock, upload_dir):
    recording_mock.fetch.return_value = FetchedRecording("https://ariel-ac-il.zoom.us/rec/share/abc", text=ZOOM_VTT)
    response = client.post(URL, data={"url": "https://ariel-ac-il.zoom.us/rec/share/abc"})
    assert response.status_code == 200
    assert response.json()["source"] == "url" and response.json()["input_kind"] == "transcript"
    assert recording_mock.fetch.call_args.args[0] == "https://ariel-ac-il.zoom.us/rec/share/abc"
    sent = groq_mock.summarize_transcript.call_args.args[0]
    assert sent.startswith("Dvir Keren Zvi: Good morning everyone")
    assert os.listdir(upload_dir) == []


def test_tc13_media_url_is_downloaded_transcribed_and_deleted(client, groq_mock, recording_mock, upload_dir):
    def fetch(url: str, work_dir: Path) -> FetchedRecording:
        media = work_dir / "zoom_recording.mp4"
        media.write_bytes(FAKE_MP4)
        return FetchedRecording(url, media_path=media)

    recording_mock.fetch.side_effect = fetch
    response = client.post(URL, data={"url": "https://ariel-ac-il.zoom.us/rec/share/xyz"})
    assert response.status_code == 200 and response.json()["input_kind"] == "audio"
    assert groq_mock.transcribe_audio.call_count == 2
    assert os.listdir(upload_dir) == []


@pytest.mark.parametrize("bad_url", ["not-a-url", "ftp://example.com/lecture.mp4", "https://", "http://localhost"])
def test_tc13_invalid_url_rejected_before_any_fetch(client, groq_mock, recording_mock, bad_url):
    response = client.post(URL, data={"url": bad_url})
    assert response.status_code == 400
    assert "Invalid lecture recording URL" in response.json()["detail"]
    recording_mock.fetch.assert_not_called()
    groq_mock.summarize_transcript.assert_not_called()


def test_tc13_inaccessible_zoom_recording_is_reported(client, recording_mock, upload_dir):
    recording_mock.fetch.side_effect = ContentUnavailableError(
        "The Zoom recording could not be accessed automatically (it may require a passcode...)."
    )
    response = client.post(URL, data={"url": "https://ariel-ac-il.zoom.us/rec/share/locked"})
    assert response.status_code == 422 and "passcode" in response.json()["detail"]
    assert os.listdir(upload_dir) == []


@pytest.mark.parametrize("filename,mime", [("slides.pdf", "application/pdf"), ("setup.exe", "application/octet-stream")])
def test_tc13_unsupported_upload_rejected_with_zero_temp_files(client, groq_mock, audio_mock, upload_dir, filename, mime):
    response = upload(client, filename, b"%PDF-1.7 binary", mime)
    assert response.status_code == 415
    assert "Unsupported file format" in response.json()["detail"]
    audio_mock.extract_audio_chunks.assert_not_called()
    groq_mock.summarize_transcript.assert_not_called()
    assert os.listdir(upload_dir) == []


@pytest.mark.parametrize(
    "payload",
    [{}, {"data": {"url": "https://example.com/a.vtt"}, "files": {"file": ("a.mp4", FAKE_MP4, "video/mp4")}}],
    ids=["nothing", "both"],
)
def test_tc13_requires_exactly_one_input(client, upload_dir, payload):
    response = client.post(URL, **payload)
    assert response.status_code == 400
    assert "either a lecture recording URL or a file" in response.json()["detail"]
    assert os.listdir(upload_dir) == []


def test_tc13_too_short_transcript(client, groq_mock):
    response = upload(client, "empty.vtt", b"WEBVTT\n\n00:00.000 --> 00:01.000\nHi.\n", "text/vtt")
    assert response.status_code == 422 and "too short" in response.json()["detail"]
    groq_mock.summarize_transcript.assert_not_called()


def test_tc13_groq_quota_429_is_a_clear_error(client, groq_mock):
    groq_mock.summarize_transcript.side_effect = AIRateLimitError("The AI service rate limit (Groq free tier) has been reached.")
    response = upload(client, "lecture.txt", LONG_TRANSCRIPT.encode(), "text/plain")
    assert response.status_code == 429 and "rate limit" in response.json()["detail"]


# ------------------------------------- end to end with the real HTTP clients
@pytest.fixture
def real_clients_app(upload_dir, clock, audio_mock):
    """Real GroqClient + RecordingClient + parser; only HTTP is served by MockTransports."""
    groq_requests: list[httpx.Request] = []

    def groq_handler(request: httpx.Request) -> httpx.Response:
        groq_requests.append(request)
        if request.url.path.endswith("/audio/transcriptions"):
            return httpx.Response(200, json={"text": LONG_TRANSCRIPT})
        return httpx.Response(200, json={"choices": [{"message": {"content": SAMPLE_SUMMARY}}]})

    share = "https://ariel-ac-il.zoom.us/rec/share/E2E"
    page = '<script>var d={"transcriptUrl":"https:\\/\\/ariel-ac-il.zoom.us\\/rec\\/play\\/vtt?fid=E2E"};</script>'

    def zoom_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == share:
            return httpx.Response(200, text=page)
        if request.url.path == "/rec/play/vtt":
            return httpx.Response(200, text=ZOOM_VTT, headers={"content-type": "text/vtt"})
        return httpx.Response(404)

    groq = GroqClient(api_key="gsk_test", transport=httpx.MockTransport(groq_handler))
    application = create_app(
        db_path=":memory:", groq_client=groq, github_client=MagicMock(), vision_detector=MagicMock(),
        audio_extractor=audio_mock, recording_client=RecordingClient(transport=httpx.MockTransport(zoom_handler)),
        temp_dir=upload_dir, clock=clock, prefetch_vision_model=False,
    )
    with TestClient(application) as http:
        yield http, groq_requests, share
    groq.close()
    application.state.db.close()


def test_tc13_end_to_end_zoom_share_link_to_summary(real_clients_app, upload_dir):
    http, groq_requests, share = real_clients_app
    response = http.post(URL, data={"url": share})
    assert response.status_code == 200, response.text
    assert response.json()["summary"] == SAMPLE_SUMMARY
    assert len(groq_requests) == 1  # one chat completion, no Whisper needed for a transcript track
    sent = json.loads(groq_requests[0].content)
    assert sent["model"] == "openai/gpt-oss-120b"
    assert sent["messages"][1]["content"].startswith("Dvir Keren Zvi: Good morning everyone")
    assert os.listdir(upload_dir) == []


def test_tc13_end_to_end_mp4_upload_uses_whisper_then_gpt_oss(real_clients_app, upload_dir):
    http, groq_requests, _ = real_clients_app
    response = http.post(URL, files={"file": ("lecture.mp4", FAKE_MP4, "video/mp4")})
    assert response.status_code == 200, response.text
    paths = [r.url.path for r in groq_requests]
    assert paths == ["/openai/v1/audio/transcriptions"] * 2 + ["/openai/v1/chat/completions"]
    assert os.listdir(upload_dir) == []


def test_tc13_missing_groq_key_is_a_clear_error(upload_dir, clock, audio_mock):
    application = create_app(
        db_path=":memory:", groq_client=GroqClient(api_key=""), github_client=MagicMock(), vision_detector=MagicMock(),
        audio_extractor=audio_mock, recording_client=MagicMock(), temp_dir=upload_dir, clock=clock,
        prefetch_vision_model=False,
    )
    with TestClient(application) as http:
        response = http.post(URL, files={"file": ("lecture.txt", LONG_TRANSCRIPT.encode(), "text/plain")})
    application.state.db.close()
    assert response.status_code == 503
    assert "GROQ_API_KEY" in response.json()["detail"]
