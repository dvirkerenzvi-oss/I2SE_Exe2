# System Architecture & Low-Level Design (`ARCHITECTURE.md`)

## 1. System Context & Deployment Overview

* **Client Tier (Frontend):** Responsive, mobile-first web interfaces (`HTML5`, `CSS3`, `Vanilla JavaScript`) served directly by the backend server, separated into a **Lecturer Dashboard** and a **Student Mobile View**.
  * **Client-Side Session Persistence (`localStorage`):** Upon a student's first visit to the web application (whether via direct URL or QR scan), they complete a one-time identification form (`Full Name` and `Email`), which is saved in the browser's `localStorage`. All subsequent visits bypass the login screen automatically across all student features (QR attendance check-in, live polls, feedback comments, and assignment deep review), with an option to switch user details if needed.
* **Application Tier (Backend):** A lightweight **Python FastAPI** RESTful server exposing JSON endpoints, managing active attendance session tokens, and orchestrating external integrations.
* **Data Persistence Tier (Database):** A single local **SQLite** relational database file (`classroom_assistant.db`) accessed via Python's built-in `sqlite3` module with thread-safe connection handling to satisfy concurrency requirements (`NFR-05`: 50 concurrent requests) without external database infrastructure.
* **External Systems:**
  1. **Google Gemini API (`google-genai` / `gemini-3.8-flash`):** Unified multimodal AI engine handling classroom photo head-counting and bounding-box localization (Vision), lecture recording/video summarization (Audio/Video/Text), and GitHub assignment cross-comparison (Code Review).
  2. **GitHub REST API:** Read-only retrieval of repository file trees and source files (`README.md`, code files) from public student repository URLs.
* **Live Classroom Demo Deployment:** The FastAPI server runs locally on the lecturer's machine (`localhost:8000`) and is exposed over a secure public HTTPS URL (`https://*.trycloudflare.com`) via **Cloudflare Tunnel (`cloudflared`)** so students can connect via their smartphones in class.

---

## 2. Main Software Components

The backend codebase is organized into 4 modular layers:

1. **API / Controller Layer (`routers/`):** Handles incoming HTTP/REST requests from the frontend and delegates execution to the service layer:
   * `AttendanceRouter`: Start/stop/reopen attendance sessions, retrieve the active QR token, record student check-ins, upload classroom photos for head-counting and bounding-box preview generation, manually add/remove students, and export `.xlsx` reports.
   * `EngagementRouter`: Create and close live polls, cast student votes, submit feedback comments, and retrieve chronological feedback lists.
   * `AIServicesRouter`: Summarize lecture recordings (via URL or temporary video file upload) and run comparative assignment reviews on GitHub repositories.
2. **Business Logic / Service Layer (`services/`):** Enforces all domain rules defined in `SRS.md` and `Use_Cases.md`:
   * `AttendanceService`: Enforces the single-active-session constraint (`REQ-01`), generates and validates 60-second expiring QR tokens (`REQ-02`, `REQ-04`), prevents duplicate check-ins by email against the active session attendance list (`REQ-05`), draws bounding boxes over detected students using `Pillow` and compares QR count vs. photo count (`REQ-08`, `REQ-09`), and generates two-column Excel spreadsheets via `openpyxl` (`REQ-11`).
   * `PollService`: Manages multiple concurrent open polls (`REQ-15`), enforces a single vote per student email per poll (`REQ-16`), calculates real-time vote distributions (`REQ-17`), and locks closed polls.
   * `FeedbackService`: Persists student feedback comments and retrieves them chronologically (`REQ-12`, `REQ-14`).
   * `LectureSummaryService`: Processes lecture recording URLs or temporary video uploads (`REQ-18`), delegates multimodal summarization to `GeminiClient`, and guarantees immediate deletion of temporary video files upon completion (`try ... finally` cleanup, zero permanent video storage).
   * `AssignmentReviewService`: Retrieves repository files via `GitHubClient`, fetches prior evaluation summaries from SQLite, runs comparative analysis via `GeminiClient`, and stores the new summary (`REQ-21`–`REQ-24`).
