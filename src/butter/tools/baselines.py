"""Unified per-chat baseline snapshot store and per-hunk diff engine (.butter/baselines/)."""

from __future__ import annotations

import difflib
import fnmatch
import hashlib
import json
import os
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from butter.permissions import WorkspaceGuard, is_sensitive_path
from butter.tools.read_tools import IGNORED_DIRS, _is_binary_file

MAX_HUNK_FILE_BYTES = 256 * 1024
MAX_HUNK_LINES = 5000
DEFAULT_MAX_AGE_DAYS = 14
DEFAULT_MAX_DISK_MB = 200
DEFAULT_MAX_FILE_MB = 5
DEFAULT_MAX_SNAPSHOT_FILES = 5000
DEFAULT_MAX_SNAPSHOT_MS = 1500


def _is_venv_dir(dirpath: Path) -> bool:
    return (dirpath / "pyvenv.cfg").is_file() or dirpath.name in (
        "env",
        "venv",
        ".venv",
        "site-packages",
        "__pypackages__",
    )


def _inside_venv(root: Path, rel: str) -> bool:
    parts = Path(rel).parts
    cur = root
    for part in parts[:-1]:
        cur = cur / part
        if _is_venv_dir(cur):
            return True
    return False


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class HunkInfo:
    """One diff hunk identified by content and surrounding context lines."""

    hunk_id: str
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    old_lines: list[str]
    new_lines: list[str]
    context_before: list[str]
    context_after: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class BaselineEntry:
    """One pending or resolved file change tracked in a session baseline."""

    path: str
    existed: bool
    kind: str  # "modified" | "created" | "deleted" | "renamed"
    status: str = "pending"  # "pending" | "accepted" | "rejected"
    message_id: str = ""
    before_hash: str = ""
    ai_hash: str = ""
    orig_blob: str = ""
    old_path: str = ""
    size_bytes: int = 0
    added: int = 0
    removed: int = 0
    no_hunks: bool = False
    no_baseline: bool = False
    created_dirs: list[str] = field(default_factory=list)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BaselineEntry:
        return cls(
            path=str(data.get("path", "")),
            existed=bool(data.get("existed", True)),
            kind=str(data.get("kind", "modified")),
            status=str(data.get("status", "pending")),
            message_id=str(data.get("message_id", "")),
            before_hash=str(data.get("before_hash", "")),
            ai_hash=str(data.get("ai_hash", "")),
            orig_blob=str(data.get("orig_blob", "")),
            old_path=str(data.get("old_path", "")),
            size_bytes=int(data.get("size_bytes", 0)),
            added=int(data.get("added", 0)),
            removed=int(data.get("removed", 0)),
            no_hunks=bool(data.get("no_hunks", False)),
            no_baseline=bool(data.get("no_baseline", False)),
            created_dirs=list(data.get("created_dirs") or []),
            updated_at=float(data.get("updated_at", time.time())),
        )


def compute_hunks(old_text: str, new_text: str) -> list[HunkInfo]:
    """Compute content+context hunks between ``old_text`` and ``new_text``."""
    old_lines = old_text.splitlines(keepends=True)
    new_lines = new_text.splitlines(keepends=True)
    sm = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    out: list[HunkInfo] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        ctx_before = old_lines[max(0, i1 - 3) : i1]
        ctx_after = old_lines[i2 : min(len(old_lines), i2 + 3)]
        old_seg = old_lines[i1:i2]
        new_seg = new_lines[j1:j2]
        digest = _sha256_bytes(
            "".join([*ctx_before, "---", *old_seg, "+++", *new_seg, *ctx_after]).encode(
                "utf-8", errors="replace"
            )
        )[:12]
        out.append(
            HunkInfo(
                hunk_id=digest,
                old_start=i1 + 1,
                old_count=i2 - i1,
                new_start=j1 + 1,
                new_count=j2 - j1,
                old_lines=old_seg,
                new_lines=new_seg,
                context_before=ctx_before,
                context_after=ctx_after,
            )
        )
    return out


def compute_line_stats(old_text: str, new_text: str) -> tuple[int, int]:
    """Return ``(added_lines, removed_lines)`` between ``old_text`` and ``new_text``."""
    if old_text == new_text:
        return 0, 0
    hunks = compute_hunks(old_text, new_text)
    added = sum(len(h.new_lines) for h in hunks)
    removed = sum(len(h.old_lines) for h in hunks)
    return added, removed


