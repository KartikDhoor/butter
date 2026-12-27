"""Tests for the managed llama-server runtime and preset (Session 7.12)."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fake_llama_server import FakeLlamaServer

from butter.cli import build_provider, main
from butter.config import load_config
from butter.core import Message
from butter.providers import LlamaServerManager, LlamaServerMissing, LlamaSettings
from butter.providers.llama_server import (
    LlamaServerError,
    LlamaServerHealthTimeout,
    LlamaServerStartError,
    parse_help_output,
    pick_free_port,
)
from butter.providers.openai_compat import OpenAICompatProvider

HELP_TEXT = """\
usage: llama-server [options]

--model FNAME        model path
--host HOST          bind host
--port PORT          port
--ctx-size N         context
--n-gpu-layers N     layers
--jinja              jinja template
--flash-attn [on|off|auto]
--parallel N         slots
--api-key KEY        key
"""


class FakeProc:
    """Minimal Popen stand-in for injected spawns."""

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
    """Deterministic monotonic clock for health-timeout tests."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _manager(tmp_path: Path, **kwargs: Any) -> LlamaServerManager:
    defaults: dict[str, Any] = {
        "workspace_root": tmp_path,
        "settings": LlamaSettings(binary="llama-server"),
        "binary_path": tmp_path / "llama-server.exe",
    }
    defaults.update(kwargs)
    (tmp_path / "gguf").mkdir(exist_ok=True)
    return LlamaServerManager(**defaults)


def test_parse_help_output_and_help_flag_detection() -> None:
    """Only flags that appear in --help are treated as supported."""
    flags = parse_help_output(HELP_TEXT)
    assert {"--model", "--ctx-size", "--n-gpu-layers", "--jinja"} <= flags
    assert "--cache-type-k" not in flags


def test_build_args_drops_missing_flags_with_one_warning(tmp_path: Path) -> None:
    """An older build drops unsupported flags instead of failing."""
    manager = _manager(tmp_path, help_runner=lambda _argv: HELP_TEXT)
    args = manager.build_args("model.gguf", port=8080, ctx=8192, ngl=20, api_key="secret")
    assert args[:2] == ["--model", "model.gguf"]
    assert args[args.index("--host") + 1] == "127.0.0.1"
    assert args[args.index("--port") + 1] == "8080"
    assert "--jinja" in args
    assert args[args.index("--flash-attn") + 1] == "on"
    assert "--cache-type-k" not in args
    assert any("does not support" in w and "--cache-type-k" in w for w in manager.warnings)
    assert sum("does not support" in w for w in manager.warnings) == 1


def test_build_args_without_help_passes_core_flags_only(tmp_path: Path) -> None:
    """A failed --help read keeps the core flags and warns once."""

    def broken(_argv: list[str]) -> str:
        raise OSError("help failed")

    manager = _manager(tmp_path, help_runner=broken)
    args = manager.build_args("m.gguf", port=8081)
    assert "--model" in args and "--port" in args
    assert "--jinja" not in args
    assert any("Could not read" in w for w in manager.warnings)


