"""Module 5 — GitHub assignment deep review & comparison (TC-14 – TC-16).

Target classes: AIServicesRouter, AssignmentReviewService, GitHubClient, GeminiClient, DatabaseManager.
"""

from __future__ import annotations

import json
import os

import httpx
import pytest

import clients.github_client as github_module
from clients.github_client import GitHubClient
from helpers import make_review
from models.exceptions import GitHubRateLimitError, InvalidRepositoryUrlError, RepositoryNotFoundError

REVIEW_URL = "/api/ai/review-assignment"


def _stored_reviews(db) -> list[dict]:
    return db.execute_query("SELECT * FROM assignment_reviews ORDER BY id")


# ------------------------------------------------------------------- TC-14
def test_tc14_first_assignment_with_empty_review_database(client, db, gemini_mock, github_mock):
    """REQ-21 / REQ-23 / UC-07 3a: independent analysis, 'no prior submissions' note, summary stored."""
    assert _stored_reviews(db) == []
    response = client.post(REVIEW_URL, json={"repo_url": "https://github.com/Student-A/OOP-Assignment.git"})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["is_first_submission"] is True
    assert body["compared_against"] == 0
    assert "No prior submissions exist" in body["note"]
    review = body["review"]
    assert review["strengths"] and review["weaknesses"] and review["recommendations"]
    assert review["relative_weaknesses"] == []
    assert body["files_analyzed"] == ["README.md", "main.py"]

    github_mock.fetch_repository_files.assert_called_once_with("Student-A", "OOP-Assignment")
    target_files, peer_summaries = gemini_mock.compare_assignments.call_args.args
    assert "README.md" in target_files and peer_summaries == []

    stored = _stored_reviews(db)
    assert len(stored) == 1
    assert stored[0]["repo_url"] == "https://github.com/student-a/oop-assignment"
    assert json.loads(stored[0]["summary_json"])["review"]["overall_summary"] == review["overall_summary"]


# ------------------------------------------------------------------- TC-15
def test_tc15_cross_compare_against_populated_peer_database(client, db, gemini_mock, github_mock):
    """REQ-22 / REQ-24 / NFR-04 (mocked LLM): peers are passed to Gemini and relative gaps are reported."""
    peers = {
        "https://github.com/peer/one": make_review(overall_summary="Peer one: README with full setup and run instructions."),
        "https://github.com/peer/two": make_review(overall_summary="Peer two: README with installation steps and tests."),
    }
    for url, peer_review in peers.items():
        gemini_mock.compare_assignments.return_value = peer_review
        assert client.post(REVIEW_URL, json={"repo_url": url}).status_code == 200

    github_mock.fetch_repository_files.return_value = {"README.md": "# Target project\nNo instructions here.", "app.py": "x = 1"}
    gemini_mock.compare_assignments.return_value = make_review(
        weaknesses=["README.md lacks setup/execution instructions"],
        relative_weaknesses=["Unlike 2 of 2 peers, README.md has no setup or execution instructions"],
        recommendations=["Add 'Installation' and 'How to run' sections to README.md"],
    )
    response = client.post(REVIEW_URL, json={"repo_url": "https://github.com/target/repo"})

    assert response.status_code == 200
    body = response.json()
    assert body["is_first_submission"] is False
    assert body["compared_against"] == 2
    assert any("setup or execution instructions" in gap for gap in body["review"]["relative_weaknesses"])
    assert body["review"]["recommendations"]

    _, peer_summaries = gemini_mock.compare_assignments.call_args.args
    assert len(peer_summaries) == 2
    assert any("Peer one" in s for s in peer_summaries) and any("Peer two" in s for s in peer_summaries)
    assert len(_stored_reviews(db)) == 3  # new evaluation stored for future comparisons


def test_tc15_reevaluating_same_repository_does_not_compare_against_itself(client, gemini_mock):
    client.post(REVIEW_URL, json={"repo_url": "https://github.com/peer/one"})
    client.post(REVIEW_URL, json={"repo_url": "https://github.com/me/project"})
    response = client.post(REVIEW_URL, json={"repo_url": "https://github.com/ME/project/tree/main"})
    _, peer_summaries = gemini_mock.compare_assignments.call_args.args
    assert response.json()["compared_against"] == 1
    assert all("me/project" not in s for s in peer_summaries)


