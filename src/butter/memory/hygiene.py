"""Memory hygiene: save limits, hit counters, ranking, prune, soft cap (Session 7.5)."""

from __future__ import annotations

import difflib
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from butter.memory.index import MemorySearchResult, relevance_from_bm25
from butter.memory.legacy import normalize_fact
from butter.memory.store import Fact, MarkdownMemoryStore

logger = logging.getLogger(__name__)

SAVES_PER_TASK = 3
SOFT_CAP_DEFAULT = 200
STALE_DAYS = 60
NEAR_DUP_RATIO = 0.9
HITS_CAP = 10
HITS_WEIGHT = 0.1
RECENCY_WINDOW_DAYS = 30
RECENCY_BOOST_MAX = 0.05

SAVE_LIMIT_MESSAGE = (
    "memory save limit for this task (3 saves max); "
    "do not retry, tell the user which facts were not saved."
)
ONE_WORD_ERROR = (
    "Fact text must be a full self-contained sentence "
    "(e.g. 'my editor is vim'), not a single word."
)
MISSING_TEXT_ERROR = (
    "remember needs the `text` argument: the full sentence to save, "
    "e.g. text='my editor is vim'"
)


def remember_text_error(text: object) -> str | None:
    """Return an error when model `remember` text is empty or a single bare word."""
    words = str(text or "").split()
    if len(words) < 2:
        return ONE_WORD_ERROR
    return None


def resolve_remember_text(args: Mapping[str, object]) -> tuple[str, str | None]:
    """Return `(fact_text, error)` for a model `remember` call.

    Uses `text`. When `text` is absent or empty, falls back to `query` (7B
    models sometimes pass the fact as `query`). Both values go through the
    same empty/one-word validation; with neither value, the error names the
    missing `text` argument.
    """
    for key in ("text", "query"):
        raw = args.get(key)
        text = str(raw).strip() if raw is not None else ""
        if text:
            return text, remember_text_error(text)
    return "", MISSING_TEXT_ERROR


