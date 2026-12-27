"""Tests for `butter doctor`, `/doctor`, and doctor report checks (Session 7.17)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from butter.cli import build_agent, handle_doctor_command, main, run_interactive_chat
from butter.config import LoadedConfig, load_config
from butter.health.doctor import (
    DoctorCheck,
    DoctorReport,
    _check_binary,
    _check_disk,
    _check_index,
    _check_llama_runtime,
    _check_memory_cap,
    _check_ollama,
    _check_python,
    _check_rules,
    _check_runtime_orphan,
    _check_self_test_age,
    _check_sessions,
    _check_vram,
    _run_version,
    collect_report,
    doctor_exit_code,
    format_report,
    run_doctor,
)
from butter.health.ledger import FailureLedger
from butter.health.taxonomy import EDIT_NO_MATCH, event_for
from butter.providers import FakeProvider


class _FakeResponse:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


def _cfg(**kwargs: Any) -> Any:
    values: dict[str, Any] = {
        "provider": "ollama",
        "ollama_url": "http://127.0.0.1:11434",
        "llama_binary": "auto",
        "llama_attach": "",
        "llama_models_dir": str(kwargs.pop("models_dir", "") or ""),
        "llama_vram_mb": 0,
        "memory_soft_cap": 200,
        "offline": False,
        "no_web": False,
    }
    values.update(kwargs)
    return SimpleNamespace(**values)


def test_doctor_exit_codes() -> None:
    """OK -> 0, WARN -> 1, FAIL -> 2."""
    assert doctor_exit_code(DoctorReport([DoctorCheck("a", "ok", "fine")])) == 0
    assert doctor_exit_code(DoctorReport([DoctorCheck("a", "warn", "hmm")])) == 1
    assert doctor_exit_code(DoctorReport([DoctorCheck("a", "error", "bad")])) == 2


def test_doctor_all_ok_in_fake_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """All checks succeed in a healthy fake environment (no GPU needed)."""
    monkeypatch.setattr("butter.health.doctor.shutil.which", lambda _n: "/usr/bin/" + _n)
    monkeypatch.setattr(
        "butter.health.doctor.detect_vram_mb", lambda _v: (4096, "config")
    )
    binary = tmp_path / "llama-server"
    binary.write_text("stub", encoding="utf-8")
    cfg = _cfg(provider="llama", llama_binary=str(binary))
    report, text = run_doctor(
        tmp_path,
        cfg,
        ollama_probe=lambda _url, **_kw: _FakeResponse(200),
        llama_version_runner=lambda _argv: "llama-server v1.0\n",
        llama_flags_runner=lambda _argv: "--jinja --ctx-size",
    )
    assert doctor_exit_code(report) == 0
    assert "[OK] Python:" in text
    assert "Butter doctor" in text
    assert "Top failures (last 7 days):" in text
    assert "Next actions:" in text
    assert "No recent failures recorded" in text
    labels = [check.label for check in report.checks]
    assert {"llama-server runtime", "Tool-call self-test", "Runtime orphan"} <= set(labels)
    assert all(check.fix == "" for check in report.checks if check.status == "ok")


def test_doctor_warnings_and_failures_in_broken_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing tools, unreachable Ollama, full memory cap, stale sessions warn."""
    monkeypatch.setattr("butter.health.doctor.shutil.which", lambda _n: None)
    from butter.memory.store import MarkdownMemoryStore

    store = MarkdownMemoryStore(tmp_path)
    for i in range(3):
        store.add(f"Fact number {i} about butter")
    (tmp_path / ".butter" / "sessions").mkdir(parents=True)
    (tmp_path / ".butter" / "sessions" / "bad.jsonl").write_text(
        "{not json\n", encoding="utf-8"
    )
    cfg = _cfg(memory_soft_cap=2)
    reg = tmp_path / "models.toml"
    reg.write_text('[models.untested]\npath = "x.gguf"\n', encoding="utf-8")
    report, text = run_doctor(
        tmp_path,
        cfg,
        ollama_probe=lambda _url, **_kw: (_ for _ in ()).throw(OSError("offline")),
        registry_path=reg,
    )
    assert doctor_exit_code(report) == 1
    assert "not found on PATH" in text
    assert "not reachable" in text
    assert "soft cap" in text
    assert "unreadable JSON lines" in text
    by_label = {check.label: check for check in report.checks}
    assert by_label["Tool-call self-test"].status == "warn"
    assert by_label["llama-server runtime"].status == "warn"


def test_doctor_corrupt_index_rebuilt_and_failure_insights(tmp_path: Path) -> None:
    """Corrupt index.db is rebuilt and top classes include tools and models."""
    logger = FailureLedger(tmp_path)
    audit = _audit_logger(tmp_path)
    for i in range(3):
        event = event_for(
            tool="edit_file",
            error_class=EDIT_NO_MATCH,
            model="qwen2.5-coder-7b",
            provider="ollama",
            attempt=i + 1,
            ts="2026-12-26T00:00:00+00:00",
        )
        logger.record(event)
        audit.log_failure(event.to_record())
    (tmp_path / ".butter" / "index.db").write_bytes(b"corrupt sqlite bytes")
    report, text = run_doctor(tmp_path, _cfg(), quick=True)
    assert report.ok is True
    assert "indexed" in text
    assert "EDIT_NO_MATCH" in text
    assert "qwen2.5-coder-7b" in text
    assert report.top_failures[0]["count"] == 3
    assert "Re-read the file" in report.next_actions[0]