3. **External Integration Clients (`clients/`):**
   * `GeminiClient`: Encapsulates all communication with `gemini-3.8-flash` (photo head-counting with bounding-box coordinates, lecture/video summarization, assignment comparison), including structured output parsing and graceful error handling for API quota/rate limits (`HTTP 429`, failing fast without retries). Transient model-overload errors (`HTTP 503` / "high demand") are retried up to 3 times on `gemini-3.8-flash` with exponential backoff (1 s, 2 s, 4 s); an alternative model is tried as a final fallback only if `GEMINI_FALLBACK_MODEL` is explicitly configured; vision calls disable model thinking (`thinking_budget=0`) to keep head-counting under the 10-second `NFR-02` target.
   * `GitHubClient`: Parses GitHub repository URLs and fetches relevant project files via the public GitHub REST API.
4. **Data Persistence & Domain Models (`database/` & `models/`):**
   * `DatabaseManager`: Initializes SQLite tables and executes parameterized SQL queries safely.
   * **Domain Entities:** `AttendanceSession`, `AttendanceRecord`, `Poll`, `PollOption`, `Comment`, `AssignmentReview` (Note: student identity persistence across visits is handled client-side via `localStorage`, requiring no `users` table on the server).

---

## 3. Database Schema (SQLite)

1. **`sessions`**: `id INTEGER PRIMARY KEY AUTOINCREMENT`, `status TEXT NOT NULL` (`OPEN` / `CLOSED`), `photo_detected_count INTEGER DEFAULT NULL`, `created_at TEXT NOT NULL`.
2. **`attendance_records`**: `id INTEGER PRIMARY KEY AUTOINCREMENT`, `session_id INTEGER NOT NULL`, `full_name TEXT NOT NULL`, `email TEXT NOT NULL`, `checked_in_at TEXT NOT NULL`, `UNIQUE(session_id, email)`, `FOREIGN KEY(session_id) REFERENCES sessions(id)`.
3. **`polls`**: `id INTEGER PRIMARY KEY AUTOINCREMENT`, `question TEXT NOT NULL`, `is_open INTEGER NOT NULL DEFAULT 1`, `created_at TEXT NOT NULL`.
4. **`poll_options`**: `id INTEGER PRIMARY KEY AUTOINCREMENT`, `poll_id INTEGER NOT NULL`, `text TEXT NOT NULL`, `vote_count INTEGER NOT NULL DEFAULT 0`, `FOREIGN KEY(poll_id) REFERENCES polls(id)`.
5. **`poll_votes`**: `id INTEGER PRIMARY KEY AUTOINCREMENT`, `poll_id INTEGER NOT NULL`, `voter_email TEXT NOT NULL`, `UNIQUE(poll_id, voter_email)`.
6. **`comments`**: `id INTEGER PRIMARY KEY AUTOINCREMENT`, `content TEXT NOT NULL`, `created_at TEXT NOT NULL`.
7. **`assignment_reviews`**: `id INTEGER PRIMARY KEY AUTOINCREMENT`, `repo_url TEXT NOT NULL`, `summary_json TEXT NOT NULL`, `created_at TEXT NOT NULL`.

---

## 4. Low-Level Class Diagram

