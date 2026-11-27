# Classroom Assistant

A responsive, KISS-oriented end-to-end web application for real-time and asynchronous classroom teaching management. It replaces manual, fragmented classroom workflows with lightweight, LLM-ready tools, operating independently without integration into external university platforms (such as Moodle, Personal Information Portals, or Zoom APIs).

## Core Features & Project Scope

1. **Hybrid Attendance Tracking & Verification:**
   * Auto-refreshing dynamic QR code (60-second token rotation) on the Lecturer Dashboard.
   * One-time student identification (`Full Name` and `Email`) persisted in browser `localStorage` for frictionless entry across all features.
   * Automated classroom head-counting from uploaded photos with a **local `YOLOX-s` person detector (OpenCV DNN, zero cloud API tokens)**, generating a bounding-box annotated preview image for the lecturer alongside a numerical comparison against QR check-ins.
   * Manual attendance list editing (add/remove entries) and `.xlsx` Excel report export (`Full Name`, `Email`).
2. **Real-Time & Offline Student Feedback Channel:**
   * Chronological student comments and suggestions feed on the lecturer's interface, with automatic client-side queuing (`localStorage`) and auto-sync when connectivity is restored.
3. **On-the-Spot Live Polls (KISS Polls):**
   * Creation of concurrent ad-hoc polls (2–4 options), single-vote enforcement per student email, and real-time result visualization (< 2 seconds).
4. **Lecture Recording Summarization (LLM Summary):**
   * Generates structured lecture summaries (main topics, key takeaways, and follow-up tasks) in Hebrew or English from a Zoom share link, a recording/transcript URL, an uploaded video or audio file (`MP4`, `WebM`, `MP3` …), or a `.vtt` / `.srt` / `.txt` transcript. Recordings are transcribed with Whisper; every temporary file is deleted immediately after processing.
5. **Code Assignment Deep Review & Comparison (LLM Deep Review):**
   * Fetches documentation and source files from public GitHub repositories (condensed to at most 12,000 characters per repository), cross-compares submissions against previously evaluated assignments in SQLite, and outputs actionable feedback highlighting strengths and relative gaps.

---

## Architecture & Technology Stack

The system uses a **hybrid AI architecture**: computer vision runs locally at the edge, while language and speech tasks use a free-tier cloud API.

* **Backend & Frontend:** Single `Python FastAPI` server serving static `HTML5`, `CSS3`, and `Vanilla JavaScript` views (Lecturer Dashboard & Student Mobile View).
* **Database & Client State:** Local `SQLite` database (`classroom_assistant.db`) paired with client-side `localStorage` for student credentials and offline feedback queuing.
* **Edge Computer Vision — `VisionDetector`:** The `YOLOX-s` COCO person-detection model (ONNX, official OpenCV Zoo release) executed by **OpenCV DNN** on the server's CPU. The model is downloaded once (SHA-256 verified) and loaded in the background at startup; head-counting consumes **zero cloud API tokens**. `Pillow` draws the bounding-box preview.
* **Cloud Language & Speech AI — `GroqClient`:** Groq's OpenAI-compatible API (`GROQ_API_KEY`) with **`openai/gpt-oss-120b`** for structured Hebrew/English lecture summaries and cross-repository GitHub code review (JSON mode), and **`whisper-large-v3-turbo`** for transcribing chunked mono audio extracted from recordings with `ffmpeg` (bundled by `imageio-ffmpeg`). Quota errors (`HTTP 429`) fail fast with a clear message; transient errors are retried with exponential backoff.
* **Dependency Injection:** `main.create_app()` builds each client once and injects it through constructors — `VisionDetector` → `AttendanceService`; `GroqClient` (+ `AudioExtractor`, `RecordingClient`) → `LectureSummaryService`; `GroqClient` (+ `GitHubClient`) → `AssignmentReviewService`.
* **Documents:** `openpyxl` for in-memory `.xlsx` export.
* **Live Classroom Demo:** Local execution exposed over HTTPS via `Cloudflare Tunnel` (`cloudflared`).

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the component, class, and sequence diagrams.

---

## Quick Start: Installation & Execution

