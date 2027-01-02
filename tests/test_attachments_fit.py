"""Tests for Block 13D: Fit-to-Context engine, BM25, read_attachment, map-reduce, and refit."""

from __future__ import annotations

import threading
from pathlib import Path

from butter.agent.budget import _format_middle_transcript
from butter.attachments import (
    AttachmentStore,
    bm25_search_chunks,
    extract_attachment,
    fit_attachments_to_context,
    refit_on_context_error,
)
from butter.core import UNTRUSTED_BEGIN, Message
from butter.tools.read_attachment import ReadAttachmentTool


def test_fit_small_window_vs_cloud_and_bm25_tool(tmp_path: Path) -> None:
    # Create a large document (~30 KB, ~8500 tokens)
    sections = [
        f"# Section {i}\n" + ("alpha beta gamma " * 60)
        for i in range(1, 16)
    ]
    sections[7] = "# Section 8\nUNIQUE_OAUTH_REFRESH_TOKEN_BUG details here.\n" + ("x " * 100)
    big_doc = tmp_path / "spec.md"
    big_doc.write_text("\n".join(sections), encoding="utf-8")

    store = AttachmentStore(tmp_path)
    att = store.add_file(big_doc, source="path")
    ready = extract_attachment(store, att.id)

    # Small window (6144) -> should NOT inline ~8500 tokens; picks outline+retrieval or digest
    small_dec = fit_attachments_to_context(
        store,
        [ready],
        window_tokens=6144,
        fixed_overhead_tokens=1180,
        output_reserve_tokens=922,
        query="UNIQUE_OAUTH_REFRESH_TOKEN_BUG",
    )
    assert small_dec.mode in ("outline+retrieval", "digest", "map-reduce")
    assert UNTRUSTED_BEGIN in small_dec.content
    assert "UNIQUE_OAUTH_REFRESH_TOKEN_BUG" in small_dec.content
    assert ready.id in small_dec.pinned_summary

    # Large cloud window (131072) -> inlines exact content
    cloud_dec = fit_attachments_to_context(
        store,
        [ready],
        window_tokens=131072,
        fixed_overhead_tokens=2000,
        output_reserve_tokens=4096,
        query="anything",
    )
    assert cloud_dec.mode == "inline"
    assert "[exact]" in cloud_dec.content

    # ReadAttachmentTool query + chunk + line range
    tool = ReadAttachmentTool(tmp_path, max_chars=1500)
    r_query = tool.execute({"id": ready.id, "query": "UNIQUE_OAUTH_REFRESH_TOKEN_BUG"})
    assert r_query.ok is True
    assert "UNIQUE_OAUTH_REFRESH_TOKEN_BUG" in r_query.output

    r_chunk = tool.execute({"id": ready.id, "chunk": "c0"})
    assert r_chunk.ok is True
    assert f"[chunk {ready.id}:c0]" in r_chunk.output

    r_lines = tool.execute({"id": ready.id, "start_line": 1, "end_line": 3})
    assert r_lines.ok is True
    assert "[lines 1-3]" in r_lines.output


def test_map_reduce_digest_caching_cancel_and_refit(tmp_path: Path) -> None:
    # 200-page / many-chunk simulation (~60 KB)
    big_txt = "\n".join(
        [
            f"[page {i}]\nContent on page {i} about module_{i}.\n" + ("data " * 45)
            for i in range(1, 80)
        ]
    )
    doc = tmp_path / "manual.txt"
    doc.write_text(big_txt, encoding="utf-8")

    store = AttachmentStore(tmp_path)
    att = store.add_file(doc, source="path")
    ready = extract_attachment(store, att.id)

    calls: list[str] = []
    progress_events: list[tuple[int, int, str]] = []

    def _fake_chat(msgs: list[Message]) -> str:
        calls.append(msgs[0].content[:40])
        return "Digest summary of chunk."

    dec = fit_attachments_to_context(
        store,
        [ready],
        window_tokens=6144,
        fixed_overhead_tokens=1180,
        output_reserve_tokens=922,
        chat_fn=_fake_chat,
        on_progress=lambda d, t, m: progress_events.append((d, t, m)),
        force_mode="map-reduce",
    )
    assert "Based on digests of" in dec.content
    assert progress_events

    # Second call uses cached chunk digests (no new chat_fn calls for chunks)
    prev_calls = len(calls)
    fit_attachments_to_context(
        store,
        [ready],
        window_tokens=6144,
        fixed_overhead_tokens=1180,
        output_reserve_tokens=922,
        chat_fn=_fake_chat,
        force_mode="map-reduce",
    )
    assert len(calls) == prev_calls

    # Cancel event stops mid-way
    ev = threading.Event()
    ev.set()
    dec_cancelled = fit_attachments_to_context(
        store,
        [ready],
        window_tokens=6144,
        fixed_overhead_tokens=1180,
        output_reserve_tokens=922,
        chat_fn=_fake_chat,
        cancel_event=ev,
        force_mode="map-reduce",
    )
    assert "Based on digests of 0 chunks" in dec_cancelled.content

    # Refit drops level and shrinks chunk cap by 30%
    refitted = refit_on_context_error(
        store,
        [ready],
        window_tokens=6144,
        fixed_overhead_tokens=1180,
        output_reserve_tokens=922,
        attempt=1,
    )
    assert refitted.chunk_char_cap == int(1500 * 0.7)


def test_compaction_omits_attachment_body_and_bm25_ranks() -> None:
    middle = [
        Message(role="user", content="HUGE ATTACHMENT BODY", meta={"attachment": True}),
        Message(role="user", content="Normal question"),
    ]
    summary_in = _format_middle_transcript(middle)
    assert "HUGE ATTACHMENT BODY" not in summary_in
    assert "attachment content omitted" in summary_in

    chunks = [
        {"id": "c0", "text": "unrelated intro words"},
        {"id": "c1", "text": "database connection pool timeout retry logic"},
    ]
    hits = bm25_search_chunks(chunks, "database timeout", top_k=1)
    assert hits[0]["id"] == "c1"
