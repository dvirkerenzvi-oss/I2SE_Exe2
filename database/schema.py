"""SQLite schema for the Classroom Assistant (ARCHITECTURE.md §3 — 7 tables)."""

SCHEMA_STATEMENTS: tuple[str, ...] = (
    # 1. Attendance sessions (single OPEN session enforced by AttendanceService, REQ-01)
    """
    CREATE TABLE IF NOT EXISTS sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        status TEXT NOT NULL CHECK (status IN ('OPEN', 'CLOSED')),
        photo_detected_count INTEGER DEFAULT NULL,
        created_at TEXT NOT NULL
    )
    """,
    # 2. Attendance records (duplicate prevention by email per session, REQ-05)
    """
    CREATE TABLE IF NOT EXISTS attendance_records (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id INTEGER NOT NULL,
        full_name TEXT NOT NULL,
        email TEXT NOT NULL,
        checked_in_at TEXT NOT NULL,
        UNIQUE (session_id, email),
        FOREIGN KEY (session_id) REFERENCES sessions (id)
    )
    """,
    # 3. Live polls (REQ-15)
    """
    CREATE TABLE IF NOT EXISTS polls (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        question TEXT NOT NULL,
        is_open INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL
    )
    """,
    # 4. Poll answer options with aggregated vote counters (REQ-17)
    """
    CREATE TABLE IF NOT EXISTS poll_options (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        poll_id INTEGER NOT NULL,
        text TEXT NOT NULL,
        vote_count INTEGER NOT NULL DEFAULT 0,
        FOREIGN KEY (poll_id) REFERENCES polls (id)
    )
    """,
    # 5. Poll votes (single vote per student email per poll, REQ-16)
    """
    CREATE TABLE IF NOT EXISTS poll_votes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        poll_id INTEGER NOT NULL,
        voter_email TEXT NOT NULL,
        UNIQUE (poll_id, voter_email)
    )
    """,
    # 6. Student feedback comments (REQ-12, REQ-14)
    """
    CREATE TABLE IF NOT EXISTS comments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        content TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    # 7. Stored assignment evaluations for cross-repository comparison (REQ-22)
    """
    CREATE TABLE IF NOT EXISTS assignment_reviews (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        repo_url TEXT NOT NULL,
        summary_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
)

TABLE_NAMES: tuple[str, ...] = (
    "sessions",
    "attendance_records",
    "polls",
    "poll_options",
    "poll_votes",
    "comments",
    "assignment_reviews",
)
