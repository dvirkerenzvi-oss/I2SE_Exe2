"""Test helpers shared by the TC-01 – TC-18 modules."""

from __future__ import annotations

import io

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFilter

FACE_CENTERS = ((150, 230), (450, 230), (750, 230))  # in a 900x500 image
FACES_IMAGE_SIZE = (900, 500)


def make_faces_image_bytes(fmt: str = "JPEG") -> bytes:
    """Synthetic 'classroom' with 3 simple drawn faces that OpenCV's Haar cascade detects.

    Lets the local-fallback tests run the *real* OpenCV detector deterministically
    without shipping a photo of real people in the repository.
    """
    image = Image.new("RGB", FACES_IMAGE_SIZE, (235, 235, 240))
    draw = ImageDraw.Draw(image)
    s = 160  # face size in pixels
    for cx, cy in FACE_CENTERS:
        draw.ellipse((cx - 0.62 * s, cy - 0.85 * s, cx + 0.62 * s, cy + 0.55 * s), fill=(60, 40, 30))  # hair
        draw.ellipse((cx - 0.5 * s, cy - 0.65 * s, cx + 0.5 * s, cy + 0.7 * s), fill=(225, 190, 160))  # face
        for ex in (-0.22, 0.22):
            draw.rectangle((cx + (ex - 0.13) * s, cy - 0.27 * s, cx + (ex + 0.13) * s, cy - 0.21 * s), fill=(70, 50, 40))
            draw.ellipse((cx + (ex - 0.1) * s, cy - 0.14 * s, cx + (ex + 0.1) * s, cy - 0.03 * s), fill=(40, 30, 30))
        draw.polygon([(cx, cy - 0.05 * s), (cx - 0.07 * s, cy + 0.22 * s), (cx + 0.07 * s, cy + 0.22 * s)], fill=(200, 160, 130))
        draw.rectangle((cx - 0.18 * s, cy + 0.36 * s, cx + 0.18 * s, cy + 0.42 * s), fill=(150, 70, 70))  # mouth
    buffer = io.BytesIO()
    image.filter(ImageFilter.GaussianBlur(2)).save(buffer, format=fmt)
    return buffer.getvalue()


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
