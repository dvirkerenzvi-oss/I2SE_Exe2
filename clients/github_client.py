"""Public GitHub REST API wrapper (ARCHITECTURE.md §2.3 — GitHubClient).

Parses repository URLs and retrieves a ``RepositorySnapshot`` for LLM review
(REQ-22): the repository's file tree plus the most informative files — README,
``docs/``, entry points, dependency manifests, then other source files — within
size limits that respect the unauthenticated API rate limit (TESTING_STRATEGY.md §4).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import quote

import httpx

from models.exceptions import (
    ExternalServiceError,
    GitHubRateLimitError,
    InvalidInputError,
    InvalidRepositoryUrlError,
    RepositoryNotFoundError,
)

REPO_URL_PATTERN = re.compile(
    r"^(?:https?://)?(?:www\.)?github\.com/(?P<owner>[A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/"
    r"(?P<repo>[A-Za-z0-9._-]+?)(?:\.git)?(?:/.*)?/?$",
    re.IGNORECASE,
)

SOURCE_EXTENSIONS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".kt", ".c", ".h", ".cpp", ".hpp", ".cc",
    ".cs", ".go", ".rs", ".rb", ".php", ".swift", ".scala", ".html", ".css", ".sql", ".sh",
    ".ipynb", ".m", ".r",
}
DOC_EXTENSIONS = {".md", ".rst", ".txt"}
MANIFEST_FILES = {
    "requirements.txt", "pyproject.toml", "setup.py", "package.json", "pom.xml", "build.gradle",
    "cargo.toml", "go.mod", "makefile", "dockerfile", "cmakelists.txt",
}
ENTRY_POINT_FILES = {
    "main.py", "app.py", "manage.py", "run.py", "server.py", "__main__.py", "wsgi.py", "asgi.py",
    "index.js", "main.js", "app.js", "server.js", "index.ts", "main.ts", "app.ts", "index.html",
    "main.go", "main.rs", "lib.rs", "main.java", "app.java", "application.java", "program.cs",
    "main.c", "main.cpp", "main.kt",
}
EXCLUDED_DIRS = {
    "node_modules", "venv", ".venv", "env", "dist", "build", ".git", "__pycache__", "vendor",
    "target", ".idea", ".vscode", "bin", "obj", "out", "coverage", ".next",
}

MAX_FILES = 25
MAX_FILE_BYTES = 60_000
MAX_TOTAL_CHARS = 80_000  # raw download budget; the review context itself is capped at ~12k chars


@dataclass
class RepositorySnapshot:
    """A repository's file tree and the contents of its most relevant files."""

    owner: str
    repo: str
    paths: list[str] = field(default_factory=list)       # every reviewable blob path (directory tree)
    files: dict[str, str] = field(default_factory=dict)  # path -> content, in priority order


def file_priority(path: str) -> Optional[int]:
    """Lower = more important for the review; ``None`` = not useful (binary, generated...)."""
    parts = path.split("/")
    name = parts[-1].lower()
    extension = os.path.splitext(name)[1]
    if name.endswith((".min.js", ".min.css", ".lock")) or name == "package-lock.json":
        return None
    if name.startswith("readme"):
        return 0 if len(parts) == 1 else 1
    if parts[0].lower() == "docs" and extension in DOC_EXTENSIONS:
        return 2
    if name in ENTRY_POINT_FILES:
        return 3
    if name in MANIFEST_FILES:
        return 4
    if extension in DOC_EXTENSIONS:
        return 5
    if extension in SOURCE_EXTENSIONS:
        return 6
    return None


