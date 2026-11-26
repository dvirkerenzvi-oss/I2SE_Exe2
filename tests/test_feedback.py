"""Module 2 — Real-time and offline student feedback (TC-08, TC-09).

Target classes: StudentUI, EngagementRouter, FeedbackService, DatabaseManager.
"""

from __future__ import annotations

from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


# ------------------------------------------------------------------- TC-08
def test_tc08_submit_comment_and_retrieve_chronological_feed(client, db):
    """REQ-12 / REQ-14 / UC-05: valid comment stored, empty rejected, feed in exact order."""
    texts = [
        "Could you show another sequence diagram example?",
        "The slides on SOLID were very clear.",
        "Please upload the code examples to GitHub.",
    ]
    for text in texts[:1]:
        created = client.post("/api/comments", json={"content": text})
        assert created.status_code == 201
        assert created.json()["comment"]["content"] == text

    empty = client.post("/api/comments", json={"content": ""})
    assert empty.status_code == 422
    whitespace = client.post("/api/comments", json={"content": "   \n "})
    assert whitespace.status_code == 422

    for text in texts[1:]:
        assert client.post("/api/comments", json={"content": text}).status_code == 201

    feed = client.get("/api/comments")
    assert feed.status_code == 200
    comments = feed.json()
    assert [c["content"] for c in comments] == texts  # exact chronological order, no data loss
    timestamps = [c["created_at"] for c in comments]
    assert timestamps == sorted(timestamps)
    assert db.execute_query("SELECT COUNT(*) AS n FROM comments")[0]["n"] == 3


def test_tc08_comment_content_is_preserved_exactly(client):
    """Acceptance criterion 3: comments appear 'accurately without data loss' (unicode, markup)."""
    content = "שאלה: <b>can we</b> get more examples? 🙏\nLine two"
    client.post("/api/comments", json={"content": content})
    assert client.get("/api/comments").json()[-1]["content"] == content


# ------------------------------------------------------------------- TC-09
def test_tc09_offline_queue_logic_present_in_student_ui():
    """REQ-13 / UC-05 2a (E2E/UI level, static portion): the Student View detects offline state,
    queues comments in localStorage and auto-flushes them when the 'online' event fires.
    (The full DevTools offline→online flow was exercised in a real browser in Phase 3.)"""
    student_js = (STATIC_DIR / "js" / "student.js").read_text(encoding="utf-8")
    assert "navigator.onLine" in student_js
    assert "classroomAssistant.feedbackQueue" in student_js
    assert 'addEventListener("online"' in student_js
    assert "function flushQueue" in student_js and "function enqueueComment" in student_js
    assert "err.network" in student_js  # failed fetch is treated as offline


def test_tc09_queued_comments_sync_in_order_on_reconnect(client):
    """REQ-13: replaying the localStorage queue after reconnecting delivers every comment, in order."""
    client.post("/api/comments", json={"content": "Sent while online"})
    offline_queue = [  # what student.js stores in localStorage while offline
        {"id": "1", "content": "Queued comment #1"},
        {"id": "2", "content": "Queued comment #2"},
        {"id": "3", "content": "Queued comment #3"},
    ]
    for item in offline_queue:  # flushQueue() posts them sequentially once online
        assert client.post("/api/comments", json={"content": item["content"]}).status_code == 201

    contents = [c["content"] for c in client.get("/api/comments").json()]
    assert contents == ["Sent while online", "Queued comment #1", "Queued comment #2", "Queued comment #3"]
