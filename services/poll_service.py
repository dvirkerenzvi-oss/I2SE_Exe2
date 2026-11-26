"""Live KISS polls (ARCHITECTURE.md §2.2 — PollService; REQ-15 – REQ-17)."""

from __future__ import annotations

import sqlite3
import threading
from typing import Callable, Optional

from database.db_manager import DatabaseManager
from models.entities import Poll, PollOption, from_iso, to_iso, utc_now
from models.exceptions import (
    DuplicateVoteError,
    InvalidInputError,
    NotFoundError,
    PollClosedError,
)
from models.schemas import MAX_POLL_OPTIONS, MIN_POLL_OPTIONS, normalize_email


class PollService:
    def __init__(self, db: DatabaseManager, clock: Optional[Callable] = None) -> None:
        self.db = db
        self._clock = clock or utc_now
        # Serializes the "is the poll open?" check with the vote / close write so
        # a vote can never slip in after the lecturer closed the poll.
        self._lock = threading.RLock()

    # ------------------------------------------------------------- creation
    def create_poll(self, question: str, options: list[str]) -> Poll:
        """Publish a poll with 2–4 options; multiple polls may be open at once (REQ-15)."""
        question = (question or "").strip()
        cleaned = [(option or "").strip() for option in options or []]
        if not question:
            raise InvalidInputError("Poll question must not be empty.")
        if any(not option for option in cleaned):
            raise InvalidInputError("Poll options must not be empty.")
        if not MIN_POLL_OPTIONS <= len(cleaned) <= MAX_POLL_OPTIONS:
            raise InvalidInputError(
                f"A poll must have between {MIN_POLL_OPTIONS} and {MAX_POLL_OPTIONS} options."
            )

        with self.db.transaction() as connection:
            poll_id = connection.execute(
                "INSERT INTO polls (question, is_open, created_at) VALUES (?, 1, ?)",
                (question, to_iso(self._clock())),
            ).lastrowid
            for text in cleaned:
                connection.execute(
                    "INSERT INTO poll_options (poll_id, text, vote_count) VALUES (?, ?, 0)", (poll_id, text)
                )
        return self.get_poll(int(poll_id))

    # -------------------------------------------------------------- queries
    def get_poll(self, poll_id: int) -> Poll:
        rows = self.db.execute_query("SELECT * FROM polls WHERE id = ?", (poll_id,))
        if not rows:
            raise NotFoundError(f"Poll {poll_id} was not found.")
        return self._build_polls(rows)[0]

    def get_active_polls(self) -> list[Poll]:
        """All currently open polls, newest first (REQ-16)."""
        rows = self.db.execute_query("SELECT * FROM polls WHERE is_open = 1 ORDER BY id DESC")
        return self._build_polls(rows)

    def list_polls(self, include_closed: bool = False) -> list[Poll]:
        if not include_closed:
            return self.get_active_polls()
        rows = self.db.execute_query("SELECT * FROM polls ORDER BY id DESC")
        return self._build_polls(rows)

    def voted_poll_ids(self, voter_email: str) -> set[int]:
        rows = self.db.execute_query(
            "SELECT poll_id FROM poll_votes WHERE voter_email = ?", ((voter_email or "").strip().lower(),)
        )
        return {int(row["poll_id"]) for row in rows}

    def _build_polls(self, poll_rows: list[dict]) -> list[Poll]:
        if not poll_rows:
            return []
        ids = [row["id"] for row in poll_rows]
        placeholders = ",".join("?" for _ in ids)
        option_rows = self.db.execute_query(
            f"SELECT * FROM poll_options WHERE poll_id IN ({placeholders}) ORDER BY id", ids
        )
        options_by_poll: dict[int, list[PollOption]] = {poll_id: [] for poll_id in ids}
        for row in option_rows:
            options_by_poll[row["poll_id"]].append(PollOption.from_row(row))
        return [
            Poll(
                id=row["id"],
                question=row["question"],
                is_open=bool(row["is_open"]),
                created_at=from_iso(row["created_at"]),
                options=options_by_poll[row["id"]],
            )
            for row in poll_rows
        ]

    # --------------------------------------------------------------- voting
    def cast_vote(self, poll_id: int, option_id: int, voter_email: str) -> Poll:
        """Record one vote per email per poll, atomically with the option counter (REQ-16, REQ-17)."""
        voter_email = normalize_email(voter_email)
        with self._lock:
            poll = self.get_poll(poll_id)
            if not poll.is_open:
                raise PollClosedError()
            if option_id not in {option.id for option in poll.options}:
                raise InvalidInputError("The selected option does not belong to this poll.")
            try:
                self.db.execute_transaction(
                    [
                        (
                            "INSERT INTO poll_votes (poll_id, voter_email) VALUES (?, ?)",
                            (poll_id, voter_email),
                        ),
                        (
                            "UPDATE poll_options SET vote_count = vote_count + 1 WHERE id = ? AND poll_id = ?",
                            (option_id, poll_id),
                        ),
                    ]
                )
            except sqlite3.IntegrityError as exc:  # UNIQUE(poll_id, voter_email)
                raise DuplicateVoteError() from exc
        return self.get_poll(poll_id)

    def close_poll(self, poll_id: int) -> bool:
        """Lock the poll against further votes (REQ-17)."""
        with self._lock:
            self.get_poll(poll_id)
            self.db.execute_write("UPDATE polls SET is_open = 0 WHERE id = ?", (poll_id,))
            return True
