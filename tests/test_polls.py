"""Module 3 — Live KISS polls (TC-10, TC-11).

Target classes: EngagementRouter, PollService, DatabaseManager.
"""

from __future__ import annotations

import time
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from helpers import create_poll


# ------------------------------------------------------------------- TC-10
def test_tc10_create_concurrent_polls(client):
    """REQ-15 / UC-04 1a: several polls can be open at the same time."""
    first = create_poll(client, "Which diagram next?", ["Class", "Sequence", "Use case"])
    second = create_poll(client, "Was the pace OK?", ["Yes", "No"])
    assert len(first["options"]) == 3 and len(second["options"]) == 2
    assert first["is_open"] and second["is_open"]

    open_polls = client.get("/api/polls").json()
    assert {p["id"] for p in open_polls} == {first["id"], second["id"]}
    assert all(o["vote_count"] == 0 and o["percentage"] == 0 for p in open_polls for o in p["options"])


@pytest.mark.parametrize(
    "payload",
    [
        {"question": "One option?", "options": ["Only"]},
        {"question": "Five options?", "options": ["A", "B", "C", "D", "E"]},
        {"question": "", "options": ["A", "B"]},
        {"question": "Blank option?", "options": ["A", "  "]},
    ],
    ids=["1-option", "5-options", "empty-question", "blank-option"],
)
def test_tc10_rejects_invalid_poll_fields(client, payload):
    """UC-04 1b: out-of-bounds option counts / missing fields are rejected (422)."""
    response = client.post("/api/polls", json=payload)
    assert response.status_code == 422
    assert client.get("/api/polls").json() == []


def test_tc10_option_bounds_are_inclusive(client):
    assert len(create_poll(client, "Two?", ["A", "B"])["options"]) == 2
    assert len(create_poll(client, "Four?", ["A", "B", "C", "D"])["options"]) == 4


# ------------------------------------------------------------------- TC-11
def test_tc11_vote_block_duplicate_and_close_poll(client, db):
    """REQ-16 / REQ-17 / NFR-01 / UC-04."""
    poll = create_poll(client, options=("UML", "SOLID", "Testing"))
    poll_id, option_ids = poll["id"], [o["id"] for o in poll["options"]]

    # 1. Vote recorded; the lecturer's view reflects it in < 2 s.
    started = time.perf_counter()
    vote = client.post(f"/api/polls/{poll_id}/vote", json={"option_id": option_ids[1], "student_email": "noa@ariel.ac.il"})
    results = client.get(f"/api/polls/{poll_id}").json()
    elapsed = time.perf_counter() - started
    assert vote.status_code == 200
    assert elapsed < 2.0
    assert results["total_votes"] == 1
    assert [(o["vote_count"], o["percentage"]) for o in results["options"]] == [(0, 0.0), (1, 100.0), (0, 0.0)]

    # 2. Duplicate vote (same email, any case, any option) is rejected.
    duplicate = client.post(
        f"/api/polls/{poll_id}/vote", json={"option_id": option_ids[0], "student_email": "NOA@ariel.ac.il"}
    )
    assert duplicate.status_code == 409
    assert client.get(f"/api/polls/{poll_id}").json()["total_votes"] == 1
    voted = client.get("/api/polls", params={"voter_email": "noa@ariel.ac.il"}).json()
    assert voted[0]["has_voted"] is True  # student UI locks the poll (UC-04 3a)

    # 3. After closing, a new student's vote is rejected.
    closed = client.post(f"/api/polls/{poll_id}/close")
    assert closed.status_code == 200 and closed.json()["poll"]["is_open"] is False
    late = client.post(f"/api/polls/{poll_id}/vote", json={"option_id": option_ids[0], "student_email": "new@ariel.ac.il"})
    assert late.status_code in (400, 403)
    assert late.json()["detail"] == "This poll has been closed."
    assert client.get("/api/polls").json() == []  # closed polls leave the student list
    assert len(client.get("/api/polls", params={"include_closed": True}).json()) == 1
    assert db.execute_query("SELECT COUNT(*) AS n FROM poll_votes")[0]["n"] == 1


def test_tc11_percentages_reflect_distribution(client):
    poll = create_poll(client, options=("A", "B"))
    a, b = (o["id"] for o in poll["options"])
    for i, option in enumerate([a, a, a, b]):
        client.post(f"/api/polls/{poll['id']}/vote", json={"option_id": option, "student_email": f"s{i}@ariel.ac.il"})
    options = client.get(f"/api/polls/{poll['id']}").json()["options"]
    assert [(o["vote_count"], o["percentage"]) for o in options] == [(3, 75.0), (1, 25.0)]


def test_tc11_vote_for_foreign_option_or_missing_poll(client):
    first = create_poll(client, options=("A", "B"))
    second = create_poll(client, options=("C", "D"))
    foreign = client.post(
        f"/api/polls/{first['id']}/vote", json={"option_id": second["options"][0]["id"], "student_email": "x@ariel.ac.il"}
    )
    assert foreign.status_code == 400
    missing = client.post("/api/polls/999/vote", json={"option_id": 1, "student_email": "x@ariel.ac.il"})
    assert missing.status_code == 404


def test_tc11_vote_is_atomic_on_failure(app, client, db):
    """The vote row and the option counter are written in one transaction (execute_transaction)."""
    poll = create_poll(client, options=("A", "B"))
    option_id = poll["options"][0]["id"]
    original = db.execute_transaction

    def failing_transaction(statements):
        statements = list(statements)
        statements.append(("INSERT INTO table_that_does_not_exist VALUES (1)", ()))
        return original(statements)

    with patch.object(db, "execute_transaction", side_effect=failing_transaction), TestClient(
        app, raise_server_exceptions=False
    ) as lenient_client:
        response = lenient_client.post(
            f"/api/polls/{poll['id']}/vote", json={"option_id": option_id, "student_email": "a@ariel.ac.il"}
        )
    assert response.status_code == 500
    assert response.json()["detail"] == "An unexpected server error occurred."  # clean JSON, no traceback
    assert db.execute_query("SELECT COUNT(*) AS n FROM poll_votes")[0]["n"] == 0  # rolled back
    assert db.execute_query("SELECT vote_count FROM poll_options WHERE id = ?", (option_id,))[0]["vote_count"] == 0
