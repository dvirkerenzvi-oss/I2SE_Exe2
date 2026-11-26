"""Test helpers shared by the TC-01 – TC-18 modules."""

from __future__ import annotations

import io

from fastapi.testclient import TestClient
from PIL import Image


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
