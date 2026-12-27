# ADR-14: Three-stage edit matching for `edit_file` (ADR-6 revision)

- Status: Accepted
- Date: 2026-12-26
- Session: 7.6
- Revises: ADR-6 (exact-match edits, Part 2 T4)
- Spec: Part 7 Section 8 (Session 7.6), Part 2 T4, Part 3 Section 7.7

## Context

ADR-6 chose exact-string matching for `edit_file` because small models copy a
snippet from a previous `read_file` result reliably. That held for short
snippets. On the 4 GB dev machine, a 7B model regularly reproduces the text
with one extra or one missing indentation level, a dropped blank line, or
trailing whitespace that the read result did not show. Each strict failure
costs a full 20–180 s retry turn, and three failures stop the task.

A fuzzy matcher could also apply an edit to the wrong region. The 7B also
writes lines that never existed in the file (a hallucinated line). Refusing
those is correct; the error should show the real text instead of forcing
another read.

## Decision

`edit_file` resolves an edit in three stages, in order. Every stage requires
exactly one accepted region; zero or several candidates fail with an explicit
message. The permission preview is always built from the resolved region, so
the human sees the real diff.

1. **Stage 1 — exact.** `current_text.count(old_text) == 1`. This is ADR-6
   behaviour and runs first. No similarity note is added.
2. **Stage 2 — whitespace-tolerant.** Compare `old_text` line bodies against
   the file after trimming leading and trailing whitespace and ignoring blank
   lines. A single matching window is applied with:
   - the file's line endings (LF, CRLF, or CR preserved),
   - the file's own leading whitespace per matched line (a tab file stays a
     tab file, a deeper indent stays deeper) and a base-indent shift for
     inserted lines.
   More than one window is ambiguous and is refused.
3. **Stage 3 — similarity.** Candidate regions are bounded by the first and
   last non-blank lines of `old_text`. `difflib.SequenceMatcher`
   (`autojunk=False`) compares the trimmed region with the trimmed `old_text`.
   A region is accepted only when its ratio is `>= edit.fuzzy_threshold`
   (default `0.90`) and it is the only accepted region. Two accepted regions
   are refused as ambiguous. `1.0` disables stage 3.

On a stage 2 or stage 3 success the `ToolResult` carries
`fuzzy match applied (NN% similar) - verify the diff` before the unified diff.

On failure the error includes the nearest candidate region (up to 30 lines,
with line numbers and its similarity) so the model sees the real text without
another `read_file`.

Config: `[edit] fuzzy_threshold` (or `BUTTER_EDIT_FUZZY_THRESHOLD`), must be
`> 0` and `<= 1`.

## Rejected alternatives

- **Whole-file rewrite.** Hides the change in a large diff, burns output
  tokens, and loses content the model did not read. Stays rejected (ADR-6).
- **Unified-diff patches from the model.** A 7B miscomputes hunk headers and
  offsets; failures are harder to explain and to repair. Stays rejected.
- **No similarity floor / best-match-wins.** A single best match applies an
  edit to a region the model did not copy. The 0.90 floor, the
  single-candidate rule, and the always-shown diff are the three defenses.
- **LLM-based disambiguation.** Costs a model turn on the hardware where the
  failure already costs the most.

## Consequences

- A whitespace-only mismatch now applies in one tool call instead of a retry
  turn.
- Fuzzy acceptance is visible to the user and to the audit log through the
  tool result text.
- Stage 2 is always active (it is deterministic); `1.0` disables only stage 3.
  A fully exact match still wins first, so existing behaviour is unchanged.
- The matcher is pure and deterministic (`resolve_edit_text`) and is reused by
  the preview, the permission prompt, and the execute step.
