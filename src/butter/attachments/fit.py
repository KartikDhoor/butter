"""Fit-to-Context engine for attachments (Block 13D, Steps 27-33)."""

from __future__ import annotations

import hashlib
import json
import math
import re
import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from butter.agent.prompts import estimate_tokens
from butter.attachments.models import Attachment, wrap_attachment_content
from butter.attachments.store import AttachmentStore
from butter.core import Message

FitMode = Literal["inline", "outline+retrieval", "digest", "map-reduce"]
_TOKEN_RE = re.compile(r"[A-Za-z0-9_]{2,}")
_HEADING_RE = re.compile(
    r"^(?:#{1,6}\s+.+|\[page\s+\d+\].*|##\s+Sheet:.+|def\s+\w+.*|class\s+\w+.*)"
)


@dataclass(frozen=True)
class FitDecision:
    """Budget solver output for one or more attachments."""

    mode: FitMode
    attachment_budget_tokens: int
    content: str
    pinned_summary: str
    chunk_char_cap: int
    warnings: tuple[str, ...] = ()


def compute_attachment_budget(
    *,
    window_tokens: int,
    fixed_overhead_tokens: int,
    output_reserve_tokens: int,
    min_history_tokens: int = 600,
    memory_and_pinned_tokens: int = 0,
) -> int:
    """Compute available token budget for attachments from real budget numbers."""
    avail = (
        window_tokens
        - fixed_overhead_tokens
        - output_reserve_tokens
        - min_history_tokens
        - memory_and_pinned_tokens
    )
    return max(200, avail)


def choose_fit_mode(total_attachment_tokens: int, attachment_budget_tokens: int) -> FitMode:
    """Select the attachment fit strategy based on token ratio."""
    if total_attachment_tokens <= attachment_budget_tokens:
        return "inline"
    if total_attachment_tokens <= attachment_budget_tokens * 4:
        return "outline+retrieval"
    if total_attachment_tokens <= attachment_budget_tokens * 12:
        return "digest"
    return "map-reduce"


def extract_structure_outline(text_md: str, *, max_lines: int = 40) -> str:
    """Level 1 structure: headings, page titles, sheet names, and function/class headers."""
    picked: list[str] = []
    for ln in text_md.splitlines():
        s = ln.strip()
        if not s:
            continue
        if _HEADING_RE.match(s) or (s.startswith("| ") and len(picked) < max_lines):
            picked.append(s[:120])
            if len(picked) >= max_lines:
                break
    return "\n".join(picked)


def load_chunks(store: AttachmentStore, attachment_id: str) -> list[dict[str, Any]]:
    """Load chunk records from ``chunks.jsonl`` for an attachment."""
    p = store.workspace_root / ".butter" / "attachments" / attachment_id / "chunks.jsonl"
    if not p.is_file():
        return []
    out: list[dict[str, Any]] = []
    for ln in p.read_text(encoding="utf-8", errors="replace").splitlines():
        s = ln.strip()
        if not s:
            continue
        try:
            rec = json.loads(s)
            if isinstance(rec, dict):
                out.append(rec)
        except json.JSONDecodeError:
            continue
    return out


def bm25_search_chunks(
    chunks: list[dict[str, Any]],
    query: str,
    *,
    top_k: int = 4,
) -> list[dict[str, Any]]:
    """Pure-Python BM25 retrieval over attachment chunks."""
    if not chunks:
        return []
    q_terms = [t.lower() for t in _TOKEN_RE.findall(query)]
    if not q_terms:
        return chunks[:top_k]

    docs_tokens: list[list[str]] = [
        [t.lower() for t in _TOKEN_RE.findall(str(c.get("text", "")))] for c in chunks
    ]
    n_docs = len(docs_tokens)
    avgdl = sum(len(d) for d in docs_tokens) / max(1, n_docs)
    df: Counter[str] = Counter()
    for d in docs_tokens:
        df.update(set(d))

    k1 = 1.5
    b = 0.75
    scored: list[tuple[float, int, dict[str, Any]]] = []
    for idx, d in enumerate(docs_tokens):
        tf = Counter(d)
        dl = len(d)
        score = 0.0
        for term in q_terms:
            f = tf.get(term, 0)
            if f == 0:
                continue
            idf = math.log((n_docs - df[term] + 0.5) / (df[term] + 0.5) + 1.0)
            denom = f + k1 * (1.0 - b + b * (dl / max(1.0, avgdl)))
            score += idf * ((f * (k1 + 1.0)) / max(1e-9, denom))
        if score > 0.0:
            scored.append((score, -idx, chunks[idx]))

    if not scored:
        return chunks[:top_k]
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [item[2] for item in scored[:top_k]]


