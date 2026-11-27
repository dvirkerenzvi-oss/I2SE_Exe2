"""Module 5 — GitHub assignment deep review & comparison (TC-14 – TC-16).

Target classes: AIServicesRouter, AssignmentReviewService (+ context builder), GitHubClient,
GroqClient (mocked), DatabaseManager.
"""

from __future__ import annotations

import json
import os

import httpx
import pytest

import clients.github_client as github_module
from clients.github_client import GitHubClient, RepositorySnapshot
from helpers import make_review
from models.exceptions import GitHubRateLimitError, InvalidRepositoryUrlError, RepositoryNotFoundError
from services.assignment_service import MAX_CONTEXT_CHARS, build_repository_context

REVIEW_URL = "/api/ai/review-assignment"
REAL_HTTP_HANDLER = httpx.HTTPTransport.handle_request  # captured before the no-network fixture runs


def _stored_reviews(db) -> list[dict]:
    return db.execute_query("SELECT * FROM assignment_reviews ORDER BY id")


def big_snapshot() -> RepositorySnapshot:
    """A large repository: every category far exceeds the 12k context budget on its own."""
    files = {
        "README.md": "# Big Project\n## Setup\npip install -r requirements.txt\n## Run\npython main.py\n" + "Intro text. " * 800,
        "docs/ARCHITECTURE.md": "## Architecture\n" + "Layered design. " * 500,
        "docs/API.md": "## API\n" + "GET /items. " * 500,
        "main.py": "def main():\n    run()\n" + "# entry point logic\n" * 400,
        "requirements.txt": "fastapi\nhttpx\n",
    }
    files.update({f"src/module_{i}.py": f"class Module{i}:\n    pass\n" + "x = 1\n" * 500 for i in range(30)})
    paths = sorted(list(files) + [f"assets/img_{i}.png" for i in range(300)])
    return RepositorySnapshot(owner="student", repo="big-project", paths=paths, files=files)


# ------------------------------------------------------------------- TC-14
def test_tc14_first_assignment_with_empty_review_database(client, db, groq_mock, github_mock):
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
    assert 0 < body["context_chars"] <= MAX_CONTEXT_CHARS

    github_mock.fetch_repository.assert_called_once_with("Student-A", "OOP-Assignment")
    context, peer_summaries = groq_mock.compare_assignments.call_args.args
    assert "=== FILE: README.md ===" in context and "=== DIRECTORY TREE" in context and peer_summaries == []

    stored = _stored_reviews(db)
    assert len(stored) == 1
    assert stored[0]["repo_url"] == "https://github.com/student-a/oop-assignment"
    assert json.loads(stored[0]["summary_json"])["review"]["overall_summary"] == review["overall_summary"]


