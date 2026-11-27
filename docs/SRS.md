# Software Requirements Specification (SRS)

## 1. Introduction

### 1.1 Purpose
The system is a responsive, end-to-end web application designed for interactive classroom teaching management. It connects lecturers and students both in real time and asynchronously to streamline attendance tracking and verification, conduct live polls, collect feedback, summarize lecture recordings, and analyze and compare code assignments using Large Language Models (LLMs).

### 1.2 Scope
The system provides five core services:
1. Hybrid attendance tracking (dynamic QR code + one-time self-registration with full name and email + automated head-counting from a classroom photo with lecturer bounding-box preview + manual editing + Excel export).
2. Real-time and offline student comments and suggestions channel.
3. On-the-spot live polls (KISS Polls).
4. Structured lecture recording summarization using an LLM for lecturers.
5. Automated code assignment evaluation and cross-repository comparison (GitHub Repositories) for students and lecturers to improve submission quality.

---

## 2. Overall Description

### 2.1 Product Perspective
The system is a standalone web application independent of university platforms (requiring no integration with Moodle, Zoom APIs, or the Personal Information Portal). Access is provided directly via web browsers without a password mechanism for the lecturer, separated into a Lecturer View and a Student View.

### 2.2 User Classes
1. **Lecturer:** Initiates, manages, closes, and reopens attendance sessions via smartphone, displays the dynamic QR code to the class, captures and uploads classroom photos for verification, inspects the annotated head-count preview, manually edits attendance lists, exports Excel reports, manages live polls, views student feedback, generates lecture summaries, and runs comparative assignment reviews.
2. **Student:** Accesses the system via a smartphone web browser, completes a one-time registration using full name and email upon first entry to the application, scans the QR code to mark attendance, participates in live polls, submits comments/suggestions, and evaluates their code repository against the class database prior to submission.

### 2.3 Operating Environment
* **Client-Side:** Modern web browsers (Chrome, Safari, Edge) on smartphones (Android / iOS) for both lecturers and students, with desktop browser support for classroom screen projection.
* **Server-Side:** A runtime environment supporting a web server and HTTP/REST requests.

### 2.4 Constraints
* **Simplicity (KISS):** Lightweight local data persistence (SQLite database, avoiding complex enterprise database setups) and a minimalist, intuitive mobile-first user interface.
* **Out of Scope:** Proximity/location-based verification (GPS/Bluetooth), student-facing interactive bounding-box verification loops, and persistent video file storage on the server are excluded from this version.

### 2.5 Assumptions & Dependencies
* Active internet connectivity is available in the classroom for both the lecturer and students.
* The lecturer has a functioning smartphone to operate the interface and capture classroom photos.
* External APIs (LLM and GitHub) are operational and accessible during runtime.

---

## 3. Specific Requirements

### 3.1 Functional Requirements

#### Module 1: Attendance Registration & Verification
* **REQ-01 (Priority: High):** The system shall allow the lecturer to start a single active attendance session, display a dynamic QR code containing a unique token, and disable the option to open additional concurrent sessions while one is active.
* **REQ-02 (Priority: High):** The system shall automatically regenerate the QR code and its underlying token every 60 seconds while the session is active.
* **REQ-03 (Priority: High):** Upon a student's first access to the web application (whether navigating directly to the site URL or scanning a QR code), the system shall display a one-time registration screen requiring their **Full Name** and **Email address**, saving these credentials in local browser storage (`localStorage`) so all future visits and actions (scanning QR codes, voting in polls, submitting comments, or reviewing assignments) bypass the login screen automatically.
* **REQ-04 (Priority: High - Edge Case):** The system shall reject a check-in attempt and display a clear error message if the QR token has expired (more than 60 seconds have elapsed since generation) or if the session has been closed by the lecturer.
* **REQ-05 (Priority: High - Edge Case):** The system shall prevent duplicate check-ins within the same lecture session based on the **student's email address in the active session attendance list** (the dataset exported to Excel) rather than by IP address, ensuring that students manually added by the lecturer are also blocked from registering again via QR scan.
* **REQ-06 (Priority: High):** The system shall allow the lecturer to stop/close the active attendance session, locking it against further QR check-ins and prompting the lecturer to upload a classroom photo.
* **REQ-07 (Priority: High):** The system shall allow the lecturer to reopen a previously closed attendance session (provided no other session is active) to resume QR check-ins.
* **REQ-08 (Priority: High):** The system shall allow the lecturer to upload one or more classroom image files (JPG/PNG format), perform automated detection and counting of students present in the photo, and generate an annotated preview image with bounding boxes around detected students for the lecturer's visual verification.
* **REQ-09 (Priority: High):** The system shall display a clear numerical comparison on the lecturer's interface between the number of students registered in the session and the number of students detected in the classroom photo, alongside the bounding-box annotated preview image (visible exclusively on the lecturer's interface).
* **REQ-10 (Priority: High):** After closing a session, the system shall allow the lecturer to manually add (Full Name and Email) or remove entries from the session's attendance list prior to export.
* **REQ-11 (Priority: High):** The system shall allow the lecturer to export and download an attendance report as an Excel file (`.xlsx`) containing exactly two columns: **Full Name** and **Email** of registered students.

