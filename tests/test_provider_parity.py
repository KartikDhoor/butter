"""Tests for Gemini free-tier integration and provider parity (Session 3.11)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from openai import BadRequestError

from butter import cli as cli_mod
from butter.agent.budget import build_prompt_messages, compact_messages
from butter.agent.loop import Agent
from butter.cli import build_agent
from butter.core import Message, ToolCall
from butter.providers import (
    GEMINI_BASE_URL,
    GEMINI_DEFAULT_MODEL,
    FakeProvider,
    OllamaProvider,
    OpenAICompatProvider,
    ProviderError,
    default_base_url,
    default_model,
    is_openai_compat_provider,
    key_env_var,
    requires_api_key,
)
from butter.session.store import SessionStore
from tests.fixtures.generate_sample_repo import populate_fixture_repo
from tests.validation.runner import ValidationRunner
from tests.validation.tasks import VALIDATION_TASKS

PLANTED_GEMINI_KEY = "gemini-planted-secret-777111"


def test_cloud_provider_defaults_and_helpers() -> None:
    """Provider helper functions expose Gemini defaults and fallbacks."""
    assert default_base_url("gemini") == GEMINI_BASE_URL
    assert default_model("gemini") == GEMINI_DEFAULT_MODEL
    assert default_base_url("openai") is None
    assert default_model("ollama") is None
    assert is_openai_compat_provider("GEMINI") is True
    assert is_openai_compat_provider("ollama") is False
    assert requires_api_key("gemini") is True
    assert requires_api_key("openai") is False
    assert key_env_var("gemini") == "GEMINI_API_KEY"
    assert key_env_var("unknown-cloud") == "UNKNOWN_CLOUD_API_KEY"


class _FakeStreamClient:
    """Minimal OpenAI-compatible streaming client for Gemini CLI tests."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._turn = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        self._turn += 1
        if self._turn == 1:
            chunks = [
                SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(
                                content=None,
                                tool_calls=[
                                    SimpleNamespace(
                                        index=0,
                                        id="call_1",
                                        function=SimpleNamespace(
                                            name="read_file",
                                            arguments=json.dumps(
                                                {"path": f"{PLANTED_GEMINI_KEY}.txt"}
                                            ),
                                        ),
                                    )
                                ],
                            ),
                            finish_reason="tool_calls",
                        )
                    ],
                    usage=None,
                )
            ]
        else:
            chunks = [
                SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(content="done", tool_calls=None),
                            finish_reason="stop",
                        )
                    ],
                    usage=SimpleNamespace(prompt_tokens=10, completion_tokens=1, total_tokens=11),
                )
            ]
        return iter(chunks)


def _install_fake_openai(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[dict[str, Any]], list[_FakeStreamClient]]:
    """Patch OpenAICompatProvider's OpenAI constructor and capture clients."""
    import butter.providers.openai_compat as oc

    captured: list[dict[str, Any]] = []
    clients: list[_FakeStreamClient] = []

    def _factory(**kwargs: Any) -> _FakeStreamClient:
        captured.append(kwargs)
        client = _FakeStreamClient()
        clients.append(client)
        return client

    monkeypatch.setattr(oc, "OpenAI", _factory)
    return captured, clients


def _grep_logs(workspace: Path, needle: str) -> bool:
    log_dir = workspace / ".butter" / "log"
    for path in log_dir.glob("*"):
        if path.is_file() and needle in path.read_text(encoding="utf-8", errors="ignore"):
            return True
    return False


