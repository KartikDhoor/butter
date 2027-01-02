"""Attachment metadata model, token estimation, and untrusted wrapping (Block 13B)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from butter.agent.prompts import estimate_tokens
from butter.core import wrap_untrusted

AttachmentKind = Literal["text", "code", "pdf", "docx", "xlsx", "csv", "image", "other"]
AttachmentSource = Literal["picker", "drop", "paste", "cli", "path"]
AttachmentStatus = Literal["pending", "ready", "failed", "expired"]

_CODE_EXTS = frozenset(
    {
        ".py",
        ".pyi",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".c",
        ".h",
        ".cpp",
        ".hpp",
        ".cs",
        ".rb",
        ".php",
        ".swift",
        ".sh",
        ".bash",
        ".ps1",
        ".sql",
    }
)
_TEXT_EXTS = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".rst",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".xml",
        ".html",
        ".htm",
        ".log",
    }
)
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"})

_NATIVE_IMAGE_TOKEN_ESTIMATE: dict[str, int] = {
    "anthropic": 1600,
    "claude": 1600,
    "gemini": 258,
    "openai": 1105,
}


def short_attachment_id(sha256_hex: str) -> str:
    """Return a stable 12-character attachment id derived from content sha256."""
    return sha256_hex.strip().lower()[:12]


def infer_attachment_kind(name: str) -> AttachmentKind:
    """Infer an ``AttachmentKind`` from a filename or path."""
    ext = Path(name).suffix.lower()
    if ext == ".pdf":
        return "pdf"
    if ext == ".docx":
        return "docx"
    if ext == ".xlsx":
        return "xlsx"
    if ext in (".csv", ".tsv"):
        return "csv"
    if ext in _IMAGE_EXTS:
        return "image"
    if ext in _CODE_EXTS:
        return "code"
    if ext in _TEXT_EXTS:
        return "text"
    return "other"


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def estimate_attachment_tokens(
    text_md: str = "",
    *,
    kind: AttachmentKind = "text",
    mode: Literal["extract", "native"] = "extract",
    provider: str = "",
    pages: int = 0,
) -> int:
    """Estimate token cost for an attachment in extract or native mode."""
    if mode == "native":
        prov = provider.strip().lower()
        if kind == "image":
            return _NATIVE_IMAGE_TOKEN_ESTIMATE.get(prov, 1024)
        if kind == "pdf":
            page_est = max(1, pages) * 1500
            return max(estimate_tokens(text_md), page_est)
    return estimate_tokens(text_md)


def wrap_attachment_content(
    text: str,
    *,
    attachment_id: str,
    name: str,
    mode: Literal["digest", "exact"] = "exact",
) -> str:
    """Wrap extracted attachment text in UNTRUSTED_CONTENT markers."""
    safe_name = Path(name).name or "attachment"
    source = f"attachment:{attachment_id} ({safe_name}) [{mode}]"
    return wrap_untrusted(text, source=source, kind=f"attachment ({mode})")


@dataclass(frozen=True)
class Attachment:
    """Metadata for a stored workspace attachment."""

    id: str
    kind: AttachmentKind
    name: str
    source: AttachmentSource
    sha256: str
    bytes: int
    created_at: str
    status: AttachmentStatus = "pending"
    pages: int = 0
    tokens_estimate: int = 0
    extractor: str = ""
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Serialize attachment metadata to a JSON-compatible dictionary."""
        return {
            "id": self.id,
            "kind": self.kind,
            "name": self.name,
            "source": self.source,
            "sha256": self.sha256,
            "bytes": self.bytes,
            "created_at": self.created_at,
            "status": self.status,
            "pages": self.pages,
            "tokens_estimate": self.tokens_estimate,
            "extractor": self.extractor,
            "warnings": list(self.warnings),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Attachment:
        """Deserialize attachment metadata from a dictionary."""
        return cls(
            id=str(data["id"]),
            kind=data.get("kind", "other"),
            name=str(data["name"]),
            source=data.get("source", "path"),
            sha256=str(data["sha256"]),
            bytes=int(data["bytes"]),
            created_at=str(data["created_at"]),
            status=data.get("status", "pending"),
            pages=int(data.get("pages", 0)),
            tokens_estimate=int(data.get("tokens_estimate", 0)),
            extractor=str(data.get("extractor", "")),
            warnings=tuple(str(w) for w in data.get("warnings", ())),
        )
