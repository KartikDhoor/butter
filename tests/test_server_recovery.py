"""Tests for local server recovery, OOM fallback, and provider outage handling (Session 7.17)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from butter.agent import Agent, AgentConfig
from butter.cli import build_agent
from butter.core import Message
from butter.health.ledger import FailureLedger
from butter.health.taxonomy import PROVIDER_DOWN, PROVIDER_OOM
from butter.permissions import PermissionPolicy, WorkspaceGuard
from butter.providers import FakeProvider, LlamaServerManager, LlamaServerStartError, LlamaSettings
from butter.providers.base import ProviderUnavailable
from butter.providers.llama_server import (
    LlamaServerError,
    LlamaServerHealthTimeout,
    LlamaServerMissing,
)
from butter.session.audit import AuditLogger
from butter.tools import ToolExecutor, create_default_registry

HELP_TEXT = """\
usage: llama-server [options]
--model FNAME
--host HOST
--port PORT
--ctx-size N
--n-gpu-layers N
--jinja
--flash-attn [on|off|auto]
--api-key KEY
"""


class FakeProc:
    """Minimal Popen stand-in with a controllable exit code."""

    def __init__(self, pid: int = 4242, exit_code: int | None = None) -> None:
        self.pid = pid
        self._exit_code = exit_code
        self.killed = False

    def poll(self) -> int | None:
        return self._exit_code

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float | None = None) -> int:
        return self._exit_code or 0


class FakeClock:
    """Deterministic monotonic clock for health timeout tests."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _make_manager(
    tmp_path: Path,
    *,
    spawns: list[Any] | None = None,
    healthy_ports: set[int] | None = None,
    settings: LlamaSettings | None = None,
) -> tuple[LlamaServerManager, FakeClock, list[list[str]]]:
    """Build an isolated manager driven by fake spawn/health/clock callbacks."""
    binary = tmp_path / "llama-server"
    binary.write_text("stub", encoding="utf-8")
    clock = FakeClock()
    argv_log: list[list[str]] = []
    port_holder: dict[str, int] = {"port": 0}
    healthy = healthy_ports if healthy_ports is not None else set()
    spawns = spawns if spawns is not None else []

    def spawn(argv: list[str], _cwd: Path) -> FakeProc:
        argv_log.append(argv)
        port = int(argv[argv.index("--port") + 1])
        port_holder["port"] = port
        proc = spawns.pop(0) if spawns else FakeProc()
        if isinstance(proc, Exception):
            raise proc
        if proc.poll() is None:
            healthy.add(port)
        return proc

    manager = LlamaServerManager(
        workspace_root=tmp_path,
        settings=settings or LlamaSettings(binary=str(binary)),
        binary_path=binary,
        help_runner=lambda _argv: HELP_TEXT,
        spawn=spawn,
        health_probe=lambda port: port in healthy,
        is_free=lambda _port: True,
        pid_alive=lambda _pid: False,
        command_matches=lambda _pid, _bin: True,
        kill_pid_tree=lambda _pid: None,
        sleep=clock.sleep,
        clock=clock,
    )
    return manager, clock, argv_log


