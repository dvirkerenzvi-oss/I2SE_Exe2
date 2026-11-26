"""Assignment deep review & comparison (ARCHITECTURE.md §2.2 — AssignmentReviewService; REQ-21 – REQ-24)."""

from __future__ import annotations

import json
from typing import Any, Callable, Optional

from clients.gemini_client import GeminiClient
from clients.github_client import GitHubClient
from database.db_manager import DatabaseManager
from models.entities import AssignmentReview, to_iso, utc_now

MAX_PEER_SUMMARIES = 20
NO_PEERS_NOTE = (
    "No prior submissions exist in the system for comparison — an independent quality "
    "analysis was performed instead."
)


class AssignmentReviewService:
    def __init__(
        self,
        db: DatabaseManager,
        github_client: GitHubClient,
        gemini_client: GeminiClient,
        clock: Optional[Callable] = None,
    ) -> None:
        self.db = db
        self.github_client = github_client
        self.gemini_client = gemini_client
        self._clock = clock or utc_now

    def evaluate_repository(self, repo_url: str) -> AssignmentReview:
        """Fetch → compare against stored peers → store → return the review.

        GitHub errors (invalid/private/non-existent repository) are raised
        before Gemini is called (TC-16).
        """
        owner, repo = self.github_client.parse_repo_url(repo_url)
        canonical_url = self.github_client.canonical_url(owner, repo)
        target_files = self.github_client.fetch_repository_files(owner, repo)

        peer_summaries = self._load_peer_summaries(exclude_repo_url=canonical_url)
        review = self.gemini_client.compare_assignments(target_files, peer_summaries)

        is_first = not peer_summaries
        if is_first:
            review["relative_weaknesses"] = []
        payload = {
            "repo_url": canonical_url,
            "files_analyzed": sorted(target_files.keys()),
            "compared_against": len(peer_summaries),
            "is_first_submission": is_first,
            "note": NO_PEERS_NOTE if is_first else (
                f"Compared against {len(peer_summaries)} previously evaluated submission(s)."
            ),
            "review": review,
        }
        created_at = to_iso(self._clock())
        review_id = self.db.execute_write(
            "INSERT INTO assignment_reviews (repo_url, summary_json, created_at) VALUES (?, ?, ?)",
            (canonical_url, json.dumps(payload, ensure_ascii=False), created_at),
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
        strengths = "; ".join(review.get("strengths", [])[:5])
        weaknesses = "; ".join(review.get("weaknesses", [])[:5])
        return (
            f"{repo_url} — {review.get('overall_summary', '')} "
            f"Strengths: {strengths or 'n/a'}. Weaknesses: {weaknesses or 'n/a'}. "
            f"Score: {review.get('quality_score', 'n/a')}/100."
        )
    except (ValueError, AttributeError, TypeError):
        return f"{repo_url} — {summary_json[:1000]}"
