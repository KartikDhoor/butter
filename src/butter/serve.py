"""Localhost-only HTTP + SSE server for Butter (Session 9.7)."""

from __future__ import annotations

import json
import secrets
import threading
import traceback
from collections.abc import Callable
from dataclasses import asdict, dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Empty, Queue
from typing import Any

from butter import __version__
from butter.permissions import NeedsAsk, PermissionEngine, PromptChoice
from butter.ui.events import (
    ContextNotice,
    ErrorEvent,
    Event,
    PermissionNeeded,
    ProviderCallFinished,
    ProviderCallStarted,
    ProviderHeartbeat,
    TaskFinished,
    ThinkingDelta,
    ToolFinished,
    ToolRequested,
)

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


@dataclass(frozen=True)
class SettingsChanged(Event):
    """Emitted when mode, planner, or role-model settings change."""

    settings: dict[str, Any]


def serialize_event(event: Event, perm_id: str | None = None) -> tuple[str, dict[str, Any]]:
    """Convert an EventBus event into ``(event_name, json_payload)``."""
    if isinstance(event, ProviderCallStarted):
        return "provider_started", {"label": event.label}
    if isinstance(event, ProviderHeartbeat):
        return "provider_heartbeat", {
            "stage": event.stage,
            "elapsed_s": event.elapsed_s,
            "model": event.model,
        }
    if isinstance(event, ProviderCallFinished):
        return "provider_finished", {}
    if isinstance(event, ErrorEvent):
        return "error", {"message": event.message, "details": event.details}
    if isinstance(event, ThinkingDelta):
        return "thinking_delta", {"text": event.text}
    if isinstance(event, ToolRequested):
        return "tool_requested", {
            "name": event.call.name,
            "arguments": event.call.arguments,
            "risk": event.risk.value if event.risk else None,
        }
    if isinstance(event, ToolFinished):
        return "tool_finished", {
            "name": event.call.name,
            "ok": event.result.ok,
            "output": event.result.output,
        }
    if isinstance(event, PermissionNeeded):
        return "permission_needed", {
            "id": perm_id or "",
            "tool_name": event.tool_name,
            "risk": event.risk.value,
            "preview": event.preview,
        }
    if isinstance(event, ContextNotice):
        return "context_notice", {"message": event.message}
    if isinstance(event, TaskFinished):
        return "task_finished", {
            "reason": event.reason,
            "turns": event.turns,
            "tool_calls_count": event.tool_calls_count,
            "text": event.text,
        }
    if isinstance(event, SettingsChanged):
        return "settings_changed", {"settings": event.settings}
    if type(event).__name__ == "PlanUpdated" and hasattr(event, "steps"):
        return "plan_updated", {
            "steps": [{"status": st, "text": txt} for st, txt in event.steps]
        }
    if type(event).__name__ == "AutoReviewNeeded" and hasattr(event, "files"):
        return "auto_review_needed", {
            "files": list(event.files),
            "task_id": str(getattr(event, "task_id", "")),
        }
    raw_val = str(asdict(event)) if hasattr(event, "__dataclass_fields__") else str(event)
    return "event", {"raw": raw_val}


