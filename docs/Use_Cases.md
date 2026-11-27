# Use Cases (Client Stories)

### UC-01: Start, Manage, and Close Attendance Session

* **Actor:** Lecturer

* **Preconditions:** The lecturer is connected to the management interface via browser, and no attendance session is currently active in the system.

* **Main Success Flow:**

  1. The lecturer clicks the "Start Attendance Session" button on the management interface.

  2. The system creates a single active attendance session, generates a unique security token, and displays a dynamic QR code on the screen.

  3. While the session remains open, the system automatically refreshes the security token and QR code image every 60 seconds and updates the registered student counter in real time.

  4. Upon concluding the check-in phase, the lecturer clicks the "Stop Session" button.

  5. The system locks the session against new check-ins and transitions the lecturer to the session summary and photo verification screen (UC-03).

* **Alternative Flows:**

  * *3a. Early Session Closure:* The lecturer clicks "Stop Session" before 60 seconds have elapsed since the last QR code refresh; the system immediately halts the refresh timer and invalidates the active token so no further check-ins can be submitted.

  * *5a. Reopening a Closed Session:* After closing the session, the lecturer clicks "Reopen Session" (available only when no other session is currently active); the system restores the session to an active state and displays a new dynamic QR code to allow additional student check-ins.

* **Postconditions:** The attendance session is closed and locked against automated check-ins, and the system is ready for photo verification, manual editing, and Excel export.

### UC-02: Student One-Time Registration and Attendance Check-In via QR Scan

* **Actor:** Student

* **Preconditions:** An active attendance session has been initiated by the lecturer (UC-01), and the student has a smartphone with a web browser and internet connectivity.

* **Main Success Flow:**

  1. The student scans the QR code displayed in class (or opens the student web application URL directly) in their mobile browser.

  2. The system detects that this is the student's first visit to the application and displays a one-time login/registration screen (Full Name and Email address).

  3. The student enters their full name and email address and clicks "Confirm".

  4. The system stores the identification details in the student's local browser storage (`localStorage`) for all future interactions (QR check-ins, polls, feedback, and assignment reviews), verifies that the attendance session is still open and the QR token has not expired (under 60 seconds), and records their attendance in the session.

  5. The system displays a confirmation message to the student: "Your attendance has been recorded successfully."

* **Alternative Flows:**

  * *2a. Returning Student (Recognized via Browser):* The system detects stored student credentials in local browser storage (`localStorage`), skips the login/registration screen completely (steps 2–3), and performs automatic validation and check-in immediately upon scanning.

  * *3a. Invalid Email Format:* The student enters a syntactically invalid email address; the system highlights the input field and prompts the user to correct it before submission.

  * *4a. Expired QR Token:* More than 60 seconds have passed since the QR code was generated; the system rejects the check-in and displays: "QR code expired. Please scan the new code on the screen."

  * *4b. Session Closed by Lecturer:* The lecturer stopped the session while the student was scanning or filling out the form; the system rejects the check-in and displays: "The attendance session has been closed by the lecturer."

  * *4c. Duplicate Check-In (Checked by Email in Session Attendance List):* The system checks the submitted email address against the session's current attendance list (the data source exported to Excel), rather than by IP address. If the email already exists in the list—whether the student previously checked in via QR scan or was manually added by the lecturer prior to reopening the session—the system blocks the duplicate entry and displays: "Your attendance has already been recorded for this lecture."

* **Postconditions:** The student's identity is persisted in their browser for future visits, their details (Full Name and Email) are added to the session's attendance list, and the total attendee counter is updated.

### UC-03: Photo-Based Attendance Verification, Manual Editing, and Excel Export

* **Actor:** Lecturer

* **Preconditions:** The lecturer has closed the attendance session (UC-01), is viewing the session summary screen, and has a smartphone with a camera.

* **Main Success Flow:**

  1. Following the on-screen prompt, the lecturer captures a photo of the classroom using their smartphone and uploads the image file (JPG/PNG).

  2. The system runs a local computer vision model (`YOLOX-s` person detection via OpenCV DNN on the server, without any cloud AI service) to detect and count the attendees in the photo.

  3. The system displays a clear numerical comparison between the number of students registered via QR code and the number of students detected in the photo, alongside the list of registered students.

  4. The lecturer clicks the "Export Attendance Report (Excel)" button.

  5. The system generates and downloads an `.xlsx` file to the lecturer's device containing two columns: Full Name and Email.

* **Alternative Flows:**

  * *1a. Unsupported File Format:* The lecturer uploads a file that is not a valid image; the system rejects the upload and displays an appropriate error message.

  * *3a. Count Discrepancy (Uploading an Additional Photo):* There is a mismatch between the QR check-in count and the photo detection count (e.g., due to occluded students); the lecturer uploads an additional photo from a different angle to recalculate the head count.

  * *3b. Manual Editing of the Attendance List:* The lecturer needs to add a student who was present in class but could not scan, or remove an erroneous entry; the lecturer manually adds (Full Name and Email) or deletes a student from the closed session's attendance list prior to export.

  * *4a. Empty Attendance List:* The lecturer clicks export when no students are registered in the session; the system exports a valid Excel file containing only the header row (`Full Name`, `Email`).

* **Postconditions:** The attendance list is verified and finalized, and a valid Excel report is saved to the lecturer's device.

### UC-04: Managing and Voting in On-the-Spot Live Polls (KISS Polls)

* **Actors:** Lecturer (Initiator), Student (Participant)