def test_cli_main_gemini_uses_defaults_and_masks_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """cli.main() --provider gemini uses Gemini URL/default model and never leaks the key."""
    captured, clients = _install_fake_openai(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("GEMINI_API_KEY", PLANTED_GEMINI_KEY)

    inputs = iter(["/config", "read the file", "exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(
        [
            "--workspace",
            str(tmp_path / "ws"),
            "--provider",
            "gemini",
            "--verbose",
            "chat",
        ]
    )
    assert rc == 0
    assert captured and captured[0]["api_key"] == PLANTED_GEMINI_KEY
    assert captured[0]["base_url"] == GEMINI_BASE_URL.rstrip("/")
    assert clients and clients[0].calls
    assert clients[0].calls[0]["model"] == GEMINI_DEFAULT_MODEL

    out = capsys.readouterr()
    combined = out.out + out.err
    assert GEMINI_DEFAULT_MODEL in combined
    assert "provider default (gemini)" in combined
    assert "[verbose] raw tool call:" in combined
    assert "***REDACTED***" in combined
    assert PLANTED_GEMINI_KEY not in combined
    assert not _grep_logs(tmp_path / "ws", PLANTED_GEMINI_KEY)


def test_cli_main_gemini_missing_key_exits_with_clear_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A missing Gemini key fails cleanly before any network call."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setitem(sys.modules, "keyring", SimpleNamespace(get_password=lambda *_: None))

    rc = cli_mod.main(
        ["--workspace", str(tmp_path / "ws"), "--provider", "gemini", "chat"]
    )
    assert rc == 1
    err = capsys.readouterr().err
    assert "No API key found for provider 'gemini'" in err
    assert "GEMINI_API_KEY" in err


def test_cli_main_gemini_model_and_base_url_overrides(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Explicit --model and --base-url flags override Gemini built-in defaults."""
    captured, _clients = _install_fake_openai(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("GEMINI_API_KEY", PLANTED_GEMINI_KEY)

    inputs = iter(["/config", "exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(
        [
            "--workspace",
            str(tmp_path / "ws"),
            "--provider",
            "gemini",
            "--model",
            "gemini-3.8-flash",
            "--base-url",
            "http://127.0.0.1:11434/v1",
            "chat",
        ]
    )
    assert rc == 0
    assert captured and captured[0]["base_url"] == "http://127.0.0.1:11434/v1"
    out = capsys.readouterr().out
    assert "gemini-3.8-flash" in out
    assert "flag" in out


def test_local_and_gemini_agents_share_rules_and_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same workspace yields the same rules and tool set on local and Gemini agents."""
    _install_fake_openai(monkeypatch)
    ws = tmp_path / "ws"
    rules_dir = ws / ".butter" / "rules"
    rules_dir.mkdir(parents=True)
    (rules_dir / "project.md").write_text(
        "---\npriority: 10\n---\n- Always run tests with pytest -q.\n", encoding="utf-8"
    )
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("GEMINI_API_KEY", PLANTED_GEMINI_KEY)

    local_agent = build_agent(
        model="qwen2.5-coder:7b", workspace_path=ws, provider_name="ollama"
    )
    gemini_agent = build_agent(
        model=GEMINI_DEFAULT_MODEL, workspace_path=ws, provider_name="gemini"
    )
    assert isinstance(local_agent.provider, OllamaProvider)
    assert isinstance(gemini_agent.provider, OpenAICompatProvider)

    local_rules, _ = local_agent.rules_loader.render()  # type: ignore[union-attr]
    gemini_rules, _ = gemini_agent.rules_loader.render()  # type: ignore[union-attr]
    assert local_rules == gemini_rules
    assert "Always run tests with pytest -q." in local_agent.build_system_prompt()
    assert "Always run tests with pytest -q." in gemini_agent.build_system_prompt()

    local_tools = sorted(t.name for t in local_agent._visible_tools())
    gemini_tools = sorted(t.name for t in gemini_agent._visible_tools())
    assert local_tools == gemini_tools
    assert "read_file" in local_tools


def test_400_error_includes_provider_body_and_masks_key() -> None:
    """A 400 error exposes the provider's error.message body but never the API key."""
    req = httpx.Request("POST", f"{GEMINI_BASE_URL.rstrip('/')}/chat/completions")
    body = {
        "error": {
            "code": 400,
            "message": (
                "Function call is missing a thought_signature "
                f"(key {PLANTED_GEMINI_KEY})"
            ),
            "status": "INVALID_ARGUMENT",
        }
    }
    sdk_err = BadRequestError(
        "Error code: 400", response=httpx.Response(400, request=req), body=body
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **_kw: (_ for _ in ()).throw(sdk_err)
            )
        )
    )
    provider = OpenAICompatProvider(
        model=GEMINI_DEFAULT_MODEL,
        base_url=GEMINI_BASE_URL,
        api_key=PLANTED_GEMINI_KEY,
        client=client,
    )
    with pytest.raises(ProviderError) as exc_info:
        provider.chat(messages=[Message(role="user", content="hi")])
    msg = str(exc_info.value)
    assert "Bad request to" in msg
    assert "Function call is missing a thought_signature" in msg
    assert "(key ***REDACTED***)" in msg
    assert PLANTED_GEMINI_KEY not in msg


class _ScriptedOpenAIClient:
    """OpenAI-compatible client returning scripted streamed tool calls per call."""

    def __init__(self, extra_content: dict[str, Any] | None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._extra = extra_content
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if len(self.calls) == 1:
            delta_call = SimpleNamespace(
                index=0,
                id="call_sig",
                function=SimpleNamespace(
                    name="read_file", arguments=json.dumps({"path": "app.py"})
                ),
            )
            if self._extra is not None:
                delta_call.extra_content = self._extra
            return iter(
                [
                    SimpleNamespace(
                        choices=[
                            SimpleNamespace(
                                delta=SimpleNamespace(content=None, tool_calls=[delta_call]),
                                finish_reason="tool_calls",
                            )
                        ],
                        usage=None,
                    )
                ]
            )
        return iter(
            [
                SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(content="done", tool_calls=None),
                            finish_reason="stop",
                        )
                    ],
                    usage=None,
                )
            ]
        )


