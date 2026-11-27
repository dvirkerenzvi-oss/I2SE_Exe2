# Technical Tools Evaluation Report (`TOOLS_REPORT.md`)

## 1. Purpose and Evaluation Methodology
In accordance with the assignment guidelines (`To Do #3`) and the project constraints defined in `SOW.md` and `SRS.md` (KISS simplicity, zero-cost free-tier tooling, and live in-class demonstration readiness), a comparative evaluation and hands-on verification were conducted across the system's five core architectural layers:
1. Computer Vision engine (classroom head-counting with bounding-box localization).
2. Language & Speech AI engine (lecture transcription and summarization, code assignment review).
3. Backend, Frontend, and Excel export stack.
4. Data persistence and client-side user identity management.
5. Live classroom demo exposure for student smartphones (Deployment & Tunneling).

Every selected tool was tested in practice within the development environment against the course benchmark datasets prior to integration into the system architecture. The AI layers were re-evaluated during implementation when live testing exposed free-tier limits of the initially selected cloud provider; the findings below document that evolution into the final **hybrid architecture** (local edge vision + cloud language/speech AI).

---

## 2. Summary of Technology Decisions

| Layer / Domain | Selected Tool | Alternatives Evaluated & Rejected | Primary Rationale |
| :--- | :--- | :--- | :--- |
| **Computer Vision** | **`YOLOX-s` ONNX model via OpenCV DNN (`VisionDetector`)** | Google Gemini Vision, OpenCV Haar/HOG cascades, `YOLOv8` (`ultralytics` / `PyTorch`), `onnxruntime` | Runs locally on the CPU with zero API tokens; 45/46 students detected on the dense benchmark photo; no PyTorch, no daily request cap. |
| **Language & Speech AI** | **Groq API (`GroqClient`): `openai/gpt-oss-120b` + `whisper-large-v3-turbo`** | Google Gemini API (`gemini-2.5-flash` / `gemini-3.8-flash`), `llama-3.3-70b-versatile`, `OpenAI GPT-4o` | One free-tier, OpenAI-compatible REST API for summaries, code review and speech-to-text; avoids Gemini's ~20 requests/day free-tier cap. |
| **Media Processing** | **`ffmpeg` via `imageio-ffmpeg`** | `PyAV` (`av`), system-installed `ffmpeg` only | Bundled static binary — no system installation on the lecturer's machine; extracts compressed mono audio segments for Whisper. |
| **Backend & Frontend** | **Python FastAPI + Static HTML/JS/CSS** | `React SPA + Node.js`, `Flask` | Native async support, built-in OpenAPI documentation, and single-process static frontend serving with zero build steps. |
| **Database & Identity** | **SQLite (`sqlite3`) + Browser `localStorage`** | `PostgreSQL`, Flat `JSON` files | Built-in relational database preventing race conditions under concurrent load, paired with stateless client-side student identity persistence. |
| **Excel Generation** | **Python `openpyxl`** | `pandas`, `xlsxwriter` | Lightweight library generating standard `.xlsx` files directly in memory (`BytesIO`) without heavy data-science dependencies. |
| **Live Demo Hosting** | **Localhost + Cloudflare Tunnel (`cloudflared`)** | `Render` (Free Tier), `ngrok` | Instant exposure of the local server over a public HTTPS URL without RAM limits or cold-start delays. |

---

## 3. Hands-On Experiments and Verification Findings