def map_reduce_digest(
    store: AttachmentStore,
    att: Attachment,
    chunks: list[dict[str, Any]],
    *,
    chat_fn: Callable[[list[Message]], str],
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
    max_chunk_chars: int = 2400,
) -> str:
    """Level 3 sequential ~120-token chunk digests with caching and tree reduction."""
    if not chunks:
        return store.read_digest(att.id) or ""

    cache_dir = store.workspace_root / ".butter" / "attachments" / att.id / "digest_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    digests: list[str] = []
    total = len(chunks)

    for idx, chunk in enumerate(chunks, start=1):
        if cancel_event is not None and cancel_event.is_set():
            break
        if on_progress is not None:
            on_progress(idx, total, f"digesting {idx}/{total}")
        raw_txt = str(chunk.get("text", ""))[:max_chunk_chars]
        c_hash = hashlib.sha256(raw_txt.encode("utf-8", errors="replace")).hexdigest()[:16]
        c_file = cache_dir / f"{c_hash}.txt"
        if c_file.is_file():
            digests.append(c_file.read_text(encoding="utf-8"))
            continue
        prompt = (
            f"Summarize chunk {chunk.get('id', idx)} in <= 100 words (facts/symbols only):\n"
            f"{raw_txt}"
        )
        summary = chat_fn([Message(role="user", content=prompt)]).strip()
        c_file.write_text(summary, encoding="utf-8")
        digests.append(f"[{chunk.get('id', idx)}] {summary}")

    combined = "\n".join(digests)
    # Tree reduction if combined digests exceed ~800 tokens
    if estimate_tokens(combined) > 800 and len(digests) > 3:
        if cancel_event is None or not cancel_event.is_set():
            red_prompt = (
                "Merge these chunk digests into one concise summary (<= 200 words), "
                "keeping key chunk ids:\n" + combined[:6000]
            )
            combined = chat_fn([Message(role="user", content=red_prompt)]).strip()

    header = f"Based on digests of {len(digests)} chunks, not exact text."
    return f"{header}\n\n{combined}".strip()


def format_pinned_attachments(
    items: list[tuple[Attachment, FitMode]],
    *,
    max_tokens: int = 150,
) -> str:
    """Render compact pinned attachment list (id, name, mode, tokens) <= 150 tokens."""
    if not items:
        return ""
    lines = ["Pinned attachments:"]
    for att, mode in items:
        cand = f"- {att.id} ({att.name}) [{mode}, ~{att.tokens_estimate} tok]"
        if estimate_tokens("\n".join([*lines, cand])) > max_tokens:
            lines.append("- ... (more attachments; use read_attachment)")
            break
        lines.append(cand)
    return "\n".join(lines)