def _audit_logger(tmp_path: Path) -> Any:
    from butter.session.audit import AuditLogger

    return AuditLogger(tmp_path)


def test_doctor_snapshot_format() -> None:
    """Report formatting is deterministic and lists fixes for problems."""
    report = DoctorReport(
        [
            DoctorCheck("Python", "ok", "3.13.2"),
            DoctorCheck("Ollama", "warn", "not reachable", fix="Run ollama serve"),
            DoctorCheck("Workspace", "error", "not writable", fix="Fix permissions"),
        ],
        [
            {
                "error_class": "FS_NOT_FOUND",
                "count": 2,
                "tools": ["read_file"],
                "models": ["qwen"],
                "action": "Fix path.",
            }
        ],
        ["FS_NOT_FOUND: Fix path."],
    )
    text = format_report(report)
    assert text.startswith("Butter doctor\n")
    assert "[OK] Python: 3.13.2" in text
    assert "[WARN] Ollama: not reachable\n      fix: Run ollama serve" in text
    assert "[FAIL] Workspace: not writable\n      fix: Fix permissions" in text
    assert "FS_NOT_FOUND: 2  tools=read_file  models=qwen" in text
    assert "  - FS_NOT_FOUND: Fix path." in text


def test_doctor_individual_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Individual checks cover unknown VRAM, missing disk info, and bad rules."""
    monkeypatch.setattr("butter.health.doctor.shutil.which", lambda _n: None)
    cfg = _cfg()
    assert _check_python().status == "ok"
    assert _check_binary("ollama", "Install Ollama").status == "warn"
    assert _check_memory_cap(cfg, tmp_path).status == "ok"
    assert _check_rules(tmp_path).status == "ok"
    assert _check_sessions(tmp_path).status == "ok"
    assert _check_ollama(cfg, probe=lambda *_a, **_kw: _FakeResponse(500)).status == "warn"
    with pytest.MonkeyPatch.context() as m:
        m.setattr("butter.health.doctor.detect_vram_mb", lambda _v: (0, "unknown"))
        assert "CPU or non-NVIDIA" in _check_vram(cfg).detail
    assert "GB free" in _check_disk(tmp_path).detail
    reg = tmp_path / "models.toml"
    reg.write_text('[models.untested]\npath = "x.gguf"\n', encoding="utf-8")
    assert _check_self_test_age(cfg, registry_path=reg).status == "warn"
    assert "Python" in _run_version(["python", "--version"])
    label = _check_binary("python", "Install Python")
    assert label.status == "warn" and label.fix == "Install Python"


def test_doctor_registry_and_self_test_states(tmp_path: Path) -> None:
    """Registry reports missing files, failed self-test, and passed entries."""
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    registry_path = models_dir / "registry.toml"
    registry_path.write_text(
        '[models.good]\npath = "good.gguf"\ntool_call_ok = "yes"\nlast_used = "2026-12-26"\n'
        '[models.bad]\npath = "missing.gguf"\ntool_call_ok = "no"\n',
        encoding="utf-8",
    )
    cfg = _cfg(models_dir=str(models_dir))
    collect = collect_report(
        tmp_path, cfg, quick=False, llama_version_runner=lambda _a: "v1",
        registry_path=registry_path,
    )
    by_label = {c.label: c for c in collect.checks}
    assert by_label["Model registry"].status == "warn"
    assert by_label["Tool-call self-test"].status == "warn"
    assert "bad" in by_label["Tool-call self-test"].detail
    (models_dir / "missing.gguf").write_bytes(b"gguf")
    registry_path.write_text(
        '[models.good]\npath = "good.gguf"\ntool_call_ok = "yes"\nlast_used = "2026-12-26"\n'
        '[models.bad]\npath = "missing.gguf"\ntool_call_ok = "yes"\n',
        encoding="utf-8",
    )
    check = _check_self_test_age(cfg, registry_path=registry_path)
    assert check.status == "ok" and "2026-12-26" in check.detail


def test_doctor_runtime_orphan_cleanup(tmp_path: Path) -> None:
    """Doctor stops only a live recorded orphan and removes stale records."""
    runtime = tmp_path / ".butter" / "runtime.json"
    runtime.parent.mkdir(parents=True)
    runtime.write_text(
        json.dumps(
            {
                "pid": 7777,
                "port": 8080,
                "base_url": "http://127.0.0.1:8080/v1",
                "binary": "llama-server",
                "started_at": "2026-12-26T00:00:00+00:00",
                "started_by": "butter",
            }
        ),
        encoding="utf-8",
    )
    killed: list[int] = []
    check = _check_runtime_orphan(
        tmp_path,
        pid_alive=lambda _pid: True,
        command_matches=lambda _pid, _b: True,
        kill_pid_tree=killed.append,
    )
    assert check.status == "warn" and "stopped orphan" in check.detail
    assert killed == [7777] and not runtime.exists()

    runtime.write_text(
        json.dumps({"pid": 99999, "port": 8080, "started_by": "butter"}),
        encoding="utf-8",
    )
    stale = _check_runtime_orphan(tmp_path, pid_alive=lambda _pid: False)
    assert stale.status == "ok" and not runtime.exists()
    assert _check_runtime_orphan(tmp_path).status == "ok"


def test_doctor_llama_runtime_versions(tmp_path: Path) -> None:
    """llama-server version may be unavailable but flags are still reported."""
    cfg = _cfg(provider="llama", llama_binary=str(tmp_path / "llama-server"))
    (tmp_path / "llama-server").write_text("stub", encoding="utf-8")
    ok = _check_llama_runtime(
        cfg,
        version_runner=lambda _a: "llama-server 5000",
        flags_runner=lambda _a: "--jinja --ctx-size",
    )
    assert ok.status == "ok" and "llama-server 5000" in ok.detail
    unknown = _check_llama_runtime(
        cfg,
        version_runner=lambda _a: (_ for _ in ()).throw(OSError("no version")),
        flags_runner=lambda _a: "",
    )
    assert "version unknown" in unknown.detail


def test_doctor_cli_and_slash_command(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`butter doctor` returns exit codes; `/doctor` prints the quick subset."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "butter.health.doctor.detect_vram_mb", lambda _v: (0, "unknown")
    )
    rc = main(["doctor"])
    captured = capsys.readouterr()
    assert rc in (0, 1, 2)
    assert "Butter doctor" in captured.out

    config = load_config(workspace_root=tmp_path).config
    provider = FakeProvider(responses=["bye"])
    agent = build_agent(
        provider=provider,
        workspace_path=tmp_path,
        config_snapshot=config,
    )
    assert handle_doctor_command(agent) is True
    assert "Butter doctor" in capsys.readouterr().out

    inputs = iter(["/doctor", "exit"])
    run_interactive_chat(
        agent,
        loaded_config=LoadedConfig(config, {}),
        input_fn=lambda _p: next(inputs),
        plain=True,
    )
    assert "Butter doctor" in capsys.readouterr().out


def test_doctor_check_error_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Doctor degrades cleanly when index, memory, rules, disk, or DB fail."""
    import sqlite3

    cfg = _cfg()
    monkeypatch.setattr(
        "butter.health.doctor.MemoryIndex.reindex",
        lambda _self: (_ for _ in ()).throw(RuntimeError("index boom")),
    )
    assert _check_index(tmp_path).status == "error"
    monkeypatch.setattr(
        "butter.memory.store.MarkdownMemoryStore.list",
        lambda _self: (_ for _ in ()).throw(RuntimeError("facts boom")),
    )
    assert _check_memory_cap(cfg, tmp_path).status == "warn"
    monkeypatch.setattr(
        "butter.rules.loader.RulesLoader.render",
        lambda _self, *_a, **_kw: (_ for _ in ()).throw(RuntimeError("rules boom")),
    )
    assert _check_rules(tmp_path).status == "warn"
    monkeypatch.setattr(
        "butter.health.doctor.shutil.disk_usage",
        lambda _p: (_ for _ in ()).throw(OSError("no disk")),
    )
    assert _check_disk(tmp_path).detail == "unknown"
    monkeypatch.setattr(
        "butter.health.ledger.FailureLedger.rebuild",
        lambda _self: (_ for _ in ()).throw(sqlite3.Error("locked")),
    )
    assert collect_report(tmp_path, cfg, quick=True).top_failures == []

    sessions = tmp_path / ".butter" / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "ok.jsonl").write_text('\n{"type": "user"}\n\n', encoding="utf-8")
    assert "1 file(s) readable" in _check_sessions(tmp_path).detail
    monkeypatch.setattr("butter.health.doctor.shutil.which", lambda _n: None)
    assert "ollama binary not found" in _check_ollama(cfg).detail
    assert _check_ollama(cfg, probe=lambda *_a, **_kw: _FakeResponse(200)).status == "ok"


def test_doctor_workspace_unwritable_and_sqlite_checks(tmp_path: Path) -> None:
    """Unwritable workspace is a FAIL and corrupt index.db is recoverable."""
    cfg = _cfg()
    monkeypatch = pytest.MonkeyPatch()
    with monkeypatch.context() as m:
        real_write = Path.write_text

        def deny(self: Path, *_a: Any, **_kw: Any) -> int:
            if self.name == ".doctor-write-test":
                raise OSError("read-only")
            return real_write(self, *_a, **_kw)

        m.setattr(Path, "write_text", deny)
        report = collect_report(tmp_path, cfg, quick=True)
        assert doctor_exit_code(report) == 2
        assert any("not writable" in c.detail for c in report.checks)
