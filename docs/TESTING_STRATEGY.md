# Testing Strategy (`TESTING_STRATEGY.md` — STP & STD)

## Part A: Software Test Plan (STP)

### 1. Purpose and Scope
This document defines the verification and testing strategy for the interactive classroom teaching management web application. Its goal is to ensure that all functional requirements (`REQ-01` through `REQ-24`), non-functional requirements (`NFR-01` through `NFR-06`), and acceptance criteria defined in `SOW.md` are satisfied prior to the live in-class demonstration.

**Components Under Test (Aligned with `ARCHITECTURE.md`):**
* **Frontend Layer (`LecturerUI`, `StudentUI`):** One-time registration and identity persistence via `localStorage`, auto-refreshing dynamic QR code display, offline feedback queue (`localStorage`), real-time poll charts, and annotated verification preview rendering.
* **API / Router Layer (`Routers`):** `AttendanceRouter`, `EngagementRouter`, `AIServicesRouter`.
* **Business Logic Layer (`Services`):** `AttendanceService`, `PollService`, `FeedbackService`, `LectureSummaryService`, `AssignmentReviewService`.
* **External Integration Clients (`Clients`):** `GeminiClient`, `GitHubClient`.
* **Data Persistence Layer (`Persistence`):** `DatabaseManager` and the local SQLite database (`classroom_assistant.db`).

**Out of Scope:**
Enterprise-grade penetration testing, native mobile application testing (iOS/Android), and integration testing against excluded external systems (Moodle, Personal Information Portal, or Zoom API).

---

### 2. Test Levels and Approach

1. **Unit Testing:**
   * **Objective:** Verify business rules within each `Service` class in isolation from network dependencies and external APIs.
   * **Approach:** Execute automated test suites using `pytest` backed by an isolated in-memory SQLite database (`sqlite3 :memory:`), utilizing `unittest.mock` to stub responses from `GeminiClient` and `GitHubClient` for deterministic execution without consuming free-tier API quotas.
2. **Integration and API Testing:**
   * **Objective:** Verify the contract across REST endpoints (`Routers`), service logic, and SQLite persistence (HTTP status codes, payload validation, database `UNIQUE` constraints, bounding-box image annotation via `Pillow`, and valid `.xlsx` generation via `openpyxl`).
   * **Approach:** Dispatch simulated HTTP requests directly to the FastAPI application using `FastAPI TestClient`.
3. **Concurrency and Performance Testing:**
   * **Objective:** Verify compliance with `NFR-01` (live poll updates rendered in under 2 seconds) and `NFR-05` (handling 50 concurrent check-in or poll voting requests without database lock errors or data loss).
   * **Approach:** Execute an asynchronous Python load script built with `asyncio` and `httpx` dispatching 50 simultaneous requests to the local server.
4. **System End-to-End (E2E) and Acceptance Testing:**
   * **Objective:** Validate the complete system against live Google Gemini and GitHub REST APIs using the course benchmark datasets, and verify mobile browser workflows via `cloudflared` (including offline comment queuing in `StudentUI`).

---

### 3. Test Environment and Benchmark Datasets

* **Execution Environment:** Local Python FastAPI server (`localhost:8000`) connected to SQLite, exposed over HTTPS via `cloudflared` for mobile browser verification (Chrome on Android / Safari on iOS).
* **Benchmark Datasets:**
  1. **Classroom Reference Photo (`NFR-03`):** The official classroom reference photograph supplied in the assignment guidelines, containing **38 visible students** (verified by manual count). Passing the 90% accuracy threshold requires detecting between **34 and 38 students**.
  2. **Lecture Recording Inputs (`REQ-18`, `REQ-19`):**
     * A short local `MP4` lecture clip used to verify multimodal video upload, summarization, and immediate temporary file deletion upon completion.
     * A valid lecture recording URL used to verify URL-based lecture summarization.
  3. **Sample Assignment Repositories (`NFR-04`):** The public GitHub repositories provided in the assignment guidelines (including submissions with known gaps such as missing setup/execution instructions in `README.md`) to test both empty-database evaluation and populated cross-repository comparison.

