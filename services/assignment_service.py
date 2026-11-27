"""Assignment deep review & comparison (ARCHITECTURE.md §2.2 — AssignmentReviewService; REQ-21 – REQ-24).

Each repository is condensed into a ≤ ~12,000-character context before it is sent to
the LLM, prioritising (1) README, (2) ``docs/``, (3) the directory tree, (4) entry-point
files, then manifests and other source files.  This keeps every review well inside
the Groq free tier's per-request token budget.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Optional

from clients.github_client import ENTRY_POINT_FILES, MANIFEST_FILES, GitHubClient, RepositorySnapshot
from clients.groq_client import GroqClient
from database.db_manager import DatabaseManager
from models.entities import AssignmentReview, to_iso, utc_now

MAX_CONTEXT_CHARS = 12_000
MAX_PEER_SUMMARIES = 10
MAX_PEER_SUMMARY_CHARS = 600
TRUNCATION_MARK = "\n…[truncated]"
NO_PEERS_NOTE = (
    "No prior submissions exist in the system for comparison — an independent quality "
    "analysis was performed instead."
)

# (section, per-file character cap, total character budget for the section)
README_LIMITS = (3500, 3500)
DOCS_LIMITS = (1200, 2500)
TREE_LIMIT = 1500
ENTRY_POINT_LIMITS = (1800, 3000)
MANIFEST_LIMITS = (600, 1000)
OTHER_FILE_LIMIT = 1000


def build_repository_context(snapshot: RepositorySnapshot, max_chars: int = MAX_CONTEXT_CHARS) -> tuple[str, list[str]]:
    """Condense a repository into ≤ ``max_chars`` characters; returns (context, files included)."""
    files = snapshot.files
    shallow_first = lambda p: (p.count("/"), p.lower())  # noqa: E731 — root files before nested ones
    readmes = sorted((p for p in files if p.split("/")[-1].lower().startswith("readme")), key=shallow_first)
    docs = sorted((p for p in files if p.lower().startswith("docs/") and p not in readmes), key=shallow_first)
    entry_points = sorted((p for p in files if p.split("/")[-1].lower() in ENTRY_POINT_FILES), key=shallow_first)
    manifests = sorted((p for p in files if p.split("/")[-1].lower() in MANIFEST_FILES), key=shallow_first)
    ordered = set(readmes + docs + entry_points + manifests)
    others = [p for p in files if p not in ordered]

    parts: list[str] = []
    included: list[str] = []
    used = 0

    def add(text: str) -> bool:
        nonlocal used
        room = max_chars - used
        if room <= 0:
            return False
        if len(text) > room:
            text = text[: max(0, room - len(TRUNCATION_MARK))] + TRUNCATION_MARK
        parts.append(text)
        used += len(text)
        return True

    def add_files(paths: list[str], per_file: int, budget: int) -> None:
        spent = 0
        for path in paths:
            if spent >= budget or used >= max_chars:
                return
            content = files[path].strip()
            cap = min(per_file, budget - spent)
            if len(content) > cap:
                content = content[: max(0, cap - len(TRUNCATION_MARK))] + TRUNCATION_MARK
            block = f"=== FILE: {path} ===\n{content}\n\n"
            if add(block):
                included.append(path)
                spent += len(block)

    add(f"Repository: {snapshot.owner}/{snapshot.repo}\n\n")
    if readmes:
        add_files(readmes, *README_LIMITS)
    else:
        add("=== README: missing (no README file in the repository) ===\n\n")
    add_files(docs, *DOCS_LIMITS)
    tree_lines = snapshot.paths or list(files)
    tree = "\n".join(tree_lines)
    if len(tree) > TREE_LIMIT:
        shown = tree[:TREE_LIMIT].rsplit("\n", 1)[0]
        tree = f"{shown}\n… ({len(tree_lines) - shown.count(chr(10)) - 1} more paths)"
    add(f"=== DIRECTORY TREE ({len(tree_lines)} files) ===\n{tree}\n\n")
    add_files(entry_points, *ENTRY_POINT_LIMITS)
    add_files(manifests, *MANIFEST_LIMITS)
    add_files(others, OTHER_FILE_LIMIT, max_chars)
    return "".join(parts).strip(), included


class AssignmentReviewService:
    def __init__(
        self,
        db: DatabaseManager,
        github_client: GitHubClient,
        groq_client: GroqClient,
        clock: Optional[Callable] = None,
        max_context_chars: int = MAX_CONTEXT_CHARS,
    ) -> None:
        self.db = db
        self.github_client = github_client
        self.groq_client = groq_client
        self.max_context_chars = max_context_chars
        self._clock = clock or utc_now

    def evaluate_repository(self, repo_url: str) -> AssignmentReview:
        """Fetch → condense (≤ 12k chars) → compare against stored peers → store → return.

        GitHub errors (invalid/private/non-existent repository) are raised before
        the LLM is called (TC-16).
        """
        owner, repo = self.github_client.parse_repo_url(repo_url)
        canonical_url = self.github_client.canonical_url(owner, repo)
        snapshot = self.github_client.fetch_repository(owner, repo)
        context, included_files = build_repository_context(snapshot, self.max_context_chars)

        peer_summaries = self._load_peer_summaries(exclude_repo_url=canonical_url)
        review = self.groq_client.compare_assignments(context, peer_summaries)

        is_first = not peer_summaries
        if is_first:
            review["relative_weaknesses"] = []
        payload = {
            "repo_url": canonical_url,
            "files_analyzed": included_files,
            "context_chars": len(context),
            "compared_against": len(peer_summaries),
            "is_first_submission": is_first,
            "note": NO_PEERS_NOTE if is_first else (
                f"Compared against {len(peer_summaries)} previously evaluated submission(s)."
            ),
            "review": review,
        }
        review_id = self.db.execute_write(
            "INSERT INTO assignment_reviews (repo_url, summary_json, created_at) VALUES (?, ?, ?)",
            (canonical_url, json.dumps(payload, ensure_ascii=False), to_iso(self._clock())),
        )
        rows = self.db.execute_query("SELECT * FROM assignment_reviews WHERE id = ?", (review_id,))
        return AssignmentReview.from_row(rows[0])

    def _load_peer_summaries(self, exclude_repo_url: str) -> list[str]:
        """Latest stored evaluation per *other* repository, as compact text summaries."""
        rows = self.db.execute_query(
            "SELECT repo_url, summary_json FROM assignment_reviews WHERE repo_url != ? ORDER BY id DESC",
            (exclude_repo_url,),
        )
        seen: set[str] = set()
        summaries: list[str] = []
        for row in rows:
            if row["repo_url"] in seen:
                continue
            seen.add(row["repo_url"])
            summaries.append(_compact_summary(row["repo_url"], row["summary_json"]))
            if len(summaries) >= MAX_PEER_SUMMARIES:
                break
        return summaries

    @staticmethod
    def to_response(review: AssignmentReview) -> dict[str, Any]:
        payload = json.loads(review.summary_json)
        return {"id": review.id, "created_at": to_iso(review.created_at), **payload}


def _compact_summary(repo_url: str, summary_json: str) -> str:
    try:
        data = json.loads(summary_json)
        review = data.get("review", data)
        strengths = "; ".join(review.get("strengths", [])[:4])
        weaknesses = "; ".join(review.get("weaknesses", [])[:4])
        text = (
            f"{repo_url} — {review.get('overall_summary', '')} "
            f"Strengths: {strengths or 'n/a'}. Weaknesses: {weaknesses or 'n/a'}. "
            f"Score: {review.get('quality_score', 'n/a')}/100."
        )
    except (ValueError, AttributeError, TypeError):
        text = f"{repo_url} — {summary_json}"
    return text[:MAX_PEER_SUMMARY_CHARS]
