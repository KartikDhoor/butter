"""Markdown chunker with stable heading/page/function boundaries (Block 13C, Step 24)."""

from __future__ import annotations

import re
from typing import Any

from butter.agent.prompts import estimate_tokens

_PAGE_RE = re.compile(r"^\[page\s+(\d+)\]\s*$", re.IGNORECASE)
_BOUNDARY_RE = re.compile(
    r"^(?:#{1,6}\s+\S|def\s+\w+|async\s+def\s+\w+|class\s+\w+|\[page\s+\d+\])"
)


def chunk_markdown(
    text_md: str,
    *,
    attachment_id: str = "",
    target_tokens: int = 400,
    max_tokens: int = 500,
    overlap_tokens: int = 40,
) -> list[dict[str, Any]]:
    """Split normalized markdown into 300-500 token chunks with 40-token overlap."""
    if not text_md.strip():
        return []

    lines = text_md.splitlines()
    # First split into logical sections by headings, [page N], or top-level defs
    sections: list[tuple[int, int, int, str, list[str]]] = []
    cur_page = 1
    cur_heading = ""
    cur_start = 1
    buf: list[str] = []

    for idx, line in enumerate(lines, start=1):
        pm = _PAGE_RE.match(line.strip())
        if pm:
            if buf:
                sections.append((cur_page, cur_start, idx - 1, cur_heading, buf))
                buf = []
                cur_start = idx
            cur_page = int(pm.group(1))
            cur_heading = f"page {cur_page}"
            buf.append(line)
            continue
        if _BOUNDARY_RE.match(line.strip()) and buf and estimate_tokens("\n".join(buf)) >= 120:
            sections.append((cur_page, cur_start, idx - 1, cur_heading, buf))
            buf = [line]
            cur_start = idx
            cur_heading = line.strip()[:80]
            continue
        if not cur_heading and line.strip().startswith("#"):
            cur_heading = line.strip()[:80]
        buf.append(line)

    if buf:
        sections.append((cur_page, cur_start, len(lines), cur_heading, buf))

    # Pack sections into chunks within [target_tokens, max_tokens]
    chunks: list[dict[str, Any]] = []
    cur_lines: list[str] = []
    chunk_page = 1
    chunk_start = 1
    chunk_end = 1
    chunk_heading = ""

    def _flush() -> None:
        if not cur_lines:
            return
        body = "\n".join(cur_lines).strip()
        if not body:
            return
        c_idx = len(chunks)
        cid = f"{attachment_id}:c{c_idx}" if attachment_id else f"c{c_idx}"
        chunks.append(
            {
                "id": cid,
                "index": c_idx,
                "page": chunk_page,
                "line_start": chunk_start,
                "line_end": chunk_end,
                "heading": chunk_heading,
                "tokens": estimate_tokens(body),
                "text": body,
            }
        )

    for sec_page, sec_start, sec_end, sec_heading, sec_lines in sections:
        sec_text = "\n".join(sec_lines)
        sec_tok = estimate_tokens(sec_text)
        if sec_tok > max_tokens:
            # Split oversized section by line slices
            _flush()
            cur_lines = []
            sub_start = sec_start
            sub_buf: list[str] = []
            for offset, ln in enumerate(sec_lines):
                ln_no = sec_start + offset
                candidate = "\n".join([*sub_buf, ln])
                if sub_buf and estimate_tokens(candidate) > max_tokens:
                    chunk_page = sec_page
                    chunk_start = sub_start
                    chunk_end = ln_no - 1
                    chunk_heading = sec_heading
                    cur_lines = sub_buf
                    _flush()
                    # Overlap tail lines up to overlap_tokens
                    overlap: list[str] = []
                    for tail_ln in reversed(sub_buf):
                        cand_ov = "\n".join([tail_ln, *overlap])
                        if estimate_tokens(cand_ov) > overlap_tokens:
                            break
                        overlap.insert(0, tail_ln)
                    sub_buf = [*overlap, ln]
                    sub_start = max(sec_start, ln_no - len(overlap))
                else:
                    sub_buf.append(ln)
            if sub_buf:
                chunk_page = sec_page
                chunk_start = sub_start
                chunk_end = sec_end
                chunk_heading = sec_heading
                cur_lines = sub_buf
                _flush()
                cur_lines = []
            continue

        joined = "\n".join([*cur_lines, *sec_lines]) if cur_lines else sec_text
        if cur_lines and estimate_tokens(joined) > max_tokens:
            _flush()
            overlap_tail: list[str] = []
            for tail_ln in reversed(cur_lines):
                cand_ov = "\n".join([tail_ln, *overlap_tail])
                if estimate_tokens(cand_ov) > overlap_tokens:
                    break
                overlap_tail.insert(0, tail_ln)
            cur_lines = [*overlap_tail, *sec_lines]
            chunk_page = sec_page
            chunk_start = max(1, sec_start - len(overlap_tail))
            chunk_end = sec_end
            chunk_heading = sec_heading
        else:
            if not cur_lines:
                chunk_page = sec_page
                chunk_start = sec_start
                chunk_heading = sec_heading
            cur_lines.extend(sec_lines)
            chunk_end = sec_end
            if estimate_tokens("\n".join(cur_lines)) >= target_tokens:
                _flush()
                cur_lines = []

    _flush()
    return chunks