---

### 4. Entry Criteria, Exit Criteria, and Risk Management

* **Entry Criteria:** Completion of the four architectural layers defined in `ARCHITECTURE.md`, configuration of the `GEMINI_API_KEY` environment variable, and availability of the benchmark datasets.
* **Exit Criteria:**
  * 100% pass rate across all unit, integration, and concurrency test cases (`TC-01` through `TC-18`).
  * Achievement of $\ge 90\%$ accuracy on both the classroom reference photo head-count and the cross-repository assignment review benchmark.
  * Zero unhandled exceptions (`HTTP 500` or server crashes) on malformed inputs, private repositories, or external API quota errors.
* **Risks and Mitigation:**
  * *Gemini API Free-Tier Quota Exhaustion (`HTTP 429`):* Use `unittest.mock` across all routine automated test runs, reserving live Gemini API calls strictly for acceptance testing and the classroom demo.
  * *Unauthenticated GitHub REST API Rate Limits:* Stub repository file fetches during unit/integration tests and retrieve only relevant documentation and source files (`README.md` and code files) during live acceptance runs.

---

## Part B: Software Test Description (STD)

### Module 1: Attendance Tracking, Dynamic QR, and Photo Verification (`AttendanceRouter`, `AttendanceService`, `GeminiClient`, `DatabaseManager`)

| Test ID | Test Case & Level | Target Classes | Traces To | Preconditions & Input | Execution Steps | Expected Result |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **TC-01** | Start Attendance Session & Block Concurrent Sessions (`Integration`) | `AttendanceRouter`, `AttendanceService`, `DatabaseManager` | `REQ-01`, `UC-01` | Clean database with no active `OPEN` sessions. | 1. Send `POST /api/attendance/start`.<br>2. Send `POST /api/attendance/start` again while the first session is still `OPEN`. | 1. Returns `201 Created` with a new `session_id` and a `token` valid for 60 seconds.<br>2. Second request is rejected (`400`/`409`) indicating an active session already exists. |
| **TC-02** | First-Time Student Registration & `localStorage` Persistence (`E2E / UI`) | `StudentUI`, `AttendanceRouter`, `AttendanceService` | `REQ-03`, `UC-02` | Active session; clean mobile browser with empty `localStorage`. Input: `"Israel Israeli"`, `"israel@ariel.ac.il"`. | 1. Open QR scan URL in browser.<br>2. Enter full name and email and submit.<br>3. Scan QR again in a subsequent session. | 1. One-time identification screen is displayed.<br>2. Credentials are persisted in `localStorage`, attendance is recorded, and confirmation is shown.<br>3. Subsequent visit bypasses the login form automatically. |
| **TC-03** | Reject Expired QR Token (> 60 Seconds) (`Unit`) | `AttendanceService` | `REQ-02`, `REQ-04`, `UC-02` | Active session; mock clock advanced `61` seconds after token generation. | 1. Call `generate_qr_token()`.<br>2. Advance time by 61 seconds.<br>3. Call `validate_and_checkin()`. | Check-in is rejected with an expiration error prompting the student to scan the newly refreshed QR code. |
| **TC-04** | Prevent Duplicate Check-In by Email (Including Manual Entries) (`Integration`) | `AttendanceService`, `DatabaseManager` | `REQ-05`, `UC-02` | Active session; `dani@ariel.ac.il` is already present in the session attendance list (via QR or manual addition). | 1. Submit `POST /api/attendance/checkin` with a valid token and `dani@ariel.ac.il` (including from a different IP address). | Request is rejected (`409 Conflict`) with `"Your attendance has already been recorded for this lecture"`, and no duplicate row is inserted into `attendance_records`. |
| **TC-05** | Close Session, Lock Check-Ins, and Reopen Session (`Integration`) | `AttendanceRouter`, `AttendanceService` | `REQ-04`, `REQ-06`, `REQ-07`, `UC-01` | Active session with `session_id = 1`. | 1. Send `POST /api/attendance/1/stop`.<br>2. Attempt `checkin` with the last active token.<br>3. Send `POST /api/attendance/1/reopen`. | 1. Session transitions to `CLOSED`.<br>2. Check-in attempt is rejected.<br>3. Session returns to `OPEN` and issues a fresh QR token. |
| **TC-06** | Classroom Reference Photo Head-Count Accuracy & Bounding-Box Preview (`Acceptance`) | `AttendanceRouter`, `AttendanceService`, `GeminiClient` | `REQ-08`, `REQ-09`, `NFR-02`, `NFR-03`, `UC-03` | Closed session with 36 registered students; official classroom reference image (38 visible students). | 1. Upload reference image via `POST /api/attendance/{id}/verify-photo`.<br>2. Measure response latency and inspect output payload. | Processing completes in under 10 seconds; detected count is between **34 and 38 students** ($\ge 90\%$ accuracy), numerical comparison against QR count is displayed, and an annotated preview image with bounding boxes is returned to the lecturer. |
| **TC-07** | Manual Attendance Editing & Excel Export (Including Empty List) (`Integration`) | `AttendanceRouter`, `AttendanceService` | `REQ-10`, `REQ-11`, `UC-03` | Closed session. | 1. Manually add a student and delete another.<br>2. Call `GET /api/attendance/{id}/export`.<br>3. Repeat export on an empty session (0 students). | 1. Attendance list reflects manual edits.<br>2. Downloads a valid `.xlsx` file with exact columns (`Full Name`, `Email`).<br>3. Empty session downloads a valid `.xlsx` containing only the header row. |

