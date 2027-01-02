"""Security and resource-limit gate for attachments (Block 13B)."""

from __future__ import annotations

import io
import re
import struct
import tomllib
import zipfile
from dataclasses import dataclass
from pathlib import Path

from butter.attachments.models import AttachmentKind, AttachmentSource, infer_attachment_kind
from butter.permissions import PathEscape, WorkspaceGuard, is_sensitive_path

_BLOCKED_EXTS = frozenset(
    {
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".msi",
        ".bat",
        ".cmd",
        ".com",
        ".scr",
        ".vbs",
        ".vbe",
        ".jsa",
        ".zip",
        ".tar",
        ".gz",
        ".tgz",
        ".bz2",
        ".xz",
        ".7z",
        ".rar",
        ".jar",
        ".war",
    }
)

_EXTRA_SENSITIVE_NAMES = frozenset(
    {
        "credentials",
        "credentials.json",
        "secrets.json",
        "secrets.yaml",
        "secrets.yml",
        "secrets.toml",
        ".npmrc",
        ".pypirc",
        ".netrc",
    }
)

_SECRET_CONTENT_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\btvly-[A-Za-z0-9_-]{16,}\b"),
)


class AttachmentPolicyError(ValueError):
    """Raised when an attachment fails security, path, or size validation."""


@dataclass(frozen=True)
class FeatureKillSwitches:
    """Global kill switches read from ``~/.butter/config.toml`` (Block 13K)."""

    attachments_enabled: bool = True
    mcp_enabled: bool = True
    search_chain: tuple[str, ...] = ("searxng", "ddgs", "tavily", "exa")


def load_feature_kill_switches(config_path: Path | None = None) -> FeatureKillSwitches:
    """Load Part 13 feature kill switches from ``~/.butter/config.toml``."""
    cfg_file = config_path if config_path is not None else (Path.home() / ".butter" / "config.toml")
    if not cfg_file.is_file():
        return FeatureKillSwitches()
    try:
        with cfg_file.open("rb") as fh:
            data = tomllib.load(fh)
        att_tbl = data.get("attachments") or {}
        mcp_tbl = data.get("mcp") or {}
        web_tbl = data.get("web") or {}
        raw_chain = web_tbl.get("search_chain")
        chain = (
            tuple(str(x).strip().lower() for x in raw_chain if str(x).strip())
            if isinstance(raw_chain, list) and raw_chain
            else ("searxng", "ddgs", "tavily", "exa")
        )
        return FeatureKillSwitches(
            attachments_enabled=bool(att_tbl.get("enabled", True)),
            mcp_enabled=bool(mcp_tbl.get("enabled", True)),
            search_chain=chain,
        )
    except (OSError, tomllib.TOMLDecodeError, ValueError, TypeError):
        return FeatureKillSwitches()


@dataclass(frozen=True)
class AttachmentLimits:
    """Resource caps enforced on every attachment."""

    max_file_bytes: int = 25 * 1024 * 1024
    max_store_bytes: int = 100 * 1024 * 1024
    retention_days: int = 14
    max_pdf_pages: int = 30
    max_image_pixels: int = 40_000_000
    max_decompressed_bytes: int = 50 * 1024 * 1024
    max_zip_ratio: float = 100.0
    extractor_timeout_s: float = 30.0


def _is_sensitive_attachment_name(name_or_rel: str) -> bool:
    norm = name_or_rel.replace("\\", "/").strip()
    base = Path(norm).name.lower()
    if base in _EXTRA_SENSITIVE_NAMES or base.startswith(".env"):
        return True
    if is_sensitive_path(norm) or is_sensitive_path(base):
        return True
    parts = [p.lower() for p in norm.split("/") if p]
    return ".butter" in parts or ".git" in parts


def _check_secret_text(raw: bytes) -> None:
    if len(raw) > 2 * 1024 * 1024:
        sample = raw[:512_000]
    else:
        sample = raw
    text = sample.decode("utf-8", errors="ignore")
    for pat in _SECRET_CONTENT_RES:
        if pat.search(text):
            raise AttachmentPolicyError(
                "Attachment rejected: detected secret/credential pattern in content."
            )


def _check_zip_container(raw: bytes, limits: AttachmentLimits) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            total_uncompressed = 0
            for info in zf.infolist():
                if info.file_size < 0:
                    raise AttachmentPolicyError("Attachment rejected: invalid zip entry size.")
                total_uncompressed += info.file_size
                if total_uncompressed > limits.max_decompressed_bytes:
                    raise AttachmentPolicyError(
                        "Attachment rejected: decompressed content exceeds "
                        f"{limits.max_decompressed_bytes} bytes."
                    )
            compressed_size = max(1, len(raw))
            if (total_uncompressed / compressed_size) > limits.max_zip_ratio:
                raise AttachmentPolicyError(
                    "Attachment rejected: suspicious compression ratio (zip-bomb guard)."
                )
    except zipfile.BadZipFile as exc:
        raise AttachmentPolicyError("Attachment rejected: corrupted Office/zip container.") from exc


