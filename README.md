# Classroom Assistant

A responsive, KISS-oriented end-to-end web application for real-time and asynchronous classroom teaching management. It replaces manual, fragmented classroom workflows with lightweight, LLM-ready tools, operating independently without integration into external university platforms (such as Moodle, Personal Information Portals, or Zoom APIs).

## Core Features & Project Scope

1. **Hybrid Attendance Tracking & Verification:**
   * Auto-refreshing dynamic QR code (60-second token rotation) on the Lecturer Dashboard.
   * One-time student identification (`Full Name` and `Email`) persisted in browser `localStorage` for frictionless entry across all features.
   * Automated classroom head-counting from uploaded photos via Gemini Vision (`gemini-2.5-flash`), generating a bounding-box annotated preview image for the lecturer alongside a numerical comparison against QR check-ins.
   * Manual attendance list editing (add/remove entries) and `.xlsx` Excel report export (`Full Name`, `Email`).
2. **Real-Time & Offline Student Feedback Channel:**
   * Chronological student comments and suggestions feed on the lecturer's interface, with automatic client-side queuing (`localStorage`) and auto-sync when connectivity is restored.
3. **On-the-Spot Live Polls (KISS Polls):**
   * Creation of concurrent ad-hoc polls (2–4 options), single-vote enforcement per student email, and real-time result visualization (< 2 seconds).
4. **Lecture Recording Summarization (LLM Summary):**
   * Generates structured lecture summaries (main topics, key takeaways, and follow-up tasks) from a recording URL or a temporary uploaded video file (`MP4`) that is deleted immediately after processing.
5. **Code Assignment Deep Review & Comparison (LLM Deep Review):**
   * Fetches source files and documentation from public GitHub repositories, cross-compares submissions against previously evaluated assignments in SQLite, and outputs actionable feedback highlighting strengths and relative gaps.

---

## Architecture & Technology Stack

* **Backend & Frontend:** Single `Python FastAPI` server serving static `HTML5`, `CSS3`, and `Vanilla JavaScript` views (Lecturer Dashboard & Student Mobile View).
* **Database & Client State:** Local `SQLite` database (`classroom_assistant.db`) paired with client-side `localStorage` for student credentials and offline feedback queuing.
* **AI, Vision & Document Processing:** `Google Gemini API` (`gemini-2.5-flash`) for vision head-counting, video/URL summarization, and code review; `Pillow` for bounding-box image annotation; `openpyxl` for `.xlsx` export.
* **Live Classroom Demo:** Local execution exposed over HTTPS via `Cloudflare Tunnel` (`cloudflared`).

---

## Quick Start: Installation & Execution

### Prerequisites
* Python 3.10+
* A free-tier Google Gemini API key (`GEMINI_API_KEY`)
* `cloudflared` installed (for live classroom smartphone access)

### Setup & Run
1. **Clone the repository and navigate to the project root:**
   ```bash
   git clone <repository-url>
   cd classroom-assistant
   ```
2. **Create a virtual environment and install dependencies:**
   ```bash
   python -m venv venv
   source venv/bin/activate  # On Windows: venv\Scripts\activate
   pip install -r requirements.txt
   ```
3. **Configure environment variables:**
   Copy `.env.example` to `.env` and set your Gemini API key:
   ```env
   GEMINI_API_KEY=your_api_key_here
   ```
4. **Start the local FastAPI server:**
   ```bash
   uvicorn main:app --host 0.0.0.0 --port 8000 --reload
   ```
5. **Expose the server for live classroom mobile access (in a separate terminal):**
   ```bash
   cloudflared tunnel --url http://localhost:8000
   ```
   * **Lecturer Dashboard:** `http://localhost:8000/` (or `<trycloudflare-url>/`)
   * **Student Mobile View:** `http://localhost:8000/student` (or via scanning the dynamic QR code)

---

## Running Automated Tests

To execute the unit, integration, and concurrency test suite (`TC-01` through `TC-18` defined in [`docs/TESTING_STRATEGY.md`](docs/TESTING_STRATEGY.md)):
```bash
pytest -v
```

---

## Project Structure & Software Engineering Documentation

```text
├── main.py                  # FastAPI application entry point and static file mounting
├── requirements.txt         # Python dependencies
├── .env.example             # Environment variable template (GEMINI_API_KEY, ...)
├── routers/                 # REST API endpoints (Attendance, Engagement, AI Services)
├── services/                # Core business logic and domain rule enforcement
├── clients/                 # External API wrappers (GeminiClient, GitHubClient)
├── database/                # SQLite DatabaseManager and schema initialization
├── models/                  # Domain entities, request/response schemas, and domain errors
├── static/                  # Frontend HTML, CSS, and JS (Lecturer & Student UIs)
│   ├── index.html           # Lecturer Dashboard (/)
│   ├── student.html         # Student Mobile View (/student)
│   ├── css/styles.css       # Shared mobile-first stylesheet
│   └── js/                  # common.js, lecturer.js, student.js
├── tests/                   # Automated pytest, TestClient, and httpx concurrency suites
└── docs/                    # Software engineering documentation
    ├── SOW.md               # Scope of Work, milestones, and acceptance criteria
    ├── SRS.md               # Software Requirements Specification
    ├── Use_Cases.md         # Detailed client stories and alternative flows
    ├── ARCHITECTURE.md      # System architecture, SQLite schema, and UML diagrams
    ├── TOOLS_REPORT.md      # Technical tools evaluation and real-life test findings
    └── TESTING_STRATEGY.md  # Software Test Plan (STP), Test Description (STD), and traceability
```