---

### Module 2: Real-Time and Offline Student Feedback (`StudentUI`, `EngagementRouter`, `FeedbackService`, `DatabaseManager`)

| Test ID | Test Case & Level | Target Classes | Traces To | Preconditions & Input | Execution Steps | Expected Result |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **TC-08** | Submit Real-Time Comment & Retrieve Chronological Feed (`Integration`) | `EngagementRouter`, `FeedbackService`, `DatabaseManager` | `REQ-12`, `REQ-14`, `UC-05` | Running server; valid comment text: `"Could you show another sequence diagram example?"`. | 1. Send `POST /api/comments` with valid text.<br>2. Send `POST /api/comments` with empty string (`""`).<br>3. Send `GET /api/comments`. | 1. Valid comment is stored (`201 Created`).<br>2. Empty comment is rejected (`422`).<br>3. Comments are returned in exact chronological order without data loss. |
| **TC-09** | Queue Comment in Offline Mode & Auto-Sync on Reconnect (`E2E / UI`) | `StudentUI`, `EngagementRouter`, `FeedbackService` | `REQ-13`, `UC-05` | Student UI open; network toggled to `Offline` in browser DevTools. | 1. Enter comment and click Submit.<br>2. Inspect `localStorage`.<br>3. Restore network connection (`Online`). | 1. UI notifies student that the comment is queued locally.<br>2. Once online, the comment is automatically transmitted to the server and cleared from the local queue. |

---

### Module 3: Live KISS Polls (`EngagementRouter`, `PollService`, `DatabaseManager`)