### 3.1 Computer Vision Engine: Local `YOLOX-s` via OpenCV DNN
* **Rejected Alternatives:**
  * *Google Gemini Vision (`gemini-2.5-flash` / `gemini-3.8-flash`):* Head-counting worked functionally in early integration, but it shared the free tier's ~20 requests/day cap with every other AI feature, intermittently returned transient `HTTP 503` "This model is currently experiencing high demand" errors, and default model reasoning on a dense 46-student classroom photo exceeded the Cloudflare Tunnel response limit (`HTTP 524`). A cloud dependency for the core attendance feature was judged too fragile for a live classroom demo.
  * *OpenCV Haar cascades + HOG people detector:* Lightweight and fully local, but detected only **8 of 46** students on the dense benchmark photo because it misses angled, partially occluded and distant faces.
  * *`YOLOv8` via `ultralytics` / `PyTorch`:* Heavy package footprint (over 2 GB with PyTorch), AGPL-3.0-licensed weights, and no official pre-exported ONNX file (exporting requires `torch`).
  * *`onnxruntime`:* No wheel was available for the project's Python 3.15 runtime at evaluation time; OpenCV's built-in DNN module executes the same ONNX graph instead.
* **Real-Life Testing Documentation:**
  1. **Dense Classroom Benchmark (`NFR-02`, `NFR-03`):** On the dense benchmark classroom photo (46 visible students, verified by manual count) the final system detected **45 of 46 students (97.8 % accuracy)** locally in under 1 second, with every detection drawn as a bounding box on the lecturer's preview via `Pillow` — exceeding the 90 % acceptance threshold with zero cloud API tokens.
  2. **Dense-Scene Tiling:** Large photos are analysed as a whole and as six overlapping tiles so that distant students are seen at a higher resolution. Detections cut by inner tile borders are discarded and whole-image detections take priority, which removed duplicate half-body boxes observed in early experiments (a public 4-person test image initially produced 7 boxes; 4 after the fix).
  3. **Model Distribution & Integrity:** The 35.9 MB `object_detection_yolox_2022nov.onnx` model (official OpenCV Zoo release, Apache-2.0) is downloaded once into `.cache/models/` from GitHub, with the Hugging Face mirror as fallback; both sources served byte-identical files, and the pinned SHA-256 checksum rejects truncated or tampered downloads. The model is loaded from memory because OpenCV cannot open file paths containing non-ASCII (Hebrew) characters on Windows, and it is warmed up in a background thread at application startup.

---

### 3.2 Language & Speech AI Engine: Groq API (`openai/gpt-oss-120b` + `whisper-large-v3-turbo`)
* **Rejected Alternatives:**
  * *Google Gemini API (`gemini-2.5-flash` / `gemini-3.8-flash`):* Initially selected as a single multimodal engine, but the free tier's ~20 requests/day limit was exhausted during routine development and acceptance testing, and transient `HTTP 503` overloads made live demonstrations unreliable.
  * *`llama-3.3-70b-versatile` (Groq):* Deprecated and unavailable for the project's API key; replaced by `openai/gpt-oss-120b`, which is listed as active.
  * *OpenAI API (`GPT-4o`):* Rejected because it requires prepaid billing credits.