```mermaid
classDiagram
    %% API Routers
    class AttendanceRouter {
        -attendance_service: AttendanceService
        +start_session() dict
        +stop_session(session_id: int) dict
        +reopen_session(session_id: int) dict
        +get_active_qr() dict
        +check_in(payload: CheckInRequest) dict
        +verify_photo(session_id: int, file: UploadFile) dict
        +add_manual_student(session_id: int, name: str, email: str) dict
        +remove_student(session_id: int, email: str) dict
        +export_excel(session_id: int) FileResponse
    }

    class EngagementRouter {
        -poll_service: PollService
        -feedback_service: FeedbackService
        +create_poll(question: str, options: list[str]) dict
        +get_open_polls() list[dict]
        +vote(poll_id: int, option_id: int, student_email: str) dict
        +close_poll(poll_id: int) dict
        +submit_comment(content: str) dict
        +get_comments() list[dict]
    }

    class AIServicesRouter {
        -summary_service: LectureSummaryService
        -review_service: AssignmentReviewService
        +summarize_lecture(url: str, video_file: UploadFile) dict
        +review_assignment(repo_url: str) dict
    }

    %% Services
    class AttendanceService {
        -db: DatabaseManager
        -gemini_client: GeminiClient
        -active_token: str
        -token_expires_at: datetime
        +start_session() AttendanceSession
        +stop_session(session_id: int) AttendanceSession
        +reopen_session(session_id: int) AttendanceSession
        +generate_qr_token(session_id: int) dict
        +validate_and_checkin(token: str, full_name: str, email: str) AttendanceRecord
        +count_students_in_photo(session_id: int, image_bytes: bytes, mime_type: str) dict
        +add_student_manually(session_id: int, full_name: str, email: str) AttendanceRecord
        +remove_student(session_id: int, email: str) bool
        +generate_excel_report(session_id: int) BytesIO
    }

    class PollService {
        -db: DatabaseManager
        +create_poll(question: str, options: list[str]) Poll
        +get_active_polls() list[Poll]
        +cast_vote(poll_id: int, option_id: int, voter_email: str) Poll
        +close_poll(poll_id: int) bool
    }

    class FeedbackService {
        -db: DatabaseManager
        +add_comment(content: str) Comment
        +list_comments() list[Comment]
    }

    class LectureSummaryService {
        -gemini_client: GeminiClient
        +summarize_from_url(url: str) str
        +summarize_from_video(temp_file_path: str, mime_type: str) str
    }

    class AssignmentReviewService {
        -db: DatabaseManager
        -github_client: GitHubClient
        -gemini_client: GeminiClient
        +evaluate_repository(repo_url: str) AssignmentReview
    }

    %% External Clients
    class GeminiClient {
        -api_key: str
        -model_name: str
        +count_people_in_image(image_bytes: bytes, mime_type: str) tuple[int, list[list[int]]]
        +summarize_lecture_content(text_or_url: str) str
        +summarize_video_file(file_path: str, mime_type: str) str
        +compare_assignments(target_files: dict, peer_summaries: list[str]) dict
    }

    class GitHubClient {
        -base_url: str
        +parse_repo_url(url: str) tuple[str, str]
        +fetch_repository_files(owner: str, repo: str) dict[str, str]
    }

    %% Database & Domain Entities
    class DatabaseManager {
        -db_path: str
        +init_db() None
        +execute_query(query: str, params: tuple) list[dict]
        +execute_write(query: str, params: tuple) int
    }

    class AttendanceSession {
        +id: int
        +status: str
        +created_at: datetime
        +photo_detected_count: int
    }

    class AttendanceRecord {
        +id: int
        +session_id: int
        +full_name: str
        +email: str
        +checked_in_at: datetime
    }

    class Poll {
        +id: int
        +question: str
        +is_open: bool
        +options: list[PollOption]
    }

    class PollOption {
        +id: int
        +poll_id: int
        +text: str
        +vote_count: int
    }

    class Comment {
        +id: int
        +content: str
        +created_at: datetime
    }

    class AssignmentReview {
        +id: int
        +repo_url: str
        +summary_json: str
        +created_at: datetime
    }

    %% Relationships
    AttendanceRouter --> AttendanceService
    EngagementRouter --> PollService
    EngagementRouter --> FeedbackService
    AIServicesRouter --> LectureSummaryService
    AIServicesRouter --> AssignmentReviewService

    AttendanceService --> DatabaseManager
    AttendanceService --> GeminiClient
    PollService --> DatabaseManager
    FeedbackService --> DatabaseManager
    LectureSummaryService --> GeminiClient
    AssignmentReviewService --> DatabaseManager
    AssignmentReviewService --> GitHubClient
    AssignmentReviewService --> GeminiClient

    AttendanceSession "1" *-- "0..*" AttendanceRecord : contains
    Poll "1" *-- "2..4" PollOption : has
```

---

## 5. Sequence Diagrams

### 5.1 One-Time Student Entry & Hybrid Attendance Verification (`UC-01`, `UC-02`, `UC-03`)

