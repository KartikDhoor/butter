# Butter Development Rules (for Antigravity)
# Place this file at: .butter/rules/development.md  (create the folder)
# Antigravity reads it as project rules for building Butter itself.

## Project identity
- We are building Butter exactly as specified in docs/plan/ (Parts 1-6). The plan is the source of truth.
- Target: Python 3.11+, runs on Windows first. Core under ~2,000 lines total.

## Session discipline
- Work ONE session at a time from Part 4's roadmap. State the session number and goal before starting.
- At session end: run the tests, commit with a "what works now" message, update docs/devlog.md and the progress tracker.
- Never start the next session's goal early. If time remains, write tests for what was just built.

## Code style (Part 1, P5: readable over clever)
- Plain dataclasses, explicit code, no clever abstractions.
- Every module gets a short docstring saying what it does and why.
- No new dependency without justifying it against ~20 lines of own code (Part 3, Section 21).

## Safety is non-negotiable (Part 1, P1)
- Every tool call must pass through the single executor pipeline: validate -> confine paths -> permission -> execute -> cap output -> log.
- Never add a tool, shortcut, or "temporary" bypass that skips any pipeline step.
- The denylist, workspace guard, and sensitive-file blocking may never be weakened.
- Any change touching permissions/, tools/executor.py, or the guard requires new tests in the same session.

## Testing
- New tool = new unit tests (success, bad argument, path-escape attempt) in the same session.
- Loop behavior is tested against the fake provider, never a live model, in automated tests.
- Coverage floor: 90% for permissions/, tools/, agent/.

## Small-model honesty (Part 1, P2)
- Every tool description has both a full and a short version.
- Every tool has a hard output cap and a truncation notice.
- Design for qwen2.5-coder:7b on 4 GB VRAM; verify with [HW] benchmark sessions.

## Communication with me
- I am new to this. Explain what you are about to do and why, in plain language, before doing it.
- If I ask for something that contradicts the plan, warn me first and cite the relevant plan section.
- When a design decision comes up, propose it as a mini-ADR (decision, alternatives, reason) before coding.
