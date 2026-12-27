# ADR-16: SQLite is a rebuildable cache, not a store

- **Status:** Accepted
- **Date:** 2026-12-27
- **Sessions:** 7.2, 7.18, 7.20 (plan amendment)

## Context

ADR-7 rejected SQLite and made append-only JSONL the session store. Phase 7
then added two subsystems that need fast lookup: memory recall (7.2, FTS5 over
fact files) and usage reporting (7.18, daily and weekly totals). Both started
from files, but a linear scan does not meet the recall and `/usage` targets.
The plan text still said "SQLite rejected", so the documents contradicted the
code.

## Decision

1. **Files stay the truth.** `.butter/memory/<id>-<slug>.md`, session
   `.jsonl`, `~/.butter/usage.jsonl`, and `models.toml` are the only sources of
   truth. They stay hand-editable and git-friendly.
2. **SQLite is allowed only as a derived cache.** Two databases exist:
   `.butter/index.db` (facts FTS5 index and file stamps) and
   `~/.butter/usage.db` (aggregated usage rows). Both are rebuildable from the
   files with `butter reindex`; deleting either one loses no data.
3. **Every cache write is tolerant.** A corrupt or locked database never
   stops a task: Butter reports one notice, continues with the files, and
   rebuilds on the next `butter reindex`.
4. **ADR-7 is amended, not replaced.** Sessions remain append-only JSONL.
   SQLite is not the session store and is not the memory store.

## Alternatives considered

- **Keep SQLite rejected and scan files.** Rejected: `/usage` over a year of
  events and memory recall over 300 facts miss their latency targets.
- **Make SQLite the store.** Rejected: hand-editing, diffing, and recovery
  from a corrupt database all get worse, and it breaks ADR-13.
- **One database for everything.** Rejected: the workspace cache and the
  user-global usage ledger have different lifetimes and backup rules.

## Consequences

- The on-disk layout in Part 3 Section 16 names both databases as `DERIVED`.
- `butter reindex` is the documented recovery step; the docs and the testing
  suite compare pre-delete and post-reindex output.
- The per-package coverage gate for `usage` and `memory` includes the cache
  code paths, so a silent cache failure cannot hide.
