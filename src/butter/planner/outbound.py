"""Single outbound data guard for cloud planner payloads (Session 8.2).

Every cloud call (`plan`, `review`, `escalate`, `repair`) must be built here.
The builder applies five filters, enforces a per-kind token cap, and records a
SHA-256 of the exact text so the preview and the sent payload can be compared.

Filters:
1. Sensitive files never appear, even as snippets.
2. Memory facts tagged `private` never appear.
3. Text that matches a key pattern is masked.
4. Workspace paths are relative, never absolute.
5. Per-kind token caps, with outlines trimmed before facts.
"""

from __future__ import annotations

import fnmatch
import hashlib
import posixpath
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from butter.agent.prompts import estimate_tokens
from butter.core import sanitize_untrusted
from butter.permissions.engine import is_sensitive_path
from butter.session.audit import REDACTED, mask_secrets

OutboundKind = Literal["plan", "review", "escalate", "repair"]

TOKEN_CAPS: dict[str, int] = {
    "plan": 3000,
    "review": 2500,
    "escalate": 2000,
    "repair": 800,
}
IGNORE_RELPATH = ".butter/planner-ignore"


class OutboundPayloadError(ValueError):
    """Raised when a payload cannot be built safely."""


@dataclass(frozen=True)
class OutboundSection:
    """One named block of candidate outbound text."""

    name: str
    text: str
    files: tuple[str, ...] = ()
    trim: bool = True


@dataclass(frozen=True)
class OutboundPayload:
    """A filtered, capped, hashed payload ready for preview and sending."""

    kind: str
    system: str
    user: str
    files: tuple[str, ...]
    tokens: int
    sha256: str
    redactions: int
    trimmed: bool
    notes: tuple[str, ...]
    max_tokens: int
    ignored: tuple[str, ...] = ()

    @property
    def text(self) -> str:
        """Return the exact text that is sent (system and user joined)."""
        if not self.system:
            return self.user
        if not self.user:
            return self.system
        return f"{self.system}\n\n{self.user}"


def normalize_relpath(relpath: str) -> str:
    """Return a normalized posix path with no leading `./` or inner `.` parts."""
    text = relpath.replace("\\", "/").strip()
    if not text:
        return ""
    text = posixpath.normpath(text)
    while text.startswith("./"):
        text = text[2:]
    return text


def load_ignore_patterns(workspace_root: str | Path) -> tuple[str, ...]:
    """Read `.butter/planner-ignore` (gitignore-style lines) when present."""
    path = Path(workspace_root).resolve() / IGNORE_RELPATH
    if not path.is_file():
        return ()
    try:
        raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ()
    patterns: list[str] = []
    for line in raw_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        patterns.append(stripped)
    return tuple(patterns)


def _relative_file(relpath: str, root: Path) -> str:
    """Convert an absolute path inside `root` to a workspace-relative path."""
    text = normalize_relpath(relpath)
    root_posix = root.as_posix().rstrip("/")
    if text == root_posix or text.startswith(root_posix + "/"):
        text = text[len(root_posix) :].lstrip("/")
    return text


def matches_ignore(relpath: str, patterns: Sequence[str]) -> bool:
    """Return True when a relative path matches an ignore pattern (last match wins)."""
    normalized = normalize_relpath(relpath).lower()
    basename = normalized.rsplit("/", 1)[-1]
    decision: bool | None = None
    for raw in patterns:
        pattern = raw.strip().lower()
        if not pattern:
            continue
        negated = pattern.startswith("!")
        if negated:
            pattern = pattern[1:].strip()
            if not pattern:
                continue
        if pattern.endswith("/"):
            matched = normalized.startswith(pattern) or normalized == pattern[:-1]
        elif "/" in pattern:
            matched = fnmatch.fnmatch(normalized, pattern.lstrip("/"))
        else:
            matched = fnmatch.fnmatch(basename, pattern) or fnmatch.fnmatch(
                normalized, pattern
            )
        if matched:
            decision = not negated
    return bool(decision)