def test_missing_binary_reports_install_options_and_config_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing binary names the install options and the llama.binary key."""
    monkeypatch.setattr("butter.providers.llama_server.shutil.which", lambda _name: None)
    manager = LlamaServerManager(
        workspace_root=tmp_path, settings=LlamaSettings(binary="auto")
    )
    with pytest.raises(LlamaServerMissing) as err:
        manager.resolve_binary()
    message = str(err.value)
    assert "llama.binary" in message
    assert "llama.cpp" in message


def test_configured_binary_path_must_exist(tmp_path: Path) -> None:
    """A bad configured path is reported instead of silently falling back."""
    manager = LlamaServerManager(
        workspace_root=tmp_path,
        settings=LlamaSettings(binary=str(tmp_path / "missing-llama-server.exe")),
    )
    with pytest.raises(LlamaServerMissing):
        manager.resolve_binary()


def test_attach_mode_never_spawns_or_stops(tmp_path: Path) -> None:
    """Attach mode health-checks the URL and never starts or stops a process."""
    manager = LlamaServerManager(
        workspace_root=tmp_path,
        settings=LlamaSettings(attach="http://127.0.0.1:8099/v1"),
        health_probe=lambda _port: True,
        spawn=lambda *_a: pytest.fail("attach mode must not spawn"),
    )
    manager.start("ignored.gguf")
    assert manager.attach_mode is True
    assert manager.base_url == "http://127.0.0.1:8099/v1"
    assert manager.started_by_us is False
    manager.stop()
    assert not manager.runtime_path.exists()


def test_attach_mode_unhealthy_server_raises(tmp_path: Path) -> None:
    """Attach mode fails with a clear message when nothing answers."""
    manager = LlamaServerManager(
        workspace_root=tmp_path,
        settings=LlamaSettings(attach="http://127.0.0.1:8099/v1"),
        health_probe=lambda _port: False,
        spawn=lambda *_a: pytest.fail("attach mode must not spawn"),
    )
    with pytest.raises(LlamaServerHealthTimeout) as err:
        manager.start("ignored.gguf")
    assert "No healthy llama-server" in str(err.value)


def test_orphan_cleanup_kills_only_recorded_process(tmp_path: Path) -> None:
    """A PID recorded by Butter that is still alive is stopped once."""
    killed: list[int] = []
    manager = LlamaServerManager(
        workspace_root=tmp_path,
        settings=LlamaSettings(binary="llama-server"),
        pid_alive=lambda pid: pid == 4242,
        command_matches=lambda pid, name: pid == 4242 and "llama-server" in name,
        kill_pid_tree=killed.append,
    )
    manager.runtime_path.parent.mkdir(parents=True, exist_ok=True)
    manager.runtime_path.write_text(
        json.dumps(
            {
                "pid": 4242,
                "port": 8080,
                "base_url": "http://127.0.0.1:8080/v1",
                "binary": str(tmp_path / "llama-server.exe"),
                "started_at": "2027-03-27T10:00:00+00:00",
                "started_by": "butter",
            }
        ),
        encoding="utf-8",
    )
    assert manager.cleanup_orphan() == 4242
    assert killed == [4242]
    assert not manager.runtime_path.exists()


def test_orphan_cleanup_skips_dead_foreign_or_mismatched(tmp_path: Path) -> None:
    """A dead PID, a foreign record, or a mismatched image is never killed."""
    killed: list[int] = []
    manager = LlamaServerManager(
        workspace_root=tmp_path,
        settings=LlamaSettings(binary="llama-server"),
        pid_alive=lambda _pid: False,
        command_matches=lambda _pid, _name: False,
        kill_pid_tree=killed.append,
    )
    manager.runtime_path.parent.mkdir(parents=True, exist_ok=True)
    base = {
        "pid": 500,
        "port": 8080,
        "base_url": "",
        "binary": "llama-server.exe",
        "started_at": "",
    }
    manager.runtime_path.write_text(json.dumps(base), encoding="utf-8")
    assert manager.cleanup_orphan() is None

    manager.runtime_path.write_text(json.dumps(base), encoding="utf-8")
    alive = LlamaServerManager(
        workspace_root=tmp_path,
        settings=LlamaSettings(binary="llama-server"),
        pid_alive=lambda _pid: True,
        command_matches=lambda _pid, _name: False,
        kill_pid_tree=killed.append,
    )
    assert alive.cleanup_orphan() is None

    manager.runtime_path.write_text(
        json.dumps({**base, "started_by": "someone-else"}), encoding="utf-8"
    )
    assert manager.cleanup_orphan() is None
    assert killed == []
    assert not manager.runtime_path.exists()


def test_pick_free_port_skips_busy_ports() -> None:
    """Port selection walks the range and skips busy ports."""
    busy = {8080, 8081}
    assert pick_free_port((8080, 8099), is_free=lambda p: p not in busy) == 8082
    with pytest.raises(LlamaServerError):
        pick_free_port((8080, 8081), is_free=lambda _p: False)


def test_start_health_stop_with_real_child_process(tmp_path: Path) -> None:
    """Start a real fake server, wait for health, then stop the process tree."""
    script = tmp_path / "fake_llama.py"
    script.write_text(
        "import argparse\n"
        "from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer\n"
        "parser = argparse.ArgumentParser(add_help=False)\n"
        "parser.add_argument('--port', type=int, required=True)\n"
        "args, _ = parser.parse_known_args()\n"
        "class H(BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        self.send_response(200)\n"
        "        self.send_header('Content-Type', 'application/json')\n"
        "        self.end_headers()\n"
        "        self.wfile.write(b'{\"status\": \"ok\"}')\n"
        "    def log_message(self, *a):\n"
        "        pass\n"
        "ThreadingHTTPServer(('127.0.0.1', args.port), H).serve_forever()\n",
        encoding="utf-8",
    )
    port = pick_free_port()
    manager = LlamaServerManager(
        workspace_root=tmp_path,
        settings=LlamaSettings(binary=str(script), ctx=4096, ngl=18),
        binary_path=script,
        port_range=(port, port),
        health_timeout=30.0,
        poll_interval=0.05,
        help_runner=lambda _argv: HELP_TEXT,
    )
    manager.start(str(tmp_path / "model.gguf"))
    try:
        assert manager.started_by_us is True
        assert manager.base_url == f"http://127.0.0.1:{port}/v1"
        record = json.loads(manager.runtime_path.read_text(encoding="utf-8"))
        assert record["port"] == port
        assert record["pid"] == manager._proc.pid  # type: ignore[union-attr]
        assert record["started_by"] == "butter"
    finally:
        pid = manager._proc.pid  # type: ignore[union-attr]
        manager.stop()
    assert not manager.runtime_path.exists()
    deadline = time.monotonic() + 10
    while manager.pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert manager.pid_alive(pid) is False


def test_start_reports_fast_exit_as_start_error(tmp_path: Path) -> None:
    """A server that exits during load raises one start error and leaves no record."""
    script = tmp_path / "crash_llama.py"
    script.write_text("import sys\nsys.exit(3)\n", encoding="utf-8")
    manager = LlamaServerManager(
        workspace_root=tmp_path,
        settings=LlamaSettings(binary=str(script)),
        binary_path=script,
        health_timeout=10.0,
        poll_interval=0.01,
        help_runner=lambda _argv: HELP_TEXT,
        is_free=lambda _p: True,
    )
    with pytest.raises(LlamaServerStartError) as err:
        manager.start(str(tmp_path / "model.gguf"))
    assert "exit code 3" in str(err.value)
    assert not manager.runtime_path.exists()


def test_health_timeout_with_fallback_steps_down_layers_then_context(
    tmp_path: Path,
) -> None:
    """A server that never gets healthy is retried with fewer layers, then less ctx."""
    clock = FakeClock()
    calls: list[list[str]] = []

    def spawn(argv: list[str], _cwd: Path) -> FakeProc:
        calls.append(argv)
        return FakeProc(pid=4000 + len(calls))

    manager = LlamaServerManager(
        workspace_root=tmp_path,
        settings=LlamaSettings(binary="llama-server", ctx=8192, ngl=20),
        binary_path=tmp_path / "llama-server.exe",
        health_timeout=1.0,
        poll_interval=0.5,
        help_runner=lambda _argv: HELP_TEXT,
        spawn=spawn,
        health_probe=lambda _port: False,
        is_free=lambda _p: True,
        sleep=clock.sleep,
        clock=clock,
    )
    statuses: list[str] = []
    with pytest.raises(LlamaServerHealthTimeout):
        manager.start("m.gguf", fallback=True, on_status=statuses.append)
    assert len(calls) == 6
    ngl_values = [int(argv[argv.index("--n-gpu-layers") + 1]) for argv in calls]
    ctx_values = [int(argv[argv.index("--ctx-size") + 1]) for argv in calls]
    assert ngl_values == [20, 16, 12, 8, 20, 20]
    assert ctx_values[-2:] == [6144, 4096]
    assert any("retrying" in status for status in statuses)
    assert not manager.runtime_path.exists()


def test_provider_streams_tool_call_fragments_from_fake_server() -> None:
    """The OpenAI-compatible adapter assembles streamed tool-call fragments."""
    with FakeLlamaServer(reply_mode="native") as server:
        provider = OpenAICompatProvider(
            model="fake-local",
            base_url=server.base_url,
            api_key="test-key",
            name="llama",
        )
        response = provider.chat(
            [Message(role="user", content="call echo")],
            tools=[
                {
                    "name": "echo",
                    "description": "Echo text.",
                    "parameters": {
                        "type": "object",
                        "properties": {"text": {"type": "string"}},
                        "required": ["text"],
                    },
                }
            ],
        )
        assert response.message.tool_calls
        call = response.message.tool_calls[0]
        assert call.name == "echo"
        assert call.arguments == {"text": "ok"}
        assert server.state()["requests"][0]["authorization"] == "Bearer test-key"


def test_build_provider_llama_uses_local_url_and_preset() -> None:
    """The `llama` provider id uses the OpenAI-compatible adapter and 8192 preset."""
    provider = build_provider("llama", "some-local-gguf", api_key_override="abc")
    assert isinstance(provider, OpenAICompatProvider)
    assert provider.base_url == "http://127.0.0.1:8080/v1"
    assert provider.api_key == "abc"
    assert provider.num_ctx == 8192
    assert provider.name == "llama"


def test_config_llama_section_and_attach_boolean(tmp_path: Path) -> None:
    """`[llama]` config keys load, and attach = true maps to the local default URL."""
    global_dir = tmp_path / "global"
    global_dir.mkdir()
    (global_dir / "config.toml").write_text(
        "[llama]\n"
        'binary = "C:/tools/llama/llama-server.exe"\n'
        "attach = true\n"
        "vram_mb = 4096\n"
        'models_dir = "D:/models"\n',
        encoding="utf-8",
    )
    cfg = load_config(global_config_dir=global_dir, env={})
    assert cfg.config.llama_binary == "C:/tools/llama/llama-server.exe"
    assert cfg.config.llama_attach == "http://127.0.0.1:8080/v1"
    assert cfg.config.llama_vram_mb == 4096
    assert cfg.config.llama_models_dir == "D:/models"

    (global_dir / "config.toml").write_text(
        '[llama]\nattach = "http://127.0.0.1:9000/v1"\n', encoding="utf-8"
    )
    cfg2 = load_config(global_config_dir=global_dir, env={})
    assert cfg2.config.llama_attach == "http://127.0.0.1:9000/v1"


def test_start_runtime_requires_a_registered_model(tmp_path: Path) -> None:
    """A missing registry entry names the registry commands."""
    from butter.cli import resolve_local_model
    from butter.providers.models import ModelError, ModelRegistry

    registry = ModelRegistry(path=tmp_path / "models.toml", models_dir=tmp_path / "models")
    with pytest.raises(ModelError) as err:
        resolve_local_model("not-registered", registry)
    assert "butter model list" in str(err.value)


def test_main_provider_llama_missing_binary_exits_2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A missing binary prints the config key and exits 2, offline included."""
    from butter import cli as cli_mod

    def missing(_config: Any, _workspace: Path) -> Any:
        raise LlamaServerMissing("llama-server was not found. Config key: llama.binary.")

    monkeypatch.setattr(cli_mod, "_start_llama_runtime", missing)
    ws = tmp_path / "ws"
    ws.mkdir()
    code = main(
        ["--workspace", str(ws), "--provider", "llama", "--model", "x", "--offline", "hi"]
    )
    assert code == 2
    err = capsys.readouterr().err
    assert "llama.binary" in err
    assert "is non-local and is refused" not in err


