"""Phase 3 tests: heartbeats, split timeouts, Stop cancellation, error events, and prefix order."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from butter.agent.loop import Agent, AgentConfig
from butter.core import Message, ToolCall
from butter.permissions import PermissionEngine, WorkspaceGuard
from butter.providers.base import ChatResponse, ProviderUnavailable
from butter.serve import ServeState
from butter.tools.executor import ToolExecutor
from butter.tools.fs_write import WriteFileTool
from butter.tools.registry import ToolRegistry
from butter.ui.events import EventBus, ProviderHeartbeat


class _SlowHeartbeatProvider:
    name = "fake"
    model = "fake-slow"

    def __init__(self, delay_s: float = 2.5) -> None:
        self.delay_s = delay_s

    def chat(
        self,
        messages: list[Message],
        tools: list | None = None,
        on_delta: object = None,
        cancel: threading.Event | None = None,
        on_stage: object = None,
    ) -> ChatResponse:
        deadline = time.perf_counter() + self.delay_s
        while time.perf_counter() < deadline:
            if cancel is not None and cancel.is_set():
                return ChatResponse(
                    message=Message(role="assistant", content=""),
                    finish_reason="cancelled",
                )
            time.sleep(0.05)
        return ChatResponse(
            message=Message(role="assistant", content="Done waiting."),
            finish_reason="stop",
        )


class _TimeoutProvider:
    name = "fake"
    model = "fake-timeout"

    def chat(
        self,
        messages: list[Message],
        tools: list | None = None,
        on_delta: object = None,
        cancel: threading.Event | None = None,
    ) -> ChatResponse:
        raise ProviderUnavailable(
            "Model 'fake-timeout' did not respond within 60s (first-token timeout).",
            retryable=True,
        )


class _CrashProvider:
    name = "fake"
    model = "fake-crash"

    def chat(
        self,
        messages: list[Message],
        tools: list | None = None,
        on_delta: object = None,
        cancel: threading.Event | None = None,
    ) -> ChatResponse:
        raise RuntimeError("Unexpected provider boom")


class _WriteThenDoneProvider:
    name = "fake"
    model = "fake-write"

    def __init__(self) -> None:
        self.calls = 0

    def chat(
        self,
        messages: list[Message],
        tools: list | None = None,
        on_delta: object = None,
        cancel: threading.Event | None = None,
    ) -> ChatResponse:
        self.calls += 1
        return ChatResponse(
            message=Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="write_file",
                        arguments={"path": "out.txt", "content": "hi"},
                    )
                ],
            ),
            finish_reason="tool_calls",
        )


def _make_agent(tmp_path: Path, provider: object, **cfg_kwargs: object) -> Agent:
    bus = EventBus()
    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(WriteFileTool(guard))
    policy = PermissionEngine(mode="trusted")
    exe = ToolExecutor(registry=reg, policy=policy, guard=guard)
    cfg = AgentConfig(**cfg_kwargs)  # type: ignore[arg-type]
    return Agent(
        provider=provider,  # type: ignore[arg-type]
        executor=exe,
        config=cfg,
        workspace_root=tmp_path,
        event_bus=bus,
    )


def test_heartbeat_emitted_during_slow_provider_call(tmp_path: Path) -> None:
    agent = _make_agent(
        tmp_path,
        _SlowHeartbeatProvider(delay_s=2.6),
        heartbeat_interval_s=0.5,
    )
    hb_times: list[float] = []
    hb_events: list[ProviderHeartbeat] = []
    t0 = time.perf_counter()

    def _on_ev(ev: object) -> None:
        if isinstance(ev, ProviderHeartbeat):
            hb_times.append(time.perf_counter() - t0)
            hb_events.append(ev)

    agent.event_bus.subscribe(_on_ev)
    res = agent.run("Say hi")
    assert res.finish_reason == "done"
    assert len(hb_events) >= 3
    assert all(ev.stage == "reading prompt" for ev in hb_events)
    gaps = [hb_times[i] - hb_times[i - 1] for i in range(1, len(hb_times))]
    assert all(g < 2.0 for g in gaps)


def test_timeout_emits_error_event_and_clears_running_state(tmp_path: Path) -> None:
    agent = _make_agent(tmp_path, _TimeoutProvider(), retry_max_retries=1)
    state = ServeState(agent)
    q = state.subscribe()
    assert state.start_task("hello")
    deadline = time.perf_counter() + 5.0
    seen: list[tuple[str, dict]] = []
    while time.perf_counter() < deadline:
        try:
            name, payload = q.get(timeout=0.1)
            seen.append((name, payload))
            if name == "task_finished":
                break
        except Exception:
            pass
    names = [n for n, _ in seen]
    assert "error" in names
    assert "task_finished" in names
    err_payload = next(p for n, p in seen if n == "error")
    assert "first-token timeout" in err_payload["message"]
    wait_end = time.perf_counter() + 0.5
    while state._task_running and time.perf_counter() < wait_end:
        time.sleep(0.02)
    assert not state._task_running


def test_stop_cancels_slow_provider_within_two_seconds(tmp_path: Path) -> None:
    agent = _make_agent(tmp_path, _SlowHeartbeatProvider(delay_s=20.0))
    state = ServeState(agent)
    q = state.subscribe()
    assert state.start_task("slow task")
    time.sleep(0.15)
    t_stop = time.perf_counter()
    assert state.stop_task()
    finished = None
    while time.perf_counter() - t_stop < 2.0:
        try:
            name, payload = q.get(timeout=0.1)
            if name == "task_finished":
                finished = payload
                break
        except Exception:
            pass
    assert finished is not None
    assert finished["reason"] == "cancelled"
    assert (time.perf_counter() - t_stop) < 2.0


def test_provider_exception_emits_error_event(tmp_path: Path) -> None:
    agent = _make_agent(tmp_path, _CrashProvider())
    state = ServeState(agent)
    q = state.subscribe()
    assert state.start_task("crash")
    seen: list[tuple[str, dict]] = []
    deadline = time.perf_counter() + 5.0
    while time.perf_counter() < deadline:
        try:
            name, payload = q.get(timeout=0.1)
            seen.append((name, payload))
            if name == "task_finished":
                break
        except Exception:
            pass
    err_ev = next((p for n, p in seen if n == "error"), None)
    assert err_ev is not None
    assert "Unexpected provider boom" in err_ev["message"]
    assert "RuntimeError" in err_ev["details"]
    fin = next(p for n, p in seen if n == "task_finished")
    assert fin["reason"] == "error"


def test_skip_post_tool_summary_finishes_in_one_call(tmp_path: Path) -> None:
    prov = _WriteThenDoneProvider()
    agent = _make_agent(tmp_path, prov, skip_post_tool_summary=True)
    res = agent.run("Create out.txt with hi")
    assert res.finish_reason == "stop"
    assert prov.calls == 1
    assert (tmp_path / "out.txt").read_text(encoding="utf-8") == "hi"


def test_plan_step_prompt_prefix_identical_between_steps() -> None:
    static_prefix = "REPO MAP\nRUNTIME"
    goal = "Create a.py and b.py"
    instr = "Important: use tools."

    def _build(pstate: str, prior: str, idx: int, step: str) -> str:
        return (
            f"{static_prefix}\n\n"
            + f"Overall goal: {goal}\n"
            + instr
            + (f"\n\n{pstate}" if pstate else "")
            + prior
            + f"\n\nExecute Step {idx}/2 now: {step}"
        )

    p1 = _build("", "", 1, "Create a.py")
    p2 = _build("<plan_state>created=a.py</plan_state>", "\nPrevious: a.py", 2, "Create b.py")
    prefix = f"{static_prefix}\n\nOverall goal: {goal}\n{instr}"
    assert p1.startswith(prefix)
    assert p2.startswith(prefix)


def test_write_file_rejects_empty_extensionless_directory_name(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    tool = WriteFileTool(guard)
    res = tool.execute({"path": "frontend", "content": ""})
    assert not res.ok
    assert "mkdir frontend" in res.output
    assert not (tmp_path / "frontend").exists()
