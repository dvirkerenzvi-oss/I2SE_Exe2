# Scope of Work (SOW)

## 1. Objectives & Background

* **Business / Academic Problem:** Existing online teaching platforms do not provide a simple, fast, and LLM-ready solution for real-time classroom management and learning process monitoring.

* **Overall Goal:** Design and develop a responsive, intuitive, end-to-end web application (following the KISS principle) that connects lecturers and students in the classroom both in real time and asynchronously.

* **Key Objectives:**

  1. Streamline and automate the classroom attendance tracking process using cross-verification to prevent fraud, alongside generating structured Excel reports.

  2. Provide an immediate, frictionless communication channel for student feedback and live polls during lectures.

  3. Leverage Machine Learning and Large Language Models (ML/LLM) to extract actionable insights from lecture recordings and perform comparative reviews of student assignments.

## 2. Deliverables

The project will deliver the following concrete outputs:

1. **Software System (Web Application):** A fully functional end-to-end web application featuring two distinct user interfaces (a Lecturer View and a mobile-friendly Student View), built exclusively using free-tier tools and APIs.

2. **Code Repository (GitHub):** An organized, documented, and runnable source code repository, including a comprehensive `README.md` file with setup and execution instructions.

3. **Software Engineering & Specification Documentation:**

   * Scope of Work (SOW) Document.

   * Software Requirements Specification (SRS) Document.

   * Use Cases (Client Stories) Document.

   * System Architecture Documentation, including low-level Class Diagrams and Sequence Diagrams.

   * Technical Tools Evaluation Report and Testing Strategy Document.

4. **Live Classroom Demo:** A real-time demonstration of the working application in class on the delivery date.

## 3. Scope Boundaries (In and Out of Scope)

### In Scope:

* **Hybrid Attendance & Authentication System:**

  * Display of a dynamic QR code on the lecturer's interface that automatically refreshes every 60 seconds.

  * Student interface for scanning the QR code and completing a one-time registration via Full Name and Email address.

  * Mechanism for the lecturer to upload a classroom photo, perform automated head-counting, and provide a numerical comparison against the number of students who scanned the QR code.

  * Export of the attendance report to an Excel file (`.xlsx`) containing columns for Full Name and Email address.

* **Comments & Suggestions Channel:** An interface allowing students to submit comments and improvement suggestions in real time or offline, viewable by the lecturer.

* **On-the-Spot Polls (KISS Polls):** Creation of ad-hoc poll questions by the lecturer during class, voting via student smartphones, and live display of results.

* **Lecture Recording Summary (LLM Summary):** An interface allowing the lecturer to submit a lecture recording link or upload a temporary lecture video file to generate a structured summary using an LLM.

* **Assignment Deep Review & Comparison (LLM Deep Review):** An interface allowing students and lecturers to analyze student assignment repositories via an LLM, performing cross-repository comparisons against stored submissions to identify relative strengths and weaknesses.

### Out of Scope:

* **Proximity / Location-Based Verification (GPS / Bluetooth):** Restricting QR code scanning based on the student's physical proximity to the classroom (may be considered for future addition if development time permits).

* **Interactive Visual Verification (Human-in-the-Loop):** Overlaying bounding boxes around detected faces in the classroom photo and sharing the annotated image with students to manually report missed detections (may be considered for future addition if development time permits).

* **University Systems Integration:** Direct integration with official university platforms such as Moodle, the Personal Information Portal ("Meida Ishi"), or university Zoom account APIs (future Moodle integration is excluded from this phase).

* **Native Mobile Applications (iOS / Android):** Development of dedicated native apps for app stores (access will be exclusively via mobile web browsers).

* **Paid Services & Persistent Video Storage:** Usage of paid cloud services or paid LLM APIs, as well as persistent storage of video files on the application's server (uploaded video files are processed temporarily and deleted immediately after summarization).

* **Multi-Course & Complex Role Management:** Support for multiple courses/faculties or complex organizational permission hierarchies beyond the separation between Lecturer and Student roles.

## 4. Milestones & Timeline

| Phase | Milestone Description | Key Deliverable(s) | Target Date | 
| ----- | ----- | ----- | ----- | 
| **Phase 1** | Specification, Architecture & Documentation | GitHub Repository setup, SOW, SRS, Use Cases, Class/Sequence Diagrams, and Technical Tools Report | Nov 22, 2026 | 
| **Phase 2** | Core Attendance Module Development | Lecturer/Student UIs, dynamic QR code, one-time email registration, photo counting, and Excel export | Nov 23, 2026 | 
| **Phase 3** | Secondary Features & End-to-End Testing | Live polls, comments channel, lecture summary, assignment comparison, and test execution | Nov 24, 2026 | 
| **Phase 4** | Final Preparation & Live Demo | Deployment readiness, final assignment conclusion write-up, and live in-class presentation | Nov 25, 2026 | 

## 5. Acceptance Criteria

The system will be deemed complete and accepted upon meeting the following measurable criteria:

1. **Attendance Registration & Counting:**

   * Scanning an active QR code and completing registration registers the student successfully; expired QR codes (older than 60 seconds) are rejected.

   * The image recognition algorithm detects and counts attendees from the provided classroom reference photo with at least **90% accuracy**.

   * The system generates a valid, readable Excel file containing the full names and email addresses of attending students.

2. **Real-Time Polls:** Student votes are aggregated and displayed on the lecturer's screen in **under 2 seconds** from submission.

3. **Comments & Suggestions Channel:** Any comment submitted from the student interface appears on the lecturer's interface accurately without data loss.

4. **Lecture Recording Summary:** Upon submitting the lecture recording link or uploading a lecture video file, the system generates a coherent textual summary accurately reflecting the lecture content.

5. **Assignment Comparison (LLM Deep Review):** Given the sample assignment repositories provided in the course guidelines, the system produces a comparative report accurately identifying relative weaknesses in each repository (e.g., missing execution instructions in `README.md` compared to peers) with at least **90% accuracy** and without omitting critical gaps.

## 6. Assumptions, Constraints & Roles

* **Roles & Responsibilities:**

  * **Provider (Dvir Keren Zvi):** Solely responsible for system specification, architectural design, full-stack implementation, testing, and conducting the live classroom demo.

  * **Client (Course Lecturer):** Responsible for defining high-level requirements, supplying test datasets (classroom photos, sample assignment repositories, and sample Zoom summary), and evaluating the demo.

* **Assumptions & Dependencies:**

  * Stable internet connectivity is available in the classroom for both the lecturer and students during the live demo.

  * The lecturer has access to a functioning smartphone to operate the interface and capture classroom photos.

  * External free-tier APIs (such as LLM providers) remain operational and within rate limits during testing and the live presentation.

* **Constraints:** The entire solution must rely strictly on free-tier tools/APIs and be ready for live demonstration by November 25, 2026.