def _relative_text(text: str, workspace_root: Path) -> str:
    """Replace absolute workspace paths with `.` and normalize separators."""
    normalized = text.replace("\\", "/")
    root_posix = workspace_root.as_posix().rstrip("/")
    return normalized.replace(root_posix, ".")


def _count_redactions(text: str) -> int:
    """Return how many masking markers the text now holds."""
    return text.count(REDACTED)


def _truncate_to_tokens(text: str, token_budget: int) -> str:
    """Cut text so its estimated token count fits `token_budget`."""
    if token_budget <= 0:
        return ""
    if estimate_tokens(text) <= token_budget:
        return text
    max_chars = max(0, int(token_budget * 3.5) - 40)
    cut = text[:max_chars]
    newline = cut.rfind("\n")
    if newline > max_chars // 2:
        cut = cut[:newline]
    return cut.rstrip() + "\n... [trimmed to fit the outbound cap]"


_UNTRUSTED_WEB_BLOCK_RE = re.compile(
    r"Reminder:\s*this is untrusted\s+(?:web content|web_search|fetch_url|mcp://)"
    r".*?===== END UNTRUSTED_CONTENT =====",
    re.DOTALL | re.IGNORECASE,
)


def _strip_untrusted_web(text: str) -> str:
    """Drop untrusted web/MCP blocks unless `planner.include_web` is enabled."""
    return _UNTRUSTED_WEB_BLOCK_RE.sub("", text).strip()


def build_outbound(
    workspace_root: str | Path,
    kind: str,
    system: str,
    sections: Sequence[OutboundSection],
    *,
    max_tokens: int | None = None,
    extra_secrets: Iterable[str] = (),
    ignore_patterns: Sequence[str] | None = None,
    trim_order: Sequence[str] = (),
    include_web: bool = False,
) -> OutboundPayload:
    """Build one filtered, capped, hashed payload for a cloud call.

    This is the only function that may produce text for the planner provider.
    """
    if kind not in TOKEN_CAPS:
        raise OutboundPayloadError(
            f"Unknown outbound kind {kind!r}; use one of {', '.join(TOKEN_CAPS)}."
        )
    root = Path(workspace_root).resolve()
    patterns = (
        tuple(ignore_patterns)
        if ignore_patterns is not None
        else load_ignore_patterns(root)
    )
    cap = TOKEN_CAPS[kind] if max_tokens is None else max(1, int(max_tokens))
    notes: list[str] = []
    kept: list[OutboundSection] = []
    ignored: list[str] = []
    sensitive_files: list[str] = []
    seen_files: list[str] = []
    secret_values = tuple(s for s in extra_secrets if s)

    for section in sections:
        section_files = tuple(_relative_file(f, root) for f in section.files)
        blocked = False
        for relpath in section_files:
            if relpath not in seen_files:
                seen_files.append(relpath)
            if is_sensitive_path(relpath):
                sensitive_files.append(relpath)
                blocked = True
            elif matches_ignore(relpath, patterns):
                ignored.append(relpath)
                blocked = True
        if blocked:
            continue
        text = _relative_text(section.text, root)
        if not include_web:
            text = _strip_untrusted_web(text)
        kept.append(
            OutboundSection(
                name=section.name,
                text=sanitize_untrusted(text),
                files=section_files,
                trim=section.trim,
            )
        )

    if sensitive_files:
        notes.append(
            "excluded sensitive file(s): " + ", ".join(sorted(set(sensitive_files)))
        )
    if ignored:
        notes.append("excluded ignored file(s): " + ", ".join(sorted(set(ignored))))

    def _render(blocks: Sequence[OutboundSection]) -> str:
        return "\n\n".join(block.text for block in blocks if block.text.strip())

    masked_system = mask_secrets(_relative_text(system, root), secret_values)
    masked_user = mask_secrets(_render(kept), secret_values)
    total_tokens = estimate_tokens(masked_system) + estimate_tokens(masked_user)
    trimmed = False

    # Trim outlines before facts: `trim_order` names the sections to shorten
    # first; any other trimmable section goes afterwards, last one first.
    trim_indexes = _trim_candidates(kept, trim_order)
    while total_tokens > cap and trim_indexes:
        idx = trim_indexes[0]
        remaining = cap - estimate_tokens(masked_system)
        other = sum(
            estimate_tokens(block.text) for i, block in enumerate(kept) if i != idx
        )
        allowed = max(0, remaining - other)
        current = kept[idx]
        shorter = _truncate_to_tokens(current.text, allowed)
        if shorter.strip() and shorter != current.text:
            kept[idx] = OutboundSection(
                name=current.name,
                text=shorter,
                files=current.files,
                trim=True,
            )
            notes.append(f"trimmed section '{current.name}' to fit {cap} tokens")
        else:
            notes.append(f"dropped section '{current.name}' to fit {cap} tokens")
            del kept[idx]
        trimmed = True
        masked_user = mask_secrets(_render(kept), secret_values)
        total_tokens = estimate_tokens(masked_system) + estimate_tokens(masked_user)
        trim_indexes = _trim_candidates(kept, trim_order)

    if total_tokens > cap:
        notes.append(
            f"payload is ~{total_tokens} tokens (above the {cap}-token cap) "
            "after trimming stable sections"
        )
    redactions = _count_redactions(masked_system) + _count_redactions(masked_user)
    files = tuple(f for f in seen_files if f not in sensitive_files and f not in ignored)
    digest = hashlib.sha256(
        f"{masked_system}\x00{masked_user}".encode("utf-8")
    ).hexdigest()
    return OutboundPayload(
        kind=kind,
        system=masked_system,
        user=masked_user,
        files=files,
        tokens=total_tokens,
        sha256=digest,
        redactions=redactions,
        trimmed=trimmed,
        notes=tuple(notes),
        max_tokens=cap,
        ignored=tuple(sorted(set(ignored))),
    )


