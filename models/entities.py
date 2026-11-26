"""Domain entities (ARCHITECTURE.md §2.4 and §4 class diagram).

Student identity is persisted client-side in ``localStorage`` — there is
intentionally no ``User`` entity / ``users`` table on the server.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

SESSION_OPEN = "OPEN"
SESSION_CLOSED = "CLOSED"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(value: datetime) -> str:
    return value.isoformat()


def from_iso(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _serialize(data: dict[str, Any]) -> dict[str, Any]:
    return {key: (to_iso(val) if isinstance(val, datetime) else val) for key, val in data.items()}


@dataclass
class AttendanceSession:
    id: int
    status: str
    created_at: datetime
    photo_detected_count: Optional[int] = None

    @property
    def is_open(self) -> bool:
        return self.status == SESSION_OPEN

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "AttendanceSession":
        return cls(
            id=row["id"],
            status=row["status"],
            created_at=from_iso(row["created_at"]),
            photo_detected_count=row.get("photo_detected_count"),
        )

    def to_dict(self) -> dict[str, Any]:
        return _serialize(asdict(self))


@dataclass
class AttendanceRecord:
    id: int
    session_id: int
    full_name: str
    email: str
    checked_in_at: datetime

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "AttendanceRecord":
        return cls(
            id=row["id"],
            session_id=row["session_id"],
            full_name=row["full_name"],
            email=row["email"],
            checked_in_at=from_iso(row["checked_in_at"]),
        )

    def to_dict(self) -> dict[str, Any]:
        return _serialize(asdict(self))


@dataclass
class PollOption:
    id: int
    poll_id: int
    text: str
    vote_count: int = 0

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "PollOption":
        return cls(id=row["id"], poll_id=row["poll_id"], text=row["text"], vote_count=row["vote_count"])


@dataclass
class Poll:
    id: int
    question: str
    is_open: bool
    created_at: datetime
    options: list[PollOption] = field(default_factory=list)

    @property
    def total_votes(self) -> int:
        return sum(option.vote_count for option in self.options)

    def to_dict(self) -> dict[str, Any]:
        """Serialize including the live vote distribution (count + percentage, REQ-17)."""
        total = self.total_votes
        return {
            "id": self.id,
            "question": self.question,
            "is_open": self.is_open,
            "created_at": to_iso(self.created_at),
            "total_votes": total,
            "options": [
                {
                    "id": option.id,
                    "text": option.text,
                    "vote_count": option.vote_count,
                    "percentage": round(option.vote_count * 100.0 / total, 1) if total else 0.0,
                }
                for option in self.options
            ],
        }


@dataclass
class Comment:
    id: int
    content: str
    created_at: datetime

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "Comment":
        return cls(id=row["id"], content=row["content"], created_at=from_iso(row["created_at"]))

    def to_dict(self) -> dict[str, Any]:
        return _serialize(asdict(self))


@dataclass
class AssignmentReview:
    id: int
    repo_url: str
    summary_json: str
    created_at: datetime

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "AssignmentReview":
        return cls(
            id=row["id"],
            repo_url=row["repo_url"],
            summary_json=row["summary_json"],
            created_at=from_iso(row["created_at"]),
        )

    def to_dict(self) -> dict[str, Any]:
        return _serialize(asdict(self))
