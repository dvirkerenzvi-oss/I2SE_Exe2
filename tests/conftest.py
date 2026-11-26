"""Shared fixtures for the Classroom Assistant test-suite (TESTING_STRATEGY.md §2).

* Every test gets a fresh, isolated ``:memory:`` SQLite database.
* ``GeminiClient`` and ``GitHubClient`` are replaced by ``unittest.mock`` stubs,
  so routine runs are deterministic and consume zero API quota (§4 risks).
* A controllable clock makes the 60-second QR token expiry testable (TC-03).
* Lecture uploads go to a per-test directory that is asserted empty afterwards,
  and a session guard fails the run if any ``*.db`` file or temporary upload
  is left behind.
"""

from __future__ import annotations

import glob
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

# Must be set before ``main`` is imported: its module-level ``app`` must not
# create classroom_assistant.db on disk during tests.
os.environ["DATABASE_PATH"] = ":memory:"

import pytest
from fastapi.testclient import TestClient

from clients.gemini_client import GeminiClient
from clients.github_client import GitHubClient
from helpers import make_review
from main import create_app
from services.lecture_summary_service import default_temp_dir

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


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def gemini_mock() -> MagicMock:
    mock = MagicMock(spec=GeminiClient)
    mock.count_people_in_image.return_value = (0, [])
    mock.summarize_lecture_content.return_value = (
        "## Main Topics\n- UML\n## Key Takeaways\n- KISS\n## Follow-up Tasks\n- Read chapter 4"
    )
    mock.summarize_video_file.return_value = (
        "## Main Topics\n- OOP\n## Key Takeaways\n- SOLID\n## Follow-up Tasks\n- Exercise 2"
    )
    mock.compare_assignments.return_value = make_review()
    return mock


@pytest.fixture
def github_mock() -> MagicMock:
    """GitHubClient stub: real URL parsing, stubbed network fetches."""
    real = GitHubClient(token="")
    mock = MagicMock(spec=GitHubClient)
    mock.parse_repo_url.side_effect = real.parse_repo_url
    mock.canonical_url.side_effect = GitHubClient.canonical_url
    mock.fetch_repository_files.return_value = {
        "README.md": "# Sample assignment\n\n## Setup\npip install -r requirements.txt\n## Run\npython main.py",
        "main.py": "print('hello')\n",
    }
    return mock


@pytest.fixture
def upload_dir(tmp_path) -> str:
    path = tmp_path / "uploads"
    path.mkdir()
    yield str(path)
    assert os.listdir(path) == [], f"Temporary lecture files were not deleted: {os.listdir(path)}"


@pytest.fixture
def app(clock, gemini_mock, github_mock, upload_dir):
    application = create_app(
        db_path=":memory:",
        gemini_client=gemini_mock,
        github_client=github_mock,
        temp_dir=upload_dir,
        clock=clock,
        public_base_url="https://classroom.example.com",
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
