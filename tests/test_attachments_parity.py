"""Tests for Block 13E: serve.py attachment upload/delete/prompt and CLI --attach."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from butter.attachments import AttachmentPolicyError
from butter.cli import build_agent, create_parser
from butter.core import UNTRUSTED_BEGIN, Message
from butter.providers.base import ChatResponse, Provider
from butter.serve import ServeState


class _DummyProvider(Provider):
    name = "ollama"
    model = "qwen2.5-coder:3b"

    def chat(self, *args, **kwargs):
        return ChatResponse(message=Message(role="assistant", content="ok"))


def test_serve_upload_list_prompt_and_delete(tmp_path: Path) -> None:
    import time

    from butter.attachments.store import AttachmentStore

    ag = build_agent(model="qwen2.5-coder:3b", provider=_DummyProvider(), workspace_path=tmp_path)
    state = ServeState(ag)

    b64 = base64.b64encode(b"def hello():\n    return 'world'\n").decode("ascii")
    uploaded = state.upload_attachment(name="hello.py", content_base64=b64, source="picker")
    assert uploaded["status"] == "processing"
    att_id = uploaded["id"]

    store = AttachmentStore(tmp_path)
    for _ in range(40):
        meta = store.load_meta(att_id)
        if meta is not None and meta.status == "ready":
            break
        time.sleep(0.05)

    listed = state.list_attachments()
    assert len(listed) == 1
    assert listed[0]["id"] == att_id
    assert listed[0]["status"] == "ready"

    full_prompt, warnings = state.prepare_prompt_with_attachments(
        "Explain hello", [{"id": att_id}]
    )
    assert warnings == []
    assert UNTRUSTED_BEGIN in full_prompt
    assert "def hello" in full_prompt
    assert "Pinned attachments:" in full_prompt

    # Sensitive file rejected by upload_attachment
    env_b64 = base64.b64encode(b"API_KEY=123").decode("ascii")
    with pytest.raises(AttachmentPolicyError):
        state.upload_attachment(name=".env", content_base64=env_b64, source="drop")

    assert state.delete_attachment(att_id) is True
    assert state.list_attachments() == []


def test_serve_upload_returns_fast_with_slow_extractor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    import butter.attachments.extractors as ext_mod

    done_ev = __import__("threading").Event()

    def _slow_extract(store, att_id, *, on_progress=None):
        time.sleep(0.5)
        done_ev.set()
        return store.load_meta(att_id)

    monkeypatch.setattr(ext_mod, "extract_attachment", _slow_extract)
    ag = build_agent(model="qwen2.5-coder:3b", provider=_DummyProvider(), workspace_path=tmp_path)
    state = ServeState(ag)

    b64 = base64.b64encode(b"hello slow").decode("ascii")
    t0 = time.perf_counter()
    res = state.upload_attachment(name="slow.txt", content_base64=b64, source="picker")
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.25
    assert res["status"] == "processing"
    assert done_ev.wait(timeout=2.0)


def test_cli_parser_attach_flag() -> None:
    args = create_parser().parse_args(["Summarize", "--attach-file", "a.txt", "b.pdf"])
    assert args.task == "Summarize"
    assert args.attach_files == ["a.txt", "b.pdf"]


def test_serve_http_upload_3mb_and_413_over_limit(tmp_path: Path) -> None:
    import json
    import urllib.error
    import urllib.request

    from butter.serve import create_serve_server

    ag = build_agent(model="qwen2.5-coder:3b", provider=_DummyProvider(), workspace_path=tmp_path)
    state = ServeState(ag)
    srv = create_serve_server(state, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    import threading

    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        # ~3 MB file (> 1 MB default JSON cap, well under 35 MB upload cap)
        raw_3mb = b"a" * (3 * 1024 * 1024)
        b64_3mb = base64.b64encode(raw_3mb).decode("ascii")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/attachments/upload",
            data=json.dumps(
                {"name": "big.txt", "content_base64": b64_3mb, "source": "picker"}
            ).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {state.token}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["ok"] is True

        # Over-limit (> 35 MB) -> HTTP 413 with clear message
        import http.client

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.putrequest("POST", "/attachments/upload")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Authorization", f"Bearer {state.token}")
        conn.putheader("Content-Length", "35000100")
        conn.endheaders()
        resp_big = conn.getresponse()
        assert resp_big.status == 413
        err_body = json.loads(resp_big.read().decode("utf-8"))
        assert "File too large, max 25 MB" in err_body["error"]
        conn.close()
    finally:
        srv.shutdown()
        srv.server_close()