```mermaid
sequenceDiagram
    autonumber
    actor Lecturer
    actor Student
    participant UI as WebFrontend
    participant API as AttendanceRouter
    participant Svc as AttendanceService
    participant DB as DatabaseManager
    participant AI as GeminiClient

    Lecturer->>UI: Click "Start Attendance Session"
    activate UI
    UI->>API: POST /api/attendance/start
    activate API
    API->>Svc: start_session()
    activate Svc
    Svc->>DB: execute_write("INSERT INTO sessions...")
    activate DB
    DB-->>Svc: session_id
    deactivate DB
    Svc-->>API: {session_id, token, expires_in: 60}
    deactivate Svc
    API-->>UI: 201 Created (Render Dynamic QR)
    deactivate API
    deactivate UI

    Student->>UI: Scan QR Code (or Open Web App)
    activate UI
    UI->>UI: Read localStorage (full_name, email)
    alt First-Time Visit (No Saved Credentials)
        Student->>UI: Enter Full Name & Email, Click "Continue"
        UI->>UI: Save (full_name, email) to localStorage
    end
    UI->>API: POST /api/attendance/checkin {token, full_name, email}
    activate API
    API->>Svc: validate_and_checkin(token, full_name, email)
    activate Svc
    Svc->>DB: execute_query("SELECT 1 FROM attendance_records...")
    activate DB
    DB-->>Svc: [] (No duplicate)
    Svc->>DB: execute_write("INSERT INTO attendance_records...")
    DB-->>Svc: record_id
    deactivate DB
    Svc-->>API: AttendanceRecord
    deactivate Svc
    API-->>UI: 200 OK ("Attendance recorded")
    deactivate API
    deactivate UI

    Lecturer->>UI: Stop Session & Upload Classroom Photo
    activate UI
    UI->>API: POST /api/attendance/{id}/verify-photo
    activate API
    API->>Svc: count_students_in_photo(id, bytes, mime)
    activate Svc
    Svc->>AI: count_people_in_image(bytes, mime)
    activate AI
    AI-->>Svc: (detected_count: 36, bounding_boxes)
    deactivate AI
    Svc->>Svc: Draw bounding boxes on preview image (Pillow)
    Svc->>DB: execute_write("UPDATE sessions SET photo_detected_count=36")
    activate DB
    DB-->>Svc: updated
    deactivate DB
    Svc-->>API: {qr_count: 35, photo_count: 36, discrepancy: -1, annotated_image_base64}
    deactivate Svc
    API-->>UI: 200 OK (Display Comparison, Annotated Preview & Excel Export)
    deactivate API
    deactivate UI
```

### 5.2 Live KISS Polls & Offline-Capable Feedback (`UC-04`, `UC-05`)

```mermaid
sequenceDiagram
    autonumber
    actor Lecturer
    actor Student
    participant S_UI as StudentUI
    participant L_UI as LecturerUI
    participant API as EngagementRouter
    participant PollSvc as PollService
    participant FeedSvc as FeedbackService
    participant DB as DatabaseManager

    Lecturer->>L_UI: Publish Poll (Question + 2..4 Options)
    activate L_UI
    L_UI->>API: POST /api/polls {question, options}
    activate API
    API->>PollSvc: create_poll(question, options)
    activate PollSvc
    PollSvc->>DB: execute_write("INSERT INTO polls...")
    activate DB
    DB-->>PollSvc: poll_id
    deactivate DB
    PollSvc-->>API: Poll
    deactivate PollSvc
    API-->>L_UI: 201 Created
    deactivate API
    deactivate L_UI

    Student->>S_UI: Open Student View (Auto-identified via localStorage) & Vote
    activate S_UI
    S_UI->>API: POST /api/polls/{id}/vote {option_id, student_email}
    activate API
    API->>PollSvc: cast_vote(id, option_id, student_email)
    activate PollSvc
    PollSvc->>DB: execute_write("INSERT INTO poll_votes...")
    activate DB
    DB-->>PollSvc: ok
    deactivate DB
    PollSvc-->>API: Updated Poll
    deactivate PollSvc
    API-->>S_UI: 200 OK (Vote Locked)
    deactivate API
    deactivate S_UI

    Student->>S_UI: Submit Feedback Comment (Offline -> Online)
    activate S_UI
    alt navigator.onLine == false
        S_UI->>S_UI: Queue comment in localStorage
    else Connection Available / Restored
        S_UI->>API: POST /api/comments {content}
        activate API
        API->>FeedSvc: add_comment(content)
        activate FeedSvc
        FeedSvc->>DB: execute_write("INSERT INTO comments...")
        activate DB
        DB-->>FeedSvc: comment_id
        deactivate DB
        FeedSvc-->>API: Comment
        deactivate FeedSvc
        API-->>S_UI: 201 Created
        deactivate API
    end
    deactivate S_UI
```

