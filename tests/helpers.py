"""Test helpers shared by the TC-01 – TC-18 modules."""

from __future__ import annotations

import io

from fastapi.testclient import TestClient
from PIL import Image

SAMPLE_SUMMARY = (
    "## Main Topics\n- UML sequence diagrams\n## Key Takeaways\n- Keep it simple\n"
    "## Follow-up Tasks\n- Read chapter 4"
)
LONG_TRANSCRIPT = (
    "Today we discuss sequence diagrams and how objects exchange messages over time. "
    "We model the attendance check-in flow, the lifelines of the router, the service and the database, "
    "and we close with the homework: draw a sequence diagram for the poll voting use case. "
)  # > 200 characters: long enough to be summarised

ZOOM_VTT = """WEBVTT

1
00:00:01.000 --> 00:00:04.500
Dvir Keren Zvi: Good morning everyone, today we talk about sequence diagrams.

2
00:00:04.500 --> 00:00:09.000
Dvir Keren Zvi: A lifeline represents one participant in the interaction.

3
00:00:09.000 --> 00:00:12.000
Noa Levi: Can a lifeline be an external system?

4
00:00:12.000 --> 00:00:16.000
Dvir Keren Zvi: Yes. Homework: draw the poll voting sequence diagram for next week.
"""


def make_review(**overrides) -> dict:
    review = {
        "overall_summary": "A small Python project with a README and a single module.",
        "strengths": ["Clear README structure"],
        "weaknesses": ["No automated tests"],
        "relative_weaknesses": [],
        "recommendations": ["Add pytest unit tests"],
        "quality_score": 72,
    }
    review.update(overrides)
    return review


def make_image_bytes(width: int = 1000, height: int = 700, fmt: str = "PNG") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (235, 235, 235)).save(buffer, format=fmt)
    return buffer.getvalue()


def start_session(client: TestClient) -> dict:
    response = client.post("/api/attendance/start")
    assert response.status_code == 201, response.text
    return response.json()


def check_in(client: TestClient, token: str, email: str, full_name: str = "Student"):
    return client.post(
        "/api/attendance/checkin", json={"token": token, "full_name": full_name, "email": email}
    )


def create_poll(client: TestClient, question: str = "Which topic next?", options=("UML", "SOLID", "Testing")) -> dict:
    response = client.post("/api/polls", json={"question": question, "options": list(options)})
    assert response.status_code == 201, response.text
    return response.json()
