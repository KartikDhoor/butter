"""Helper utility functions for string formatting and datetime parsing."""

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
