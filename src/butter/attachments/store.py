"""Per-workspace attachment store in <workspace>/.butter/attachments/<id>/ (Block 13B)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from butter.attachments.models import (
    Attachment,
    AttachmentSource,
    short_attachment_id,
    utc_now_iso,
)
from butter.attachments.policy import (
    AttachmentLimits,
    validate_attachment_candidate,
)

if TYPE_CHECKING:
    from butter.session.audit import AuditLogger


def _win_safe_path(path: Path) -> Path:
    """Apply Windows long-path prefix when path length approaches MAX_PATH."""
    if os.name == "nt":
        s = str(path.resolve())
        if len(s) >= 240 and not s.startswith("\\\\?\\"):
            return Path("\\\\?\\" + s)
    return path


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    safe_target = _win_safe_path(target)
    safe_target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(safe_target.parent),
        prefix=".tmp_",
        suffix=".part",
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, safe_target)
    except Exception:
        try:
            Path(tmp_name).unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _atomic_write_text(target: Path, text: str) -> None:
    _atomic_write_bytes(target, text.encode("utf-8"))


def audit_attachment_event(
    audit_logger: AuditLogger | None,
    action: Literal["attach", "read", "delete"],
    *,
    attachment_id: str,
    path_or_name: str,
    byte_count: int,
    source: str = "",
) -> None:
    """Log an attachment lifecycle event without recording file contents or raw external paths."""
    if audit_logger is None:
        return
    path_hash = hashlib.sha256(path_or_name.encode("utf-8", errors="replace")).hexdigest()[:16]
    audit_logger.log_event(
        f"attachment_{action}",
        {
            "id": attachment_id,
            "path_hash": path_hash,
            "bytes": int(byte_count),
            "source": source,
        },
    )


class AttachmentStore:
    """Per-workspace attachment store with sha256 deduplication and retention cleanup."""

    def __init__(
        self,
        workspace_root: str | Path,
        *,
        limits: AttachmentLimits | None = None,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.limits = limits or AttachmentLimits()
        self.root = self.workspace_root / ".butter" / "attachments"

    def _entry_dir(self, attachment_id: str) -> Path:
        clean_id = attachment_id.strip().lower()
        if not clean_id or "/" in clean_id or "\\" in clean_id or ".." in clean_id:
            raise ValueError(f"Invalid attachment id: {attachment_id!r}")
        return self.root / clean_id

    def add_bytes(
        self,
        *,
        name: str,
        raw_bytes: bytes,
        source: AttachmentSource,
        source_path: Path | None = None,
        audit_logger: AuditLogger | None = None,
        referenced_ids: set[str] | None = None,
    ) -> Attachment:
        """Validate, deduplicate, and store an attachment copy under ``.butter/attachments/``."""
        safe_name, kind = validate_attachment_candidate(
            workspace_root=self.workspace_root,
            name=name,
            raw_bytes=raw_bytes,
            source=source,
            source_path=source_path,
            limits=self.limits,
        )
        sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
        att_id = short_attachment_id(sha256_hex)
        entry_dir = self._entry_dir(att_id)
        meta_path = entry_dir / "meta.json"

        # Dedupe by sha256
        if _win_safe_path(meta_path).is_file():
            existing = self.load_meta(att_id)
            if existing is not None and existing.sha256 == sha256_hex:
                audit_attachment_event(
                    audit_logger,
                    "attach",
                    attachment_id=att_id,
                    path_or_name=str(source_path or safe_name),
                    byte_count=existing.bytes,
                    source=source,
                )
                return existing

        ext = Path(safe_name).suffix.lower()
        orig_name = f"original{ext}" if ext else "original"
        _atomic_write_bytes(entry_dir / orig_name, raw_bytes)

        meta = Attachment(
            id=att_id,
            kind=kind,
            name=safe_name,
            source=source,
            sha256=sha256_hex,
            bytes=len(raw_bytes),
            created_at=utc_now_iso(),
            status="pending",
        )
        _atomic_write_text(meta_path, json.dumps(meta.to_dict(), indent=2))
        audit_attachment_event(
            audit_logger,
            "attach",
            attachment_id=att_id,
            path_or_name=str(source_path or safe_name),
            byte_count=len(raw_bytes),
            source=source,
        )
        keep = set(referenced_ids or set())
        keep.add(att_id)
        self.prune(referenced_ids=keep)
        return meta

    def add_file(
        self,
        path: str | Path,
        *,
        source: AttachmentSource = "path",
        audit_logger: AuditLogger | None = None,
        referenced_ids: set[str] | None = None,
    ) -> Attachment:
        """Read a file from disk, validate it, and copy it into the attachment store."""
        p = Path(path)
        if not p.is_absolute() and source in ("path", "cli"):
            candidate = self.workspace_root / p
        else:
            candidate = p
        safe_candidate = _win_safe_path(candidate)
        if not safe_candidate.is_file():
            raise FileNotFoundError(f"Attachment file not found: {path}")
        size = safe_candidate.stat().st_size
        if size > self.limits.max_file_bytes:
            from butter.attachments.policy import AttachmentPolicyError

            raise AttachmentPolicyError(
                f"Attachment rejected: file size ({size} bytes) exceeds "
                f"{self.limits.max_file_bytes} byte limit."
            )
        raw_bytes = safe_candidate.read_bytes()
        return self.add_bytes(
            name=p.name,
            raw_bytes=raw_bytes,
            source=source,
            source_path=p,
            audit_logger=audit_logger,
            referenced_ids=referenced_ids,
        )

    def save_extracted(
        self,
        attachment_id: str,
        *,
        text_md: str,
        digest_md: str = "",
        chunks: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
        pages: int = 0,
        tokens_estimate: int = 0,
        extractor: str = "",
        warnings: tuple[str, ...] = (),
        status: Literal["ready", "failed"] = "ready",
    ) -> Attachment:
        """Persist extracted markdown, chunks, digest, and updated metadata."""
        entry_dir = self._entry_dir(attachment_id)
        existing = self.load_meta(attachment_id)
        if existing is None:
            raise FileNotFoundError(f"Attachment {attachment_id!r} not found.")
        _atomic_write_text(entry_dir / "text.md", text_md)
        if digest_md:
            _atomic_write_text(entry_dir / "digest.md", digest_md)
        if chunks:
            lines = [json.dumps(c, ensure_ascii=False) for c in chunks]
            _atomic_write_text(entry_dir / "chunks.jsonl", "\n".join(lines) + "\n")
        else:
            _atomic_write_text(entry_dir / "chunks.jsonl", "")

        updated = Attachment(
            id=existing.id,
            kind=existing.kind,
            name=existing.name,
            source=existing.source,
            sha256=existing.sha256,
            bytes=existing.bytes,
            created_at=existing.created_at,
            status=status,
            pages=pages,
            tokens_estimate=tokens_estimate,
            extractor=extractor,
            warnings=warnings,
        )
        _atomic_write_text(entry_dir / "meta.json", json.dumps(updated.to_dict(), indent=2))
        return updated

    def load_meta(self, attachment_id: str) -> Attachment | None:
        """Load metadata for one attachment id, or ``None`` if absent."""
        meta_path = _win_safe_path(self._entry_dir(attachment_id) / "meta.json")
        if not meta_path.is_file():
            return None
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            return Attachment.from_dict(data)
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
            return None

    def read_text(
        self,
        attachment_id: str,
        *,
        audit_logger: AuditLogger | None = None,
    ) -> str:
        """Read extracted ``text.md`` for an attachment and record an audit event."""
        meta = self.load_meta(attachment_id)
        if meta is None:
            raise FileNotFoundError(f"Attachment {attachment_id!r} not found.")
        text_path = _win_safe_path(self._entry_dir(attachment_id) / "text.md")
        if not text_path.is_file():
            raise FileNotFoundError(f"Extracted text for {attachment_id!r} not found.")
        content = text_path.read_text(encoding="utf-8")
        audit_attachment_event(
            audit_logger,
            "read",
            attachment_id=meta.id,
            path_or_name=meta.name,
            byte_count=len(content.encode("utf-8")),
            source=meta.source,
        )
        return content

    def read_digest(self, attachment_id: str) -> str:
        """Read ``digest.md`` for an attachment, or empty string if absent."""
        digest_path = _win_safe_path(self._entry_dir(attachment_id) / "digest.md")
        if not digest_path.is_file():
            return ""
        return digest_path.read_text(encoding="utf-8")

    def original_path(self, attachment_id: str) -> Path | None:
        """Return path to stored ``original.*`` file, or ``None``."""
        entry_dir = _win_safe_path(self._entry_dir(attachment_id))
        if not entry_dir.is_dir():
            return None
        for child in entry_dir.iterdir():
            if child.name.startswith("original"):
                return child
        return None

    def list_attachments(self) -> list[Attachment]:
        """List all valid attachments in the store, newest first."""
        root = _win_safe_path(self.root)
        if not root.is_dir():
            return []
        items: list[Attachment] = []
        for entry in root.iterdir():
            if not entry.is_dir():
                continue
            meta = self.load_meta(entry.name)
            if meta is not None:
                items.append(meta)
        items.sort(key=lambda a: a.created_at, reverse=True)
        return items

    def delete(
        self,
        attachment_id: str,
        *,
        audit_logger: AuditLogger | None = None,
    ) -> bool:
        """Delete an attachment directory from the store."""
        entry_dir = _win_safe_path(self._entry_dir(attachment_id))
        if not entry_dir.is_dir():
            return False
        meta = self.load_meta(attachment_id)
        shutil.rmtree(entry_dir, ignore_errors=True)
        if meta is not None:
            audit_attachment_event(
                audit_logger,
                "delete",
                attachment_id=meta.id,
                path_or_name=meta.name,
                byte_count=meta.bytes,
                source=meta.source,
            )
        return True

    def total_bytes(self) -> int:
        """Return total disk bytes used by ``.butter/attachments/``."""
        root = _win_safe_path(self.root)
        if not root.is_dir():
            return 0
        total = 0
        for p in root.rglob("*"):
            if p.is_file():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
        return total

    def prune(self, *, referenced_ids: set[str] | None = None) -> list[str]:
        """Remove expired (>14d) or over-cap (>100MB) unreferenced attachments oldest-first."""
        protected = {i.strip().lower() for i in (referenced_ids or set())}
        items = self.list_attachments()
        if not items:
            return []

        removed: list[str] = []
        cutoff = datetime.now(timezone.utc) - timedelta(days=self.limits.retention_days)
        # Oldest first
        oldest_first = sorted(items, key=lambda a: a.created_at)
        remaining: list[Attachment] = []
        for att in oldest_first:
            if att.id in protected:
                remaining.append(att)
                continue
            try:
                created = datetime.fromisoformat(att.created_at)
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
            except ValueError:
                created = datetime.now(timezone.utc)
            if created < cutoff:
                if self.delete(att.id):
                    removed.append(att.id)
            else:
                remaining.append(att)

        # Enforce total store cap oldest-first
        while self.total_bytes() > self.limits.max_store_bytes and remaining:
            victim = next((a for a in remaining if a.id not in protected), None)
            if victim is None:
                break
            remaining.remove(victim)
            if self.delete(victim.id):
                removed.append(victim.id)

        return removed
