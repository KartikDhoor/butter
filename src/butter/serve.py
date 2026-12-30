"""Localhost-only HTTP + SSE server for Butter (Session 9.7)."""

from __future__ import annotations

import json
import secrets
import threading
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
    Event,
    PermissionNeeded,
    ProviderCallFinished,
    ProviderCallStarted,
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
    if isinstance(event, ProviderCallFinished):
        return "provider_finished", {}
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
        self._unsub = agent.event_bus.subscribe(self._on_event)
        self._prev_prompt_fn = agent.executor.prompt_fn
        agent.executor.prompt_fn = self._prompt_via_event_bus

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

    def _on_event(self, event: Event) -> None:
        perm_id: str | None = None
        if isinstance(event, PermissionNeeded):
            perm_id = secrets.token_hex(8)
            with self._lock:
                self._pending_permissions[perm_id] = event
        name, payload = serialize_event(event, perm_id=perm_id)
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            q.put((name, payload))

    def subscribe(self) -> Queue[tuple[str, dict[str, Any]]]:
        q: Queue[tuple[str, dict[str, Any]]] = Queue()
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: Queue[tuple[str, dict[str, Any]]]) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def start_task(self, prompt: str) -> bool:
        with self._lock:
            if self._task_running:
                return False
            self._task_running = True
            cancel_ev = threading.Event()
            self._cancel_event = cancel_ev

        def _worker() -> None:
            try:
                if self._task_runner is not None:
                    self._task_runner(prompt, cancel_ev)
                else:
                    self.agent.run(prompt, cancel_event=cancel_ev)
            except Exception as exc:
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

        def _read_json(self) -> dict[str, Any] | None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return None
            if length <= 0 or length > 1_000_000:
                return {}
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
                return data if isinstance(data, dict) else None
            except Exception:
                return None

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                self._send_json(HTTPStatus.OK, {"ok": True, "version": __version__})
                return
            if not self._authorized():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                return
            if self.path == "/settings":
                self._send_json(HTTPStatus.OK, state.read_settings())
                return
            if self.path == "/models":
                self._send_json(HTTPStatus.OK, {"models": state.list_models()})
                return
            if self.path == "/sessions":
                self._send_json(HTTPStatus.OK, {"sessions": state.list_sessions()})
                return
            if self.path == "/events":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                q = state.subscribe()
                try:
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                    while True:
                        try:
                            name, payload = q.get(timeout=15.0)
                            msg = f"event: {name}\ndata: {json.dumps(payload)}\n\n".encode("utf-8")
                        except Empty:
                            msg = b": keepalive\n\n"
                        self.wfile.write(msg)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return
                finally:
                    state.unsubscribe(q)
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorized():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                return
            body = self._read_json()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid json"})
                return
            if self.path == "/task":
                prompt = str(body.get("prompt", "")).strip()
                if not prompt:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "empty prompt"})
                    return
                if not state.start_task(prompt):
                    self._send_json(HTTPStatus.CONFLICT, {"error": "task already running"})
                    return
                self._send_json(HTTPStatus.ACCEPTED, {"accepted": True})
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
                self._send_json(HTTPStatus.OK, updated)
                return
            if self.path == "/stop":
                self._send_json(HTTPStatus.OK, {"stopped": state.stop_task()})
                return
            if self.path == "/key":
                prov = str(body.get("provider", "")).strip()
                sec = str(body.get("secret", "")).strip()
                if not prov or not sec:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "missing provider/secret"})
                    return
                msg = state.save_api_key(prov, sec)
                self._send_json(HTTPStatus.OK, {"ok": True, "message": msg})
                return
            if self.path == "/new_session":
                if state._on_new_session is not None:
                    state._on_new_session()
                else:
                    state.agent.messages = []
                self._send_json(HTTPStatus.OK, {"ok": True})
                return
            if self.path == "/load_session":
                sid = str(body.get("id", "")).strip()
                if not sid:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "missing session id"})
                    return
                try:
                    self._send_json(HTTPStatus.OK, state.load_session(sid))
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