def _args_value(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


def test_is_alive_reflects_process_and_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """is_alive checks process poll and health endpoint; attach never spawns."""
    monkeypatch.setattr(
        "butter.providers.llama_server._kill_process_tree", lambda proc: proc.kill()
    )
    manager, _clock, _argv = _make_manager(tmp_path)
    assert manager.is_alive() is False
    manager.start("model.gguf")
    assert manager.is_alive() is True
    assert manager.port > 0 and manager.api_key
    assert manager.started_by_us is True

    manager._proc._exit_code = 137  # type: ignore[union-attr]
    assert manager.is_alive() is False
    manager.stop()

    attached = _make_manager(
        tmp_path,
        healthy_ports={9000},
        settings=LlamaSettings(attach="http://127.0.0.1:9000"),
    )[0]
    assert attached.is_alive() is False
    attached.attach()
    assert attached.is_alive() is True
    assert attached.started_by_us is False


def test_recover_restarts_dead_server_on_same_port_and_api_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recovery keeps the port and API key so existing clients stay valid."""
    monkeypatch.setattr(
        "butter.providers.llama_server._kill_process_tree", lambda proc: proc.kill()
    )
    healthy: set[int] = set()
    first = FakeProc(pid=1111)
    second = FakeProc(pid=2222)
    manager, _clock, argv_log = _make_manager(
        tmp_path, spawns=[first, second], healthy_ports=healthy
    )
    manager.start("model.gguf")
    old_port = manager.port
    old_key = manager.api_key
    old_url = manager.base_url
    assert old_port > 0 and old_key

    healthy.clear()
    first._exit_code = 137
    assert manager.is_alive() is False
    statuses: list[str] = []
    manager.recover(on_status=statuses.append)
    assert manager.pid == 2222
    assert manager.port == old_port
    assert manager.api_key == old_key
    assert manager.base_url == old_url
    assert manager.is_alive() is True
    assert _args_value(argv_log[-1], "--api-key") == old_key
    assert _args_value(argv_log[-1], "--port") == str(old_port)
    assert json.loads(manager.runtime_path.read_text(encoding="utf-8"))["pid"] == 2222
    assert statuses


def test_recover_without_model_path_or_when_alive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recovery is a no-op when healthy and requires a model path when uninitialized."""
    monkeypatch.setattr(
        "butter.providers.llama_server._kill_process_tree", lambda proc: proc.kill()
    )
    manager, _clock, argv_log = _make_manager(tmp_path)
    with pytest.raises(LlamaServerError, match="model path"):
        manager.recover()
    manager.start("model.gguf")
    assert manager.recover() is manager
    assert len(argv_log) == 1


def test_recover_oom_fallback_reduces_ctx_and_ngl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fallback retries smaller settings when the server exits on OOM."""
    monkeypatch.setattr(
        "butter.providers.llama_server._kill_process_tree", lambda proc: proc.kill()
    )
    healthy: set[int] = set()
    crashing = FakeProc(pid=3333, exit_code=137)
    good = FakeProc(pid=4444)
    settings = LlamaSettings(binary="auto", ctx=8192, ngl=20)
    manager, _clock, argv_log = _make_manager(
        tmp_path,
        spawns=[FakeProc(pid=1000), crashing, good],
        healthy_ports=healthy,
        settings=settings,
    )
    manager.start("model.gguf", ctx=8192, ngl=20)
    assert manager._last_ctx == 8192 and manager._last_ngl == 20

    healthy.clear()
    statuses: list[str] = []
    manager.recover(on_status=statuses.append, fallback=True)
    assert any("retrying with ctx=" in status for status in statuses)
    assert len(argv_log) >= 3
    assert _args_value(argv_log[-1], "--n-gpu-layers") == "16"
    assert manager._last_ngl == 16
    assert manager.is_alive() is True


def test_recover_fallback_disabled_or_all_attempts_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With fallback off a dead server fails immediately; with fallback on it raises last error."""
    monkeypatch.setattr(
        "butter.providers.llama_server._kill_process_tree", lambda proc: proc.kill()
    )
    crashing = FakeProc(pid=5555, exit_code=137)
    settings = LlamaSettings(binary="auto", ctx=8192, ngl=20)
    manager, _clock, argv_log = _make_manager(
        tmp_path,
        spawns=[FakeProc(pid=1000), crashing, FakeProc(pid=6666, exit_code=137)],
        settings=settings,
    )
    manager.start("model.gguf", ctx=8192, ngl=20)
    manager.health_probe = lambda _port: False
    with pytest.raises(LlamaServerStartError, match="exited during startup"):
        manager.recover(fallback=False)
    assert len(argv_log) == 2

    spawns = [FakeProc(pid=7000 + i, exit_code=137) for i in range(8)]
    doomed, _clock2, argv2 = _make_manager(
        tmp_path, spawns=[FakeProc(pid=1000), *spawns], settings=settings
    )
    doomed.start("model.gguf", ctx=8192, ngl=20)
    doomed.health_probe = lambda _port: False
    with pytest.raises(LlamaServerStartError):
        doomed.recover(fallback=True)
    assert len(argv2) > 2


def test_recover_attach_mode_never_spawns_or_kills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Attach mode reports a dead server as an error and never touches processes."""
    monkeypatch.setattr(
        "butter.providers.llama_server._kill_process_tree", lambda proc: proc.kill()
    )
    manager, _clock, argv_log = _make_manager(
        tmp_path,
        settings=LlamaSettings(attach="http://127.0.0.1:9001"),
    )
    with pytest.raises(LlamaServerHealthTimeout):
        manager.attach()
    with pytest.raises(LlamaServerStartError, match="attach mode"):
        manager.recover("model.gguf")
    assert argv_log == []

    healthy = {9001}
    live, _clock2, argv2 = _make_manager(
        tmp_path,
        healthy_ports=healthy,
        settings=LlamaSettings(attach="http://127.0.0.1:9001"),
    )
    live.attach()
    assert live.recover("model.gguf") is live
    assert argv2 == []


def test_recover_health_timeout_and_missing_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Health timeouts and missing binaries surface clean errors."""
    monkeypatch.setattr(
        "butter.providers.llama_server._kill_process_tree", lambda proc: proc.kill()
    )
    manager, _clock, _argv = _make_manager(tmp_path)
    manager.health_timeout = 1.0
    manager.poll_interval = 0.5
    manager.health_probe = lambda _port: False
    with pytest.raises(LlamaServerHealthTimeout, match="did not become healthy"):
        manager.start("model.gguf")
    with pytest.raises(LlamaServerStartError):
        manager.recover("model.gguf")

    missing = LlamaServerManager(
        workspace_root=tmp_path,
        settings=LlamaSettings(binary="/nonexistent/llama-server"),
        pid_alive=lambda _p: False,
    )
    with pytest.raises(LlamaServerMissing):
        missing.resolve_binary()


def test_agent_records_provider_failure_and_retries_after_recovery(tmp_path: Path) -> None:
    """ProviderUnavailable is logged once and on_provider_unavailable triggers retry."""
    guard = WorkspaceGuard(root=tmp_path)
    ledger = FailureLedger(tmp_path)
    audit = AuditLogger(tmp_path)
    executor = ToolExecutor(
        registry=create_default_registry(guard=guard),
        policy=PermissionPolicy(),
        guard=guard,
        ledger=ledger,
        audit_logger=audit,
    )
    provider = FakeProvider(
        responses=[
            Message(role="assistant", content="recovered"),
        ]
    )
    provider.chat = _FlakyComplete(  # type: ignore[method-assign]
        provider.chat, fail_times=1, message="connection refused"
    )
    recovered: list[BaseException] = []

    def on_unavailable(exc: BaseException) -> bool:
        recovered.append(exc)
        return True

    agent = Agent(
        provider=provider,
        executor=executor,
        config=AgentConfig(max_turns=3, retry_max_retries=0),
        workspace_root=tmp_path,
        failure_ledger=ledger,
        audit_logger=audit,
        on_provider_unavailable=on_unavailable,
    )
    agent._session_id = "s-recovery"
    result = agent.run("hello after restart")
    assert result.finish_reason == "done"
    assert result.text == "recovered"
    assert len(recovered) == 1
    assert ledger.counts_by_class() == {PROVIDER_DOWN: 1}
    entries = audit.jsonl_path.read_text(encoding="utf-8").strip().splitlines()
    failure_rows = [
        json.loads(line)
        for line in entries
        if json.loads(line).get("type") == "failure"
    ]
    assert len(failure_rows) == 1 and failure_rows[0]["error_class"] == PROVIDER_DOWN


class _FlakyComplete:
    """Wrap a FakeProvider chat method so the first calls raise ProviderUnavailable."""

    def __init__(
        self, original: Any, *, fail_times: int, message: str = "CUDA out of memory"
    ) -> None:
        self._original = original
        self._remaining = fail_times
        self._message = message

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if self._remaining > 0:
            self._remaining -= 1
            raise ProviderUnavailable(self._message)
        return self._original(*args, **kwargs)


def test_agent_records_provider_oom_class(tmp_path: Path) -> None:
    """OOM provider failures classify into PROVIDER_OOM in the ledger."""
    guard = WorkspaceGuard(root=tmp_path)
    ledger = FailureLedger(tmp_path)
    executor = ToolExecutor(
        registry=create_default_registry(guard=guard),
        policy=PermissionPolicy(),
        guard=guard,
        ledger=ledger,
    )
    provider = FakeProvider(responses=[Message(role="assistant", content="ok")])
    provider.chat = _FlakyComplete(provider.chat, fail_times=1)  # type: ignore[method-assign]
    agent = Agent(
        provider=provider,
        executor=executor,
        config=AgentConfig(max_turns=3, retry_max_retries=0),
        workspace_root=tmp_path,
        failure_ledger=ledger,
        on_provider_unavailable=lambda _exc: True,
    )
    assert agent.run("hi").text == "ok"
    assert ledger.counts_by_class() == {PROVIDER_OOM: 1}


def test_build_agent_wires_health_and_server_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """build_agent installs the ledger, ladder, and _recover_provider callback."""
    monkeypatch.setattr(
        "butter.providers.llama_server._kill_process_tree", lambda proc: proc.kill()
    )
    manager, _clock, _argv = _make_manager(tmp_path)
    provider = FakeProvider(responses=[Message(role="assistant", content="hello")])
    agent = build_agent(
        provider=provider,
        workspace_path=tmp_path,
        provider_name="llama",
        server=manager,
        health_ladder=True,
    )
    assert agent.executor.ladder is not None
    assert agent.failure_ledger is not None
    assert agent.on_provider_unavailable is not None

    monitor, _clock2, _argv2 = _make_manager(tmp_path)
    no_ladder = build_agent(
        provider=provider,
        workspace_path=tmp_path,
        health_ladder=False,
        server=monitor,
    )
    assert no_ladder.executor.ladder is None
    assert no_ladder.on_provider_unavailable is not None