class ServeState:
    """Thread-safe coordinator between HTTP/SSE clients and an Agent."""

    def __init__(
        self,
        agent: Any,
        *,
        token: str | None = None,
        on_settings_update: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        get_settings: Callable[[], dict[str, Any]] | None = None,
        get_models: Callable[[], list[dict[str, Any]]] | None = None,
        task_runner: Callable[[str, threading.Event], None] | None = None,
        auto_approve_fn: Callable[[NeedsAsk], bool] | None = None,
        command_fn: Callable[[str], dict[str, Any]] | None = None,
        on_new_session: Callable[[], None] | None = None,
    ) -> None:
        self.agent = agent
        self.token = token or secrets.token_urlsafe(32)
        self._on_settings_update = on_settings_update
        self._get_settings = get_settings
        self._get_models = get_models
        self._task_runner = task_runner
        self._auto_approve_fn = auto_approve_fn
        self._command_fn = command_fn
        self._on_new_session = on_new_session
        self._lock = threading.Lock()
        self._subscribers: list[Queue[tuple[str, dict[str, Any]]]] = []
        self._pending_permissions: dict[str, PermissionNeeded] = {}
        self._task_running = False
        self._cancel_event: threading.Event | None = None
        self._files_cache: tuple[float, list[dict[str, Any]]] | None = None
        self._event_seq = 0
        self._event_buffer: list[tuple[int, str, dict[str, Any]]] = []
        self._active_run: dict[str, Any] | None = None
        self._last_prompt: str = ""
        self._turn_changed_files: list[str] = []
        self._turn_tool_names: list[str] = []
        self._turn_message_id: str = ""
        self._pending_cmd_snap: dict[str, tuple[int, int]] | None = None
        self._unsub = agent.event_bus.subscribe(self._on_event)
        self._prev_prompt_fn = agent.executor.prompt_fn
        agent.executor.prompt_fn = self._prompt_via_event_bus

    def _workspace_root(self) -> Any:
        return getattr(self.agent, "workspace_root", None)

    def _rules_budget_tokens(self) -> int:
        from butter.rules.loader import compute_rules_budget

        cfg = getattr(self.agent, "config", None)
        win = int(getattr(cfg, "context_window_tokens", 8192) or 8192)
        return compute_rules_budget(win)

    def emit_context_budget(self) -> dict[str, Any]:
        from butter.agent.budget import (
            ZONE_FILES,
            ZONE_HISTORY,
            ZONE_MEMORY,
            ZONE_PINNED,
            ZONE_RESERVE,
            ZONE_RULES,
            ZONE_SKILLS,
            ZONE_SYSTEM,
            ZONE_TOOLS,
            compute_context_budget,
        )

        cfg = getattr(self.agent, "config", None)
        win = int(getattr(cfg, "context_window_tokens", 8192) or 8192)
        rules_info = self.list_rules()
        used_total = int(rules_info.get("total_tokens", 0))
        system_tok = 0
        tools_tok = 0
        skills_tok = 0
        files_tok = 0
        history_tok = 0
        memory_tok = 0
        pinned_tok = 0
        reserve_tok = 0
        rules_tok = int(rules_info.get("total_tokens", 0))
        if hasattr(self.agent, "_visible_tools") and hasattr(self.agent, "token_estimator"):
            rep = compute_context_budget(self.agent, window_tokens=win)
            zone_map = {z.name.lower(): int(z.used_tokens) for z in rep.zones}
            reserve_tok = zone_map.get(ZONE_RESERVE.lower(), 0)
            # Report real prompt tokens (exclude output reserve, which is shown separately).
            used_total = max(0, int(rep.total_used_tokens) - reserve_tok)
            system_tok = zone_map.get(ZONE_SYSTEM.lower(), 0)
            tools_tok = zone_map.get(ZONE_TOOLS.lower(), 0)
            if not rules_tok:
                rules_tok = zone_map.get(ZONE_RULES.lower(), 0)
            skills_tok = zone_map.get(ZONE_SKILLS.lower(), 0)
            memory_tok = zone_map.get(ZONE_MEMORY.lower(), 0)
            pinned_tok = zone_map.get(ZONE_PINNED.lower(), 0)
            files_tok = zone_map.get(ZONE_FILES.lower(), 0)
            history_tok = zone_map.get(ZONE_HISTORY.lower(), 0)
        trimmed: list[dict[str, str]] = []
        for rname in rules_info.get("rules_dropped", []):
            trimmed.append({"section": "rules", "detail": f"Dropped rule '{rname}' (budget)"})
        payload: dict[str, Any] = {
            "used_tokens": used_total,
            "window_tokens": win,
            "breakdown": {
                "system": system_tok,
                "tools": tools_tok,
                "rules": rules_tok,
                "skills": skills_tok,
                "memory": memory_tok,
                "pinned": pinned_tok,
                "files": files_tok,
                "history": history_tok,
                "reserve": reserve_tok,
            },
            "trimmed": trimmed,
        }
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            q.put(("context_budget", payload))
        return payload

    def list_rules(self) -> dict[str, Any]:
        from butter.rules.loader import list_workspace_rules

        ws = self._workspace_root()
        if ws is None:
            return {
                "rules": [],
                "rules_applied": [],
                "rules_dropped": [],
                "total_tokens": 0,
                "budget_tokens": 1500,
            }
        budget = self._rules_budget_tokens()
        entries = list_workspace_rules(ws)
        applied: list[str] = []
        dropped: list[str] = []
        used = 0
        for item in entries:
            if item.get("error") or not item.get("enabled", True):
                dropped.append(str(item.get("name", "")))
                continue
            tok = int(item.get("tokens", 0))
            if used + tok <= budget:
                used += tok
                applied.append(str(item.get("name", "")))
            else:
                dropped.append(str(item.get("name", "")))
        for item in entries:
            item.pop("text", None)
        return {
            "rules": entries,
            "rules_applied": applied,
            "rules_dropped": dropped,
            "total_tokens": used,
            "budget_tokens": budget,
        }

    def get_rule(self, name: str) -> dict[str, Any]:
        from butter.rules.loader import get_workspace_rule

        ws = self._workspace_root()
        if ws is None:
            raise FileNotFoundError("No workspace.")
        return get_workspace_rule(ws, name)

    def create_rule(self, body: dict[str, Any]) -> dict[str, Any]:
        from butter.rules.loader import write_workspace_rule

        ws = self._workspace_root()
        if ws is None:
            raise ValueError("No workspace.")
        rule = write_workspace_rule(
            ws,
            str(body.get("name", "")),
            str(body.get("text", "")),
            enabled=bool(body.get("enabled", True)),
            priority=int(body.get("priority", 50)),
            overwrite=False,
        )
        self.emit_context_budget()
        return rule

    def update_rule(self, name: str, body: dict[str, Any]) -> dict[str, Any]:
        from butter.rules.loader import write_workspace_rule

        ws = self._workspace_root()
        if ws is None:
            raise ValueError("No workspace.")
        rule = write_workspace_rule(
            ws,
            name,
            str(body.get("text", "")),
            enabled=bool(body.get("enabled", True)),
            priority=int(body.get("priority", 50)),
            overwrite=True,
        )
        self.emit_context_budget()
        return rule

    def toggle_rule(self, name: str, enabled: bool) -> dict[str, Any]:
        from butter.rules.loader import toggle_workspace_rule

        ws = self._workspace_root()
        if ws is None:
            raise ValueError("No workspace.")
        rule = toggle_workspace_rule(ws, name, enabled)
        self.emit_context_budget()
        return rule

    def delete_rule(self, name: str) -> bool:
        from butter.rules.loader import delete_workspace_rule

        ws = self._workspace_root()
        if ws is None:
            return False
        ok = delete_workspace_rule(ws, name)
        if ok:
            self.emit_context_budget()
        return ok

    def list_modes(self) -> list[dict[str, Any]]:
        from butter.roles import load_custom_modes

        return [m.to_dict() for m in load_custom_modes(self._workspace_root())]

    def list_runs(self) -> list[dict[str, Any]]:
        from pathlib import Path

        ws = self._workspace_root()
        if ws is None:
            return []
        runs_dir = Path(ws) / ".butter" / "runs"
        if not runs_dir.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for rdir in sorted(runs_dir.iterdir(), key=lambda p: p.name, reverse=True)[:20]:
            if not rdir.is_dir():
                continue
            has_report = (rdir / "report.md").is_file()
            goal = rdir.name
            plan_file = rdir / "plan.json"
            if plan_file.is_file():
                try:
                    pdata = json.loads(plan_file.read_text(encoding="utf-8"))
                    goal = str(pdata.get("goal") or rdir.name)[:80]
                except Exception:
                    pass
            out.append(
                {
                    "id": rdir.name,
                    "goal": goal,
                    "has_report": has_report,
                    "status": "completed" if has_report else "incomplete",
                }
            )
        return out

    def get_run_report(self, run_id: str) -> dict[str, Any]:
        from pathlib import Path

        ws = self._workspace_root()
        if ws is None:
            raise FileNotFoundError("No workspace.")
        clean_id = run_id.strip().replace("/", "").replace("\\", "")
        rpath = Path(ws) / ".butter" / "runs" / clean_id / "report.md"
        if not rpath.is_file():
            raise FileNotFoundError(f"Report not found for run '{clean_id}'.")
        return {"id": clean_id, "report": rpath.read_text(encoding="utf-8")}

    def get_active_run(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._task_running,
                "active_run": self._active_run,
                "last_seq": self._event_seq,
            }

    def _get_baseline_store(self) -> Any:
        from pathlib import Path

        from butter.tools.baselines import BaselineStore

        ws = self._workspace_root()
        if ws is None:
            return None
        sid = str(getattr(self.agent, "_session_id", "") or "default")
        return BaselineStore(Path(ws), session_id=sid)

    def list_baselines(self) -> list[dict[str, Any]]:
        store = self._get_baseline_store()
        if store is None:
            return []
        entries: list[dict[str, Any]] = store.list_pending()
        return entries

    def list_tools_info(self) -> dict[str, Any]:
        visible = self.agent._visible_tools() if hasattr(self.agent, "_visible_tools") else []
        rows: list[dict[str, Any]] = []
        for t in visible:
            short = getattr(t, "description_short", "") or str(
                getattr(t, "description", "")
            ).splitlines()[0]
            risk = getattr(getattr(t, "risk", None), "value", "read")
            rows.append(
                {
                    "name": str(getattr(t, "name", "")),
                    "risk": str(risk),
                    "description": str(short),
                    "source": "mcp" if getattr(t, "is_mcp", False) else "builtin",
                }
            )
        mcp_hint = (
            "[mcp_servers.my_server]\n"
            'command = "npx"\n'
            'args = ["-y", "@modelcontextprotocol/server-filesystem", "."]'
        )
        return {"tools": rows, "mcp_hint": mcp_hint}

    def list_skills(self) -> list[dict[str, Any]]:
        from butter.agent.prompts import estimate_tokens
        from butter.skills.loader import load_skills

        cfg = getattr(self.agent, "config", None)
        win = int(getattr(cfg, "context_window_tokens", 8192) or 8192)
        tier = "compact" if win <= 8192 else ("mixed" if win < 32768 else "full")
        out: list[dict[str, Any]] = []
        for sk in load_skills(self._workspace_root()):
            out.append(
                {
                    "name": sk.name,
                    "description": sk.description,
                    "triggers": list(sk.triggers),
                    "source": sk.source,
                    "enabled": sk.enabled,
                    "tier": tier,
                    "compact_tokens": estimate_tokens(sk.compact),
                    "full_tokens": estimate_tokens(sk.full),
                    "instructions": sk.full,
                }
            )
        return out

    def _mode_from_body(self, mode_id: str, body: dict[str, Any]) -> Any:
        from butter.roles import (
            VALID_SEARCH_BACKENDS,
            CustomMode,
            RoleEndpoint,
            validate_mode_id,
        )

        slug = validate_mode_id(mode_id)

        def _ep(key: str, default_prov: str, default_mod: str) -> RoleEndpoint:
            raw = body.get(key)
            if isinstance(raw, dict):
                return RoleEndpoint(
                    provider=str(raw.get("provider") or default_prov).strip().lower(),
                    model=str(raw.get("model") or default_mod).strip(),
                )
            return RoleEndpoint(default_prov, default_mod)

        backend = str(body.get("search_backend") or "none").strip().lower()
        if backend not in VALID_SEARCH_BACKENDS:
            backend = "none"
        return CustomMode(
            id=slug,
            label=str(body.get("label") or slug).strip(),
            planner=_ep("planner", "ollama", "qwen2.5-coder:7b"),
            researcher=_ep("researcher", "ollama", "qwen2.5-coder:3b"),
            worker=_ep("worker", "ollama", "qwen2.5-coder:3b"),
            reviewer=_ep("reviewer", "ollama", "qwen2.5-coder:7b"),
            search_backend=backend,
            max_worker_retries=max(0, int(body.get("max_worker_retries", 2))),
            max_steps=max(1, min(50, int(body.get("max_steps", 20)))),
            preset=False,
        )

    def create_mode(self, body: dict[str, Any]) -> dict[str, Any]:
        from pathlib import Path

        from butter.roles import load_custom_modes, save_custom_mode

        ws = self._workspace_root()
        mode_id = str(body.get("id") or body.get("label") or "").strip().lower().replace(" ", "-")
        existing = {m.id for m in load_custom_modes(ws)}
        if mode_id in existing:
            raise FileExistsError(f"Mode '{mode_id}' already exists.")
        mode = self._mode_from_body(mode_id, body)
        target = (
            (Path(ws) / ".butter" / "modes.toml")
            if ws is not None
            else (Path.home() / ".butter" / "modes.toml")
        )
        save_custom_mode(mode, target)
        out: dict[str, Any] = mode.to_dict()
        return out

    def update_mode(self, mode_id: str, body: dict[str, Any]) -> dict[str, Any]:
        from pathlib import Path

        from butter.roles import save_custom_mode

        ws = self._workspace_root()
        mode = self._mode_from_body(mode_id, body)
        target = (
            (Path(ws) / ".butter" / "modes.toml")
            if ws is not None
            else (Path.home() / ".butter" / "modes.toml")
        )
        save_custom_mode(mode, target)
        out: dict[str, Any] = mode.to_dict()
        return out

    def delete_mode(self, mode_id: str) -> bool:
        from pathlib import Path

        from butter.roles import delete_custom_mode

        ws = self._workspace_root()
        deleted = False
        if ws is not None:
            deleted = delete_custom_mode(mode_id, Path(ws) / ".butter" / "modes.toml")
        if not deleted:
            deleted = delete_custom_mode(mode_id, Path.home() / ".butter" / "modes.toml")
        return deleted

    def validate_mode(self, mode_id: str) -> dict[str, Any]:
        from butter.providers.discovery import list_ollama_models
        from butter.roles import load_custom_modes, validate_custom_mode

        modes = {m.id: m for m in load_custom_modes(self._workspace_root())}
        if mode_id not in modes:
            raise FileNotFoundError(f"Mode '{mode_id}' not found.")
        cfg = getattr(self.agent, "config", None)
        ollama_url = str(getattr(cfg, "ollama_url", "http://127.0.0.1:11434"))
        installed = {m.model for m in list_ollama_models(ollama_url, timeout_s=0.4)}
        return validate_custom_mode(modes[mode_id], installed_ollama=installed)

    def list_workspace_files(self, query: str = "", limit: int = 50) -> list[dict[str, Any]]:
        import fnmatch
        import os
        import time
        from pathlib import Path

        from butter.permissions import WorkspaceGuard, is_sensitive_path

        ws = self._workspace_root()
        if ws is None:
            return []
        cap = max(1, min(200, int(limit)))
        now = time.monotonic()
        if self._files_cache is not None and (now - self._files_cache[0]) < 5.0:
            all_files = self._files_cache[1]
        else:
            guard = WorkspaceGuard(ws)
            ignore_dirs = {
                ".git",
                ".butter",
                "node_modules",
                ".venv",
                "venv",
                "dist",
                "build",
                "__pycache__",
                ".next",
                "target",
                ".pytest_cache",
                ".mypy_cache",
                ".ruff_cache",
            }
            gitignore_pats: list[str] = []
            gi_file = Path(ws) / ".gitignore"
            if gi_file.is_file():
                try:
                    for raw_ln in gi_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                        ln = raw_ln.strip()
                        if ln and not ln.startswith("#") and not ln.startswith("!"):
                            gitignore_pats.append(ln.rstrip("/"))
                except OSError:
                    pass

            collected: list[dict[str, Any]] = []
            for root_str, dirs, files in os.walk(ws):
                dirs[:] = [
                    d
                    for d in dirs
                    if d not in ignore_dirs
                    and not any(fnmatch.fnmatch(d, p) for p in gitignore_pats)
                ]
                root_p = Path(root_str)
                for fname in files:
                    fpath = root_p / fname
                    try:
                        rel = fpath.relative_to(ws).as_posix()
                    except ValueError:
                        continue
                    if any(
                        fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(fname, p)
                        for p in gitignore_pats
                    ):
                        continue
                    try:
                        resolved = guard.resolve_inside(rel)
                    except Exception:
                        continue
                    if is_sensitive_path(rel):
                        continue
                    try:
                        st = resolved.stat()
                    except OSError:
                        continue
                    size = int(st.st_size)
                    attachable = size <= 1_000_000
                    if attachable and size > 0:
                        try:
                            with resolved.open("rb") as fh:
                                if b"\x00" in fh.read(1024):
                                    attachable = False
                        except OSError:
                            attachable = False
                    collected.append(
                        {
                            "path": rel,
                            "size": size,
                            "kind": resolved.suffix.lstrip(".") or "file",
                            "attachable": attachable,
                        }
                    )
            self._files_cache = (now, collected)
            all_files = collected

        q = query.strip().lower()
        if not q:
            return all_files[:cap]

        def _fuzzy_ok(needle: str, hay: str) -> bool:
            it = iter(hay)
            return all(c in it for c in needle)

        scored: list[tuple[int, int, str, dict[str, Any]]] = []
        for entry in all_files:
            rel = str(entry["path"])
            rel_l = rel.lower()
            name_l = rel_l.rsplit("/", 1)[-1]
            if name_l == q:
                rank = 0
            elif name_l.startswith(q):
                rank = 1
            elif q in name_l:
                rank = 2
            elif q in rel_l:
                rank = 3
            elif _fuzzy_ok(q, rel_l):
                rank = 4
            else:
                continue
            scored.append((rank, len(rel), rel_l, entry))
        scored.sort(key=lambda t: (t[0], t[1], t[2]))
        return [t[3] for t in scored[:cap]]

    def ensure_extras_async(self) -> dict[str, list[str]]:
        from butter.attachments.extras import (
            check_missing_extras,
            ensure_all_missing_extras,
            is_always_install_enabled,
        )

        missing = check_missing_extras()
        if not is_always_install_enabled():
            return {str(k): v for k, v in missing.items()}
        has_missing = any(missing.values())
        cfg = getattr(self.agent, "config", None)
        offline = bool(getattr(cfg, "offline", False) or getattr(cfg, "no_web", False))
        if has_missing and not offline and not getattr(self, "_extras_install_started", False):
            self._extras_install_started = True

            def _bg() -> None:
                res = ensure_all_missing_extras(
                    offline=offline,
                    on_progress=lambda msg: self.agent.event_bus.emit(
                        ContextNotice(message=f"[extras] {msg}")
                    ),
                )
                installed = [
                    g for g, (ok, msg) in res.items() if ok and msg.startswith("Installed")
                ]
                if installed:
                    self.agent.event_bus.emit(
                        ContextNotice(
                            message=f"[extras] Installed optional extras: {', '.join(installed)}"
                        )
                    )
                self.emit_custom_event(
                    "extras_ready",
                    {"missing": check_missing_extras()},
                )

            threading.Thread(target=_bg, daemon=True).start()
        return {str(k): v for k, v in missing.items()}

    def list_integrations(self) -> dict[str, Any]:
        ws = self._workspace_root()
        from butter.attachments.extras import check_missing_extras
        from butter.mcp.presets import list_mcp_servers_summary
        from butter.web.setup import managed_searxng_status

        return {
            "searxng": managed_searxng_status(),
            "mcp_servers": list_mcp_servers_summary(ws) if ws is not None else [],
            "missing_extras": check_missing_extras(),
        }

    def list_attachments(self) -> list[dict[str, Any]]:
        ws = self._workspace_root()
        if ws is None:
            return []
        from butter.attachments.store import AttachmentStore

        return [a.to_dict() for a in AttachmentStore(ws).list_attachments()]

    def _start_attachment_extraction(self, store: Any, att: Any) -> None:
        from butter.attachments.extractors import extract_attachment

        def _on_prog(done: int, total: int, stage: str) -> None:
            self.emit_custom_event(
                "attachment_progress",
                {"id": att.id, "name": att.name, "done": done, "total": total, "stage": stage},
            )

        ev = threading.Event()
        if not hasattr(self, "_att_events"):
            self._att_events: dict[str, threading.Event] = {}
        self._att_events[att.id] = ev

        def _extract_bg() -> None:
            try:
                init_stage = (
                    "Extracting text..."
                    if att.kind != "image"
                    else "Reading image (OCR)..."
                )
                _on_prog(0, 1, init_stage)
                ready = extract_attachment(store, att.id, on_progress=_on_prog)
                if ready.status == "ready":
                    try:
                        txt = store.read_text(ready.id)
                    except FileNotFoundError:
                        txt = ""
                    word_count = len(txt.split()) if txt.strip() else 0
                    preview = txt[:1000]
                    no_text_image = ready.kind == "image" and word_count == 0
                    _on_prog(1, 1, "Done")
                    att_dict = ready.to_dict()
                    att_dict["word_count"] = word_count
                    att_dict["preview"] = preview
                    att_dict["no_text_image"] = no_text_image
                    self.emit_custom_event("attachment_ready", {"attachment": att_dict})
                else:
                    msg = (
                        ready.warnings[0]
                        if ready.warnings
                        else "Extraction failed for this attachment."
                    )
                    self.emit_custom_event(
                        "attachment_failed",
                        {
                            "id": att.id,
                            "name": att.name,
                            "attachment": ready.to_dict(),
                            "error": msg,
                        },
                    )
            except Exception:
                self.emit_custom_event(
                    "attachment_failed",
                    {
                        "id": att.id,
                        "name": att.name,
                        "error": "Extraction failed; check file format or optional extras.",
                    },
                )
            finally:
                ev.set()

        threading.Thread(target=_extract_bg, daemon=True).start()

    def upload_attachment(
        self,
        *,
        name: str,
        content_base64: str,
        source: str = "picker",
    ) -> dict[str, Any]:
        import base64

        from butter.attachments.extras import (
            EXTRA_APPROX_MB,
            ExtraGroup,
            check_missing_extras,
            is_always_install_enabled,
        )
        from butter.attachments.models import AttachmentSource
        from butter.attachments.store import AttachmentStore

        ws = self._workspace_root()
        if ws is None:
            raise ValueError("No active workspace.")
        raw = base64.b64decode(content_base64.encode("ascii"), validate=True)
        src: AttachmentSource = (
            source if source in ("picker", "drop", "paste", "cli", "path") else "picker"  # type: ignore[assignment]
        )
        store = AttachmentStore(ws)
        audit = getattr(self.agent, "audit_logger", None)
        att = store.add_bytes(name=name, raw_bytes=raw, source=src, audit_logger=audit)

        needed_group: ExtraGroup | None = None
        if att.kind == "image":
            needed_group = "ocr"
        elif att.kind in ("pdf", "docx", "xlsx"):
            needed_group = "docs"

        if needed_group is not None:
            missing_pkgs = check_missing_extras().get(needed_group, [])
            if missing_pkgs and not is_always_install_enabled():
                mb = EXTRA_APPROX_MB.get(needed_group, 50)
                label = (
                    "read images (OCR)"
                    if needed_group == "ocr"
                    else f"read {att.kind.upper()} files"
                )
                msg = (
                    f"To {label}, Butter needs: {', '.join(missing_pkgs)} "
                    f"(about {mb} MB). Install now?"
                )
                self.emit_custom_event(
                    "attachment_needs_install",
                    {
                        "id": att.id,
                        "name": att.name,
                        "group": needed_group,
                        "packages": missing_pkgs,
                        "approx_mb": mb,
                        "message": msg,
                    },
                )
                out = att.to_dict()
                out["status"] = "needs_install"
                out["needed_group"] = needed_group
                return out

        out = att.to_dict()
        out["status"] = "pending"
        return out

    def delete_attachment(self, attachment_id: str) -> bool:
        ws = self._workspace_root()
        if ws is None:
            return False
        from butter.attachments.store import AttachmentStore

        audit = getattr(self.agent, "audit_logger", None)
        return AttachmentStore(ws).delete(attachment_id, audit_logger=audit)

    def prepare_prompt_with_attachments(
        self, prompt: str, attachments: list[dict[str, Any]] | None
    ) -> tuple[str, list[str]]:
        if not attachments:
            return prompt, []
        from butter.attachments.fit import fit_attachments_to_context
        from butter.attachments.models import Attachment
        from butter.attachments.store import AttachmentStore
        from butter.permissions import WorkspaceGuard, is_sensitive_path
        from butter.tools.read_tools import _resolve_tool_path

        ws = self._workspace_root()
        if ws is None:
            return prompt, []
        guard = WorkspaceGuard(ws)
        cfg = getattr(self.agent, "config", None)
        win = int(getattr(cfg, "context_window_tokens", 8192) or 8192)
        if win <= 8192:
            budget_chars = min(2400, max(900, int(win * 0.15 * 3.5)))
        else:
            budget_chars = max(1000, int(win * 0.25 * 3.5))
        per_file_chars = max(500, budget_chars // max(1, len(attachments)))
        blocks: list[str] = []
        warnings: list[str] = []
        stored_atts: list[Attachment] = []
        att_store = AttachmentStore(ws)

        for att in attachments:
            att_id = str(att.get("id", "")).strip()
            if att_id:
                meta = att_store.load_meta(att_id)
                ev = getattr(self, "_att_events", {}).get(att_id)
                if ev is not None and not ev.is_set():
                    if meta is not None:
                        self.agent.event_bus.emit(
                            ContextNotice(
                                message=f"[attach] Reading {meta.name} before sending to AI..."
                            )
                        )
                    ev.wait(timeout=120.0)
                    meta = att_store.load_meta(att_id)
                elif meta is not None and meta.status == "pending":
                    self.agent.event_bus.emit(
                        ContextNotice(
                            message=f"[attach] Extracting {meta.name} for AI..."
                        )
                    )
                    self._start_attachment_extraction(att_store, meta)
                    ev = getattr(self, "_att_events", {}).get(att_id)
                    if ev is not None:
                        ev.wait(timeout=120.0)
                    meta = att_store.load_meta(att_id)
                if meta is not None:
                    stored_atts.append(meta)
                else:
                    warnings.append(f"Attachment '{att_id}' not found.")
                continue
            raw_p = str(att.get("path", "")).strip()
            if not raw_p:
                continue
            try:
                target = _resolve_tool_path(raw_p, guard=guard)
            except Exception as exc:
                warnings.append(f"Blocked attachment '{raw_p}': {exc}")
                continue
            if is_sensitive_path(str(target)) or not target.is_file():
                warnings.append(f"Blocked or missing attachment '{raw_p}'.")
                continue
            try:
                text = target.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                warnings.append(f"Cannot read '{raw_p}': {exc}")
                continue
            lines = text.splitlines()
            total_lines = len(lines)
            if len(text) > per_file_chars and total_lines > 20:
                head_n = max(5, min(40, total_lines // 4))
                tail_n = max(5, min(20, total_lines // 6))
                omitted = max(0, total_lines - head_n - tail_n)
                snippet = (
                    "\n".join(lines[:head_n])
                    + f"\n[... {omitted} lines omitted ...]\n"
                    + "\n".join(lines[-tail_n:])
                )
                warnings.append(f"Truncated '{raw_p}' ({omitted} lines omitted).")
            else:
                snippet = text
            rel = target.relative_to(guard.root).as_posix()
            blocks.append(f'<file path="{rel}" lines="1-{total_lines}">\n{snippet}\n</file>')
        if stored_atts:
            fit = fit_attachments_to_context(
                att_store,
                stored_atts,
                window_tokens=win,
                fixed_overhead_tokens=min(2000, int(win * 0.2)),
                output_reserve_tokens=round(win * 0.15),
                query=prompt,
            )
            if fit.pinned_summary:
                blocks.append(fit.pinned_summary)
            if fit.content:
                blocks.append(fit.content)
            for sa in stored_atts:
                if sa.kind == "image":
                    try:
                        sa_txt = att_store.read_text(sa.id)
                    except FileNotFoundError:
                        sa_txt = ""
                    wc = len(sa_txt.split()) if sa_txt.strip() else 0
                    if wc > 0:
                        self.agent.event_bus.emit(
                            ContextNotice(
                                message=(
                                    f"[attach] Sent {sa.name} to AI "
                                    f"(OCR read {wc} words, ~{sa.tokens_estimate} tok)"
                                )
                            )
                        )
                    else:
                        self.agent.event_bus.emit(
                            ContextNotice(
                                message=(
                                    f"[attach] Sent {sa.name} to AI "
                                    "(no text could be read; vision model not available)"
                                )
                            )
                        )
                else:
                    self.agent.event_bus.emit(
                        ContextNotice(
                            message=(
                                f"[attach] Sent {sa.name} to AI "
                                f"({fit.mode}, ~{sa.tokens_estimate} tok)"
                            )
                        )
                    )
        if not blocks:
            return prompt, warnings
        ctx_block = "<attached_files>\n" + "\n\n".join(blocks) + "\n</attached_files>"
        has_images = any(a.kind == "image" for a in stored_atts)
        if has_images:
            tool_hint = (
                "The attached image(s) have already been read with OCR above. "
                "Answer the user's question using that extracted text."
            )
        else:
            tool_hint = (
                "Use workspace tools (edit_file, write_file, read_file, run_command) directly; "
                "do NOT print raw tool-call JSON in text."
            )
        return f"{ctx_block}\n\nTask: {prompt}\n\n{tool_hint}", warnings

    def _prompt_via_event_bus(self, req: NeedsAsk) -> PromptChoice:
        if self._auto_approve_fn is not None and self._auto_approve_fn(req):
            return "y"
        reply_q: Queue[PromptChoice] = Queue()
        self.agent.event_bus.emit(
            PermissionNeeded(
                preview=req.preview,
                risk=req.risk,
                tool_name=req.tool_name,
                reply=reply_q,
            )
        )
        return reply_q.get()

    def close(self) -> None:
        self.agent.executor.prompt_fn = self._prev_prompt_fn
        self._unsub()

    def emit_custom_event(self, name: str, payload: dict[str, Any]) -> None:
        if name == "plan_created":
            self._active_run = dict(payload)
        elif name == "report_ready":
            self._active_run = None
        with self._lock:
            self._event_seq += 1
            seq = self._event_seq
            self._event_buffer.append((seq, name, payload))
            if len(self._event_buffer) > 200:
                self._event_buffer = self._event_buffer[-200:]
            subs = list(self._subscribers)
        for q in subs:
            q.put((name, payload))

    def _on_event(self, event: Event) -> None:
        perm_id: str | None = None
        if isinstance(event, PermissionNeeded):
            perm_id = secrets.token_hex(8)
            with self._lock:
                self._pending_permissions[perm_id] = event
        name, payload = serialize_event(event, perm_id=perm_id)
        if name == "task_started":
            self._turn_changed_files = []
            self._turn_tool_names = []
            self._turn_message_id = secrets.token_hex(6)
        elif name == "tool_requested":
            tname = str(payload.get("name") or "").strip()
            args = payload.get("arguments") or {}
            bstore = self._get_baseline_store()
            if bstore is not None:
                if tname in ("write_file", "edit_file") and isinstance(args, dict):
                    fpath = str(args.get("path") or "").strip()
                    if fpath:
                        try:
                            bstore.capture_before(fpath, message_id=self._turn_message_id)
                        except Exception:
                            pass
                elif tname == "run_command":
                    snap, truncated = bstore.snapshot_workspace()
                    if truncated:
                        self._pending_cmd_snap = None
                        self.emit_custom_event(
                            "context_notice",
                            {
                                "message": (
                                    "Large repo (>5,000 files or >1.5s scan): "
                                    "command-side file changes were not tracked for review."
                                )
                            },
                        )
                    else:
                        self._pending_cmd_snap = snap
        elif name == "tool_finished" and getattr(event, "result", None) is not None:
            res = getattr(event, "result")
            if "Already done; go to the next step" in str(getattr(res, "output", "")):
                payload["repeated"] = True
            tname = str(payload.get("name") or payload.get("tool_name") or "").strip()
            if tname and tname not in self._turn_tool_names:
                self._turn_tool_names.append(tname)
            bstore = self._get_baseline_store()
            if bstore is not None and tname == "run_command" and self._pending_cmd_snap is not None:
                cmd_changed = bstore.record_command_diff(
                    self._pending_cmd_snap, message_id=self._turn_message_id
                )
                self._pending_cmd_snap = None
                if cmd_changed:
                    self.emit_custom_event(
                        "baselines_updated", {"entries": self.list_baselines()}
                    )
            changed = list(getattr(res, "changed_files", ()) or ())
            if changed:
                total_added = 0
                total_removed = 0
                total_lines = 0
                for fp in changed:
                    if fp not in self._turn_changed_files:
                        self._turn_changed_files.append(fp)
                    b_entry = None
                    if bstore is not None:
                        try:
                            b_entry = bstore.record_after(fp, message_id=self._turn_message_id)
                        except Exception:
                            pass
                    if b_entry is not None:
                        added_n = b_entry.added
                        removed_n = b_entry.removed
                        chg_type = b_entry.kind
                    else:
                        from butter.tools.baselines import compute_line_stats

                        target_p = (self.agent.workspace_root / fp).resolve()
                        txt_now = (
                            target_p.read_text(encoding="utf-8", errors="replace")
                            if target_p.is_file()
                            else ""
                        )
                        added_n, removed_n = compute_line_stats("", txt_now)
                        chg_type = "created"
                    target_file = (self.agent.workspace_root / fp).resolve()
                    line_cnt = (
                        len(target_file.read_text(encoding="utf-8", errors="replace").splitlines())
                        if target_file.is_file()
                        else 0
                    )
                    total_added += added_n
                    total_removed += removed_n
                    total_lines += line_cnt
                    self.emit_custom_event(
                        "file_changed",
                        {
                            "path": fp,
                            "change_type": chg_type,
                            "added": added_n,
                            "removed": removed_n,
                            "lines": line_cnt,
                            "diff_preview": str(getattr(res, "output", ""))[:1200],
                            "requires_approval": False,
                        },
                    )
                payload["added"] = total_added
                payload["removed"] = total_removed
                payload["lines"] = total_lines
                if bstore is not None:
                    self.emit_custom_event(
                        "baselines_updated", {"entries": self.list_baselines()}
                    )
        elif name == "task_finished" and not str(payload.get("text") or "").strip():
            n_tools = int(payload.get("tool_calls_count") or 0)
            if self._turn_changed_files or n_tools > 0:
                files_part = (
                    f"Updated {', '.join(self._turn_changed_files)}."
                    if self._turn_changed_files
                    else "Completed."
                )
                tools_part = (
                    f" ({n_tools} tool calls: {', '.join(self._turn_tool_names[:5])})"
                    if self._turn_tool_names
                    else f" ({n_tools} tool calls)"
                )
                payload["text"] = f"Done: {files_part}{tools_part}"
        self.emit_custom_event(name, payload)
        if name == "task_finished":
            self.emit_context_budget()

    def subscribe(self) -> Queue[tuple[str, dict[str, Any]]]:
        q: Queue[tuple[str, dict[str, Any]]] = Queue()
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: Queue[tuple[str, dict[str, Any]]]) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def start_task(
        self,
        prompt: str,
        *,
        attachments: list[dict[str, Any]] | None = None,
    ) -> bool:
        with self._lock:
            if self._task_running:
                return False
            self._task_running = True
            self._last_prompt = prompt
            self._turn_changed_files = []
            self._turn_tool_names = []
            self._turn_message_id = secrets.token_hex(6)
            cancel_ev = threading.Event()
            self._cancel_event = cancel_ev

        def _worker() -> None:
            try:
                run_prompt = prompt
                if attachments:
                    run_prompt, att_warnings = self.prepare_prompt_with_attachments(
                        prompt, attachments
                    )
                    for w in att_warnings:
                        self.agent.event_bus.emit(ContextNotice(message=f"[attach] {w}"))
                from butter.skills.loader import load_skills, select_skills_for_prompt

                cfg = getattr(self.agent, "config", None)
                win = int(getattr(cfg, "context_window_tokens", 8192) or 8192)
                sk_meta, sk_block = select_skills_for_prompt(
                    load_skills(self._workspace_root()), prompt, window_tokens=win
                )
                if sk_block:
                    run_prompt = run_prompt + "\n\n" + sk_block
                    names = ", ".join(f"{s['name']}({s['tier']})" for s in sk_meta)
                    self.agent.event_bus.emit(ContextNotice(message=f"[skills] {names}"))
                if self._task_runner is not None:
                    self._task_runner(run_prompt, cancel_ev)
                else:
                    self.agent.run(run_prompt, cancel_event=cancel_ev)
            except Exception as exc:
                tb = traceback.format_exc()
                self.agent.event_bus.emit(ErrorEvent(message=str(exc), details=tb))
                self.agent.event_bus.emit(ContextNotice(message=f"[error] {exc}"))
                self.agent.event_bus.emit(
                    TaskFinished(
                        reason="error",
                        turns=0,
                        tool_calls_count=0,
                        text=f"Error: {exc}",
                    )
                )
            finally:
                with self._lock:
                    self._task_running = False
                    self._cancel_event = None

        threading.Thread(target=_worker, daemon=True).start()
        return True

    def stop_task(self) -> bool:
        with self._lock:
            ev = self._cancel_event
        if ev is None:
            return False
        ev.set()
        return True

    def save_api_key(self, provider: str, secret: str) -> str:
        from butter.providers.keys import save_secret

        pname = provider.strip().lower()
        dest = save_secret(pname, secret)
        if pname in ("tavily", "exa"):
            web_tool = self.agent.executor.registry.get("web_search")
            if web_tool is not None:
                setattr(web_tool, f"_{pname}_api_key", secret)
                setattr(web_tool, "search_backend", pname)
                setattr(web_tool, "_backend", None)
        return f"Saved '{pname}' key to {dest}."

    def resolve_permission(self, perm_id: str, choice: str) -> bool:
        if choice not in ("y", "n", "a", "x"):
            return False
        with self._lock:
            req = self._pending_permissions.pop(perm_id, None)
        if req is None:
            return False
        typed_choice: PromptChoice = choice  # type: ignore[assignment]
        req.reply.put(typed_choice)
        return True

    def run_command(self, cmd: str) -> dict[str, Any]:
        if self._command_fn is None:
            return {"ok": False, "message": "Commands unavailable."}
        return self._command_fn(cmd)

    def read_settings(self) -> dict[str, Any]:
        if self._get_settings is not None:
            return self._get_settings()
        pol = self.agent.executor.policy
        mode = pol.mode if isinstance(pol, PermissionEngine) else "ask"
        return {
            "mode": mode,
            "provider": str(getattr(self.agent.provider, "name", "ollama")),
            "model": str(getattr(self.agent.provider, "model", "")),
        }

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        if self._on_settings_update is not None:
            updated = self._on_settings_update(patch)
        else:
            updated = self.read_settings()
            if "mode" in patch and isinstance(self.agent.executor.policy, PermissionEngine):
                raw_mode = str(patch["mode"]).strip().lower()
                mapped = "ask" if raw_mode == "act" else raw_mode
                if mapped in ("ask", "plan", "trusted", "locked"):
                    self.agent.executor.policy.mode = mapped  # type: ignore[assignment]
                    updated["mode"] = raw_mode
        if "model" in patch and str(patch["model"]).strip():
            new_model = str(patch["model"]).strip()
            new_prov = str(
                patch.get("provider") or getattr(self.agent.provider, "name", "ollama")
            ).strip().lower()
            cur_prov = str(getattr(self.agent.provider, "name", "ollama")).strip().lower()
            if new_prov == cur_prov and hasattr(self.agent.provider, "model"):
                self.agent.provider.model = new_model
            else:
                from butter.cli import build_provider

                self.agent.provider = build_provider(new_prov, model=new_model)
            updated["provider"] = new_prov
            updated["model"] = new_model
        self.agent.event_bus.emit(SettingsChanged(settings=updated))
        return updated

    def list_models(self) -> list[dict[str, Any]]:
        if self._get_models is not None:
            return self._get_models()
        from butter.providers.discovery import (
            CLOUD_MODEL_CHOICES,
            list_gguf_models,
            list_ollama_models,
        )

        ollama_items = list_ollama_models("http://127.0.0.1:11434", timeout_s=0.3)
        gguf_items = list_gguf_models()
        items = [*ollama_items, *gguf_items, *CLOUD_MODEL_CHOICES]
        out = [
            {"id": m.model, "provider": m.provider, "source": m.source, "detail": m.detail}
            for m in items
        ]
        cur_id = str(getattr(self.agent.provider, "model", "qwen2.5-coder:3b"))
        cur_prov = str(getattr(self.agent.provider, "name", "ollama"))
        if not any(r["id"] == cur_id and r["provider"] == cur_prov for r in out):
            out.insert(
                0,
                {"id": cur_id, "provider": cur_prov, "source": cur_prov, "detail": "active"},
            )
        return out

    def list_sessions(self) -> list[dict[str, Any]]:
        from butter.session.store import SessionStore

        ws = getattr(self.agent, "workspace_root", None)
        if ws is None:
            return []
        store = SessionStore(workspace=ws)
        items: list[dict[str, Any]] = []
        for info in store.list_sessions()[:20]:
            preview = info.id
            try:
                loaded = store.load_session(info.id)
                for msg in loaded.messages:
                    role = getattr(msg, "role", "")
                    text = str(getattr(msg, "content", "")).strip()
                    if role == "user" and text:
                        preview = text.splitlines()[0][:60]
                        break
            except Exception:
                pass
            items.append(
                {
                    "id": info.id,
                    "updated_at": info.updated_at,
                    "message_count": info.message_count,
                    "preview": preview,
                }
            )
        return items

    def load_session(self, session_id: str) -> dict[str, Any]:
        from butter.session.store import SessionStore

        ws = getattr(self.agent, "workspace_root", None)
        if ws is None:
            return {"ok": False, "error": "no workspace"}
        store = SessionStore(workspace=ws)
        loaded = store.load_session(session_id)
        self.agent.messages = list(loaded.messages)
        if hasattr(self.agent, "session_id"):
            self.agent.session_id = session_id
        ui_msgs: list[dict[str, str]] = []
        for msg in loaded.messages:
            role = str(getattr(msg, "role", ""))
            content = str(getattr(msg, "content", "") or "")
            if role in ("user", "assistant") and content.strip():
                ui_msgs.append({"role": role, "text": content})
        return {"ok": True, "id": session_id, "messages": ui_msgs}


def _make_handler(state: ServeState) -> type[BaseHTTPRequestHandler]:
    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _authorized(self) -> bool:
            auth = self.headers.get("Authorization", "")
            return secrets.compare_digest(auth, f"Bearer {state.token}")

        def _send_json(self, status: int, body: Any) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self, max_bytes: int = 1_000_000) -> dict[str, Any] | None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return None
            if length <= 0:
                return {}
            if length > max_bytes:
                raise ValueError(f"too_large:{max_bytes}")
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
                return data if isinstance(data, dict) else None
            except Exception:
                return None

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "version": __version__,
                        "capabilities": ["attachments_v2", "extras_consent", "health_v2"],
                    },
                )
                return
            if not self._authorized():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                return
            if self.path == "/settings":
                state.emit_context_budget()
                self._send_json(HTTPStatus.OK, state.read_settings())
                return
            if self.path == "/models":
                self._send_json(HTTPStatus.OK, {"models": state.list_models()})
                return
            if self.path == "/sessions":
                self._send_json(HTTPStatus.OK, {"sessions": state.list_sessions()})
                return
            if self.path == "/files" or self.path.startswith("/files?"):
                from urllib.parse import parse_qs, urlparse

                qs = parse_qs(urlparse(self.path).query)
                query_str = str(qs.get("q", [""])[0])
                try:
                    lim = int(qs.get("limit", ["50"])[0])
                except ValueError:
                    lim = 50
                self._send_json(
                    HTTPStatus.OK, {"files": state.list_workspace_files(query_str, lim)}
                )
                return
            if self.path == "/rules":
                self._send_json(HTTPStatus.OK, state.list_rules())
                return
            if self.path == "/modes":
                self._send_json(HTTPStatus.OK, {"modes": state.list_modes()})
                return
            if self.path == "/skills":
                self._send_json(HTTPStatus.OK, {"skills": state.list_skills()})
                return
            if self.path == "/attachments":
                self._send_json(HTTPStatus.OK, {"attachments": state.list_attachments()})
                return
            if self.path == "/integrations":
                self._send_json(HTTPStatus.OK, state.list_integrations())
                return
            if self.path == "/tools":
                self._send_json(HTTPStatus.OK, state.list_tools_info())
                return
            if self.path == "/memory":
                from butter.memory import MarkdownMemoryStore
                from butter.tools.memory import fact_mentions_file

                mstore = MarkdownMemoryStore(state.agent.workspace_root)
                facts = [
                    {
                        "id": str(f.id),
                        "text": f.text,
                        "tags": list(getattr(f, "tags", ()) or ()),
                        "mentions_file": fact_mentions_file(f.text),
                    }
                    for f in mstore.list()
                ]
                self._send_json(HTTPStatus.OK, {"facts": facts})
                return
            if self.path == "/baselines":
                self._send_json(HTTPStatus.OK, {"entries": state.list_baselines()})
                return
            if self.path.startswith("/baselines/hunks"):
                from urllib.parse import parse_qs, urlparse

                qs = parse_qs(urlparse(self.path).query)
                fpath = str(qs.get("path", [""])[0])
                bstore = state._get_baseline_store()
                hunks = bstore.list_hunks(fpath) if (bstore is not None and fpath) else []
                self._send_json(HTTPStatus.OK, {"path": fpath, "hunks": hunks})
                return
            if self.path == "/runs":
                self._send_json(HTTPStatus.OK, {"runs": state.list_runs()})
                return
            if self.path == "/runs/active":
                self._send_json(HTTPStatus.OK, state.get_active_run())
                return
            if self.path.startswith("/runs/") and self.path.endswith("/report"):
                rid = self.path[len("/runs/") : -len("/report")].strip("/")
                try:
                    self._send_json(HTTPStatus.OK, state.get_run_report(rid))
                except FileNotFoundError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            if self.path.startswith("/rules/"):
                rname = self.path[len("/rules/") :].split("?", 1)[0]
                try:
                    self._send_json(HTTPStatus.OK, {"rule": state.get_rule(rname)})
                except (FileNotFoundError, ValueError) as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            if self.path == "/events":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                q = state.subscribe()
                last_id_raw = self.headers.get("Last-Event-ID", "").strip()
                try:
                    last_id = int(last_id_raw) if last_id_raw else 0
                except ValueError:
                    last_id = 0
                try:
                    self.wfile.write(b": connected\n\n")
                    if last_id > 0:
                        with state._lock:
                            replay = [
                                item for item in state._event_buffer if item[0] > last_id
                            ]
                        for seq, rname, rpayload in replay:
                            rmsg = (
                                f"id: {seq}\nevent: {rname}\n"
                                f"data: {json.dumps(rpayload)}\n\n"
                            ).encode("utf-8")
                            self.wfile.write(rmsg)
                    self.wfile.flush()
                    while True:
                        try:
                            name, payload = q.get(timeout=15.0)
                            with state._lock:
                                cur_seq = state._event_seq
                            msg = (
                                f"id: {cur_seq}\nevent: {name}\n"
                                f"data: {json.dumps(payload)}\n\n"
                            ).encode("utf-8")
                        except Empty:
                            msg = b": keepalive\n\n"
                        self.wfile.write(msg)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return
                except Exception as exc:
                    try:
                        err_payload = json.dumps(
                            {"message": str(exc), "details": traceback.format_exc()}
                        )
                        err_msg = f"event: error\ndata: {err_payload}\n\n".encode()
                        self.wfile.write(err_msg)
                        self.wfile.flush()
                    except OSError:
                        pass
                    return
                finally:
                    state.unsubscribe(q)
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorized():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                return
            max_body = 35_000_000 if self.path == "/attachments/upload" else 1_000_000
            try:
                body = self._read_json(max_bytes=max_body)
            except ValueError:
                max_mb = 25 if self.path == "/attachments/upload" else 1
                self.close_connection = True
                err_body: dict[str, Any] = {"error": f"File too large, max {max_mb} MB"}
                if self.path == "/attachments/upload":
                    err_body["ok"] = False
                self._send_json(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    err_body,
                )
                return
            if body is None:
                bad_body: dict[str, Any] = {"error": "invalid json"}
                if self.path == "/attachments/upload":
                    bad_body["ok"] = False
                self._send_json(HTTPStatus.BAD_REQUEST, bad_body)
                return
            if self.path == "/task":
                prompt = str(body.get("prompt", "")).strip()
                if not prompt:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "empty prompt"})
                    return
                raw_atts = body.get("attachments")
                atts = raw_atts if isinstance(raw_atts, list) else []
                if not state.start_task(prompt, attachments=atts):
                    self._send_json(HTTPStatus.CONFLICT, {"error": "task already running"})
                    return
                self._send_json(HTTPStatus.ACCEPTED, {"accepted": True, "warnings": []})
                return
            if self.path == "/permission":
                perm_id = str(body.get("id", ""))
                choice = str(body.get("choice", ""))
                if not state.resolve_permission(perm_id, choice):
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "unknown permission or choice"})
                    return
                self._send_json(HTTPStatus.OK, {"ok": True})
                return
            if self.path == "/settings":
                updated = state.update_settings(body)
                state.emit_context_budget()
                self._send_json(HTTPStatus.OK, updated)
                return
            if self.path == "/attachments/upload":
                name = str(body.get("name", "")).strip()
                b64 = str(body.get("content_base64", "")).strip()
                src = str(body.get("source", "picker")).strip()
                if not name or not b64:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": "missing name or content_base64"},
                    )
                    return
                try:
                    att_dict = state.upload_attachment(
                        name=name, content_base64=b64, source=src
                    )
                    self._send_json(HTTPStatus.OK, {"ok": True, "attachment": att_dict})
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            if self.path == "/attachments/delete":
                att_id = str(body.get("id", "")).strip()
                if not att_id:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "missing id"})
                    return
                self._send_json(
                    HTTPStatus.OK, {"ok": state.delete_attachment(att_id)}
                )
                return
            if self.path == "/extras/ensure":
                from butter.attachments.extras import check_missing_extras

                self._send_json(HTTPStatus.OK, {"ok": True, "missing": check_missing_extras()})
                return
            if self.path == "/extras/install":
                from butter.attachments.extras import (
                    ExtraGroup,
                    ensure_extra_installed,
                    set_always_install_enabled,
                )
                from butter.attachments.store import AttachmentStore

                grp_raw = str(body.get("group", "ocr")).strip().lower()
                if grp_raw not in ("ocr", "docs", "search"):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "unknown extra group"})
                    return
                grp: ExtraGroup = grp_raw  # type: ignore[assignment]
                always = bool(body.get("always", False))
                att_id = str(body.get("attachment_id", "")).strip()
                if always:
                    set_always_install_enabled(True)
                cfg = getattr(state.agent, "config", None)
                offline = bool(getattr(cfg, "offline", False) or getattr(cfg, "no_web", False))

                def _install_bg() -> None:
                    ok, msg = ensure_extra_installed(grp, offline=offline)
                    state.emit_custom_event(
                        "extras_install_result",
                        {
                            "ok": ok,
                            "group": grp,
                            "message": msg,
                            "attachment_id": att_id,
                            "missing": state.list_integrations().get("missing_extras", {}),
                        },
                    )
                    if ok and att_id:
                        ws = state._workspace_root()
                        if ws is not None:
                            st = AttachmentStore(ws)
                            meta = st.load_meta(att_id)
                            if meta is not None:
                                state._start_attachment_extraction(st, meta)

                threading.Thread(target=_install_bg, daemon=True).start()
                self._send_json(HTTPStatus.ACCEPTED, {"ok": True, "installing": grp})
                return
            if self.path == "/attachments/retry":
                ws = state._workspace_root()
                if ws is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "no workspace"})
                    return
                att_id = str(body.get("id", "")).strip()
                from butter.attachments.store import AttachmentStore

                st = AttachmentStore(ws)
                meta = st.load_meta(att_id)
                if meta is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "attachment not found"})
                    return
                state._start_attachment_extraction(st, meta)
                self._send_json(HTTPStatus.OK, {"ok": True, "status": "processing"})
                return
            if self.path == "/attachments/clear":
                ws = state._workspace_root()
                if ws is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "no workspace"})
                    return
                from butter.attachments.store import AttachmentStore

                st = AttachmentStore(ws)
                items = st.list_attachments()
                cleared = sum(1 for a in items if st.delete(a.id))
                self._send_json(HTTPStatus.OK, {"ok": True, "cleared": cleared})
                return
            if self.path == "/integrations/search":
                action = str(body.get("action", "status")).strip().lower()
                from butter.web.setup import (
                    managed_searxng_status,
                    start_managed_searxng,
                    stop_managed_searxng,
                    test_searxng_instance,
                )

                if action == "start":
                    ok, msg = start_managed_searxng()
                elif action == "stop":
                    ok, msg = stop_managed_searxng()
                elif action == "test":
                    ok, msg, _ = test_searxng_instance()
                else:
                    ok, msg = True, "Status refreshed."
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": ok, "message": msg, "searxng": managed_searxng_status()},
                )
                return
            if self.path == "/integrations/mcp":
                ws = state._workspace_root()
                if ws is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "no workspace"})
                    return
                action = str(body.get("action", "")).strip().lower()
                name = str(body.get("name", "")).strip().lower()
                from butter.mcp.presets import (
                    add_mcp_preset,
                    list_mcp_servers_summary,
                    remove_mcp_server,
                )

                try:
                    if action == "add":
                        add_mcp_preset(ws, name)
                    elif action == "remove":
                        remove_mcp_server(ws, name)
                    else:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "unknown action"})
                        return
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "mcp_servers": list_mcp_servers_summary(ws)},
                    )
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if self.path == "/stop":
                self._send_json(HTTPStatus.OK, {"stopped": state.stop_task()})
                return
            if self.path == "/retry":
                if not state._last_prompt:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "nothing to retry"})
                    return
                if not state.start_task(state._last_prompt):
                    self._send_json(HTTPStatus.CONFLICT, {"error": "task already running"})
                    return
                self._send_json(HTTPStatus.ACCEPTED, {"accepted": True})
                return
            if self.path == "/key":
                from butter.providers.keys import list_auth_statuses

                prov = str(body.get("provider", "")).strip()
                sec = str(body.get("secret", "")).strip()
                if not prov or not sec:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "missing provider/secret"})
                    return
                msg = state.save_api_key(prov, sec)
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "message": msg, "keys": list_auth_statuses()},
                )
                return
            if self.path == "/new_session":
                if state._on_new_session is not None:
                    state._on_new_session()
                else:
                    state.agent.messages = []
                state.emit_context_budget()
                self._send_json(HTTPStatus.OK, {"ok": True})
                return
            if self.path == "/load_session":
                sid = str(body.get("id", "")).strip()
                if not sid:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "missing session id"})
                    return
                try:
                    loaded = state.load_session(sid)
                    state.emit_context_budget()
                    self._send_json(HTTPStatus.OK, loaded)
                except Exception as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            if self.path == "/command":
                cmd = str(body.get("command", "")).strip()
                if not cmd:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "missing command"})
                    return
                self._send_json(HTTPStatus.OK, state.run_command(cmd))
                return
            if self.path == "/baselines/accept":
                bstore = state._get_baseline_store()
                if bstore is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "no workspace"})
                    return
                if body.get("all"):
                    res = bstore.accept_all()
                elif body.get("path"):
                    res = bstore.accept_file(str(body["path"]))
                else:
                    res = {"ok": False, "error": "missing path or all"}
                state.emit_custom_event("baselines_updated", {"entries": state.list_baselines()})
                self._send_json(HTTPStatus.OK, res)
                return
            if self.path == "/baselines/reject":
                bstore = state._get_baseline_store()
                if bstore is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "no workspace"})
                    return
                force = bool(body.get("force", False))
                if body.get("all"):
                    res = bstore.reject_all(force=force)
                elif body.get("message_id"):
                    res = bstore.reject_message(str(body["message_id"]), force=force)
                elif body.get("path"):
                    res = bstore.reject_file(str(body["path"]), force=force)
                else:
                    res = {"ok": False, "error": "missing path, message_id, or all"}
                state.emit_custom_event("baselines_updated", {"entries": state.list_baselines()})
                self._send_json(HTTPStatus.OK, res)
                return
            if self.path == "/baselines/hunk/accept":
                bstore = state._get_baseline_store()
                if bstore is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "no workspace"})
                    return
                res = bstore.accept_hunk(str(body.get("path", "")), str(body.get("hunk_id", "")))
                state.emit_custom_event("baselines_updated", {"entries": state.list_baselines()})
                self._send_json(HTTPStatus.OK, res)
                return
            if self.path == "/baselines/hunk/reject":
                bstore = state._get_baseline_store()
                if bstore is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "no workspace"})
                    return
                res = bstore.reject_hunk(str(body.get("path", "")), str(body.get("hunk_id", "")))
                state.emit_custom_event("baselines_updated", {"entries": state.list_baselines()})
                self._send_json(HTTPStatus.OK, res)
                return
            if self.path == "/memory/delete":
                from butter.memory import MarkdownMemoryStore

                fid_raw = str(body.get("id", "")).strip()
                if not fid_raw:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "missing id"})
                    return
                try:
                    fid = int(fid_raw)
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid id"})
                    return
                mstore = MarkdownMemoryStore(state.agent.workspace_root)
                ok_del = mstore.delete(fid)
                self._send_json(HTTPStatus.OK, {"ok": bool(ok_del)})
                return
            if self.path == "/skills":
                ws = state._workspace_root()
                if ws is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "no workspace"})
                    return
                from butter.skills.loader import save_workspace_skill

                name = str(body.get("name", "")).strip()
                desc = str(body.get("description", "")).strip()
                instr = str(body.get("instructions", "")).strip()
                overwrite = bool(body.get("overwrite", False))
                try:
                    save_workspace_skill(
                        ws, name=name, description=desc, instructions=instr, overwrite=overwrite
                    )
                    self._send_json(HTTPStatus.OK, {"ok": True, "skills": state.list_skills()})
                except FileExistsError as exc:
                    self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if self.path == "/skills/toggle":
                ws = state._workspace_root()
                if ws is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "no workspace"})
                    return
                from butter.skills.loader import set_skill_enabled

                name = str(body.get("name", "")).strip()
                enabled = bool(body.get("enabled", True))
                try:
                    res = set_skill_enabled(ws, name, enabled)
                    self._send_json(
                        HTTPStatus.OK, {"ok": True, **res, "skills": state.list_skills()}
                    )
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if self.path == "/skills/delete":
                ws = state._workspace_root()
                if ws is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "no workspace"})
                    return
                from butter.skills.loader import delete_workspace_skill

                name = str(body.get("name", "")).strip()
                try:
                    ok = delete_workspace_skill(ws, name)
                    if not ok:
                        self._send_json(
                            HTTPStatus.NOT_FOUND, {"error": f"Workspace skill '{name}' not found."}
                        )
                        return
                    self._send_json(HTTPStatus.OK, {"ok": True, "skills": state.list_skills()})
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if self.path == "/rules":
                try:
                    self._send_json(HTTPStatus.CREATED, {"rule": state.create_rule(body)})
                except FileExistsError as exc:
                    self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if self.path == "/modes":
                try:
                    self._send_json(HTTPStatus.CREATED, {"mode": state.create_mode(body)})
                except FileExistsError as exc:
                    self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if self.path.startswith("/modes/") and self.path.endswith("/validate"):
                mid = self.path[len("/modes/") : -len("/validate")].strip("/")
                try:
                    self._send_json(HTTPStatus.OK, state.validate_mode(mid))
                except (FileNotFoundError, ValueError) as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_PUT(self) -> None:  # noqa: N802
            if not self._authorized():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                return
            max_body = 35_000_000 if self.path == "/attachments/upload" else 1_000_000
            try:
                body = self._read_json(max_bytes=max_body)
            except ValueError:
                max_mb = 25 if self.path == "/attachments/upload" else 1
                self.close_connection = True
                err_body: dict[str, Any] = {"error": f"File too large, max {max_mb} MB"}
                if self.path == "/attachments/upload":
                    err_body["ok"] = False
                self._send_json(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    err_body,
                )
                return
            if body is None:
                bad_body: dict[str, Any] = {"error": "invalid json"}
                if self.path == "/attachments/upload":
                    bad_body["ok"] = False
                self._send_json(HTTPStatus.BAD_REQUEST, bad_body)
                return
            if self.path.startswith("/rules/"):
                rname = self.path[len("/rules/") :].split("?", 1)[0]
                try:
                    self._send_json(HTTPStatus.OK, {"rule": state.update_rule(rname, body)})
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if self.path.startswith("/modes/"):
                mid = self.path[len("/modes/") :].split("?", 1)[0]
                try:
                    self._send_json(HTTPStatus.OK, {"mode": state.update_mode(mid, body)})
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_PATCH(self) -> None:  # noqa: N802
            if not self._authorized():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                return
            max_body = 35_000_000 if self.path == "/attachments/upload" else 1_000_000
            try:
                body = self._read_json(max_bytes=max_body)
            except ValueError:
                max_mb = 25 if self.path == "/attachments/upload" else 1
                self.close_connection = True
                err_body: dict[str, Any] = {"error": f"File too large, max {max_mb} MB"}
                if self.path == "/attachments/upload":
                    err_body["ok"] = False
                self._send_json(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    err_body,
                )
                return
            if body is None:
                bad_body: dict[str, Any] = {"error": "invalid json"}
                if self.path == "/attachments/upload":
                    bad_body["ok"] = False
                self._send_json(HTTPStatus.BAD_REQUEST, bad_body)
                return
            if self.path.startswith("/rules/"):
                rname = self.path[len("/rules/") :].split("?", 1)[0]
                if "enabled" not in body:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "missing enabled"})
                    return
                try:
                    self._send_json(
                        HTTPStatus.OK, {"rule": state.toggle_rule(rname, bool(body["enabled"]))}
                    )
                except (FileNotFoundError, ValueError) as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_DELETE(self) -> None:  # noqa: N802
            if not self._authorized():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                return
            if self.path.startswith("/rules/"):
                rname = self.path[len("/rules/") :].split("?", 1)[0]
                try:
                    ok = state.delete_rule(rname)
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                if not ok:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                    return
                self._send_json(HTTPStatus.OK, {"ok": True})
                return
            if self.path.startswith("/modes/"):
                mid = self.path[len("/modes/") :].split("?", 1)[0]
                try:
                    ok = state.delete_mode(mid)
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                if not ok:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                    return
                self._send_json(HTTPStatus.OK, {"ok": True})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    return _Handler


def create_serve_server(
    state: ServeState,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
) -> ThreadingHTTPServer:
    """Create a localhost-only ThreadingHTTPServer bound to ``host:port``."""
    if host.strip().lower() not in LOOPBACK_HOSTS:
        raise ValueError(f"butter serve refuses non-loopback host '{host}'.")
    return ThreadingHTTPServer((host, port), _make_handler(state))
