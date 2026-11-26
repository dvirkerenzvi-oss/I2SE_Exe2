"""Student feedback channel (ARCHITECTURE.md §2.2 — FeedbackService; REQ-12, REQ-14).

Offline queuing (REQ-13) is handled client-side in ``localStorage``; queued
comments are replayed against :meth:`add_comment` once connectivity returns.
"""

from __future__ import annotations

from typing import Callable, Optional

from database.db_manager import DatabaseManager
from models.entities import Comment, to_iso, utc_now
from models.exceptions import InvalidInputError
from models.schemas import MAX_COMMENT_LENGTH


class FeedbackService:
    def __init__(self, db: DatabaseManager, clock: Optional[Callable] = None) -> None:
        self.db = db
        self._clock = clock or utc_now

    def add_comment(self, content: str) -> Comment:
        content = (content or "").strip()
        if not content:
            raise InvalidInputError("Please enter a comment before submitting.")
        if len(content) > MAX_COMMENT_LENGTH:
            raise InvalidInputError(f"Comments are limited to {MAX_COMMENT_LENGTH} characters.")
        created_at = to_iso(self._clock())
        comment_id = self.db.execute_write(
            "INSERT INTO comments (content, created_at) VALUES (?, ?)", (content, created_at)
        )
        rows = self.db.execute_query("SELECT * FROM comments WHERE id = ?", (comment_id,))
        return Comment.from_row(rows[0])

    def list_comments(self) -> list[Comment]:
        """All comments in chronological order (oldest first)."""
        rows = self.db.execute_query("SELECT * FROM comments ORDER BY created_at, id")
        return [Comment.from_row(row) for row in rows]
