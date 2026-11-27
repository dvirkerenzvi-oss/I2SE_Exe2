"""Shared fixtures for the Classroom Assistant test-suite (TESTING_STRATEGY.md §2).

* Every test gets a fresh, isolated ``:memory:`` SQLite database.
* ``GroqClient``, ``VisionDetector``, ``AudioExtractor``, ``RecordingClient`` and
  ``GitHubClient`` are replaced by ``unittest.mock`` stubs, so routine runs are
  deterministic and consume zero API quota (§4 risks).
* **No live network:** real ``httpx`` transports are disabled for every test; tests of
  the HTTP clients inject ``httpx.MockTransport`` instead.  The YOLOX model path points
  into ``tmp_path`` so a developer's cached model is never used either.
* A controllable clock makes the 60-second QR token expiry testable (TC-03).
* Lecture uploads go to a per-test directory that is asserted empty afterwards, and a
  session guard fails the run if any ``*.db`` file or temporary upload is left behind.
"""

from __future__ import annotations

import glob
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

# Must be set before ``main`` is imported: its module-level ``app`` must not create
# classroom_assistant.db on disk or start downloading the vision model during tests.
os.environ["DATABASE_PATH"] = ":memory:"
os.environ["VISION_PREFETCH_MODEL"] = "0"

import httpx
import pytest
from fastapi.testclient import TestClient

from clients.audio_extractor import AudioExtractor
from clients.github_client import GitHubClient, RepositorySnapshot
from clients.groq_client import GroqClient
from clients.recording_client import RecordingClient
from clients.vision_detector import VisionDetector
from helpers import LONG_TRANSCRIPT, SAMPLE_SUMMARY, make_review
from main import create_app
from services.lecture_service import default_temp_dir

DEFAULT_UPLOAD_DIR = default_temp_dir()
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FakeClock:
    """Deterministic, manually advanced UTC clock."""

    def __init__(self) -> None:
        self.now = datetime(2026, 11, 26, 10, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        self.now += timedelta(microseconds=1)  # strictly increasing timestamps
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def _list_files(directory: str) -> set[str]:
    if not os.path.isdir(directory):
        return set()
    return {os.path.join(directory, name) for name in os.listdir(directory)}


@pytest.fixture(scope="session", autouse=True)
def no_stray_files():
    """Fail the session if tests leave *.db files or temporary lecture uploads behind."""
    db_before = set(glob.glob(os.path.join(PROJECT_ROOT, "*.db*")))
    uploads_before = _list_files(DEFAULT_UPLOAD_DIR)
    yield
    new_dbs = set(glob.glob(os.path.join(PROJECT_ROOT, "*.db*"))) - db_before
    new_uploads = _list_files(DEFAULT_UPLOAD_DIR) - uploads_before
    assert not new_dbs, f"Tests left database files behind: {sorted(new_dbs)}"
    assert not new_uploads, f"Tests left temporary uploads behind: {sorted(new_uploads)}"


@pytest.fixture(autouse=True)
def no_live_network(monkeypatch, tmp_path):
    """Block every real HTTP request (Groq, GitHub, Zoom, model download) in every test."""

    def blocked(self, request):
        raise RuntimeError(f"Live network access is disabled in tests: {request.method} {request.url}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)
    monkeypatch.setenv("PERSON_DETECTOR_MODEL_PATH", str(tmp_path / "person-model" / "yolox.onnx"))
    monkeypatch.delenv("GROQ_API_KEY", raising=False)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def groq_mock() -> MagicMock:
    mock = MagicMock(spec=GroqClient)
    mock.summarize_transcript.return_value = SAMPLE_SUMMARY
    mock.transcribe_audio.side_effect = lambda path, mime=None: f"[{Path(path).name}] {LONG_TRANSCRIPT}"
    mock.compare_assignments.return_value = make_review()
    return mock


@pytest.fixture
def vision_mock() -> MagicMock:
    mock = MagicMock(spec=VisionDetector)
    mock.detect.return_value = []
    return mock


@pytest.fixture
def audio_mock() -> MagicMock:
    """AudioExtractor stub that really writes two MP3 'segments' so deletion can be verified."""
    mock = MagicMock(spec=AudioExtractor)

    def extract(source: Path, output_dir: Path) -> list[Path]:
        output_dir.mkdir(parents=True, exist_ok=True)
        chunks = [output_dir / "audio_000.mp3", output_dir / "audio_001.mp3"]
        for chunk in chunks:
            chunk.write_bytes(b"ID3fake-mp3")
        return chunks

    mock.extract_audio_chunks.side_effect = extract
    return mock


@pytest.fixture
def recording_mock() -> MagicMock:
    return MagicMock(spec=RecordingClient)


@pytest.fixture
def github_mock() -> MagicMock:
    """GitHubClient stub: real URL parsing, stubbed network fetches."""
    real = GitHubClient(token="")
    mock = MagicMock(spec=GitHubClient)
    mock.parse_repo_url.side_effect = real.parse_repo_url
    mock.canonical_url.side_effect = GitHubClient.canonical_url
    mock.fetch_repository.side_effect = lambda owner, repo: RepositorySnapshot(
        owner=owner,
        repo=repo,
        paths=["README.md", "main.py"],
        files={
            "README.md": "# Sample assignment\n\n## Setup\npip install -r requirements.txt\n## Run\npython main.py",
            "main.py": "print('hello')\n",
        },
    )
    return mock


@pytest.fixture
def upload_dir(tmp_path) -> str:
    path = tmp_path / "uploads"
    path.mkdir()
    yield str(path)
    assert os.listdir(path) == [], f"Temporary lecture files were not deleted: {os.listdir(path)}"


@pytest.fixture
def app(clock, groq_mock, github_mock, vision_mock, audio_mock, recording_mock, upload_dir):
    application = create_app(
        db_path=":memory:",
        groq_client=groq_mock,
        github_client=github_mock,
        vision_detector=vision_mock,
        audio_extractor=audio_mock,
        recording_client=recording_mock,
        temp_dir=upload_dir,
        clock=clock,
        public_base_url="https://classroom.example.com",
        prefetch_vision_model=False,
    )
    yield application
    application.state.db.close()


@pytest.fixture
def client(app) -> TestClient:
    with TestClient(app) as test_client:  # runs the startup lifespan (DB init)
        yield test_client


@pytest.fixture
def db(app):
    return app.state.db
