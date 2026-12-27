"""Outbound data guard, payload preview, and audit tests (Session 8.2)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from butter.planner.outbound import (
    IGNORE_RELPATH,
    TOKEN_CAPS,
    OutboundPayloadError,
    OutboundSection,
    audit_record,
    build_outbound,
    format_payload_preview,
    load_ignore_patterns,
    matches_ignore,
    normalize_relpath,
)
from butter.planner.provider import PlannerGateway
from butter.planner.runtime import PlannerRuntime
from butter.providers.fake import FakeProvider
from butter.session.audit import REDACTED, AuditLogger

CANARY_KEY = "sk-canary-outbound-9876543210"
CANARY_ENV = "CANARY_ENV_SECRET=sk-env-canary-1234567890"


def _outbound(
    root: Path,
    kind: str = "plan",
    sections: tuple[OutboundSection, ...] = (),
    **kwargs: object,
):
    """Build one outbound payload for a test workspace."""
    return build_outbound(root, kind, "Stable system prompt.", sections, **kwargs)


def test_filters_sensitive_files_even_as_snippets(tmp_path: Path) -> None:
    for rel in (
        ".env",
        ".env.local",
        "certs/server.pem",
        "id_rsa",
        ".butter/config.toml",
        ".git/config",
    ):
        payload = _outbound(
            tmp_path,
            sections=(
                OutboundSection(name="task", text="fix the bug", trim=False),
                OutboundSection(
                    name="leak",
                    text=f"{CANARY_ENV} in {rel}",
                    files=(rel,),
                ),
            ),
        )
        assert rel not in payload.files
        assert CANARY_ENV not in payload.text
        assert "excluded sensitive file(s)" in " ".join(payload.notes)


def test_masks_api_keys_and_counts_redactions(tmp_path: Path) -> None:
    payload = _outbound(
        tmp_path,
        sections=(
            OutboundSection(
                name="code",
                text=f"token = '{CANARY_KEY}'\n{CANARY_ENV}",
                files=("src/app.py",),
                trim=False,
            ),
        ),
    )
    assert CANARY_KEY not in payload.text
    assert CANARY_ENV not in payload.text
    assert REDACTED in payload.text
    assert payload.redactions >= 2


def test_extra_secrets_are_masked(tmp_path: Path) -> None:
    payload = _outbound(
        tmp_path,
        sections=(
            OutboundSection(
                name="task",
                text="use my secret value xyzzy-special-token",
                trim=False,
            ),
        ),
        extra_secrets=("xyzzy-special-token",),
    )
    assert "xyzzy-special-token" not in payload.text
    assert payload.redactions == 1


def test_workspace_absolute_paths_become_relative(tmp_path: Path) -> None:
    abs_path = (tmp_path / "src" / "app.py").as_posix()
    payload = _outbound(
        tmp_path,
        sections=(
            OutboundSection(
                name="outline",
                text=f"Outline of {abs_path} (line 4)",
                files=(abs_path,),
                trim=False,
            ),
        ),
    )
    assert abs_path not in payload.text
    assert "src/app.py" in payload.text
    assert abs_path not in payload.files
    assert payload.files == ("src/app.py",)


def test_private_memory_facts_never_reach_outbound(tmp_path: Path) -> None:
    from butter.planner.config import PlannerConfig

    class _Fact:
        def __init__(self, text: str, tags: tuple[str, ...]) -> None:
            self.text = text
            self.tags = tags

    class _Memory:
        def search(self, _query: str, limit: int = 8):
            return [
                _Fact("private canary fact 42", ("private", "project")),
                _Fact("public fact about routing", ("project",)),
            ]

    runtime = PlannerRuntime(
        tmp_path,
        PlannerConfig(mode="always"),
        provider=FakeProvider(["pong"]),
        memory_index=_Memory(),
        input_fn=lambda _p: "",
    )
    payload = runtime.build_plan_payload("Update routing", ("src/app.py",))
    assert "private canary fact 42" not in payload.text
    assert "public fact about routing" in payload.text


def test_ignore_file_excludes_user_paths(tmp_path: Path) -> None:
    ignore_file = tmp_path / IGNORE_RELPATH
    ignore_file.parent.mkdir(parents=True, exist_ok=True)
    ignore_file.write_text(
        "# comment\nsecrets/\n*.generated.ts\n!secrets/keep.txt\n",
        encoding="utf-8",
    )
    patterns = load_ignore_patterns(tmp_path)
    assert matches_ignore("secrets/api.txt", patterns)
    assert matches_ignore("src/gen.generated.ts", patterns)
    assert matches_ignore("secrets/keep.txt", patterns) is False

    payload = _outbound(
        tmp_path,
        sections=(
            OutboundSection(name="task", text="refactor", trim=False),
            OutboundSection(
                name="outline",
                text="SECRET_CANARY hidden content",
                files=("secrets/api.txt", "src/gen.generated.ts"),
            ),
        ),
    )
    assert "SECRET_CANARY" not in payload.text
    assert payload.files == ()
    assert "excluded ignored file(s)" in " ".join(payload.notes)
    assert set(payload.ignored) == {"secrets/api.txt", "src/gen.generated.ts"}


def test_preview_hash_equals_sent_payload_hash(tmp_path: Path) -> None:
    payload = _outbound(
        tmp_path,
        sections=(OutboundSection(name="task", text="Fix login", trim=False),),
    )
    assert payload.sha256 == hashlib.sha256(
        f"{payload.system}\x00{payload.user}".encode("utf-8")
    ).hexdigest()
    preview = format_payload_preview(
        payload, provider="deepseek", model="deepseek-chat", limit=20
    )
    assert payload.sha256 in preview
    assert "kind:      plan" in preview
    assert "provider:  deepseek" in preview
    assert "tokens:    ~" in preview
    assert "preview:   first part only" in preview


def test_audit_record_contains_metadata_and_optional_masked_text(tmp_path: Path) -> None:
    payload = _outbound(
        tmp_path,
        sections=(
            OutboundSection(
                name="task",
                text=f"Fix {CANARY_KEY}",
                files=("src/app.py",),
                trim=False,
            ),
        ),
    )
    record = audit_record(
        payload,
        provider="deepseek",
        model="deepseek-chat",
        prompt_version="plan-1",
    )
    assert record["kind"] == "plan"
    assert record["payload_sha256"] == payload.sha256
    assert record["token_estimate"] == payload.tokens
    assert record["files"] == ["src/app.py"]
    assert record["redactions"] == payload.redactions
    assert "payload_text" not in record
    masked = audit_record(
        payload,
        provider="deepseek",
        model="deepseek-chat",
        prompt_version="plan-1",
        stored_text=payload.text,
    )
    assert CANARY_KEY not in masked["payload_text"]
    assert REDACTED in masked["payload_text"]


def test_cap_trims_outlines_before_facts(tmp_path: Path) -> None:
    outline = "Outline of src/a.py\n" + ("def big_function():  (line 1)\n" * 120)
    facts = "Known project facts: " + ("important project note " * 30)
    payload = build_outbound(
        tmp_path,
        "plan",
        "System.",
        (
            OutboundSection(name="task", text="Refactor", trim=False),
            OutboundSection(name="outlines", text=outline, trim=True),
            OutboundSection(name="facts", text=facts, trim=True),
        ),
        max_tokens=120,
        trim_order=("outlines", "facts"),
    )
    assert payload.trimmed
    assert payload.tokens <= 120
    assert "important project note" in payload.user
    notes = " ".join(payload.notes)
    assert "section 'outlines'" in notes
    assert "section 'facts'" in notes
    assert notes.index("section 'outlines'") < notes.index("section 'facts'")


def test_unknown_kind_raises(tmp_path: Path) -> None:
    with pytest.raises(OutboundPayloadError, match="Unknown outbound kind"):
        _outbound(tmp_path, kind="arbitrary")


def test_normalize_relpath() -> None:
    assert normalize_relpath(".\\src\\.\\app.py") == "src/app.py"
    assert normalize_relpath("./src/app.py") == "src/app.py"


def test_gateway_rejects_raw_text_and_logs_one_audit_event(tmp_path: Path) -> None:
    from butter.core import Message
    from butter.providers.base import ChatResponse

    audit = AuditLogger(tmp_path)
    provider = FakeProvider([ChatResponse(message=Message(role="assistant", content="pong"))])
    gateway = PlannerGateway(
        provider, provider_name="deepseek", model="deepseek-chat", audit_logger=audit
    )
    payload = _outbound(
        tmp_path,
        sections=(OutboundSection(name="ping", text="Reply pong", trim=False),),
    )
    with pytest.raises(Exception, match="build_outbound"):
        gateway.complete("raw text")  # type: ignore[arg-type]
    assert len(provider.recorded_calls) == 0

    response = gateway.complete(payload)
    assert response.text == "pong"
    assert response.payload_sha256 == payload.sha256
    assert len(provider.recorded_calls) == 1
    events = [
        json.loads(line)
        for line in audit.jsonl_path.read_text(encoding="utf-8").splitlines()
    ]
    assert len(events) == 1
    assert events[0]["type"] == "planner_outbound"
    assert events[0]["payload_sha256"] == payload.sha256
    assert events[0]["provider"] == "deepseek"


def test_verbose_payloads_masks_stored_text(tmp_path: Path) -> None:
    audit = AuditLogger(tmp_path)
    provider = FakeProvider(["pong"])
    gateway = PlannerGateway(
        provider,
        provider_name="deepseek",
        model="deepseek-chat",
        audit_logger=audit,
        verbose_payloads=True,
    )
    payload = _outbound(
        tmp_path,
        sections=(
            OutboundSection(name="task", text=f"Use {CANARY_KEY}", trim=False),
        ),
    )
    gateway.complete(payload)
    event = json.loads(audit.jsonl_path.read_text(encoding="utf-8").strip())
    assert CANARY_KEY not in event["payload_text"]
    assert REDACTED in event["payload_text"]


def test_single_outbound_choke_point_scan() -> None:
    """No module outside planner/outbound.py or provider.py may construct outbound text."""
    src = Path(__file__).resolve().parent.parent / "src" / "butter"
    provider_gateways = []
    for py_file in sorted((src / "planner").glob("*.py")):
        for lineno, line in enumerate(py_file.read_text(encoding="utf-8").splitlines(), 1):
            if "self.provider.chat(" in line or "provider.chat(" in line:
                provider_gateways.append(f"{py_file.name}:{lineno}")
    assert len(provider_gateways) == 1
    assert provider_gateways[0].startswith("provider.py:")
    assert TOKEN_CAPS["escalate"] == 2000