* **Preconditions:** Both the lecturer and students are connected to the web application in their browsers, and the student has completed the one-time identification (`localStorage` credentials present; if not, the student is prompted once upon entry).

* **Main Success Flow:**

  1. The lecturer enters a poll question along with 2 to 4 answer options and clicks "Publish Poll".

  2. The system adds the poll to the list of open polls and displays it directly on the student interfaces without requiring re-login.

  3. A student views the list of open polls, selects an answer for the desired poll, and clicks "Vote".

  4. The system records the vote using the student's stored email, prevents the same student from voting again on that poll, and updates the results chart on the lecturer's interface in under 2 seconds.

  5. Once responses are collected, the lecturer clicks "Close Poll", locking the poll against further submissions.

* **Alternative Flows:**

  * *1a. Opening Multiple Concurrent Polls:* The lecturer publishes a new poll while a previous poll is still open; the system keeps all open polls active simultaneously and displays the full list of active polls to students.

  * *1b. Invalid Poll Fields:* The lecturer attempts to publish a poll without a question, with fewer than 2 options, or with more than 4 options; the system blocks publication and prompts the lecturer to fix the fields.

  * *3a. Duplicate Vote Attempt:* A student attempts to vote again on a poll they have already answered; the system disables voting for that poll and displays their previously submitted choice.

  * *3b. Voting After Poll Closure:* A student attempts to submit a vote after the lecturer has closed the poll; the system rejects the vote and displays: "This poll has been closed."

* **Postconditions:** Student votes are recorded, the updated vote distribution is displayed in real time on the lecturer's screen, and the poll is locked upon closure.

### UC-05: Submitting Student Feedback and Suggestions (Real-Time & Offline)

* **Actor:** Student

* **Preconditions:** The student interface is open in the smartphone browser (following the one-time browser identification).

* **Main Success Flow:**

  1. The student types a comment or improvement suggestion into the designated text field and clicks "Submit Feedback".

  2. The system transmits the comment to the server and displays a confirmation message to the student.

  3. The system appends the comment to the chronological feedback list displayed on the lecturer's interface.

* **Alternative Flows:**

  * *1a. Empty Comment Submission:* The student clicks "Submit" without entering any text; the system ignores the action and prompts the user to enter content.

  * *2a. Network Disconnection (Offline Mode):* No active internet connection is available when the student clicks "Submit Feedback"; the system saves the comment in local browser storage (`localStorage`), notifies the student that the comment is queued for automatic delivery once connectivity is restored, and transmits it to the server as soon as the connection returns.

* **Postconditions:** The feedback is stored in the system and visible in the lecturer's chronological comments feed.

### UC-06: Generating Lecture Recording Summary via LLM

* **Actor:** Lecturer

* **Preconditions:** The lecturer is on the management interface, possesses a valid URL link to a lecture recording (e.g., a Zoom cloud-recording share link) or a local lecture video, audio, or transcript file (`.vtt`/`.srt`/`.txt`), and has active internet connectivity.

* **Main Success Flow:**

  1. The lecturer pastes a lecture recording URL or selects a local lecture video, audio, or transcript file and clicks "Summarize Lecture".

  2. The system obtains the lecture transcript — directly from a transcript file or the recording's transcript track, or by extracting the audio and transcribing it with a speech-to-text model — storing any uploaded or downloaded media only temporarily and deleting it immediately afterward, and sends the transcript to the LLM.

  3. The system displays a structured textual summary outlining main lecture topics, key takeaways, and follow-up tasks on the lecturer's screen.

* **Alternative Flows:**

  * *2a. Invalid or Inaccessible URL:* The submitted URL is malformed, private (e.g., a passcode-protected Zoom recording), or contains no readable content; the system halts processing and displays a clear error message suggesting that the lecturer upload the recording or its transcript file instead.

  * *2b. Unsupported Video Format or AI Quota Exceeded:* The uploaded file is not a valid video/audio format or the external LLM API quota is temporarily exhausted; the system deletes any temporary file, prevents a crash, and displays a clear error message.

* **Postconditions:** A clear, structured textual summary of the lecture is displayed on the lecturer's interface.

### UC-07: Code Assignment Evaluation and Class Comparison (LLM Deep Review)

* **Actor:** Student or Lecturer

* **Preconditions:** A public GitHub repository exists for the assignment being evaluated (and if accessed by a student, one-time browser identification is completed upon entry).

* **Main Success Flow:**

  1. The user pastes the GitHub repository URL into the input field and clicks "Analyze & Compare Assignment".

  2. The system fetches relevant repository files (such as `README.md` and source code files) via the GitHub API.

  3. The system sends the repository content to the LLM for cross-comparison against previously evaluated assignments stored in the system's database, and saves the new evaluation summary into the database.

  4. The system presents the user with a structured review report detailing strengths, relative weaknesses compared to peer submissions (e.g., missing setup/execution instructions), and actionable recommendations for improvement.

* **Alternative Flows:**

  * *2a. Non-Existent or Private GitHub Repository:* The entered URL is invalid or the repository is set to private; the system displays an error message asking the user to verify that the link is valid and public.

  * *3a. Empty Assignment Database (First Submission):* No prior submissions are stored in the system's database; the system performs an independent quality analysis of the repository, presents a general strengths-and-weaknesses report, and notes that no prior submissions exist for comparison.

* **Postconditions:** A detailed evaluation and comparison report is presented to the user, and the assignment summary is saved in the database for future comparisons.