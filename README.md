# Classroom Assistant

A responsive, KISS-oriented end-to-end web application for real-time and asynchronous classroom teaching management. It replaces manual, fragmented classroom workflows with lightweight, LLM-ready tools, operating independently without integration into external university platforms (such as Moodle, Personal Information Portals, or Zoom APIs).

## Core Features & Project Scope

1. **Hybrid Attendance Tracking & Verification:**
   * Auto-refreshing dynamic QR code (60-second token rotation) on the Lecturer Dashboard.
   * One-time student identification (`Full Name` and `Email`) persisted in browser `localStorage` for frictionless entry across all features.
   * Automated classroom head-counting from uploaded photos via Gemini Vision (`gemini-3.8-flash`), generating a bounding-box annotated preview image for the lecturer alongside a numerical comparison against QR check-ins.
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
* **AI, Vision & Document Processing:** `Google Gemini API` (`gemini-3.8-flash`, with automatic `gemini-3.8-flash-lite` fallback on transient HTTP 503 "high demand" errors) for vision head-counting, video/URL summarization, and code review; `Pillow` for bounding-box image annotation; `openpyxl` for `.xlsx` export.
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

---

## Assignment Results & Conclusion

### 1. Automated Test Suite (`pytest`)
All **67** automated unit, integration, and concurrency tests (`TC-01` – `TC-18`) pass in ~6 seconds with **0 failures**, using an isolated `:memory:` SQLite database and mocked Gemini/GitHub clients (zero API quota). Two opt-in live acceptance tests (`TC-06`, `TC-15`) are skipped by default.
* **50 simultaneous attendance check-ins:** completed in **0.077 s** — all `200 OK`, exactly 50 rows stored.
* **50 simultaneous poll votes:** completed in **0.073 s** — vote total exactly 50.
* **Zero** `database is locked` errors or lost records; a burst of 50 identical requests stores exactly one row.

### 2. Classroom Photo Verification (`gemini-3.8-flash` + `Pillow`)
* **Automated (mocked Gemini):** the comparison of QR count vs. photo count, bounding-box drawing with `Pillow`, rejection of non-image files, and processing in under 10 seconds are all verified (`TC-06`).
* **Live run on the 38-student reference photo with the final system:** *pending — detected count to be recorded.* The tool-evaluation experiment in [`docs/TOOLS_REPORT.md`](docs/TOOLS_REPORT.md) §3.1 detected 34–38 students in 3–4 seconds. It can be reproduced with:
  `RUN_LIVE_TESTS=1 CLASSROOM_PHOTO_PATH=<photo> pytest -m live`

### 3. Live Poll Latency & Offline Feedback
Verified end-to-end in a real browser (headless Microsoft Edge driving both the Lecturer and the Student views):
* A student's vote appeared on the lecturer's results chart in **0.04–0.82 s**, under the 2-second target (`NFR-01`).
* Feedback submitted while offline was queued in `localStorage` and synced automatically, in order, on reconnection (`REQ-13`).

### 4. Lecture Summary & GitHub Assignment Comparison
Verified with mocked Gemini/GitHub APIs (`TC-12` – `TC-16`). These tests check the processing steps — routing, error handling, and file cleanup — not the quality of the LLM's output:
* Summaries from both recording URLs and uploaded MP4/WebM files. The temporary video file is deleted in a `try ... finally` block, even when Gemini fails, and the remote Gemini file is deleted too.
* Invalid input, unsupported files, and Gemini `HTTP 429` quota errors return clear error messages instead of crashing.
* The first submission receives an independent analysis; later submissions are compared against stored peer reviews.
* Private or invalid repositories are rejected before Gemini is called.

Live LLM-quality acceptance (`NFR-04`, `TC-15`) is documented in [`docs/TOOLS_REPORT.md`](docs/TOOLS_REPORT.md) §3.1. It can be re-run with the opt-in `pytest -m live` test.

### 5. Reflection
The KISS architecture delivered every planned feature with **zero paid infrastructure**:
* **FastAPI + static HTML/JS:** a single process with no build step.
* **SQLite:** built into Python, and handled the 50-request concurrency target with no lock errors.
* **`gemini-3.8-flash`:** one free-tier API covers photo head-counting, lecture summarization, and code review.
* **`cloudflared`:** a free HTTPS tunnel for the live classroom demo.

All functional requirements and the performance, concurrency, and usability targets were verified by the automated tests and the browser run. The two accuracy criteria that depend on the live model (`NFR-03` photo count, `NFR-04` review accuracy) remain to be confirmed in the final live acceptance run.
