"""Generate the standard test project fixture for Butter validation suite.

Per Part 5 Section 2:
~40 files, 3 languages, deliberate mess: two similar files, one large file,
ground truth targets for validation tasks 1 to 4.
"""

from __future__ import annotations

from pathlib import Path


def populate_fixture_repo(target_dir: Path) -> list[Path]:
    target_dir.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []

    def write(rel_path: str, content: str) -> None:
        p = target_dir / rel_path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content.strip() + "\n", encoding="utf-8")
        created.append(p)

    # 1. Root documentation & configuration
    write(
        "README.md",
        """# Taskflow

Taskflow is a lightweight task orchestration API service designed to schedule,
route, and execute background tasks. It provides a clean REST interface for creating jobs,
managing worker pools, and receiving webhook triggers.
Built with Python, SQLite storage, and a vanilla JavaScript monitoring dashboard.
""",
    )

    write(
        "pyproject.toml",
        """[project]
name = "taskflow"
version = "0.1.0"
description = "Lightweight background task orchestration service"
dependencies = []
""",
    )

    write(
        "config.py",
        '''"""Taskflow application configuration and environment settings."""

# SQLite database path for persistent task storage
DATABASE_URL: str = "sqlite:///data/taskflow.db"

# HTTP server listening port
PORT: int = 8080

# Maximum request execution timeout in seconds
TIMEOUT_SECONDS: int = 30

# Number of retry attempts on transient network or storage failure
MAX_RETRIES: int = 3

# Whether verbose debug logging is enabled
DEBUG: bool = False

# Number of concurrent background worker execution threads
WORKER_THREADS: int = 4

# Logging verbosity level ("DEBUG", "INFO", "WARN", "ERROR")
LOG_LEVEL: str = "INFO"
''',
    )

    write(
        "utils.py",
        r'''"""Helper utility functions for string formatting and datetime parsing."""

import re
from datetime import datetime


def slugify(text: str) -> str:
    """Convert text to URL-friendly lowercase slug."""
    text = re.sub(r"[^\w\s-]", "", text).strip().lower()
    return re.sub(r"[-\s]+", "-", text)


def format_timestamp(dt: datetime | None = None) -> str:
    """Format datetime as ISO 8601 string."""
    dt = dt or datetime.utcnow()
    return dt.isoformat()


def truncate_string(s: str, max_chars: int = 50) -> str:
    """Truncate string with trailing ellipsis if exceeding limit."""
    if len(s) <= max_chars:
        return s
    return s[:max_chars] + "..."
''',
    )

    write(
        "calc.py",
        '''"""Basic metrics and calculation routines."""

def compute_total(items: list[float]) -> float:
    x = 0.0
    for val in items:
        x += val
    return x
''',
    )

    write(
        "validators.py",
        '''"""Input validation helpers."""

def validate_positive(num: int | float) -> bool:
    return num > 0
''',
    )

    # 2. Application Core (src/taskflow)
    write(
        "src/taskflow/__init__.py",
        '"""Taskflow package."""\n__version__ = "0.1.0"\n',
    )

    write(
        "src/taskflow/app.py",
        '''"""Main application initialization and endpoint routing."""

from taskflow.services.user_service import fetch_user


def get_current_user_profile(user_id: int):
    # Call site 1 for fetch_user
    user = fetch_user(user_id)
    return {"id": user_id, "username": user.get("name")}
''',
    )

    write(
        "src/taskflow/server.py",
        '''"""HTTP Server bootstrap routine."""

from config import DEBUG, PORT


def run_server():
    print(f"Starting Taskflow server on port {PORT} (debug={DEBUG})")
''',
    )

    write(
        "src/taskflow/router.py",
        '''"""URL dispatch routing."""

ROUTES = {
    "/tasks": "taskflow.handlers.tasks",
    "/auth": "taskflow.handlers.auth",
    "/health": "taskflow.handlers.health",
}
''',
    )

    # 3. Handlers (with handle_* functions)
    write(
        "src/taskflow/handlers/__init__.py",
        '"""Request handlers package."""\n',
    )

    write(
        "src/taskflow/handlers/tasks.py",
        '''"""Task creation and status handlers."""

from taskflow.services.user_service import fetch_user


def handle_task_create(payload: dict):
    # Call site 2 for fetch_user
    author = fetch_user(payload.get("user_id", 0))
    return {"status": "created", "author": author}


def handle_task_update(task_id: str, updates: dict):
    return {"task_id": task_id, "status": "updated"}
''',
    )

    write(
        "src/taskflow/handlers/auth.py",
        '''"""Authentication session handlers."""

from taskflow.services.user_service import fetch_user


def handle_login(creds: dict):
    # Call site 3 for fetch_user
    session_user = fetch_user(creds.get("user_id", 0))
    return {"token": "auth_token_xyz", "user": session_user}


def handle_logout(token: str):
    return {"status": "logged_out"}
''',
    )

    write(
        "src/taskflow/handlers/webhooks.py",
        '''"""External event webhook handlers."""

from taskflow.services.user_service import fetch_user


def handle_webhook_event(event: dict):
    # Call site 4 for fetch_user
    sender = fetch_user(event.get("sender_id", 0))
    return {"handled": True, "sender": sender}
''',
    )

    write(
        "src/taskflow/handlers/health.py",
        '''"""Health check diagnostics handler."""


def handle_health_check():
    return {"status": "ok", "uptime": 1234}
''',
    )

    # 4. Models (Database schemas)
    write(
        "src/taskflow/models/__init__.py",
        '"""Database models."""\n',
    )

    write(
        "src/taskflow/models/user.py",
        '''"""User database entity."""


class User:
    """User database representation with primary key and credentials."""

    def __init__(self, id: int, name: str, email: str, password_hash: str):
        self.id = id
        self.name = name
        self.email = email
        self.password_hash = password_hash
''',
    )

    write(
        "src/taskflow/models/task.py",
        '''"""Task database entity."""


class Task:
    def __init__(self, id: str, title: str, status: str = "pending"):
        self.id = id
        self.title = title
        self.status = status
''',
    )

    # 5. Schemas (API serialization schemas - deliberate similar files)
    write(
        "src/taskflow/schemas/__init__.py",
        '"""API data schemas."""\n',
    )

    write(
        "src/taskflow/schemas/user.py",
        '''"""User API response serialization schema."""


class UserSchema:
    """User schema for JSON REST API payload (excludes password_hash)."""

    def __init__(self, id: int, name: str, email: str):
        self.id = id
        self.name = name
        self.email = email

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "email": self.email}
''',
    )

    write(
        "src/taskflow/schemas/task.py",
        '''"""Task API schema."""


class TaskSchema:
    def __init__(self, id: str, title: str, status: str):
        self.id = id
        self.title = title
        self.status = status
''',
    )

    # 6. Services (Service layer with call sites & decoys)
    write(
        "src/taskflow/services/__init__.py",
        '"""Domain services package."""\n',
    )

    write(
        "src/taskflow/services/user_service.py",
        '''"""User data access service."""


def fetch_user(user_id: int) -> dict:
    """Retrieve user dictionary by user identifier."""
    return {"id": user_id, "name": f"User_{user_id}", "email": f"user{user_id}@example.com"}


def fetch_user_profile(user_id: int) -> dict:
    """Decoy function for precision search tests."""
    return {"user_id": user_id, "bio": "Software developer", "badges": []}


def fetch_users_batch(ids: list[int]) -> list[dict]:
    """Another decoy function."""
    return [fetch_user(i) for i in ids]
''',
    )

    write(
        "src/taskflow/services/billing.py",
        '''"""Billing service."""

from taskflow.services.user_service import fetch_user


def charge_user_account(account_id: int, amount: float):
    # Call site 5 for fetch_user
    customer = fetch_user(account_id)
    return {"charged": amount, "customer_name": customer["name"]}
''',
    )

    write(
        "src/taskflow/services/notifier.py",
        '''"""Notification dispatching service."""

from taskflow.services.user_service import fetch_user_profile


def send_welcome_notification(user_id: int):
    # Decoy call site (calls fetch_user_profile, NOT fetch_user!)
    profile = fetch_user_profile(user_id)
    return {"sent_to": profile.get("user_id")}
''',
    )

    # 7. Database helpers
    write(
        "src/taskflow/db/__init__.py",
        '"""Database connection module."""\n',
    )

    write(
        "src/taskflow/db/connection.py",
        '''"""Database pool manager."""

def get_connection():
    return "sqlite3://mock_connection"
''',
    )

    write(
        "src/taskflow/db/migrations.py",
        '''"""Database schema migrations."""

def apply_migrations():
    pass
''',
    )

    # 8. Web Frontend (JS, HTML, CSS - 2nd language)
    write(
        "web/package.json",
        '''{
  "name": "taskflow-dashboard",
  "version": "1.0.0",
  "private": true
}
''',
    )

    write(
        "web/index.html",
        '''<!DOCTYPE html>
<html>
<head>
  <title>Taskflow Dashboard</title>
  <link rel="stylesheet" href="styles/main.css">
</head>
<body>
  <h1>Taskflow Monitor</h1>
  <div id="tasks-container"></div>
  <script src="app.js"></script>
</body>
</html>
''',
    )

    write(
        "web/app.js",
        '''// Dashboard entry point
console.log("Taskflow monitor loaded");

function refreshTasks() {
  fetch("/api/tasks")
    .then(r => r.json())
    .then(data => console.log(data));
}
''',
    )

    write(
        "web/components/task_card.js",
        '''// Task Card component
export function renderTaskCard(task) {
  return `<div class="card">${task.title}</div>`;
}
''',
    )

    write(
        "web/styles/main.css",
        '''body {
  font-family: sans-serif;
  margin: 20px;
  background-color: #f7f7f7;
}
.card {
  border: 1px solid #ccc;
  padding: 10px;
}
''',
    )

    # 9. Shell / SQL scripts (3rd language)
    write(
        "scripts/setup.sh",
        '''#!/usr/bin/env bash
set -e
echo "Setting up Taskflow environment..."
python -m pip install -e .
echo "Setup complete."
''',
    )

    write(
        "scripts/seed.py",
        '''"""Database seeding script."""

def seed():
    print("Seeding initial task data...")
''',
    )

    write(
        "scripts/schema.sql",
        '''-- Database tables for Taskflow
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  email TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  status TEXT DEFAULT 'pending'
);
''',
    )

    # 10. Tests inside fixture project
    write(
        "tests/test_tasks.py",
        '''"""Task handler tests."""

def test_task_creation():
    assert True
''',
    )

    write(
        "tests/test_auth.py",
        '''"""Auth handler tests."""

def test_login():
    assert True
''',
    )

    write(
        "tests/test_calc.py",
        '''"""Math tests."""

from calc import compute_total


def test_compute_total():
    assert compute_total([1.0, 2.0, 3.0]) == 6.0
''',
    )

    # 11. Large data file (for truncation and line range tests)
    large_lines = [
        (
            f"Event_{i:04d}: Task job_{i % 100:03d} transitioned to 'completed' "
            f"at timestamp 2026-11-29T12:00:{i % 60:02d}"
        )
        for i in range(1, 260)
    ]
    write("data/sample_large.txt", "\n".join(large_lines))

    return created


if __name__ == "__main__":
    repo_dir = Path(__file__).parent / "sample_repo"
    created_files = populate_fixture_repo(repo_dir)
    print(f"Created {len(created_files)} files in {repo_dir}")
