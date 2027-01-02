"""Native image/PDF content-block builder for Claude and Gemini (Block 13J)."""

from __future__ import annotations

import base64
import mimetypes
from pathlib import Path
from typing import Any

from butter.attachments.models import Attachment, estimate_attachment_tokens
from butter.attachments.store import AttachmentStore


def _guess_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".pdf":
        return "application/pdf"
    if ext in (".jpg", ".jpeg"):
        return "image/jpeg"
    if ext == ".png":
        return "image/png"
    if ext == ".webp":
        return "image/webp"
    if ext == ".gif":
        return "image/gif"
    guessed, _ = mimetypes.guess_type(str(path))
    return guessed or "application/octet-stream"


def build_native_content_blocks(
    store: AttachmentStore,
    attachments: list[Attachment],
    *,
    provider: str,
    cost_confirm_token_threshold: int = 12000,
) -> tuple[list[dict[str, Any]], int, str | None]:
    """Build native image/PDF blocks for Claude/Gemini and return cost-confirm notice if large.

    Returns ``(blocks, estimated_tokens, confirm_notice_or_none)``.
    """
    prov = provider.strip().lower()
    if prov not in ("gemini", "anthropic", "claude"):
        return [], 0, None

    blocks: list[dict[str, Any]] = []
    total_tokens = 0
    for att in attachments:
        if att.kind not in ("image", "pdf"):
            continue
        orig = store.original_path(att.id)
        if orig is None or not orig.is_file():
            continue
        raw = orig.read_bytes()
        b64 = base64.b64encode(raw).decode("ascii")
        mime = _guess_mime(orig)
        est = estimate_attachment_tokens(
            kind=att.kind, mode="native", provider=prov, pages=att.pages
        )
        total_tokens += est
        if prov in ("anthropic", "claude"):
            src_type = "document" if att.kind == "pdf" else "image"
            blocks.append(
                {
                    "type": src_type,
                    "source": {"type": "base64", "media_type": mime, "data": b64},
                    "attachment_id": att.id,
                }
            )
        else:
            blocks.append(
                {
                    "inline_data": {"mime_type": mime, "data": b64},
                    "attachment_id": att.id,
                }
            )

    notice: str | None = None
    if total_tokens > cost_confirm_token_threshold:
        notice = (
            f"Native attachment payload is ~{total_tokens:,} tokens "
            f"(exceeds {cost_confirm_token_threshold:,} threshold); confirm before sending."
        )
    return blocks, total_tokens, notice