def test_streamed_extra_content_is_replayed_unchanged() -> None:
    """extra_content from streamed tool calls is stored and sent back unchanged."""
    extra = {"google": {"thought_signature": "sig-abc-123"}}
    client = _ScriptedOpenAIClient(extra_content=extra)
    provider = OpenAICompatProvider(
        model=GEMINI_DEFAULT_MODEL,
        base_url=GEMINI_BASE_URL,
        api_key="test-key",
        client=client,
    )

    first = provider.chat(messages=[Message(role="user", content="read app.py")])
    assert first.message.tool_calls[0].extra_content == extra

    provider.chat(
        messages=[
            Message(role="user", content="read app.py"),
            first.message,
            Message(role="tool", content="x=1", tool_call_id="call_sig", tool_name="read_file"),
        ]
    )
    second_payload = client.calls[1]["messages"]
    assistant_payload = next(m for m in second_payload if m["role"] == "assistant")
    sent_call = assistant_payload["tool_calls"][0]
    assert sent_call["extra_content"] == extra
    assert sent_call["id"] == "call_sig"


def test_streamed_tool_call_without_extra_content_omits_field() -> None:
    """When no extra_content exists, replayed tool calls do not invent one."""
    client = _ScriptedOpenAIClient(extra_content=None)
    provider = OpenAICompatProvider(
        model=GEMINI_DEFAULT_MODEL,
        base_url=GEMINI_BASE_URL,
        api_key="test-key",
        client=client,
    )

    first = provider.chat(messages=[Message(role="user", content="read app.py")])
    assert first.message.tool_calls[0].extra_content is None
    provider.chat(
        messages=[
            Message(role="user", content="read app.py"),
            first.message,
            Message(role="tool", content="x=1", tool_call_id="call_sig", tool_name="read_file"),
        ]
    )
    second_payload = client.calls[1]["messages"]
    assistant_payload = next(m for m in second_payload if m["role"] == "assistant")
    assert "extra_content" not in assistant_payload["tool_calls"][0]


def test_demotion_preserves_extra_content() -> None:
    """Demoting old tool results does not strip extra_content from assistant calls."""
    extra = {"google": {"thought_signature": "sig-demote"}}
    messages: list[Message] = [Message(role="user", content="go")]
    for i in range(6):
        messages.append(
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id=f"c{i}",
                        name="read_file",
                        arguments={"path": "a.py"},
                        extra_content=extra if i == 1 else None,
                    )
                ],
            )
        )
        messages.append(
            Message(
                role="tool",
                content="result " * 40,
                tool_call_id=f"c{i}",
                tool_name="read_file",
            )
        )

    prompt_messages = build_prompt_messages(messages, demote_after_turns=1)
    assert any(m.role == "tool" and m.meta.get("demoted") for m in prompt_messages)
    assistant = next(
        m
        for m in prompt_messages
        if m.role == "assistant" and m.tool_calls and m.tool_calls[0].id == "c1"
    )
    assert assistant.tool_calls[0].extra_content == extra