def test_start_runtime_missing_binary_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_start_llama_runtime` resolves the model and surfaces the missing binary."""
    from butter import cli as cli_mod
    from butter.providers.models import ModelEntry, ModelRegistry

    model_file = tmp_path / "models" / "local-q4.gguf"
    model_file.parent.mkdir(parents=True)
    model_file.write_bytes(b"GGUF" + b"\x00" * 60)
    registry = ModelRegistry(path=tmp_path / "models.toml", models_dir=tmp_path / "models")
    registry.add(
        ModelEntry(
            name="local-q4",
            path=model_file.as_posix(),
            size_bytes=model_file.stat().st_size,
        )
    )
    monkeypatch.setattr(cli_mod, "_model_registry", lambda _dir="": registry)
    config = SimpleNamespace(
        model="local-q4",
        llama_binary=str(tmp_path / "nope" / "llama-server.exe"),
        llama_attach="",
        llama_models_dir="",
        offline=False,
    )
    with pytest.raises(LlamaServerMissing):
        cli_mod._start_llama_runtime(config, tmp_path)


def test_start_runtime_applies_stored_self_test_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A registry `tool_call_ok = no` marks the preset unreliable on the next run."""
    from butter import cli as cli_mod
    from butter.providers.models import ModelEntry, ModelRegistry
    from butter.providers.presets import TOOL_CALLING_OVERRIDES, lookup_preset

    model_file = tmp_path / "models" / "m.gguf"
    model_file.parent.mkdir(parents=True, exist_ok=True)
    model_file.write_bytes(b"GGUF" + b"\x00" * 60)
    entry = ModelEntry(
        name="local-q4", path=model_file.as_posix(), tool_call_ok="no"
    )
    registry = ModelRegistry(path=tmp_path / "models.toml", models_dir=tmp_path / "models")
    registry.add(entry)
    monkeypatch.setattr(cli_mod, "_model_registry", lambda _dir="": registry)

    class FakeManager:
        warnings: list[str] = []

        def __init__(self, **_kwargs: Any) -> None:
            pass

        def start(self, _path: str, **_kwargs: Any) -> None:
            pass

        @property
        def base_url(self) -> str:
            return "http://127.0.0.1:8080/v1"

        @property
        def api_key(self) -> str:
            return ""

        @property
        def attach_mode(self) -> bool:
            return False

        @property
        def port(self) -> int:
            return 8080

        @property
        def pid(self) -> int:
            return 1

    monkeypatch.setattr(cli_mod, "LlamaServerManager", FakeManager)
    config = SimpleNamespace(
        model="local-q4",
        llama_binary="auto",
        llama_attach="",
        llama_models_dir="",
        offline=False,
    )
    TOOL_CALLING_OVERRIDES.clear()
    cli_mod._start_llama_runtime(config, tmp_path)
    try:
        assert lookup_preset("local-q4", "llama").tool_calling == "unreliable"
    finally:
        TOOL_CALLING_OVERRIDES.clear()


def test_attach_base_url_forms(tmp_path: Path) -> None:
    """Attach URLs gain a /v1 suffix; the boolean form uses the default URL."""
    manager = LlamaServerManager(
        workspace_root=tmp_path,
        settings=LlamaSettings(attach="true"),
        health_probe=lambda _port: True,
    )
    assert manager.attach_base_url() == "http://127.0.0.1:8080/v1"
    manager2 = LlamaServerManager(
        workspace_root=tmp_path,
        settings=LlamaSettings(attach="http://127.0.0.1:8090"),
        health_probe=lambda _port: True,
    )
    assert manager2.attach_base_url() == "http://127.0.0.1:8090/v1"


def test_python_script_binary_uses_interpreter_prefix(tmp_path: Path) -> None:
    """A .py fake binary runs through the current interpreter."""
    manager = _manager(tmp_path)
    prefix = manager._argv_prefix(tmp_path / "fake.py")
    assert prefix == [sys.executable, str(tmp_path / "fake.py")]
