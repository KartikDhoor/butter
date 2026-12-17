"""Tests for Session 3.13: --offline and --no-web enforcement."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from butter import cli as cli_mod
from butter.cli import build_agent
from butter.core import Message, Risk, ToolCall, ToolResult
from butter.providers import FakeProvider
from butter.tools import Tool


class DummyNetworkTool(Tool):
    """Minimal Risk.NETWORK tool stub for offline/no-web visibility tests."""

    name = "web_search"
    description = "Search the web (test dummy)."
    description_short = "Search the web (dummy)."
    risk = Risk.NETWORK
    parameters = {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
    }

    def __init__(self) -> None:
        self.executed_calls: list[dict[str, Any]] = []

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        self.executed_calls.append(dict(args))
        return ToolResult(ok=True, output=f"results for {args['query']}")


def test_cli_main_offline_with_cloud_provider_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    for provider in ("gemini", "openai"):
        rc = cli_mod.main(
            [
                "--workspace",
                str(tmp_path),
                "--provider",
                provider,
                "--offline",
                "chat",
            ]
        )
        assert rc == 2
        captured = capsys.readouterr()
        assert f"Offline mode: provider '{provider}' is non-local and is refused." in (
            captured.err
        )
        assert "remove --offline" in captured.err
        assert "No API key found" not in captured.err
        assert "Butter v" not in captured.out


def test_cli_main_offline_from_env_with_cloud_provider_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BUTTER_OFFLINE", "true")
    monkeypatch.setenv("BUTTER_PROVIDER", "gemini")
    rc = cli_mod.main(["--workspace", str(tmp_path), "chat"])
    assert rc == 2
    captured = capsys.readouterr()
    assert "Offline mode: provider 'gemini' is non-local and is refused." in captured.err


def test_cli_main_offline_ollama_allowed_banner_and_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    inputs = iter(["/config", "exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(
        [
            "--workspace",
            str(ws),
            "--model",
            "qwen2.5-coder:3b",
            "--offline",
            "chat",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "Offline mode: network tools disabled, local provider only." in out
    offline_lines = [line for line in out.splitlines() if line.startswith("offline")]
    assert any("True" in line and "flag" in line for line in offline_lines)


def test_cli_main_offline_refuses_remote_ollama_url(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli_mod.main(
        [
            "--workspace",
            str(tmp_path),
            "--offline",
            "--ollama-url",
            "http://192.168.1.50:11434",
            "chat",
        ]
    )
    assert rc == 2
    captured = capsys.readouterr()
    assert "host '192.168.1.50' is non-local and is refused" in captured.err
    assert "remove --offline" in captured.err
    assert "Butter v" not in captured.out


@pytest.mark.parametrize(
    "ollama_url",
    [
        "http://localhost:11434",
        "http://127.0.0.1:11434",
        "http://[::1]:11434",
    ],
)
def test_cli_main_offline_allows_local_ollama_urls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    ollama_url: str,
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    inputs = iter(["exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(
        [
            "--workspace",
            str(ws),
            "--model",
            "qwen2.5-coder:3b",
            "--offline",
            "--ollama-url",
            ollama_url,
            "chat",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "Offline mode: network tools disabled, local provider only." in out


def test_cli_main_offline_env_remote_host_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("BUTTER_OFFLINE", "true")
    monkeypatch.setenv("BUTTER_OLLAMA_URL", "http://remote.example:11434")
    rc = cli_mod.main(["--workspace", str(ws), "chat"])
    assert rc == 2
    captured = capsys.readouterr()
    assert "host 'remote.example' is non-local and is refused" in captured.err


def test_cli_main_offline_config_file_remote_host_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "ws"
    (ws / ".butter").mkdir(parents=True)
    (ws / ".butter" / "config.toml").write_text(
        'offline = true\nollama_url = "http://10.0.0.5:11434"\n',
        encoding="utf-8",
    )
    rc = cli_mod.main(["--workspace", str(ws), "chat"])
    assert rc == 2
    captured = capsys.readouterr()
    assert "host '10.0.0.5' is non-local and is refused" in captured.err


def test_cli_main_custom_refused_under_offline_even_on_localhost(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli_mod.main(
        [
            "--workspace",
            str(tmp_path),
            "--provider",
            "custom",
            "--offline",
            "--base-url",
            "http://localhost:1234/v1",
            "chat",
        ]
    )
    assert rc == 2
    captured = capsys.readouterr()
    assert "provider 'custom' is non-local and is refused" in captured.err


def test_cli_main_no_web_allows_cloud_provider_and_prints_banner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTESTKEYFORNOWEB123456")
    inputs = iter(["/config", "exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(
        [
            "--workspace",
            str(ws),
            "--provider",
            "gemini",
            "--no-web",
            "chat",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "No-web mode: network tools disabled." in out
    assert "Offline mode:" not in out
    assert "Butter v" in out
    noweb_lines = [line for line in out.splitlines() if line.startswith("no_web")]
    assert any("True" in line and "flag" in line for line in noweb_lines)


def test_cli_main_no_web_ollama_allowed_banner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    inputs = iter(["exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(
        [
            "--workspace",
            str(ws),
            "--model",
            "qwen2.5-coder:3b",
            "--no-web",
            "chat",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "No-web mode: network tools disabled." in out


@pytest.mark.parametrize(
    "flag_name,expected_label",
    [("offline", "--offline"), ("no_web", "--no-web")],
)
def test_agent_hides_and_blocks_network_tools(
    tmp_path: Path, flag_name: str, expected_label: str
) -> None:
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")
    network_tool = DummyNetworkTool()
    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="web_search",
                        arguments={"query": "butter"},
                    )
                ],
            ),
            "done",
        ]
    )
    kwargs: dict[str, Any] = {flag_name: True}
    agent = build_agent(workspace_path=tmp_path, provider=provider, **kwargs)
    agent.executor.registry.unregister("web_search")
    agent.executor.registry.register(network_tool)

    visible_names = [tool.name for tool in agent._visible_tools()]
    assert "web_search" not in visible_names
    assert "read_file" in visible_names

    result = agent.run("search the web")
    assert result.finish_reason == "done"
    assert network_tool.executed_calls == []
    assert provider.recorded_calls
    first_tools = [
        getattr(t, "name", None) for t in provider.recorded_calls[0].tools or []
    ]
    assert "web_search" not in first_tools
    tool_messages = [m for m in result.messages if m.role == "tool"]
    assert tool_messages
    assert f"Network tool 'web_search' is disabled in this session ({expected_label})." in (
        tool_messages[0].content
    )


def test_agent_offline_still_allows_read_tools_and_reports_unknown_tool(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")
    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="read_file",
                        arguments={"path": "a.txt"},
                    )
                ],
            ),
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="c2", name="missing_tool", arguments={})],
            ),
            "done",
        ]
    )
    agent = build_agent(workspace_path=tmp_path, provider=provider, offline=True)
    result = agent.run("read the file")
    assert result.finish_reason == "done"
    tool_messages = [m for m in result.messages if m.role == "tool"]
    assert len(tool_messages) == 2
    assert "hello" in tool_messages[0].content
    assert "Unknown tool 'missing_tool'" in tool_messages[1].content


def test_agent_network_tool_visible_and_callable_when_online(tmp_path: Path) -> None:
    network_tool = DummyNetworkTool()
    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="web_search",
                        arguments={"query": "butter"},
                    )
                ],
            ),
            "done",
        ]
    )
    agent = build_agent(
        workspace_path=tmp_path,
        provider=provider,
        prompt_fn=lambda _: "y",
    )
    agent.executor.registry.unregister("web_search")
    agent.executor.registry.register(network_tool)
    assert "web_search" in [tool.name for tool in agent._visible_tools()]
    result = agent.run("search the web")
    assert result.finish_reason == "done"
    assert network_tool.executed_calls == [{"query": "butter"}]