def test_compaction_preserves_extra_content_in_retained_turns(tmp_path: Path) -> None:
    """Compaction keeps extra_content on assistant calls in the retained recent turns."""
    ws = tmp_path / "ws"
    ws.mkdir()
    extra = {"google": {"thought_signature": "sig-keep"}}
    provider = FakeProvider(responses=["Summary of earlier work on app.py."])
    agent = build_agent(workspace_path=ws, provider=provider)
    agent.messages = [
        Message(role="system", content="sys"),
        Message(role="user", content="Goal"),
    ]
    for i in range(4):
        agent.messages.append(Message(role="user", content=f"Old step {i}: " + ("text " * 30)))
        agent.messages.append(Message(role="assistant", content=f"Old reply {i}: " + ("ans " * 30)))
    agent.messages.append(Message(role="user", content="Recent request"))
    agent.messages.append(
        Message(
            role="assistant",
            content="",
            tool_calls=[
                ToolCall(
                    id="keep_call",
                    name="read_file",
                    arguments={"path": "app.py"},
                    extra_content=extra,
                )
            ],
        )
    )

    result = compact_messages(agent, window_tokens=1000, keep_recent_turns=1, force=True)
    assert result.compacted is True
    kept = [
        tc for m in agent.messages for tc in m.tool_calls if tc.id == "keep_call"
    ]
    assert kept and kept[0].extra_content == extra


def test_session_round_trip_preserves_extra_content(tmp_path: Path) -> None:
    """Session save/load keeps extra_content on stored tool calls."""
    extra = {"google": {"thought_signature": "sig-store"}}
    store = SessionStore(sessions_dir=tmp_path / "sessions")
    messages = [
        Message(
            role="assistant",
            content="",
            tool_calls=[
                ToolCall(
                    id="c1",
                    name="read_file",
                    arguments={"path": "a.py"},
                    extra_content=extra,
                )
            ],
        )
    ]
    store.save("sess-1", messages)
    loaded = store.load("sess-1")
    assert loaded[0].tool_calls[0].extra_content == extra


@pytest.mark.live
def test_provider_parity_live(tmp_path: Path) -> None:
    """Run one validation task on local 7B and Gemini with identical rules and tools."""
    if not os.environ.get("GEMINI_API_KEY"):
        pytest.skip("GEMINI_API_KEY is not set; live provider-parity test skipped")

    fixture_dir = tmp_path / "sample_repo"
    populate_fixture_repo(fixture_dir)
    task = next(t for t in VALIDATION_TASKS if t.id == 3)
    runs: dict[str, tuple[Agent, Any]] = {}

    for label, provider_name, model in (
        ("local-7b", "ollama", "qwen2.5-coder:7b"),
        ("gemini", "gemini", GEMINI_DEFAULT_MODEL),
    ):
        agent = build_agent(model=model, workspace_path=fixture_dir, provider_name=provider_name)
        runner = ValidationRunner(
            agent_factory=lambda _root, _task=None, built_agent=agent: built_agent,
            fixture_dir=fixture_dir,
        )
        runs[label] = (agent, runner.run_task(task, verbose=True))

    local_agent, local_result = runs["local-7b"]
    gemini_agent, gemini_result = runs["gemini"]
    assert local_agent.rules_loader is not None and gemini_agent.rules_loader is not None
    assert local_agent.rules_loader.render()[0] == gemini_agent.rules_loader.render()[0]
    assert sorted(t.name for t in local_agent._visible_tools()) == sorted(
        t.name for t in gemini_agent._visible_tools()
    )
    assert local_result.turns >= 1
    assert gemini_result.turns >= 1

    print("\n=== Provider parity (Session 3.11) ===")
    print("| Provider | Model | Task | Status | Score | Turns | Calls | Wall (s) |")
    print("| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |")
    for label, model, res in (
        ("local-7b", "qwen2.5-coder:7b", local_result),
        ("gemini", GEMINI_DEFAULT_MODEL, gemini_result),
    ):
        status = "PASS" if res.passed else ("PARTIAL" if res.score > 0 else "FAIL")
        print(
            f"| {label} | {model} | {res.task_id} {res.task_name} | {status} | "
            f"{res.score:.1f} | {res.turns} | {res.tool_calls_count} | "
            f"{res.wall_time_s:.2f}s |"
        )