def _find_anchored_span(
    lines: list[str],
    target: list[str],
    ctx_before: list[str],
    ctx_after: list[str],
    hint_idx: int,
) -> int | None:
    """Locate ``target`` in ``lines`` anchored by surrounding context lines."""
    n = len(lines)
    m = len(target)
    if m == 0:
        # Pure insertion: match ctx_before + ctx_after boundary
        candidates: list[int] = []
        for idx in range(0, n + 1):
            b_ok = not ctx_before or (
                idx >= len(ctx_before) and lines[idx - len(ctx_before) : idx] == ctx_before
            )
            a_ok = not ctx_after or (
                idx + len(ctx_after) <= n and lines[idx : idx + len(ctx_after)] == ctx_after
            )
            if b_ok and a_ok:
                candidates.append(idx)
        if not candidates:
            return None
        return min(candidates, key=lambda c: abs(c - hint_idx))

    candidates = []
    for idx in range(0, n - m + 1):
        if lines[idx : idx + m] != target:
            continue
        b_ok = not ctx_before or (
            idx >= len(ctx_before) and lines[idx - len(ctx_before) : idx] == ctx_before
        )
        a_ok = not ctx_after or (
            idx + m + len(ctx_after) <= n
            and lines[idx + m : idx + m + len(ctx_after)] == ctx_after
        )
        if b_ok and a_ok:
            candidates.append(idx)
    if not candidates:
        # Relax context if exact target appears uniquely
        exact = [idx for idx in range(0, n - m + 1) if lines[idx : idx + m] == target]
        if len(exact) == 1:
            return exact[0]
        return None
    return min(candidates, key=lambda c: abs(c - hint_idx))