### 5.3 Lecture Summary & Assignment Deep Review (`UC-06`, `UC-07`)

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant UI as WebFrontend
    participant API as AIServicesRouter
    participant SumSvc as LectureSummaryService
    participant RevSvc as AssignmentReviewService
    participant GH as GitHubClient
    participant AI as GeminiClient
    participant DB as DatabaseManager

    User->>UI: Upload Video File / Paste Recording URL
    activate UI
    UI->>API: POST /api/ai/summarize-lecture
    activate API
    API->>SumSvc: summarize_from_video(temp_path, mime)
    activate SumSvc
    SumSvc->>AI: summarize_video_file(temp_path, mime)
    activate AI
    AI-->>SumSvc: structured_summary
    deactivate AI
    SumSvc->>SumSvc: os.remove(temp_path) (Immediate deletion)
    SumSvc-->>API: {summary}
    deactivate SumSvc
    API-->>UI: 200 OK (Display Summary)
    deactivate API
    deactivate UI

    User->>UI: Paste GitHub Repo URL
    activate UI
    UI->>API: POST /api/ai/review-assignment {repo_url}
    activate API
    API->>RevSvc: evaluate_repository(repo_url)
    activate RevSvc
    RevSvc->>GH: fetch_repository_files(owner, repo)
    activate GH
    GH-->>RevSvc: target_files
    deactivate GH
    RevSvc->>DB: execute_query("SELECT summary_json FROM assignment_reviews")
    activate DB
    DB-->>RevSvc: peer_summaries
    deactivate DB
    RevSvc->>AI: compare_assignments(target_files, peer_summaries)
    activate AI
    AI-->>RevSvc: review_dict
    deactivate AI
    RevSvc->>DB: execute_write("INSERT INTO assignment_reviews...")
    activate DB
    DB-->>RevSvc: review_id
    deactivate DB
    RevSvc-->>API: AssignmentReview
    deactivate RevSvc
    API-->>UI: 200 OK (Display Deep Review)
    deactivate API
    deactivate UI
```

---

## 6. Architectural Rationale & Traceability

### 6.1 Key Architectural Decisions
| Decision | Selected Choice | Alternative Considered | Rationale |
| :--- | :--- | :--- | :--- |
| **Backend & Frontend** | Python FastAPI + Static HTML/JS/CSS | Separate React SPA + Node.js server | Single deployable process, built-in OpenAPI docs, zero build-step complexity (`SRS §2.4`). |
| **Database & User Identity** | Local SQLite (`sqlite3`) + Client `localStorage` | Server-side `users` table / JSON files | Built into Python, handles 50 concurrent requests safely (`NFR-05`), and keeps student one-time login stateless on the server (`SRS §2.4`). |
| **Vision & AI** | Unified Google Gemini API (`gemini-3.8-flash`) + `Pillow` | Local YOLOv8 (`torch`) + separate LLM | Eliminates heavy PyTorch dependencies while handling bounding-box image head-counting, video summarization, and code review in one free-tier client (`SOW §6`). |
| **Demo Hosting** | Localhost + `cloudflared` | Free-tier cloud PaaS (Render) | Free (`$0`), avoids 512MB RAM limits and 40-second cold-start delays during live classroom presentation. |

### 6.2 Traceability Matrix (SRS & Use Cases → Components)
| SRS Requirement | Use Case | Responsible Classes |
| :--- | :--- | :--- |
| `REQ-01` – `REQ-07` | `UC-01`, `UC-02` | `StudentUI` (`localStorage`), `AttendanceRouter`, `AttendanceService`, `DatabaseManager` |
| `REQ-08` – `REQ-11` | `UC-03` | `AttendanceRouter`, `AttendanceService`, `GeminiClient`, `DatabaseManager` |
| `REQ-12` – `REQ-14` | `UC-05` | `StudentUI` (`localStorage`), `EngagementRouter`, `FeedbackService`, `DatabaseManager` |
| `REQ-15` – `REQ-17` | `UC-04` | `StudentUI` (`localStorage`), `EngagementRouter`, `PollService`, `DatabaseManager` |
| `REQ-18` – `REQ-20` | `UC-06` | `AIServicesRouter`, `LectureSummaryService`, `GeminiClient` |
| `REQ-21` – `REQ-24` | `UC-07` | `StudentUI` (`localStorage`), `AIServicesRouter`, `AssignmentReviewService`, `GitHubClient`, `GeminiClient`, `DatabaseManager` |