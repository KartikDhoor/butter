"""Attachment models, policy, and per-workspace store (Part 13, Block 13B)."""

from __future__ import annotations

from butter.attachments.chunker import chunk_markdown
from butter.attachments.extractors import (
    ExtractResult,
    extract_attachment,
    get_extractor_for_kind,
)
from butter.attachments.fit import (
    FitDecision,
    bm25_search_chunks,
    compute_attachment_budget,
    fit_attachments_to_context,
    format_pinned_attachments,
    refit_on_context_error,
)
from butter.attachments.models import (
    Attachment,
    AttachmentKind,
    AttachmentSource,
    AttachmentStatus,
    estimate_attachment_tokens,
    infer_attachment_kind,
    short_attachment_id,
    wrap_attachment_content,
)
from butter.attachments.policy import (
    AttachmentLimits,
    AttachmentPolicyError,
    validate_attachment_candidate,
)
from butter.attachments.store import (
    AttachmentStore,
    audit_attachment_event,
)

__all__ = [
    "Attachment",
    "AttachmentKind",
    "AttachmentLimits",
    "AttachmentPolicyError",
    "AttachmentSource",
    "AttachmentStatus",
    "AttachmentStore",
    "ExtractResult",
    "FitDecision",
    "audit_attachment_event",
    "bm25_search_chunks",
    "chunk_markdown",
    "compute_attachment_budget",
    "estimate_attachment_tokens",
    "extract_attachment",
    "fit_attachments_to_context",
    "format_pinned_attachments",
    "get_extractor_for_kind",
    "infer_attachment_kind",
    "refit_on_context_error",
    "short_attachment_id",
    "validate_attachment_candidate",
    "wrap_attachment_content",
]