| Test ID | Test Case & Level | Target Classes | Traces To | Preconditions & Input | Execution Steps | Expected Result |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **TC-10** | Create Concurrent Polls & Validate Option Bounds (`Integration`) | `EngagementRouter`, `PollService` | `REQ-15`, `UC-04` | Running server. | 1. Create a poll with a question and 3 options.<br>2. Create a second poll with 2 options while the first is open.<br>3. Attempt to create polls with 1 option or 5 options. | 1–2. Both polls remain active simultaneously.<br>3. Out-of-bounds option counts are rejected (`422`). |
| **TC-11** | Cast Vote, Block Duplicate Vote, and Close Poll (`Integration`) | `EngagementRouter`, `PollService`, `DatabaseManager` | `REQ-16`, `REQ-17`, `NFR-01`, `UC-04` | Open poll `poll_id = 1`; student `noa@ariel.ac.il`. | 1. Send `POST /api/polls/1/vote` for `noa@ariel.ac.il`.<br>2. Send a second vote from `noa@ariel.ac.il`.<br>3. Close poll (`POST /api/polls/1/close`) and attempt a vote from a new student. | 1. Vote is recorded and percentages update in under 2 seconds.<br>2. Duplicate vote is rejected.<br>3. Vote after closure is rejected (`400`/`403`). |

---

### Module 4: Lecture Recording Summary (`AIServicesRouter`, `LectureSummaryService`, `GeminiClient`)

| Test ID | Test Case & Level | Target Classes | Traces To | Preconditions & Input | Execution Steps | Expected Result |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **TC-12** | Summarize Uploaded `MP4` Video & Verify Immediate Deletion (`Integration & E2E`) | `AIServicesRouter`, `LectureSummaryService`, `GeminiClient` | `REQ-18`, `REQ-19`, `UC-06` | Short local `MP4` demo video file. | 1. Upload `MP4` file via `POST /api/ai/summarize-lecture`.<br>2. Inspect server temporary directory immediately after response. | Structured summary (main topics, key takeaways, follow-up tasks) is returned, and the temporary video file is completely deleted from disk (`os.remove` in `finally` block). |
| **TC-13** | Summarize Lecture URL & Handle Invalid Input / Quota Errors (`Unit & E2E`) | `AIServicesRouter`, `LectureSummaryService`, `GeminiClient` | `REQ-18`, `REQ-20`, `UC-06` | (a) Valid lecture recording URL.<br>(b) Malformed URL / unsupported `.txt` file / mocked Gemini `HTTP 429`. | 1. Submit valid URL.<br>2. Submit `.txt` file and invalid URL.<br>3. Simulate `HTTP 429` from Gemini API. | 1. Structured summary is returned.<br>2–3. Server does not crash; returns controlled error status with a clear message and leaves zero temporary files. |

---

### Module 5: GitHub Assignment Deep Review & Comparison (`AIServicesRouter`, `AssignmentReviewService`, `GitHubClient`, `GeminiClient`, `DatabaseManager`)

| Test ID | Test Case & Level | Target Classes | Traces To | Preconditions & Input | Execution Steps | Expected Result |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **TC-14** | Evaluate First Assignment with Empty Review Database (`Integration`) | `AssignmentReviewService`, `GitHubClient`, `GeminiClient`, `DatabaseManager` | `REQ-21`, `REQ-23`, `UC-07` | Empty `assignment_reviews` table; valid public GitHub repository URL. | 1. Send `POST /api/ai/review-assignment` with repository URL. | System generates an independent quality report (strengths, weaknesses, recommendations), notes no prior submissions exist for comparison, and saves the summary to SQLite. |
| **TC-15** | Cross-Compare Assignment Against Populated Peer Database (`Acceptance`) | `AssignmentReviewService`, `GitHubClient`, `GeminiClient`, `DatabaseManager` | `REQ-22`, `REQ-24`, `NFR-04`, `UC-07` | `assignment_reviews` populated with course sample repositories; target repository missing setup instructions in `README.md`. | 1. Send `POST /api/ai/review-assignment` for the target repository. | System identifies relative weaknesses against peer submissions with $\ge 90\%$ accuracy (e.g., missing setup/execution instructions in `README.md`) and provides actionable improvements. |
| **TC-16** | Handle Private or Non-Existent GitHub Repository (`Unit & Integration`) | `AIServicesRouter`, `AssignmentReviewService`, `GitHubClient` | `UC-07` (`2a`) | Private repository URL (`404` from GitHub API) or malformed URL. | 1. Send `POST /api/ai/review-assignment` with the invalid/private URL. | Processing halts prior to calling Gemini and returns a clear message instructing the user to verify the link is valid and public. |

