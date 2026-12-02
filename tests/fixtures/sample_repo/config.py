"""Taskflow application configuration and environment settings."""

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