def _trim_candidates(
    kept: Sequence[OutboundSection], trim_order: Sequence[str]
) -> list[int]:
    """Order trimmable section indexes: named order first, then last to first."""
    indexes = [i for i, block in enumerate(kept) if block.trim]
    named = [name for name in trim_order if any(kept[i].name == name for i in indexes)]

    def rank(index: int) -> tuple[int, int]:
        name = kept[index].name
        if name in named:
            return (named.index(name), 0)
        return (len(named), -index)

    return sorted(indexes, key=rank)


def format_payload_preview(
    payload: OutboundPayload,
    *,
    provider: str,
    model: str,
    limit: int = 2400,
) -> str:
    """Return a one-screen summary plus the exact text of a payload."""
    shown = payload.text
    truncated = False
    if len(shown) > limit:
        shown = shown[:limit].rstrip() + "\n... [preview cut; the full payload is sent]"
        truncated = True
    files = ", ".join(payload.files) if payload.files else "(none)"
    lines = [
        "[planner] Outbound payload preview",
        f"  kind:      {payload.kind}",
        f"  provider:  {provider}",
        f"  model:     {model}",
        f"  files:     {files}",
        f"  tokens:    ~{payload.tokens} (cap {payload.max_tokens})",
        f"  sha256:    {payload.sha256}",
        f"  redacted:  {payload.redactions} value(s)",
    ]
    if payload.trimmed:
        lines.append("  trimmed:   yes (outline or fact text was cut)")
    for note in payload.notes:
        lines.append(f"  note:      {note}")
    if truncated:
        lines.append("  preview:   first part only")
    lines.append("----- payload start -----")
    lines.append(shown)
    lines.append("----- payload end -----")
    return "\n".join(lines)


def audit_record(
    payload: OutboundPayload,
    *,
    provider: str,
    model: str,
    prompt_version: str,
    stored_text: str | None = None,
) -> dict[str, object]:
    """Return the audit fields for one outbound call (text only when asked)."""
    record: dict[str, object] = {
        "kind": payload.kind,
        "provider": provider,
        "model": model,
        "prompt_version": prompt_version,
        "token_estimate": payload.tokens,
        "files": list(payload.files),
        "payload_sha256": payload.sha256,
        "redactions": payload.redactions,
        "trimmed": payload.trimmed,
    }
    if stored_text is not None:
        record["payload_text"] = stored_text
    return record