@pytest.mark.live
@pytest.mark.skipif(
    not (os.getenv("RUN_LIVE_TESTS") == "1" and os.getenv("GEMINI_API_KEY")
         and os.getenv("PEER_REPO_URLS") and os.getenv("TARGET_REPO_URL")),
    reason="Live acceptance: set RUN_LIVE_TESTS=1, GEMINI_API_KEY, PEER_REPO_URLS (comma-separated) and TARGET_REPO_URL",
)
def test_tc15_live_cross_repository_comparison(tmp_path):
    """TC-15 acceptance against the real GitHub and Gemini APIs with the course sample repositories."""
    from fastapi.testclient import TestClient

    from main import create_app

    application = create_app(db_path=":memory:", temp_dir=str(tmp_path))
    try:
        with TestClient(application) as live_client:
            for url in os.environ["PEER_REPO_URLS"].split(","):
                assert live_client.post(REVIEW_URL, json={"repo_url": url.strip()}).status_code == 200
            body = live_client.post(REVIEW_URL, json={"repo_url": os.environ["TARGET_REPO_URL"]}).json()
        assert body["compared_against"] >= 1
        assert body["review"]["relative_weaknesses"]
    finally:
        application.state.db.close()


# ------------------------------------------------------------------- TC-16
def test_tc16_private_or_missing_repository_halts_before_gemini(client, db, gemini_mock, github_mock):
    """UC-07 2a: GitHub 404 → clear message; Gemini is never called; nothing stored."""
    github_mock.fetch_repository_files.side_effect = RepositoryNotFoundError()
    response = client.post(REVIEW_URL, json={"repo_url": "https://github.com/someone/private-repo"})
    assert response.status_code == 404
    assert response.json()["detail"] == (
        "The GitHub repository could not be found. Please verify that the link is valid and public."
    )
    gemini_mock.compare_assignments.assert_not_called()
    assert _stored_reviews(db) == []


@pytest.mark.parametrize(
    "bad_url", ["https://gitlab.com/a/b", "github.com/only-owner", "not a url", "https://github.com/"]
)
def test_tc16_malformed_url_halts_before_github_and_gemini(client, gemini_mock, github_mock, bad_url):
    response = client.post(REVIEW_URL, json={"repo_url": bad_url})
    assert response.status_code == 400
    assert "Invalid GitHub repository URL" in response.json()["detail"]
    github_mock.fetch_repository_files.assert_not_called()
    gemini_mock.compare_assignments.assert_not_called()


def test_tc16_empty_repo_url_rejected(client, gemini_mock):
    assert client.post(REVIEW_URL, json={"repo_url": "  "}).status_code == 422
    gemini_mock.compare_assignments.assert_not_called()


# ---- GitHubClient unit tests (HTTP layer mocked with httpx.MockTransport)
@pytest.fixture
def github_transport(monkeypatch):
    """Route GitHubClient's internal httpx.Client through a programmable MockTransport."""
    routes: dict[str, httpx.Response] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        return routes.get(str(request.url), httpx.Response(404, json={"message": "Not Found"}))

    real_client = httpx.Client
    monkeypatch.setattr(
        github_module.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs)
    )
    return routes


def test_tc16_github_client_maps_404_to_repository_not_found(github_transport):
    with pytest.raises(RepositoryNotFoundError):
        GitHubClient(token="").fetch_repository_files("someone", "private-repo")


def test_tc16_github_client_rate_limit(github_transport):
    github_transport["https://api.github.com/repos/a/b"] = httpx.Response(
        403, headers={"x-ratelimit-remaining": "0"}, json={"message": "API rate limit exceeded"}
    )
    with pytest.raises(GitHubRateLimitError):
        GitHubClient(token="").fetch_repository_files("a", "b")


def test_tc16_github_client_fetches_readme_and_source_files(github_transport):
    github_transport["https://api.github.com/repos/a/b"] = httpx.Response(200, json={"default_branch": "main"})
    github_transport["https://api.github.com/repos/a/b/git/trees/main?recursive=1"] = httpx.Response(
        200,
        json={"tree": [
            {"type": "blob", "path": "src/app.py", "size": 20},
            {"type": "blob", "path": "README.md", "size": 30},
            {"type": "blob", "path": "node_modules/lib/index.js", "size": 10},
            {"type": "blob", "path": "logo.png", "size": 999},
            {"type": "tree", "path": "src"},
        ]},
    )
    github_transport["https://raw.githubusercontent.com/a/b/main/README.md"] = httpx.Response(200, text="# Readme")
    github_transport["https://raw.githubusercontent.com/a/b/main/src/app.py"] = httpx.Response(200, text="print(1)")

    files = GitHubClient(token="").fetch_repository_files("a", "b")
    assert list(files) == ["README.md", "src/app.py"]  # README first; node_modules & binaries skipped
    assert files["README.md"] == "# Readme"


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://github.com/octo/hello-world", ("octo", "hello-world")),
        ("github.com/octo/repo.git", ("octo", "repo")),
        ("https://www.github.com/a/b/tree/main/src", ("a", "b")),
    ],
)
def test_tc16_parse_repo_url_valid(url, expected):
    assert GitHubClient(token="").parse_repo_url(url) == expected


def test_tc16_parse_repo_url_invalid():
    with pytest.raises(InvalidRepositoryUrlError):
        GitHubClient(token="").parse_repo_url("https://bitbucket.org/a/b")