#### Module 2: Student Feedback & Comments
* **REQ-12 (Priority: Medium):** The system shall allow students to enter and submit text comments or suggestions through the student interface.
* **REQ-13 (Priority: Medium - Edge Case):** When network connectivity is unavailable on a student's device upon submission (Offline mode), the system shall cache the comment locally in the browser and automatically transmit it to the server once connectivity is restored.
* **REQ-14 (Priority: Medium):** The system shall display all received comments in a chronological list on the lecturer's interface.

#### Module 3: On-the-Spot Live Polls (KISS Polls)
* **REQ-15 (Priority: Medium):** The system shall allow the lecturer to create and publish multiple concurrent quick polls, each consisting of a question and 2 to 4 answer options.
* **REQ-16 (Priority: Medium):** The system shall display all open polls on the student interface and restrict each student to a single vote per poll.
* **REQ-17 (Priority: Medium):** The system shall update and display the vote distribution (count and percentage per option) on the lecturer's interface in real time, and allow the lecturer to close a poll to lock it against further votes.

#### Module 4: Lecture Recording Summary
* **REQ-18 (Priority: Medium):** The system shall allow the lecturer to input a URL link to a lecture recording (including a public Zoom cloud-recording share link) or upload a lecture video, audio, or transcript file (e.g., MP4/WebM, MP3, `.vtt`/`.srt`/`.txt`) and submit it for temporary processing (with immediate file deletion upon completion).
* **REQ-19 (Priority: Medium):** The system shall generate and display a structured textual summary outlining main lecture topics, key takeaways, and follow-up tasks using an LLM.
* **REQ-20 (Priority: Low - Edge Case):** If the submitted URL is invalid/inaccessible, the uploaded file format is unsupported, or the external AI service reaches its rate limit, the system shall display a clear, non-crashing error message to the user.

#### Module 5: Assignment Deep Review & Comparison
* **REQ-21 (Priority: High):** The system shall allow both students and lecturers to input a GitHub Repository URL of a student assignment.
* **REQ-22 (Priority: High):** The system shall retrieve relevant repository files (such as `README.md` and source code files), compare the submission against previously stored assignments in the system using an LLM, and store the evaluated summary in the repository database for future comparisons.
* **REQ-23 (Priority: High - Edge Case):** If the assignment database is empty at the time of evaluation (the first submission in the system), the system shall perform an independent quality analysis without cross-repository comparison and inform the user that no prior submissions exist for comparison.
* **REQ-24 (Priority: High):** The system shall present the user (student or lecturer) with a structured review report detailing strengths, relative weaknesses compared to peer submissions (e.g., missing setup instructions in `README.md`), and actionable recommendations for improvement prior to final submission.

---

### 3.2 External Interfaces
* **User Interface (UI):** A responsive, mobile-first web interface featuring a Lecturer View and a Student View.
* **Application Programming Interfaces (APIs):**
  * **Local Computer Vision Model (`YOLOX-s` via OpenCV DNN):** Executed on the server's CPU for automated classroom photo head-counting and bounding-box localization (`REQ-08`); requires no cloud API or API key.
  * **LLM & Speech-to-Text API (Groq: `openai/gpt-oss-120b`, `whisper-large-v3-turbo`):** Used for lecture recording transcription and structured summarization (`REQ-18`, `REQ-19`) and assignment comparison (`REQ-22`).
  * **GitHub REST API:** Used to fetch repository file trees and file contents from submitted GitHub URLs (`REQ-22`).

---

### 3.3 Non-Functional Requirements
* **NFR-01 (Performance - Polls):** Poll vote results shall update and render on the lecturer's screen in **under 2 seconds** from student submission.
* **NFR-02 (Performance - Image Processing):** Automated student head-counting and bounding-box preview generation from an uploaded classroom photo shall complete in **under 10 seconds**.
* **NFR-03 (Accuracy - Visual Detection):** The photo counting algorithm shall achieve at least **90% accuracy** relative to the visible students in the classroom image.
* **NFR-04 (Accuracy - Assignment Review):** The LLM comparative report shall identify substantive relative weaknesses in a repository with at least **90% accuracy**.
* **NFR-05 (Concurrency):** The system shall handle **50 concurrent check-in or poll voting requests** without crashing or losing data.
* **NFR-06 (Usability - KISS):** A registered student shall be able to complete an attendance check-in (scanning the QR code and confirming) in **under 10 seconds** without prior training.