class GitHubClient:
    """Read-only access to public repositories via the GitHub REST API."""

    def __init__(
        self,
        base_url: str = "https://api.github.com",
        raw_base_url: str = "https://raw.githubusercontent.com",
        token: Optional[str] = None,
        timeout: float = 15.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.raw_base_url = raw_base_url.rstrip("/")
        self.token = token if token is not None else os.getenv("GITHUB_TOKEN") or None
        self.timeout = timeout

    # ------------------------------------------------------------- parsing
    def parse_repo_url(self, url: str) -> tuple[str, str]:
        """Return ``(owner, repo)`` from a GitHub repository URL."""
        match = REPO_URL_PATTERN.match((url or "").strip())
        if not match:
            raise InvalidRepositoryUrlError()
        repo = match.group("repo")
        if repo.lower().endswith(".git"):
            repo = repo[:-4]
        if not repo or repo in {".", ".."}:
            raise InvalidRepositoryUrlError()
        return match.group("owner"), repo

    @staticmethod
    def canonical_url(owner: str, repo: str) -> str:
        return f"https://github.com/{owner.lower()}/{repo.lower()}"

    # ------------------------------------------------------------ fetching
    def fetch_repository(self, owner: str, repo: str) -> RepositorySnapshot:
        """Fetch the file tree and the most relevant files of a public repository."""
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "classroom-assistant"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        try:
            with httpx.Client(timeout=self.timeout, headers=headers, follow_redirects=True) as http:
                repo_info = self._get_json(http, f"{self.base_url}/repos/{owner}/{repo}")
                branch = repo_info.get("default_branch") or "main"
                tree = self._get_json(
                    http, f"{self.base_url}/repos/{owner}/{repo}/git/trees/{quote(branch, safe='')}?recursive=1"
                )
                paths = self._reviewable_paths(tree.get("tree", []))
                selected = self._select_paths(tree.get("tree", []))
                if not selected:
                    raise InvalidInputError("No README or source code files were found in this repository.")

                files: dict[str, str] = {}
                total_chars = 0
                for path in selected:
                    if total_chars >= MAX_TOTAL_CHARS:
                        break
                    raw_url = f"{self.raw_base_url}/{owner}/{repo}/{quote(branch, safe='')}/{quote(path)}"
                    response = http.get(raw_url)
                    if response.status_code != 200 or not response.text:
                        continue
                    content = response.text[: MAX_TOTAL_CHARS - total_chars]
                    files[path] = content
                    total_chars += len(content)
                if not files:
                    raise ExternalServiceError("Repository files could not be downloaded from GitHub.")
                return RepositorySnapshot(owner=owner, repo=repo, paths=paths, files=files)
        except httpx.HTTPError as exc:
            raise ExternalServiceError(f"Could not reach GitHub: {exc}") from exc

    def _get_json(self, http: httpx.Client, url: str) -> dict:
        response = http.get(url)
        if response.status_code == 200:
            return response.json()
        if response.status_code == 404:
            raise RepositoryNotFoundError()
        if response.status_code == 409:  # empty repository (no commits)
            raise InvalidInputError("The GitHub repository is empty.")
        if response.status_code in (403, 429) and (
            response.headers.get("x-ratelimit-remaining") == "0" or response.status_code == 429
        ):
            raise GitHubRateLimitError()
        if response.status_code in (401, 403):
            raise RepositoryNotFoundError()
        raise ExternalServiceError(f"GitHub API returned HTTP {response.status_code}.")

    @staticmethod
    def _reviewable_paths(tree: list[dict]) -> list[str]:
        """All blob paths outside dependency/build directories (used as the directory tree)."""
        return sorted(
            entry["path"]
            for entry in tree
            if entry.get("type") == "blob"
            and not any(part.lower() in EXCLUDED_DIRS for part in entry.get("path", "").split("/")[:-1])
        )

    @staticmethod
    def _select_paths(tree: list[dict]) -> list[str]:
        """Most informative files first: README, docs/, entry points, manifests, other docs, source."""
        candidates: list[tuple[int, int, str]] = []
        for entry in tree:
            if entry.get("type") != "blob":
                continue
            path: str = entry.get("path", "")
            parts = path.split("/")
            if any(part.lower() in EXCLUDED_DIRS for part in parts[:-1]) or int(entry.get("size") or 0) > MAX_FILE_BYTES:
                continue
            priority = file_priority(path)
            if priority is not None:
                candidates.append((priority, len(parts), path))
        candidates.sort()
        return [path for _, _, path in candidates[:MAX_FILES]]
