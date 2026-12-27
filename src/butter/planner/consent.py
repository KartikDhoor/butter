"""Per-project planner consent file (Session 8.1).

Consent is required before any planner mode other than `off` may send text off
the machine. The file records the provider, the model family, the date, and the
user's yes. A new provider or model family needs new consent.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

CONSENT_RELPATH = ".butter/planner-consent.json"
CONSENT_VERSION = 1

CONSENT_CATEGORIES: tuple[str, ...] = (
    "the task text you type",
    "file outlines (declarations and line numbers, never full file bodies)",
    "path names of named files, relative to the workspace",
    "rules summaries and non-private memory facts",
    "validation error text when a plan must be repaired",
)

CONSENT_NEVER_SENT: tuple[str, ...] = (
    "sensitive files (.env, keys, certificates, .butter/config)",
    "memory facts tagged `private`",
    "file bodies (outlines only, unless a review of one diff is enabled)",
    "your API keys (masked before any log write)",
)


class ConsentError(ValueError):
    """Raised when a consent file exists but cannot be trusted."""


@dataclass(frozen=True)
class ConsentRecord:
    """One recorded consent decision for a provider and model family."""

    provider: str
    model: str
    family: str
    granted_on: str
    version: int = CONSENT_VERSION

    def to_record(self) -> dict[str, object]:
        """Return the JSON-serializable record."""
        return {
            "version": self.version,
            "provider": self.provider,
            "model": self.model,
            "family": self.family,
            "granted_on": self.granted_on,
            "consent": True,
        }


def consent_path(workspace_root: str | Path) -> Path:
    """Return the consent file path for a workspace."""
    return Path(workspace_root).resolve() / CONSENT_RELPATH


def model_family(model: str) -> str:
    """Return the coarse model family used for consent matching."""
    text = model.strip().lower()
    for separator in (":", "/", "-", "_", "."):
        text = text.split(separator, 1)[0]
    return text or "unknown"


def load_consent(workspace_root: str | Path) -> ConsentRecord | None:
    """Load the stored consent record, or None when no file exists.

    Raises ConsentError when the file is unreadable or malformed; a bad file
    must never be read as "consented".
    """
    path = consent_path(workspace_root)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConsentError(f"Consent file {path.as_posix()} is unreadable: {exc}") from exc
    if not isinstance(data, dict) or data.get("consent") is not True:
        raise ConsentError(
            f"Consent file {path.as_posix()} has no recorded yes; run /planner consent again."
        )
    provider = str(data.get("provider") or "").strip().lower()
    model = str(data.get("model") or "").strip()
    family = str(data.get("family") or (model_family(model) if model else "")).strip().lower()
    granted_on = str(data.get("granted_on") or "").strip()
    if not provider or not family or not model or not granted_on:
        raise ConsentError(
            f"Consent file {path.as_posix()} is incomplete; run /planner consent again."
        )
    return ConsentRecord(
        provider=provider,
        model=model,
        family=family,
        granted_on=granted_on,
        version=int(data.get("version", CONSENT_VERSION) or CONSENT_VERSION),
    )


def save_consent(
    workspace_root: str | Path,
    provider: str,
    model: str,
    *,
    today: date | None = None,
) -> ConsentRecord:
    """Write a consent record for `provider` and the family of `model`."""
    record = ConsentRecord(
        provider=provider.strip().lower(),
        model=model.strip(),
        family=model_family(model),
        granted_on=(today or date.today()).isoformat(),
    )
    path = consent_path(workspace_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(record.to_record(), indent=2) + "\n", encoding="utf-8"
    )
    tmp_path.replace(path)
    return record


def revoke_consent(workspace_root: str | Path) -> bool:
    """Delete the consent file; returns True when a file was removed."""
    path = consent_path(workspace_root)
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False


def has_consent(
    workspace_root: str | Path, provider: str, model: str
) -> bool:
    """Return True when the stored consent covers this provider and family."""
    try:
        record = load_consent(workspace_root)
    except ConsentError:
        return False
    if record is None:
        return False
    return (
        record.provider == provider.strip().lower()
        and record.family == model_family(model)
    )


def consent_explanation(provider: str, model: str) -> str:
    """Return the text shown before recording consent (exactly what is sent)."""
    lines = [
        f"Planner consent for provider '{provider}' (model family '{model_family(model)}').",
        "If you consent, Butter may send these categories of text to that provider:",
    ]
    lines.extend(f"  - {item}" for item in CONSENT_CATEGORIES)
    lines.append("Butter never sends:")
    lines.extend(f"  - {item}" for item in CONSENT_NEVER_SENT)
    lines.extend(
        [
            "Consent is stored per project in .butter/planner-consent.json.",
            "Run '/planner consent' to record your yes, or '/planner revoke' to remove it.",
        ]
    )
    return "\n".join(lines)