def _check_image_dimensions(raw: bytes, ext: str, limits: AttachmentLimits) -> None:
    width = 0
    height = 0
    if ext == ".png" and len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n":
        width, height = struct.unpack(">II", raw[16:24])
    elif ext in (".gif",) and len(raw) >= 10 and raw[:4] == b"GIF8":
        width, height = struct.unpack("<HH", raw[6:10])
    elif ext == ".bmp" and len(raw) >= 26 and raw[:2] == b"BM":
        width, height = struct.unpack("<II", raw[18:26])
    elif ext in (".jpg", ".jpeg"):
        if not raw.startswith(b"\xff\xd8"):
            raise AttachmentPolicyError("Attachment rejected: corrupted JPEG header.")
        idx = 2
        while idx + 9 < len(raw):
            if raw[idx] != 0xFF:
                break
            marker = raw[idx + 1]
            idx += 2
            if marker in (0xD8, 0xD9) or (0xD0 <= marker <= 0xD7):
                continue
            if idx + 2 > len(raw):
                break
            seg_len = struct.unpack(">H", raw[idx : idx + 2])[0]
            if seg_len < 2 or idx + seg_len > len(raw):
                break
            if marker in (0xC0, 0xC1, 0xC2, 0xC3) and idx + 7 <= len(raw):
                height, width = struct.unpack(">HH", raw[idx + 3 : idx + 7])
                break
            idx += seg_len

    if width > 0 and height > 0 and (width * height) > limits.max_image_pixels:
        raise AttachmentPolicyError(
            f"Attachment rejected: image dimensions {width}x{height} exceed pixel limit."
        )


def _check_pdf_header_and_pages(raw: bytes, limits: AttachmentLimits) -> None:
    if not raw.lstrip().startswith(b"%PDF-"):
        raise AttachmentPolicyError("Attachment rejected: invalid or corrupted PDF header.")
    # Quick heuristic page check before optional pypdf import
    page_markers = len(re.findall(rb"/Type\s*/Page\b", raw))
    if page_markers > limits.max_pdf_pages:
        raise AttachmentPolicyError(
            f"Attachment rejected: PDF exceeds page limit "
            f"({page_markers} > {limits.max_pdf_pages})."
        )


def validate_attachment_candidate(
    *,
    workspace_root: Path,
    name: str,
    raw_bytes: bytes,
    source: AttachmentSource,
    source_path: Path | None = None,
    limits: AttachmentLimits | None = None,
) -> tuple[str, AttachmentKind]:
    """Validate path confinement, sensitive files, file type, and resource limits.

    Returns ``(safe_basename, inferred_kind)`` on success; raises
    ``AttachmentPolicyError`` on any violation.
    """
    lim = limits or AttachmentLimits()
    safe_name = Path(name.replace("\\", "/")).name
    if not safe_name or safe_name in (".", ".."):
        raise AttachmentPolicyError("Attachment rejected: invalid filename.")

    if len(raw_bytes) > lim.max_file_bytes:
        raise AttachmentPolicyError(
            f"Attachment rejected: file size ({len(raw_bytes)} bytes) exceeds "
            f"{lim.max_file_bytes} byte limit."
        )

    # Path confinement: workspace-path attachments must stay inside workspace_root
    # and never target .butter/ or .git/. Picker/drop/paste files are copied into
    # the store by bytes, so external paths are allowed only for those sources.
    if source_path is not None and source in ("path", "cli"):
        raw_str = str(source_path).replace("\\", "/")
        if _is_sensitive_attachment_name(raw_str):
            raise AttachmentPolicyError(
                f"Attachment rejected: '{safe_name}' is a sensitive or internal path."
            )
        guard = WorkspaceGuard(workspace_root)
        try:
            resolved = guard.resolve_inside(source_path)
            rel = resolved.relative_to(guard.root).as_posix()
        except (PathEscape, ValueError, OSError) as exc:
            raise AttachmentPolicyError(
                f"Attachment rejected: path '{source_path}' is outside workspace root."
            ) from exc
        if _is_sensitive_attachment_name(rel):
            raise AttachmentPolicyError(
                f"Attachment rejected: '{rel}' is a sensitive or internal path."
            )

    if _is_sensitive_attachment_name(safe_name):
        raise AttachmentPolicyError(
            f"Attachment rejected: '{safe_name}' is a sensitive or restricted filename."
        )

    ext = Path(safe_name).suffix.lower()
    if ext in _BLOCKED_EXTS:
        raise AttachmentPolicyError(
            f"Attachment rejected: file extension '{ext}' is blocked by default."
        )

    kind = infer_attachment_kind(safe_name)

    if kind in ("text", "code", "csv"):
        _check_secret_text(raw_bytes)
    elif kind in ("docx", "xlsx"):
        _check_zip_container(raw_bytes, lim)
    elif kind == "image":
        _check_image_dimensions(raw_bytes, ext, lim)
    elif kind == "pdf":
        _check_pdf_header_and_pages(raw_bytes, lim)

    return safe_name, kind