# ------------------------------------------------------------------- TC-15
def test_tc15_cross_compare_against_populated_peer_database(client, db, groq_mock, github_mock):
    """REQ-22 / REQ-24 / NFR-04 (mocked LLM): peers are passed to the LLM and relative gaps are reported."""
    peers = {
        "https://github.com/peer/one": make_review(overall_summary="Peer one: README with full setup and run instructions."),
        "https://github.com/peer/two": make_review(overall_summary="Peer two: README with installation steps and tests."),
    }
    for url, peer_review in peers.items():
        groq_mock.compare_assignments.return_value = peer_review
        assert client.post(REVIEW_URL, json={"repo_url": url}).status_code == 200

    groq_mock.compare_assignments.return_value = make_review(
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

    _, peer_summaries = groq_mock.compare_assignments.call_args.args
    assert len(peer_summaries) == 2
    assert any("Peer one" in s for s in peer_summaries) and any("Peer two" in s for s in peer_summaries)
    assert all(len(s) <= 600 for s in peer_summaries)  # compact peer summaries keep requests small
    assert len(_stored_reviews(db)) == 3  # new evaluation stored for future comparisons


def test_tc15_reevaluating_same_repository_does_not_compare_against_itself(client, groq_mock):
    client.post(REVIEW_URL, json={"repo_url": "https://github.com/peer/one"})
    client.post(REVIEW_URL, json={"repo_url": "https://github.com/me/project"})
    response = client.post(REVIEW_URL, json={"repo_url": "https://github.com/ME/project/tree/main"})
    _, peer_summaries = groq_mock.compare_assignments.call_args.args
    assert response.json()["compared_against"] == 1
    assert all("me/project" not in s for s in peer_summaries)


def test_tc15_large_repository_context_is_capped_at_12k_chars(client, groq_mock, github_mock):
    github_mock.fetch_repository.side_effect = lambda owner, repo: big_snapshot()
    response = client.post(REVIEW_URL, json={"repo_url": "https://github.com/student/big-project"})
    assert response.status_code == 200
    context, _ = groq_mock.compare_assignments.call_args.args
    assert len(context) <= MAX_CONTEXT_CHARS == 12_000
    assert response.json()["context_chars"] == len(context)


@pytest.mark.live
@pytest.mark.skipif(
    not (os.getenv("RUN_LIVE_TESTS") == "1" and os.getenv("GROQ_API_KEY_LIVE")
         and os.getenv("PEER_REPO_URLS") and os.getenv("TARGET_REPO_URL")),
    reason="Live acceptance: set RUN_LIVE_TESTS=1, GROQ_API_KEY_LIVE, PEER_REPO_URLS (comma-separated) and TARGET_REPO_URL",
)
def test_tc15_live_cross_repository_comparison(tmp_path, monkeypatch):
    """TC-15 acceptance against the real GitHub and Groq APIs with the course sample repositories."""
    from fastapi.testclient import TestClient

    from clients.groq_client import GroqClient
    from main import create_app

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", REAL_HTTP_HANDLER)
    application = create_app(db_path=":memory:", temp_dir=str(tmp_path), prefetch_vision_model=False,
                             groq_client=GroqClient(api_key=os.environ["GROQ_API_KEY_LIVE"]))
    try:
        with TestClient(application) as live_client:
            for url in os.environ["PEER_REPO_URLS"].split(","):
                assert live_client.post(REVIEW_URL, json={"repo_url": url.strip()}).status_code == 200
            body = live_client.post(REVIEW_URL, json={"repo_url": os.environ["TARGET_REPO_URL"]}).json()
        assert body["compared_against"] >= 1
        assert body["review"]["relative_weaknesses"]
    finally:
        application.state.db.close()


# ------------------------------------------------ repository context (unit)
def test_context_prioritises_readme_docs_tree_and_entry_points():
    context, included = build_repository_context(big_snapshot())

    assert len(context) <= 12_000
    positions = {
        name: context.index(marker)
        for name, marker in [
            ("readme", "=== FILE: README.md ==="),
            ("docs", "=== FILE: docs/"),
            ("tree", "=== DIRECTORY TREE"),
            ("entry", "=== FILE: main.py ==="),
        ]
    }
    assert positions["readme"] < positions["docs"] < positions["tree"] < positions["entry"]
    assert included[:4] == ["README.md", "docs/API.md", "docs/ARCHITECTURE.md", "main.py"]
    assert "## Setup" in context and "## Run" in context  # README instructions survive truncation
    assert "…[truncated]" in context
    assert "more paths)" in context  # long directory tree is abbreviated
    assert "src/module_29.py" not in included  # low-priority source files dropped once the budget is used


def test_context_flags_missing_readme():
    snapshot = RepositorySnapshot("s", "r", paths=["app.py"], files={"app.py": "print('hi')"})
    context, included = build_repository_context(snapshot)
    assert "README: missing" in context
    assert included == ["app.py"]


@pytest.mark.parametrize("limit", [500, 3000, 12_000])
def test_context_never_exceeds_the_limit(limit):
    context, _ = build_repository_context(big_snapshot(), max_chars=limit)
    assert len(context) <= limit


# ------------------------------------------------------------------- TC-16
def test_tc16_private_or_missing_repository_halts_before_llm(client, db, groq_mock, github_mock):
    """UC-07 2a: GitHub 404 → clear message; the LLM is never called; nothing stored."""
    github_mock.fetch_repository.side_effect = RepositoryNotFoundError()
    response = client.post(REVIEW_URL, json={"repo_url": "https://github.com/someone/private-repo"})
    assert response.status_code == 404
    assert response.json()["detail"] == (
        "The GitHub repository could not be found. Please verify that the link is valid and public."
    )
    groq_mock.compare_assignments.assert_not_called()
    assert _stored_reviews(db) == []


@pytest.mark.parametrize(
    "bad_url", ["https://gitlab.com/a/b", "github.com/only-owner", "not a url", "https://github.com/"]
)
def test_tc16_malformed_url_halts_before_github_and_llm(client, groq_mock, github_mock, bad_url):
    response = client.post(REVIEW_URL, json={"repo_url": bad_url})
    assert response.status_code == 400
    assert "Invalid GitHub repository URL" in response.json()["detail"]
    github_mock.fetch_repository.assert_not_called()
    groq_mock.compare_assignments.assert_not_called()


def test_tc16_empty_repo_url_rejected(client, groq_mock):
    assert client.post(REVIEW_URL, json={"repo_url": "  "}).status_code == 422
    groq_mock.compare_assignments.assert_not_called()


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
        GitHubClient(token="").fetch_repository("someone", "private-repo")


def test_tc16_github_client_rate_limit(github_transport):
    github_transport["https://api.github.com/repos/a/b"] = httpx.Response(
        403, headers={"x-ratelimit-remaining": "0"}, json={"message": "API rate limit exceeded"}
    )
    with pytest.raises(GitHubRateLimitError):
        GitHubClient(token="").fetch_repository("a", "b")


def test_github_client_returns_tree_and_prioritised_files(github_transport):
    github_transport["https://api.github.com/repos/a/b"] = httpx.Response(200, json={"default_branch": "main"})
    github_transport["https://api.github.com/repos/a/b/git/trees/main?recursive=1"] = httpx.Response(
        200,
        json={"tree": [
            {"type": "blob", "path": "src/util.py", "size": 20},
            {"type": "blob", "path": "main.py", "size": 20},
            {"type": "blob", "path": "docs/guide.md", "size": 20},
            {"type": "blob", "path": "README.md", "size": 30},
            {"type": "blob", "path": "node_modules/lib/index.js", "size": 10},
            {"type": "blob", "path": "logo.png", "size": 999},
            {"type": "tree", "path": "src"},
        ]},
    )
    for path, text in [("README.md", "# Readme"), ("docs/guide.md", "Guide"), ("main.py", "run()"), ("src/util.py", "x=1")]:
        github_transport[f"https://raw.githubusercontent.com/a/b/main/{path}"] = httpx.Response(200, text=text)

    snapshot = GitHubClient(token="").fetch_repository("a", "b")
    assert list(snapshot.files) == ["README.md", "docs/guide.md", "main.py", "src/util.py"]  # priority order
    assert snapshot.paths == ["README.md", "docs/guide.md", "logo.png", "main.py", "src/util.py"]  # no node_modules
    assert snapshot.files["README.md"] == "# Readme"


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
