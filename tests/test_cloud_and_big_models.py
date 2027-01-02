"""Tests for Block 13J: capability table, native blocks, cloud golden payload, and switching."""

from __future__ import annotations

from pathlib import Path

from butter.agent.budget import serialize_tools_for_budget
from butter.agent.profiles import PROVIDER_CAPABILITY_TABLE, resolve_model_profile
from butter.agent.prompts import build_system_prompt
from butter.attachments import AttachmentStore
from butter.attachments.native import build_native_content_blocks
from butter.cli import build_agent
from butter.core import Message
from butter.providers.base import ChatResponse, Provider


class _MockProv(Provider):
    def __init__(self, name: str, model: str) -> None:
        self.name = name
        self.model = model

    def chat(self, *args, **kwargs):
        return ChatResponse(message=Message(role="assistant", content="ok"))


def test_capability_table_and_native_blocks(tmp_path: Path) -> None:
    assert "gemini" in PROVIDER_CAPABILITY_TABLE
    assert "anthropic" in PROVIDER_CAPABILITY_TABLE
    assert "deepseek" in PROVIDER_CAPABILITY_TABLE

    p_gem = resolve_model_profile("gemini", "gemini-2.5-flash")
    assert p_gem.attachment_mode == "native"
    assert p_gem.supports_pdf is True
    assert p_gem.supports_native_search is True

    p_ds = resolve_model_profile("deepseek", "deepseek-chat")
    assert p_ds.attachment_mode == "extract"
    assert p_ds.supports_images is False
    assert p_ds.supports_prompt_cache is True

    store = AttachmentStore(tmp_path)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde"
    )
    att = store.add_bytes(name="tiny.png", raw_bytes=png_bytes, source="paste")

    blocks_claude, tok_c, notice_c = build_native_content_blocks(
        store, [att], provider="anthropic", cost_confirm_token_threshold=100
    )
    assert len(blocks_claude) == 1
    assert blocks_claude[0]["type"] == "image"
    assert tok_c == 1600
    assert notice_c is not None and "confirm" in notice_c

    blocks_gem, tok_g, _ = build_native_content_blocks(
        store, [att], provider="gemini", cost_confirm_token_threshold=1000
    )
    assert len(blocks_gem) == 1
    assert "inline_data" in blocks_gem[0]
    assert tok_g == 258

    # DeepSeek does not emit native blocks
    blocks_ds, _, _ = build_native_content_blocks(store, [att], provider="deepseek")
    assert blocks_ds == []


def test_cloud_golden_payload_and_mid_session_switch(tmp_path: Path) -> None:
    ag_cloud = build_agent(
        model="gemini-2.5-flash",
        provider_name="gemini",
        provider=_MockProv("gemini", "gemini-2.5-flash"),
        workspace_path=tmp_path,
    )
    sys_p = ag_cloud.build_system_prompt("")
    expected_base = build_system_prompt(
        workspace_root=ag_cloud.workspace_root,
        tools=ag_cloud._visible_tools(""),
        short_tool_descriptions=ag_cloud.config.short_descriptions,
        lean=False,
    )
    assert sys_p.startswith(expected_base)
    tools_json = serialize_tools_for_budget(
        ag_cloud._visible_tools(""), compact=ag_cloud.config.short_descriptions
    )
    assert "read_attachment" not in tools_json

    # Mid-session switch 3B -> Claude -> 3B profile resolution
    p3b = resolve_model_profile("ollama", "qwen2.5-coder:3b", num_ctx=6144)
    pcl = resolve_model_profile("anthropic", "claude-sonnet-4")
    assert p3b.effective_window_tokens == 6144
    assert pcl.effective_window_tokens >= 8192
    assert p3b.attachment_mode == "extract"
    assert pcl.attachment_mode == "native"
