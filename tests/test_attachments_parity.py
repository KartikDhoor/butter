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
    ag = build_agent(model="qwen2.5-coder:3b", provider=_DummyProvider(), workspace_path=tmp_path)
    state = ServeState(ag)

    b64 = base64.b64encode(b"def hello():\n    return 'world'\n").decode("ascii")
    uploaded = state.upload_attachment(name="hello.py", content_base64=b64, source="picker")
    assert uploaded["status"] == "ready"
    att_id = uploaded["id"]

    listed = state.list_attachments()
    assert len(listed) == 1
    assert listed[0]["id"] == att_id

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


def test_cli_parser_attach_flag() -> None:
    args = create_parser().parse_args(["Summarize", "--attach-file", "a.txt", "b.pdf"])
    assert args.task == "Summarize"
    assert args.attach_files == ["a.txt", "b.pdf"]
