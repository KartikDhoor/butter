"""`read_attachment` tool for BM25/chunk/range reading of stored attachments (Block 13D)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from butter.attachments.fit import bm25_search_chunks, load_chunks
from butter.attachments.models import wrap_attachment_content
from butter.attachments.store import AttachmentStore
from butter.core import Risk, ToolResult
from butter.tools.base import Tool


class ReadAttachmentTool(Tool):
    """Read an attached document by chunk id, line range, or BM25 search query."""

    name = "read_attachment"
    description = (
        "Read an attached document from the workspace attachment store by attachment id, "
        "optional chunk index/id, line range (start_line, end_line), or BM25 search query."
    )
    description_short = "Read an attachment by id, chunk, line range, or query."
    risk = Risk.READ
    max_output_chars = 3000
    untrusted_output = False  # Already wrapped with attachment UNTRUSTED_CONTENT markers
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "Attachment id (e.g. a1b2c3d4e5f6)."},
            "chunk": {"type": "string", "description": "Optional chunk id or index (e.g. c0)."},
            "query": {"type": "string", "description": "Optional BM25 search query."},
            "start_line": {"type": "integer", "description": "Optional 1-based start line."},
            "end_line": {"type": "integer", "description": "Optional 1-based end line."},
        },
        "required": ["id"],
        "additionalProperties": False,
    }

    def __init__(self, workspace_root: str | Path, *, max_chars: int = 1500) -> None:
        self.store = AttachmentStore(workspace_root)
        self.max_output_chars = max(400, max_chars)

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        att_id = str(args.get("id") or "").strip().lower()
        if not att_id:
            return ToolResult(ok=False, output="Attachment id is required.")
        meta = self.store.load_meta(att_id)
        if meta is None:
            return ToolResult(ok=False, output=f"Attachment '{att_id}' not found.")

        chunks = load_chunks(self.store, att_id)
        chunk_arg = str(args.get("chunk") or "").strip()
        query_arg = str(args.get("query") or "").strip()
        start_line = args.get("start_line")
        end_line = args.get("end_line")

        if chunk_arg and chunks:
            match = next(
                (
                    c
                    for c in chunks
                    if str(c.get("id", "")) == chunk_arg
                    or str(c.get("index", "")) == chunk_arg
                    or f"c{c.get('index', '')}" == chunk_arg
                ),
                None,
            )
            if match is None:
                return ToolResult(
                    ok=False,
                    output=f"Chunk '{chunk_arg}' not found in attachment '{att_id}'.",
                )
            chunk_txt = str(match.get("text", ""))[: self.max_output_chars]
            body = f"[chunk {match.get('id')}]\n{chunk_txt}"
            wrapped = wrap_attachment_content(
                body, attachment_id=meta.id, name=meta.name, mode="exact"
            )
            return ToolResult(ok=True, output=wrapped)

        if query_arg and chunks:
            hits = bm25_search_chunks(chunks, query_arg, top_k=3)
            per_hit = max(300, self.max_output_chars // max(1, len(hits)))
            parts = [f"[chunk {h.get('id')}]\n{str(h.get('text', ''))[:per_hit]}" for h in hits]
            wrapped = wrap_attachment_content(
                "\n\n".join(parts),
                attachment_id=meta.id,
                name=meta.name,
                mode="digest",
            )
            return ToolResult(ok=True, output=wrapped)

        try:
            full_text = self.store.read_text(att_id)
        except FileNotFoundError:
            full_text = self.store.read_digest(att_id)

        if start_line is not None or end_line is not None:
            lines = full_text.splitlines()
            s_idx = max(1, int(start_line or 1))
            e_idx = min(len(lines), int(end_line or len(lines)))
            sliced = "\n".join(lines[s_idx - 1 : e_idx])[: self.max_output_chars]
            wrapped = wrap_attachment_content(
                f"[lines {s_idx}-{e_idx}]\n{sliced}",
                attachment_id=meta.id,
                name=meta.name,
                mode="exact",
            )
            return ToolResult(ok=True, output=wrapped)

        truncated = full_text[: self.max_output_chars]
        wrapped = wrap_attachment_content(
            truncated, attachment_id=meta.id, name=meta.name, mode="exact"
        )
        return ToolResult(ok=True, output=wrapped)
