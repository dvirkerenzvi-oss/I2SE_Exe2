"""Polls & feedback REST endpoints (ARCHITECTURE.md §2.1 — EngagementRouter)."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query

from models.schemas import CommentCreateRequest, PollCreateRequest, VoteRequest
from services.feedback_service import FeedbackService
from services.poll_service import PollService


class EngagementRouter:
    def __init__(self, poll_service: PollService, feedback_service: FeedbackService) -> None:
        self.poll_service = poll_service
        self.feedback_service = feedback_service
        self.router = APIRouter(prefix="/api", tags=["Engagement"])
        r = self.router
        r.add_api_route("/polls", self.create_poll, methods=["POST"], status_code=201)
        r.add_api_route("/polls", self.get_open_polls, methods=["GET"])
        r.add_api_route("/polls/{poll_id}", self.get_poll, methods=["GET"])
        r.add_api_route("/polls/{poll_id}/vote", self.vote, methods=["POST"])
        r.add_api_route("/polls/{poll_id}/close", self.close_poll, methods=["POST"])
        r.add_api_route("/comments", self.submit_comment, methods=["POST"], status_code=201)
        r.add_api_route("/comments", self.get_comments, methods=["GET"])

    # ---------------------------------------------------------------- polls
    def create_poll(self, payload: PollCreateRequest) -> dict:
        poll = self.poll_service.create_poll(payload.question, payload.options)
        return poll.to_dict()

    def get_open_polls(
        self,
        include_closed: bool = Query(False, description="Lecturer view: also return closed polls"),
        voter_email: Optional[str] = Query(None, description="Student view: mark polls already voted on"),
    ) -> list[dict]:
        polls = self.poll_service.list_polls(include_closed=include_closed)
        voted = self.poll_service.voted_poll_ids(voter_email) if voter_email else set()
        result = []
        for poll in polls:
            data = poll.to_dict()
            if voter_email:
                data["has_voted"] = poll.id in voted
            result.append(data)
        return result

    def get_poll(self, poll_id: int) -> dict:
        return self.poll_service.get_poll(poll_id).to_dict()

    def vote(self, poll_id: int, payload: VoteRequest) -> dict:
        poll = self.poll_service.cast_vote(poll_id, payload.option_id, payload.student_email)
        return {"message": "Your vote has been recorded.", "poll": poll.to_dict()}

    def close_poll(self, poll_id: int) -> dict:
        self.poll_service.close_poll(poll_id)
        return {"message": "Poll closed.", "poll": self.poll_service.get_poll(poll_id).to_dict()}

    # ------------------------------------------------------------- feedback
    def submit_comment(self, payload: CommentCreateRequest) -> dict:
        comment = self.feedback_service.add_comment(payload.content)
        return {"message": "Thank you! Your feedback was sent.", "comment": comment.to_dict()}

    def get_comments(self) -> list[dict]:
        return [comment.to_dict() for comment in self.feedback_service.list_comments()]