---

### Module 6: Load and Concurrency Tests (`Load & Concurrency`)

| Test ID | Test Case & Level | Target Classes | Traces To | Preconditions & Input | Execution Steps | Expected Result |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **TC-17** | 50 Concurrent Attendance Check-In Requests (`Concurrency`) | `AttendanceRouter`, `AttendanceService`, `DatabaseManager` | `NFR-05` | Active session; `asyncio` + `httpx` script with 50 distinct student emails and valid token. | 1. Dispatch 50 simultaneous `POST /api/attendance/checkin` requests. | All 50 requests succeed with `200 OK`, zero `database is locked` errors occur, and exactly 50 records are persisted in `attendance_records`. |
| **TC-18** | 50 Concurrent Live Poll Votes (`Concurrency`) | `EngagementRouter`, `PollService`, `DatabaseManager` | `NFR-01`, `NFR-05` | Open poll; 50 distinct voter emails. | 1. Dispatch 50 simultaneous `POST /api/polls/{id}/vote` requests.<br>2. Fetch poll results. | All 50 votes are persisted in under 2 seconds, and total vote counts across options equal exactly 50. |

---

## Part C: End-to-End Traceability Matrix

This matrix extends the architectural traceability table in `ARCHITECTURE.md` by linking every requirement in `SRS.md` and use case in `Use_Cases.md` to its implementing classes and verification test cases (`STD`):

| SRS Requirement | Use Case | Responsible Classes (`ARCHITECTURE.md`) | Test Cases (`STD`) |
| :--- | :--- | :--- | :--- |
| `REQ-01`, `REQ-02` | `UC-01` | `AttendanceRouter`, `AttendanceService`, `DatabaseManager` | `TC-01`, `TC-03` |
| `REQ-03` | `UC-02` | `StudentUI` (`localStorage`), `AttendanceRouter`, `AttendanceService` | `TC-02` |
| `REQ-04`, `REQ-05` | `UC-01`, `UC-02` | `AttendanceService`, `DatabaseManager` | `TC-03`, `TC-04`, `TC-05` |
| `REQ-06`, `REQ-07` | `UC-01` | `AttendanceRouter`, `AttendanceService`, `DatabaseManager` | `TC-05` |
| `REQ-08`, `REQ-09` | `UC-03` | `AttendanceRouter`, `AttendanceService`, `GeminiClient`, `DatabaseManager` | `TC-06` |
| `REQ-10`, `REQ-11` | `UC-03` | `AttendanceRouter`, `AttendanceService`, `DatabaseManager` | `TC-07` |
| `REQ-12`, `REQ-14` | `UC-05` | `EngagementRouter`, `FeedbackService`, `DatabaseManager` | `TC-08` |
| `REQ-13` | `UC-05` | `StudentUI` (`localStorage`), `EngagementRouter`, `FeedbackService` | `TC-09` |
| `REQ-15`, `REQ-16`, `REQ-17` | `UC-04` | `StudentUI`, `EngagementRouter`, `PollService`, `DatabaseManager` | `TC-10`, `TC-11` |
| `REQ-18`, `REQ-19`, `REQ-20` | `UC-06` | `AIServicesRouter`, `LectureSummaryService`, `GeminiClient` | `TC-12`, `TC-13` |
| `REQ-21` – `REQ-24` | `UC-07` | `StudentUI`, `AIServicesRouter`, `AssignmentReviewService`, `GitHubClient`, `GeminiClient`, `DatabaseManager` | `TC-14`, `TC-15`, `TC-16` |
| `NFR-01` – `NFR-06` | `UC-02`, `UC-03`, `UC-04`, `UC-07` | All Layers (`SQLite` + `FastAPI` + `GeminiClient` + `StudentUI`) | `TC-02`, `TC-06`, `TC-11`, `TC-15`, `TC-17`, `TC-18` |