class BaselineStore:
    """Manages per-session baselines in ``<workspace>/.butter/baselines/<session_id>/``."""

    def __init__(
        self,
        workspace_root: Path,
        *,
        session_id: str = "default",
        max_age_days: int = DEFAULT_MAX_AGE_DAYS,
        max_disk_mb: int = DEFAULT_MAX_DISK_MB,
        max_file_mb: int = DEFAULT_MAX_FILE_MB,
        max_snapshot_files: int = DEFAULT_MAX_SNAPSHOT_FILES,
        max_snapshot_ms: int = DEFAULT_MAX_SNAPSHOT_MS,
    ) -> None:
        self.root = workspace_root.resolve()
        self.guard = WorkspaceGuard(self.root)
        self.session_id = session_id or "default"
        self.baselines_root = self.root / ".butter" / "baselines"
        self.session_dir = self.baselines_root / self.session_id
        self.manifest_path = self.session_dir / "manifest.json"
        self.max_age_days = max_age_days
        self.max_disk_mb = max_disk_mb
        self.max_file_bytes = max(1, max_file_mb) * 1024 * 1024
        self.max_snapshot_files = max_snapshot_files
        self.max_snapshot_ms = max_snapshot_ms

    def _load_manifest(self) -> dict[str, BaselineEntry]:
        if not self.manifest_path.is_file():
            return {}
        try:
            raw = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        entries = raw.get("entries") if isinstance(raw, dict) else None
        if not isinstance(entries, dict):
            return {}
        return {
            str(k): BaselineEntry.from_dict(v)
            for k, v in entries.items()
            if isinstance(v, dict)
        }

    def _save_manifest(self, entries: dict[str, BaselineEntry]) -> None:
        self.session_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "session_id": self.session_id,
            "updated_at": time.time(),
            "entries": {k: v.to_dict() for k, v in entries.items()},
        }
        self.manifest_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def _safe_rel(self, path_str: str) -> tuple[Path, str]:
        target = self.guard.resolve_inside(path_str)
        rel = target.relative_to(self.root).as_posix()
        if is_sensitive_path(rel) or rel.startswith(".butter/"):
            raise PermissionError(f"Blocked sensitive or internal path: {rel}")
        return target, rel

    def capture_before(self, path_str: str, *, message_id: str = "") -> BaselineEntry | None:
        """Capture the pre-edit baseline for ``path_str`` if not already pending."""
        target, rel = self._safe_rel(path_str)
        entries = self._load_manifest()
        existing = entries.get(rel)
        if existing is not None and existing.status == "pending":
            if message_id:
                existing.message_id = message_id
                self._save_manifest(entries)
            return existing

        if not target.exists():
            # Record any missing parent directories that will be created
            created_dirs: list[str] = []
            cur = target.parent
            while cur != self.root and not cur.exists():
                created_dirs.append(cur.relative_to(self.root).as_posix())
                cur = cur.parent
            entry = BaselineEntry(
                path=rel,
                existed=False,
                kind="created",
                status="pending",
                message_id=message_id,
                created_dirs=created_dirs,
            )
            entries[rel] = entry
            self._save_manifest(entries)
            return entry

        if not target.is_file():
            return None

        size = target.stat().st_size
        is_bin = _is_binary_file(target)
        if size > self.max_file_bytes:
            entry = BaselineEntry(
                path=rel,
                existed=True,
                kind="modified",
                status="pending",
                message_id=message_id,
                before_hash=_sha256_file(target),
                size_bytes=size,
                no_hunks=True,
                no_baseline=True,
            )
            entries[rel] = entry
            self._save_manifest(entries)
            return entry

        data = target.read_bytes()
        bhash = _sha256_bytes(data)
        self.session_dir.mkdir(parents=True, exist_ok=True)
        blob_name = f"{hashlib.sha256(rel.encode('utf-8')).hexdigest()[:16]}.orig"
        (self.session_dir / blob_name).write_bytes(data)
        entry = BaselineEntry(
            path=rel,
            existed=True,
            kind="modified",
            status="pending",
            message_id=message_id,
            before_hash=bhash,
            orig_blob=blob_name,
            size_bytes=size,
            no_hunks=is_bin or size > MAX_HUNK_FILE_BYTES,
        )
        entries[rel] = entry
        self._save_manifest(entries)
        return entry

    def record_after(self, path_str: str, *, message_id: str = "") -> BaselineEntry | None:
        """Update diff counts and ``ai_hash`` after a write/edit completes."""
        target, rel = self._safe_rel(path_str)
        entries = self._load_manifest()
        entry = entries.get(rel)
        if entry is None:
            return None
        if message_id:
            entry.message_id = message_id
        entry.updated_at = time.time()
        if not target.exists():
            entry.kind = "deleted"
            entry.ai_hash = ""
            entry.size_bytes = 0
            entries[rel] = entry
            self._save_manifest(entries)
            return entry

        data = target.read_bytes()
        entry.ai_hash = _sha256_bytes(data)
        entry.size_bytes = len(data)
        if entry.existed and entry.orig_blob and not entry.no_hunks:
            orig_path = self.session_dir / entry.orig_blob
            if orig_path.is_file() and not _is_binary_file(target):
                old_txt = orig_path.read_bytes().decode("utf-8", errors="replace")
                new_txt = data.decode("utf-8", errors="replace")
                if len(new_txt.splitlines()) <= MAX_HUNK_LINES:
                    entry.added, entry.removed = compute_line_stats(old_txt, new_txt)
                else:
                    entry.no_hunks = True
        elif not entry.existed:
            entry.kind = "created"
            entry.added, entry.removed = compute_line_stats(
                "", data.decode("utf-8", errors="replace")
            )
        entries[rel] = entry
        self._save_manifest(entries)
        return entry

    def list_pending(self) -> list[dict[str, Any]]:
        """Return all pending baseline entries for UI display."""
        entries = self._load_manifest()
        out: list[dict[str, Any]] = []
        for entry in entries.values():
            if entry.status == "pending":
                out.append(entry.to_dict())
        return out

    def list_hunks(self, path_str: str) -> list[dict[str, Any]]:
        """Return current recomputed hunks for ``path_str``."""
        target, rel = self._safe_rel(path_str)
        entries = self._load_manifest()
        entry = entries.get(rel)
        if entry is None or entry.status != "pending" or entry.no_hunks or entry.no_baseline:
            return []
        old_txt = ""
        if entry.existed and entry.orig_blob:
            orig_path = self.session_dir / entry.orig_blob
            if orig_path.is_file():
                old_txt = orig_path.read_bytes().decode("utf-8", errors="replace")
        new_txt = target.read_bytes().decode("utf-8", errors="replace") if target.is_file() else ""
        return [h.to_dict() for h in compute_hunks(old_txt, new_txt)]

    def accept_hunk(self, path_str: str, hunk_id: str) -> dict[str, Any]:
        """Accept one hunk by updating the baseline snapshot to include its new lines."""
        target, rel = self._safe_rel(path_str)
        entries = self._load_manifest()
        entry = entries.get(rel)
        if entry is None or entry.status != "pending" or not entry.orig_blob:
            return {"ok": False, "error": "No pending baseline for file."}
        orig_path = self.session_dir / entry.orig_blob
        old_txt = orig_path.read_bytes().decode("utf-8", errors="replace")
        new_txt = target.read_bytes().decode("utf-8", errors="replace") if target.is_file() else ""
        hunks = compute_hunks(old_txt, new_txt)
        match = next((h for h in hunks if h.hunk_id == hunk_id), None)
        if match is None:
            return {"ok": False, "conflict": True, "error": "Hunk no longer matches file."}
        old_lines = old_txt.splitlines(keepends=True)
        pos = _find_anchored_span(
            old_lines,
            match.old_lines,
            match.context_before,
            match.context_after,
            match.old_start - 1,
        )
        if pos is None:
            return {"ok": False, "conflict": True, "error": "Could not anchor hunk in baseline."}
        updated_old = (
            old_lines[:pos] + match.new_lines + old_lines[pos + len(match.old_lines) :]
        )
        updated_old_txt = "".join(updated_old)
        orig_path.write_text(updated_old_txt, encoding="utf-8")
        entry.before_hash = _sha256_bytes(updated_old_txt.encode("utf-8"))
        remaining = compute_hunks(updated_old_txt, new_txt)
        if not remaining:
            entry.status = "accepted"
        else:
            entry.added = sum(len(h.new_lines) for h in remaining)
            entry.removed = sum(len(h.old_lines) for h in remaining)
        entries[rel] = entry
        self._save_manifest(entries)
        return {"ok": True, "remaining_hunks": [h.to_dict() for h in remaining]}

    def reject_hunk(self, path_str: str, hunk_id: str) -> dict[str, Any]:
        """Reject one hunk by reverting its new lines back to old lines in the working file."""
        target, rel = self._safe_rel(path_str)
        entries = self._load_manifest()
        entry = entries.get(rel)
        if entry is None or entry.status != "pending" or not entry.orig_blob:
            return {"ok": False, "error": "No pending baseline for file."}
        orig_path = self.session_dir / entry.orig_blob
        old_txt = orig_path.read_bytes().decode("utf-8", errors="replace")
        new_txt = target.read_bytes().decode("utf-8", errors="replace") if target.is_file() else ""
        hunks = compute_hunks(old_txt, new_txt)
        match = next((h for h in hunks if h.hunk_id == hunk_id), None)
        if match is None:
            return {"ok": False, "conflict": True, "error": "Hunk no longer matches file."}
        cur_lines = new_txt.splitlines(keepends=True)
        pos = _find_anchored_span(
            cur_lines,
            match.new_lines,
            match.context_before,
            match.context_after,
            match.new_start - 1,
        )
        if pos is None:
            return {
                "ok": False,
                "conflict": True,
                "error": "Hunk region changed manually; resolve via full-file diff.",
            }
        reverted = cur_lines[:pos] + match.old_lines + cur_lines[pos + len(match.new_lines) :]
        reverted_txt = "".join(reverted)
        target.write_text(reverted_txt, encoding="utf-8")
        entry.ai_hash = _sha256_bytes(reverted_txt.encode("utf-8"))
        remaining = compute_hunks(old_txt, reverted_txt)
        if not remaining:
            entry.status = "rejected"
        else:
            entry.added = sum(len(h.new_lines) for h in remaining)
            entry.removed = sum(len(h.old_lines) for h in remaining)
        entries[rel] = entry
        self._save_manifest(entries)
        return {"ok": True, "remaining_hunks": [h.to_dict() for h in remaining]}

    def accept_file(self, path_str: str) -> dict[str, Any]:
        _, rel = self._safe_rel(path_str)
        entries = self._load_manifest()
        entry = entries.get(rel)
        if entry is None:
            return {"ok": False, "error": "Not found."}
        entry.status = "accepted"
        entry.updated_at = time.time()
        entries[rel] = entry
        self._save_manifest(entries)
        return {"ok": True, "path": rel}

    def reject_file(self, path_str: str, *, force: bool = False) -> dict[str, Any]:
        target, rel = self._safe_rel(path_str)
        entries = self._load_manifest()
        entry = entries.get(rel)
        if entry is None:
            return {"ok": False, "error": "Not found."}
        if entry.no_baseline:
            return {"ok": False, "error": "File exceeded max baseline cap; cannot auto-restore."}
        if target.is_file() and entry.ai_hash and not force:
            if _sha256_file(target) != entry.ai_hash:
                return {
                    "ok": False,
                    "conflict": True,
                    "error": f"'{rel}' was edited manually after Butter's change.",
                }
        if not entry.existed:
            if target.is_file():
                target.unlink()
            for drel in entry.created_dirs:
                dpath = self.guard.resolve_inside(drel)
                if dpath.is_dir():
                    try:
                        dpath.rmdir()
                    except OSError:
                        pass
        else:
            orig_path = self.session_dir / entry.orig_blob
            if not orig_path.is_file():
                return {"ok": False, "error": "Baseline blob missing."}
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(orig_path.read_bytes())
        if entry.kind == "renamed" and entry.old_path:
            old_target, _ = self._safe_rel(entry.old_path)
            if old_target.exists():
                pass
        entry.status = "rejected"
        entry.updated_at = time.time()
        entries[rel] = entry
        self._save_manifest(entries)
        return {"ok": True, "path": rel}

    def accept_all(self) -> dict[str, Any]:
        entries = self._load_manifest()
        count = 0
        for e in entries.values():
            if e.status == "pending":
                e.status = "accepted"
                count += 1
        self._save_manifest(entries)
        if self.session_dir.is_dir():
            shutil.rmtree(self.session_dir, ignore_errors=True)
        return {"ok": True, "accepted": count}

    def reject_all(self, *, force: bool = False) -> dict[str, Any]:
        entries = self._load_manifest()
        conflicts: list[str] = []
        rejected = 0
        for rel, e in list(entries.items()):
            if e.status != "pending":
                continue
            res = self.reject_file(rel, force=force)
            if res.get("ok"):
                rejected += 1
            elif res.get("conflict"):
                conflicts.append(rel)
        if not conflicts and self.session_dir.is_dir():
            shutil.rmtree(self.session_dir, ignore_errors=True)
        return {"ok": len(conflicts) == 0, "rejected": rejected, "conflicts": conflicts}

    def reject_message(self, message_id: str, *, force: bool = False) -> dict[str, Any]:
        entries = self._load_manifest()
        rejected = 0
        conflicts: list[str] = []
        for rel, e in list(entries.items()):
            if e.status == "pending" and e.message_id == message_id:
                res = self.reject_file(rel, force=force)
                if res.get("ok"):
                    rejected += 1
                elif res.get("conflict"):
                    conflicts.append(rel)
        return {"ok": len(conflicts) == 0, "rejected": rejected, "conflicts": conflicts}

    def reject_last_message(self, *, force: bool = False) -> dict[str, Any]:
        entries = self._load_manifest()
        pending = [e for e in entries.values() if e.status == "pending"]
        if not pending:
            return {"ok": False, "rejected": 0, "error": "No pending changes."}
        latest = max(pending, key=lambda e: e.updated_at)
        if latest.message_id:
            return self.reject_message(latest.message_id, force=force)
        res = self.reject_file(latest.path, force=force)
        return {"ok": res.get("ok", False), "rejected": 1 if res.get("ok") else 0}

    def snapshot_workspace(self) -> tuple[dict[str, tuple[int, int]], bool]:
        """Take a fast ``(size, mtime_ns)`` snapshot of workspace files for ``run_command``."""
        t0 = time.monotonic()
        snap: dict[str, tuple[int, int]] = {}
        files_list: list[Path] = []
        git_dir = self.root / ".git"
        if git_dir.exists():
            try:
                res = subprocess.run(
                    ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
                    cwd=str(self.root),
                    capture_output=True,
                    text=True,
                    timeout=1.0,
                )
                if res.returncode == 0:
                    for line in res.stdout.splitlines():
                        rel = line.strip()
                        if rel and not rel.startswith(".butter/") and not _inside_venv(
                            self.root, rel
                        ):
                            files_list.append(self.root / rel)
            except Exception:
                files_list = []

        if not files_list:
            gi_pats: list[str] = []
            gi_file = self.root / ".gitignore"
            if gi_file.is_file():
                gi_pats = [
                    ln.strip().rstrip("/")
                    for ln in gi_file.read_text(encoding="utf-8", errors="replace").splitlines()
                    if ln.strip() and not ln.strip().startswith("#")
                ]
            for rdir, dirs, fnames in os.walk(self.root):
                dirs[:] = [
                    d
                    for d in dirs
                    if d not in IGNORED_DIRS
                    and not _is_venv_dir(Path(rdir) / d)
                    and not any(fnmatch.fnmatch(d, p) for p in gi_pats)
                ]
                for fn in fnames:
                    fp = Path(rdir) / fn
                    rel = fp.relative_to(self.root).as_posix()
                    if any(fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(fn, p) for p in gi_pats):
                        continue
                    files_list.append(fp)
                    if len(files_list) > self.max_snapshot_files:
                        return {}, True
                if (time.monotonic() - t0) * 1000 > self.max_snapshot_ms:
                    return {}, True

        if len(files_list) > self.max_snapshot_files:
            return {}, True

        for fp in files_list:
            if (time.monotonic() - t0) * 1000 > self.max_snapshot_ms:
                return {}, True
            try:
                rel = fp.relative_to(self.root).as_posix()
                if is_sensitive_path(rel) or _inside_venv(self.root, rel) or not fp.is_file():
                    continue
                st = fp.stat()
                snap[rel] = (int(st.st_size), int(st.st_mtime_ns))
            except OSError:
                continue
        return snap, False

    def record_command_diff(
        self,
        before_snap: dict[str, tuple[int, int]],
        *,
        message_id: str = "",
    ) -> list[str]:
        """Compare post-command workspace against ``before_snap`` and record changes."""
        after_snap, truncated = self.snapshot_workspace()
        if truncated:
            return []
        entries = self._load_manifest()
        changed: list[str] = []
        all_paths = set(before_snap) | set(after_snap)
        for rel in sorted(all_paths):
            b_meta = before_snap.get(rel)
            a_meta = after_snap.get(rel)
            if b_meta == a_meta:
                continue
            target = self.root / rel
            if b_meta is None and a_meta is not None:
                # Newly created by command
                if rel not in entries or entries[rel].status != "pending":
                    entries[rel] = BaselineEntry(
                        path=rel,
                        existed=False,
                        kind="created",
                        status="pending",
                        message_id=message_id,
                        ai_hash=_sha256_file(target) if target.is_file() else "",
                        size_bytes=a_meta[0],
                    )
                    changed.append(rel)
            elif b_meta is not None and a_meta is None:
                # Deleted by command
                if rel not in entries or entries[rel].status != "pending":
                    entries[rel] = BaselineEntry(
                        path=rel,
                        existed=True,
                        kind="deleted",
                        status="pending",
                        message_id=message_id,
                        no_baseline=True,
                    )
                    changed.append(rel)
            elif target.is_file():
                # Modified by command
                if rel not in entries or entries[rel].status != "pending":
                    entries[rel] = BaselineEntry(
                        path=rel,
                        existed=True,
                        kind="modified",
                        status="pending",
                        message_id=message_id,
                        ai_hash=_sha256_file(target),
                        size_bytes=a_meta[0] if a_meta else 0,
                        no_baseline=True,
                    )
                    changed.append(rel)
        if changed:
            self._save_manifest(entries)
        return changed

    def gc_resolved(self) -> list[str]:
        """Prune resolved baselines older than ``max_age_days`` or above ``max_disk_mb``."""
        if not self.baselines_root.is_dir():
            return []
        warnings: list[str] = []
        now = time.time()
        cutoff = now - (self.max_age_days * 86400)
        total_bytes = 0
        resolved_dirs: list[tuple[float, Path, int]] = []
        for sdir in self.baselines_root.iterdir():
            if not sdir.is_dir():
                continue
            mpath = sdir / "manifest.json"
            has_pending = False
            updated = sdir.stat().st_mtime
            if mpath.is_file():
                try:
                    raw = json.loads(mpath.read_text(encoding="utf-8"))
                    updated = float(raw.get("updated_at", updated))
                    entries = raw.get("entries") or {}
                    has_pending = any(
                        isinstance(v, dict) and v.get("status") == "pending"
                        for v in entries.values()
                    )
                except Exception:
                    pass
            dir_size = sum(f.stat().st_size for f in sdir.rglob("*") if f.is_file())
            total_bytes += dir_size
            if not has_pending:
                if updated < cutoff:
                    shutil.rmtree(sdir, ignore_errors=True)
                    total_bytes -= dir_size
                else:
                    resolved_dirs.append((updated, sdir, dir_size))

        max_bytes = self.max_disk_mb * 1024 * 1024
        if total_bytes > max_bytes:
            resolved_dirs.sort(key=lambda t: t[0])
            for _, sdir, dsize in resolved_dirs:
                if total_bytes <= max_bytes:
                    break
                shutil.rmtree(sdir, ignore_errors=True)
                total_bytes -= dsize
            if total_bytes > max_bytes:
                warnings.append(
                    f".butter/baselines exceeds {self.max_disk_mb} MB, "
                    "but pending changes were preserved."
                )
        return warnings
