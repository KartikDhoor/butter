"""Helper utility functions for string formatting and datetime parsing."""

import re
from datetime import datetime


def slugify(text: str) -> str:
    text = re.sub(r"[^\w\s-]", "", text).strip().lower()
    return re.sub(r"[-\s]+", "-", text)


def format_timestamp(dt: datetime | None = None) -> str:
    dt = dt or datetime.utcnow()
    return dt.isoformat()


def truncate_string(s: str, max_chars: int = 50) -> str:
    if len(s) <= max_chars:
        return s
    return s[:max_chars] + "..."