def utc_now() -> datetime:
    """Return the current UTC time as a naive datetime (matches store timestamps)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def parse_timestamp(raw: str) -> datetime | None:
    """Parse an ISO timestamp into a naive UTC datetime, or return None."""
    text = str(raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def recency_boost(updated: str, now: datetime | None = None) -> float:
    """Return a mild recency boost in [0, RECENCY_BOOST_MAX], capped by a fixed window."""
    stamp = parse_timestamp(updated)
    if stamp is None:
        return 0.0
    current = now if now is not None else utc_now()
    age_days = max(0.0, (current - stamp).total_seconds() / 86400.0)
    if age_days >= RECENCY_WINDOW_DAYS:
        return 0.0
    return RECENCY_BOOST_MAX * (1.0 - age_days / RECENCY_WINDOW_DAYS)


def rank_score(
    base_score: float,
    *,
    hits: int = 0,
    updated: str = "",
    now: datetime | None = None,
) -> float:
    """Rank a positive relevance score: bm25 * (1 + 0.1 * min(hits, 10)) * recency."""
    relevance = max(0.0, float(base_score))
    if relevance <= 0.0:
        return 0.0
    hit_factor = 1.0 + HITS_WEIGHT * min(max(0, int(hits)), HITS_CAP)
    return relevance * hit_factor * (1.0 + recency_boost(updated, now))


def rerank_results(
    results: Sequence[MemorySearchResult],
    *,
    now: datetime | None = None,
) -> list[MemorySearchResult]:
    """Apply hit and recency boosts to search results and sort best first."""
    boosted = [
        replace(
            item,
            score=rank_score(item.score, hits=item.hits, updated=item.updated, now=now),
        )
        for item in results
    ]
    boosted.sort(key=lambda item: item.score, reverse=True)
    return boosted


class SaveLimiter:
    """Per-task limiter for model `memory remember` calls (counts all attempts)."""

    def __init__(self, limit: int = SAVES_PER_TASK) -> None:
        self.limit = limit
        self._attempts = 0

    @property
    def attempts(self) -> int:
        return self._attempts

    def begin_task(self) -> None:
        """Reset the attempt count for a new user task."""
        self._attempts = 0

    def attempt(self) -> bool:
        """Count one attempt and return True when it is within the task limit."""
        self._attempts += 1
        return self._attempts <= self.limit


class HitTracker:
    """Buffer fact hits once per task, then flush them atomically in a batch."""

    def __init__(
        self,
        store: MarkdownMemoryStore,
        *,
        now_fn: Callable[[], str] | None = None,
    ) -> None:
        self.store = store
        self._now_fn = now_fn or (lambda: utc_now().strftime("%Y-%m-%dT%H:%M:%S"))
        self._pending: list[int] = []
        self._seen: set[int] = set()

    @property
    def pending_ids(self) -> tuple[int, ...]:
        return tuple(self._pending)

    def begin_task(self) -> None:
        """Start a new task with an empty pending set."""
        self._pending.clear()
        self._seen.clear()

    def mark(self, fact_id: int) -> None:
        """Record that a fact was injected or recalled in this task (once per task)."""
        if fact_id in self._seen:
            return
        self._seen.add(fact_id)
        self._pending.append(fact_id)

    def flush(self) -> int:
        """Write buffered hits to disk (re-read before write); return files written."""
        if not self._pending:
            return 0
        when = self._now_fn()
        ids = list(self._pending)
        self._pending.clear()
        self._seen.clear()
        written = 0
        for fact_id in ids:
            if self.store.record_hit(fact_id, when=when) is not None:
                written += 1
        return written


@dataclass(frozen=True)
class PruneItem:
    """One candidate shown by `/memory prune`."""

    kind: str  # "stale" or "duplicate"
    ids: tuple[int, ...]
    reason: str


def _last_activity(fact: Fact) -> datetime | None:
    """Return the newest known activity time for a fact."""
    for raw in (fact.last_used, fact.updated, fact.created):
        stamp = parse_timestamp(raw)
        if stamp is not None:
            return stamp
    return None


def find_prune_items(
    facts: Sequence[Fact],
    *,
    now: datetime | None = None,
    stale_days: int = STALE_DAYS,
    dup_ratio: float = NEAR_DUP_RATIO,
) -> list[PruneItem]:
    """Return stale facts (>60 days unused) and near-duplicate pairs (ratio >= 0.9)."""
    current = now if now is not None else utc_now()
    items: list[PruneItem] = []
    for fact in sorted(facts, key=lambda f: f.id):
        stamp = _last_activity(fact)
        if stamp is None:
            continue
        age_days = (current - stamp).total_seconds() / 86400.0
        if age_days > stale_days:
            items.append(
                PruneItem(
                    kind="stale",
                    ids=(fact.id,),
                    reason=f"not used in {int(age_days)} days",
                )
            )

    ordered = [(fact, normalize_fact(fact.text)) for fact in sorted(facts, key=lambda f: f.id)]
    for i, (first, first_norm) in enumerate(ordered):
        for second, second_norm in ordered[i + 1 :]:
            # Cheap upper bound on SequenceMatcher.ratio() (2 * matches / total,
            # with matches <= min length): skip pairs that cannot reach dup_ratio.
            total = len(first_norm) + len(second_norm)
            if total == 0 or 2.0 * min(len(first_norm), len(second_norm)) / total < dup_ratio:
                continue
            ratio = difflib.SequenceMatcher(None, first_norm, second_norm).ratio()
            if ratio >= dup_ratio:
                items.append(
                    PruneItem(
                        kind="duplicate",
                        ids=(first.id, second.id),
                        reason=f"similarity {ratio:.2f}",
                    )
                )
    return items


def union_tags(first: Sequence[str], second: Sequence[str]) -> tuple[str, ...]:
    """Merge two tag tuples, keeping order and dropping case-insensitive duplicates."""
    seen: set[str] = set()
    result: list[str] = []
    for tag in (*first, *second):
        lower = tag.lower()
        if lower not in seen:
            seen.add(lower)
            result.append(tag)
    return tuple(result)


def soft_cap_warning(count: int, soft_cap: int = SOFT_CAP_DEFAULT) -> str:
    """Return a warning line when the fact count is above the soft cap."""
    if count > soft_cap:
        return f"Memory has {count} facts, over the soft cap of {soft_cap} (prune?)"
    return ""


def footer_warning(count: int, soft_cap: int = SOFT_CAP_DEFAULT) -> str:
    """Return the footer suffix when the fact count is above the soft cap."""
    if count > soft_cap:
        return f"memory: {count} facts (prune?)"
    return ""


__all__ = [
    "HITS_CAP",
    "HITS_WEIGHT",
    "MISSING_TEXT_ERROR",
    "NEAR_DUP_RATIO",
    "ONE_WORD_ERROR",
    "RECENCY_BOOST_MAX",
    "RECENCY_WINDOW_DAYS",
    "SAVES_PER_TASK",
    "SAVE_LIMIT_MESSAGE",
    "SOFT_CAP_DEFAULT",
    "STALE_DAYS",
    "HitTracker",
    "PruneItem",
    "SaveLimiter",
    "find_prune_items",
    "footer_warning",
    "parse_timestamp",
    "rank_score",
    "recency_boost",
    "relevance_from_bm25",
    "remember_text_error",
    "rerank_results",
    "resolve_remember_text",
    "soft_cap_warning",
    "union_tags",
    "utc_now",
]
