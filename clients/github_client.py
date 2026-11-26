"""Public GitHub REST API wrapper (ARCHITECTURE.md §2.3 — GitHubClient).

Parses repository URLs and retrieves the relevant files (README / docs,
dependency manifests and source code) for LLM review (REQ-22).  Only
documentation and source files are fetched, within size limits, to respect
unauthenticated API rate limits (TESTING_STRATEGY.md §4).
"""

from __future__ import annotations

import os
import re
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
    "cargo.toml", "go.mod", "makefile", "dockerfile", "cmakelists.txt", ".gitignore",
}
EXCLUDED_DIRS = {
    "node_modules", "venv", ".venv", "env", "dist", "build", ".git", "__pycache__", "vendor",
    "target", ".idea", ".vscode", "bin", "obj", "out", "coverage", ".next",
}

MAX_FILES = 40
MAX_FILE_BYTES = 60_000
MAX_TOTAL_CHARS = 250_000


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
    def fetch_repository_files(self, owner: str, repo: str) -> dict[str, str]:
        """Fetch README/docs, manifests and source files: ``{path: content}``."""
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
                paths = self._select_paths(tree.get("tree", []))
                if not paths:
                    raise InvalidInputError(
                        "No README or source code files were found in this repository."
                    )

                files: dict[str, str] = {}
                total_chars = 0
                for path in paths:
                    raw_url = f"{self.raw_base_url}/{owner}/{repo}/{quote(branch, safe='')}/{quote(path)}"
                    response = http.get(raw_url)
                    if response.status_code != 200:
                        continue
                    content = response.text
                    if total_chars + len(content) > MAX_TOTAL_CHARS:
                        content = content[: max(MAX_TOTAL_CHARS - total_chars, 0)]
                    if not content:
                        break
                    files[path] = content
                    total_chars += len(content)
                if not files:
                    raise ExternalServiceError("Repository files could not be downloaded from GitHub.")
                return files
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
    def _select_paths(tree: list[dict]) -> list[str]:
        """Pick relevant files, README/docs first, then manifests, then source code."""
        candidates: list[tuple[int, int, str]] = []
        for entry in tree:
            if entry.get("type") != "blob":
                continue
            path: str = entry.get("path", "")
            size = int(entry.get("size") or 0)
            parts = path.split("/")
            if any(part.lower() in EXCLUDED_DIRS for part in parts[:-1]) or size > MAX_FILE_BYTES:
                continue
            name = parts[-1].lower()
            ext = os.path.splitext(name)[1]
            if name.endswith((".min.js", ".min.css", ".lock")) or name == "package-lock.json":
                continue
            if name.startswith("readme"):
                priority = 0
            elif name in MANIFEST_FILES:
                priority = 2
            elif ext in DOC_EXTENSIONS:
                priority = 1
            elif ext in SOURCE_EXTENSIONS:
                priority = 3
            else:
                continue
            candidates.append((priority, len(parts), path))
        candidates.sort()
        return [path for _, _, path in candidates[:MAX_FILES]]