def fit_attachments_to_context(
    store: AttachmentStore,
    attachments: list[Attachment],
    *,
    window_tokens: int,
    fixed_overhead_tokens: int,
    output_reserve_tokens: int,
    query: str = "",
    chat_fn: Callable[[list[Message]], str] | None = None,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
    force_mode: FitMode | None = None,
    chunk_char_cap: int | None = None,
) -> FitDecision:
    """Solve context budget and produce wrapped attachment context for the prompt."""
    budget = compute_attachment_budget(
        window_tokens=window_tokens,
        fixed_overhead_tokens=fixed_overhead_tokens,
        output_reserve_tokens=output_reserve_tokens,
    )
    total_tok = sum(max(1, a.tokens_estimate) for a in attachments)
    mode = force_mode or choose_fit_mode(total_tok, budget)
    cap = chunk_char_cap or (1500 if window_tokens <= 6144 else 3500)
    rendered_parts: list[str] = []
    pinned_pairs: list[tuple[Attachment, FitMode]] = []
    warnings: list[str] = []

    for att in attachments:
        pinned_pairs.append((att, mode))
        try:
            full_text = store.read_text(att.id)
        except FileNotFoundError:
            full_text = store.read_digest(att.id)

        if att.kind == "image":
            if not full_text.strip():
                full_text = "Image attached but no text could be read"
            else:
                full_text = (
                    f"[OCR text extracted from image '{att.name}'. "
                    "Use this text to answer the user's question about the image:]\n"
                    + full_text
                )

        if mode == "inline":
            wrapped = wrap_attachment_content(
                full_text, attachment_id=att.id, name=att.name, mode="exact"
            )
            rendered_parts.append(wrapped)
            continue

        # Level 1 structure always first
        struct = extract_structure_outline(full_text)
        chunks = load_chunks(store, att.id)

        if mode == "outline+retrieval":
            hits = bm25_search_chunks(chunks, query, top_k=3) if chunks else []
            snippets = [
                f"[chunk {h.get('id')}] {str(h.get('text', ''))[:cap]}" for h in hits
            ]
            body = "\n\n".join(p for p in (struct, *snippets) if p)
            if not body:
                body = full_text[:cap]
            rendered_parts.append(
                wrap_attachment_content(body, attachment_id=att.id, name=att.name, mode="digest")
            )
            continue

        # Level 3 digest / map-reduce
        if chat_fn is not None and chunks:
            digest_txt = map_reduce_digest(
                store,
                att,
                chunks,
                chat_fn=chat_fn,
                cancel_event=cancel_event,
                on_progress=on_progress,
                max_chunk_chars=cap,
            )
        else:
            digest_txt = (
                f"Based on digests of {len(chunks) or 1} chunks, not exact text.\n\n"
                + (struct or store.read_digest(att.id) or full_text[:cap])
            )
        rendered_parts.append(
            wrap_attachment_content(digest_txt, attachment_id=att.id, name=att.name, mode="digest")
        )

    return FitDecision(
        mode=mode,
        attachment_budget_tokens=budget,
        content="\n\n".join(rendered_parts),
        pinned_summary=format_pinned_attachments(pinned_pairs),
        chunk_char_cap=cap,
        warnings=tuple(warnings),
    )


def refit_on_context_error(
    store: AttachmentStore,
    attachments: list[Attachment],
    *,
    window_tokens: int,
    fixed_overhead_tokens: int,
    output_reserve_tokens: int,
    query: str = "",
    chat_fn: Callable[[list[Message]], str] | None = None,
    attempt: int = 1,
) -> FitDecision:
    """Drop one fit level and shrink chunk caps by 30% per retry (up to 3 attempts)."""
    ladder: list[FitMode] = ["inline", "outline+retrieval", "digest", "map-reduce"]
    budget = compute_attachment_budget(
        window_tokens=window_tokens,
        fixed_overhead_tokens=fixed_overhead_tokens,
        output_reserve_tokens=output_reserve_tokens,
    )
    base_mode = choose_fit_mode(sum(max(1, a.tokens_estimate) for a in attachments), budget)
    idx = min(len(ladder) - 1, ladder.index(base_mode) + max(1, attempt))
    base_cap = 1500 if window_tokens <= 6144 else 3500
    shrunk_cap = max(300, int(base_cap * (0.7 ** max(1, attempt))))
    return fit_attachments_to_context(
        store,
        attachments,
        window_tokens=window_tokens,
        fixed_overhead_tokens=fixed_overhead_tokens,
        output_reserve_tokens=output_reserve_tokens,
        query=query,
        chat_fn=chat_fn,
        force_mode=ladder[idx],
        chunk_char_cap=shrunk_cap,
    )
