"""Module 6 — Load & concurrency (TC-17, TC-18; NFR-01, NFR-05).

50 simultaneous requests are dispatched with ``asyncio`` + ``httpx.AsyncClient``
to the FastAPI app (in-process ASGI transport).  Synchronous endpoints run in
FastAPI's worker thread pool, so the SQLite layer is exercised under genuinely
concurrent access.
"""

from __future__ import annotations

import asyncio
import time

import httpx

from helpers import create_poll, start_session

CONCURRENT_REQUESTS = 50


async def _dispatch_concurrently(app, method: str, requests: list[tuple[str, dict]]) -> tuple[list[httpx.Response], float]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver", timeout=30) as async_client:
        started = time.perf_counter()
        responses = await asyncio.gather(
            *(async_client.request(method, url, json=payload) for url, payload in requests)
        )
        return list(responses), time.perf_counter() - started


# ------------------------------------------------------------------- TC-17
def test_tc17_50_concurrent_attendance_checkins(app, client, db):
    """NFR-05: 50 simultaneous check-ins all succeed, no 'database is locked', exactly 50 rows."""
    session = start_session(client)
    requests = [
        (
            "/api/attendance/checkin",
            {"token": session["token"], "full_name": f"Student {i:02d}", "email": f"student{i:02d}@ariel.ac.il"},
        )
        for i in range(CONCURRENT_REQUESTS)
    ]

    responses, elapsed = asyncio.run(_dispatch_concurrently(app, "POST", requests))

    statuses = [r.status_code for r in responses]
    assert statuses == [200] * CONCURRENT_REQUESTS, [r.text for r in responses if r.status_code != 200][:3]
    assert not any("database is locked" in r.text for r in responses)
    rows = db.execute_query(
        "SELECT email FROM attendance_records WHERE session_id = ?", (session["session_id"],)
    )
    assert len(rows) == CONCURRENT_REQUESTS
    assert {row["email"] for row in rows} == {f"student{i:02d}@ariel.ac.il" for i in range(CONCURRENT_REQUESTS)}
    print(f"\nTC-17: {CONCURRENT_REQUESTS} concurrent check-ins in {elapsed:.3f}s")


def test_tc17_concurrent_duplicate_checkins_store_exactly_one_row(app, client, db):
    """The UNIQUE(session_id, email) constraint holds under a burst of identical requests."""
    session = start_session(client)
    payload = {"token": session["token"], "full_name": "Dani", "email": "dani@ariel.ac.il"}
    responses, _ = asyncio.run(
        _dispatch_concurrently(app, "POST", [("/api/attendance/checkin", payload)] * CONCURRENT_REQUESTS)
    )
    statuses = sorted(r.status_code for r in responses)
    assert statuses.count(200) == 1 and statuses.count(409) == CONCURRENT_REQUESTS - 1
    assert len(db.execute_query("SELECT * FROM attendance_records")) == 1


# ------------------------------------------------------------------- TC-18
def test_tc18_50_concurrent_poll_votes(app, client, db):
    """NFR-01 / NFR-05: 50 simultaneous votes persisted in < 2 s; totals equal exactly 50."""
    poll = create_poll(client, "Concurrency poll", ("A", "B", "C", "D"))
    option_ids = [o["id"] for o in poll["options"]]
    requests = [
        (
            f"/api/polls/{poll['id']}/vote",
            {"option_id": option_ids[i % 4], "student_email": f"voter{i:02d}@ariel.ac.il"},
        )
        for i in range(CONCURRENT_REQUESTS)
    ]

    responses, elapsed = asyncio.run(_dispatch_concurrently(app, "POST", requests))
    results = client.get(f"/api/polls/{poll['id']}").json()

    assert [r.status_code for r in responses] == [200] * CONCURRENT_REQUESTS
    assert elapsed < 2.0, f"50 votes took {elapsed:.2f}s"
    assert results["total_votes"] == CONCURRENT_REQUESTS
    assert sum(o["vote_count"] for o in results["options"]) == CONCURRENT_REQUESTS
    assert [o["vote_count"] for o in results["options"]] == [13, 13, 12, 12]
    assert db.execute_query("SELECT COUNT(*) AS n FROM poll_votes")[0]["n"] == CONCURRENT_REQUESTS
    print(f"\nTC-18: {CONCURRENT_REQUESTS} concurrent votes in {elapsed:.3f}s")


def test_tc18_concurrent_duplicate_votes_counted_once(app, client, db):
    poll = create_poll(client, "Duplicate burst", ("A", "B"))
    payload = {"option_id": poll["options"][0]["id"], "student_email": "noa@ariel.ac.il"}
    responses, _ = asyncio.run(
        _dispatch_concurrently(app, "POST", [(f"/api/polls/{poll['id']}/vote", payload)] * CONCURRENT_REQUESTS)
    )
    assert sorted(r.status_code for r in responses).count(200) == 1
    assert client.get(f"/api/polls/{poll['id']}").json()["total_votes"] == 1