* **Real-Life Testing Documentation:**
  1. **Lecture Summarization (`REQ-18`, `REQ-19`):** Live lecture inputs were summarized by `openai/gpt-oss-120b` (low reasoning effort) into the three required sections (main topics, key takeaways, follow-up tasks); headings stay in English while bullet text follows the lecture's language (Hebrew or English).
  2. **Speech-to-Text Pipeline:** `ffmpeg` (bundled by `imageio-ffmpeg`) extracts 16 kHz mono MP3 audio at 32 kbit/s in 20-minute segments (~4.8 MB each, far below Whisper's 25 MB per-file limit), which `whisper-large-v3-turbo` transcribes before summarization. Zoom share links and `.vtt` / `.srt` / `.txt` transcripts skip speech-to-text entirely: timestamps are stripped and consecutive lines of the same speaker are merged, reducing LLM tokens. Every temporary file is deleted in a `try ... finally` block once processing ends.
  3. **Code Assignment Deep Review & Comparison (`REQ-22` – `REQ-24`):** Sample course repositories were reviewed and cross-compared live in JSON mode. Each repository is condensed to at most **12,000 characters** (README → `docs/` → directory tree → entry-point files → manifests → other sources), keeping every request within the free tier's tokens-per-minute budget while preserving the evidence needed to detect relative gaps such as missing setup instructions.
  4. **Error Handling & Free-Tier Limits (`REQ-20`):** Groq's rate-limit page listed `openai/gpt-oss-120b` at 30 RPM / 1K RPD / 8K TPM / 200K TPD and `whisper-large-v3-turbo` at 20 RPM / 2K RPD / 7,200 audio-seconds per hour at evaluation time. `GroqClient` therefore fails fast on `HTTP 429` with a clear message (no quota-wasting retries), retries only transient `5xx` / network errors (1 s, 2 s, 4 s backoff), and summarizes long transcripts in two passes so no single request exceeds the per-minute token budget.

---

### 3.3 Server & User Interface Infrastructure: Python FastAPI + Static HTML/JS/CSS
* **Rejected Alternatives:**
  * *Decoupled Microservices / SPA (`React` + `Node.js`):* Rejected because running separate frontend and backend build/runtime pipelines adds unnecessary complexity relative to the KISS principle.
* **Real-Life Testing Documentation:**
  * A local FastAPI server was configured to serve the Lecturer Dashboard and Student Mobile View static files (`HTML5`, `CSS3`, `Vanilla JS`) directly.
  * Automatic interactive API documentation (`/docs` — Swagger UI) was verified for testing REST endpoints directly.
  * In-memory `.xlsx` report generation via `openpyxl` was tested and verified to open cleanly in Microsoft Excel and Google Sheets.

---

### 3.4 Database & State Persistence: SQLite + Browser `localStorage`
* **Rejected Alternatives:**
  * *Local `JSON` Flat Files:* Rejected due to data corruption risks (`Race Conditions`) when 50 students check in or vote simultaneously (`NFR-05`).
  * *Cloud-Hosted `PostgreSQL`:* Rejected to avoid external network latency per query and free-tier connection limits.
* **Real-Life Testing Documentation:**
  * All 7 relational tables defined in `ARCHITECTURE.md` were initialized with `UNIQUE(session_id, email)` and `UNIQUE(poll_id, voter_email)` constraints.
  * Database-level duplicate prevention for check-ins and poll votes was verified under concurrent requests.
  * Client-side persistence of student credentials (`full_name`, `email`) and the offline feedback queue (`localStorage`) was verified on mobile Chrome and Safari browsers.

---

### 3.5 Live Classroom Demo Exposure: Cloudflare Tunnel (`cloudflared`)
* **Rejected Alternatives:**
  * *Free Cloud PaaS (`Render` / `Railway`):* Rejected due to 512MB RAM caps and 30–50 second cold-start delays after inactivity, posing a risk during a live classroom demonstration.
  * *`ngrok` (Free Tier):* Rejected because it displays an interstitial warning page to first-time mobile visitors scanning the QR link, degrading the KISS user experience.
* **Real-Life Testing Documentation:**
  * Executed `cloudflared tunnel --url http://localhost:8000` on the development machine.
  * Obtained a public HTTPS endpoint (`https://*.trycloudflare.com`) within 3 seconds without account setup or firewall reconfiguration.
  * Scanned the QR code from a smartphone connected over an external cellular network (outside local Wi-Fi), confirming sub-second access to the Student View and successful attendance check-in.

---

## 4. Conclusion
Hands-on verification confirmed that the hybrid **FastAPI + SQLite + local `YOLOX-s` (OpenCV DNN) + Groq (`openai/gpt-oss-120b`, `whisper-large-v3-turbo`) + Cloudflare Tunnel** stack satisfies the project's performance, accuracy, cost, and simplicity requirements. Moving computer vision to the edge removed the cloud dependency from the core attendance feature and raised head-count accuracy to 45/46 (97.8 %), while consolidating the language and speech features on Groq removed the free-tier daily-request bottleneck. All empirical findings were incorporated directly into `ARCHITECTURE.md` and `TESTING_STRATEGY.md`.