### Prerequisites
* Python 3.10+
* A free-tier Groq API key (`GROQ_API_KEY`, from [console.groq.com/keys](https://console.groq.com/keys))
* `cloudflared` installed (for live classroom smartphone access)
* No system `ffmpeg` installation is needed (bundled by `imageio-ffmpeg`), and the `YOLOX-s` model (35.9 MB) is downloaded automatically into `.cache/models/` on first start.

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
   Copy `.env.example` to `.env` and set your Groq API key:
   ```env
   GROQ_API_KEY=your_groq_api_key_here
   ```
   Optional overrides (models, transcription language, `ffmpeg` path, model location) are documented in `.env.example`.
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
The suite needs no API keys and makes no network calls: every external client is mocked (`unittest.mock`, `httpx.MockTransport`) and a global kill-switch blocks real HTTP traffic. Opt-in live acceptance tests run against the real model and APIs:
```bash
RUN_LIVE_TESTS=1 CLASSROOM_PHOTO_PATH=<photo> CLASSROOM_PHOTO_STUDENTS=46 pytest -m live
```

---

## Project Structure & Software Engineering Documentation

```text
├── main.py                  # FastAPI composition root: dependency injection, startup, static files
├── requirements.txt         # Python dependencies
├── .env.example             # Environment variable template (GROQ_API_KEY, optional overrides)
├── routers/                 # REST API endpoints (Attendance, Engagement, AI Services)
├── services/                # Core business logic and domain rule enforcement
│   ├── attendance_service.py  # Sessions, QR tokens, photo verification, Excel export
│   ├── lecture_service.py     # Lecture summary pipeline (transcript / audio → summary)
│   ├── assignment_service.py  # GitHub review with 12,000-char repository context
│   └── transcript_parser.py   # WebVTT / SRT / HTML transcript normalisation
├── clients/                 # External integrations
│   ├── vision_detector.py     # VisionDetector: local YOLOX-s via OpenCV DNN
│   ├── groq_client.py         # GroqClient: gpt-oss-120b + whisper-large-v3-turbo
│   ├── audio_extractor.py     # AudioExtractor: ffmpeg mono-audio segmentation
│   ├── recording_client.py    # RecordingClient: Zoom share links, transcript/media URLs
│   └── github_client.py       # GitHubClient: repository tree and files
├── database/                # SQLite DatabaseManager and schema initialization
├── models/                  # Domain entities, request/response schemas, and domain errors
├── static/                  # Frontend HTML, CSS, and JS (Lecturer & Student UIs)
│   ├── index.html           # Lecturer Dashboard (/)
│   ├── student.html         # Student Mobile View (/student)
│   ├── css/styles.css       # Shared mobile-first stylesheet
│   └── js/                  # common.js, lecturer.js, student.js
├── tests/                   # Automated pytest, TestClient, and httpx concurrency suites
├── .cache/models/           # Downloaded YOLOX-s ONNX model (git-ignored)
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
`pytest -v` result: **148 passed, 2 skipped, 0 failures**. The two skipped tests are the opt-in live acceptance tests (`TC-06`, `TC-15`). The suite covers `TC-01` – `TC-18` plus dedicated unit and integration tests for `VisionDetector`, `GroqClient`, the Zoom/VTT/SRT/MP4 `ffmpeg` media pipeline, and the 12,000-character repository cap. It uses an isolated `:memory:` SQLite database and mocked external clients, so it runs with zero API quota and no network access.
* **50 simultaneous attendance check-ins:** completed in **0.077 s** — all `200 OK`, exactly 50 rows stored.
* **50 simultaneous poll votes:** completed in **0.073 s** — vote total exactly 50.
* **Zero** `database is locked` errors or lost records; a burst of 50 identical requests stores exactly one row.

### 2. Classroom Photo Verification (`YOLOX-s` via OpenCV DNN + `Pillow`)
* **Live result:** on the dense benchmark classroom photo, the local detector found **45 of 46 students (97.8% accuracy)**, exceeding the 90% acceptance threshold (`NFR-03`), in **under 1 second**, with zero cloud API tokens.
* Every detection is drawn as a bounding box on the lecturer's preview, next to the QR check-in comparison (`REQ-08`, `REQ-09`).
* For comparison, the earlier OpenCV Haar/HOG approach found only 8 of 46 students on the same photo.

### 3. Live Polls & Offline Student Feedback
* A student's vote appeared on the lecturer's results chart in **under 1 second** (0.04–0.82 s measured in a real browser), well within the 2-second target (`NFR-01`).
* Feedback submitted while offline was queued in `localStorage` and synced automatically, in order, on reconnection (`REQ-13`).

### 4. Lecture Summarization & GitHub Assignment Comparison (`GroqClient`)
* **Lecture summaries** were verified live with `openai/gpt-oss-120b` and `whisper-large-v3-turbo`. Recordings are converted by `ffmpeg` into 20-minute mono audio segments and transcribed. Transcript files and Zoom transcript tracks skip speech-to-text. Every temporary file is deleted automatically in a `try ... finally` block.
* **Assignment reviews** were verified live: each repository is condensed to at most 12,000 characters (README, `docs/`, directory tree, and entry points first) and compared against stored peer reviews to report relative gaps and recommendations.
* **Errors** (invalid input, unsupported files, inaccessible Zoom links, private repositories, and Groq `HTTP 429` quota errors) return clear messages instead of crashing.

### 5. Reflection
The KISS architecture delivered every planned feature with **zero paid infrastructure**:
* **FastAPI + static HTML/JS:** a single process with no build step.
* **SQLite:** built into Python, and handled the 50-request concurrency target with no lock errors.
* **Edge vision (`YOLOX-s` via OpenCV DNN):** the core attendance feature no longer depends on a cloud AI quota or availability, and accuracy rose to 45/46.
* **Groq (`openai/gpt-oss-120b`, `whisper-large-v3-turbo`):** one free-tier, OpenAI-compatible API for summaries, code review, and speech-to-text, after the initially selected Gemini free tier (about 20 requests per day) became a bottleneck.
* **`cloudflared`:** a free HTTPS tunnel for the live classroom demo.

The main engineering lesson came from live testing: free-tier cloud limits and overloads justified moving computer vision to the edge, while keeping the language tasks in the cloud behind clean, dependency-injected client interfaces. Because the services depend only on those interfaces, the provider change required no rewrite of the business logic and remains fully covered by the automated tests.
