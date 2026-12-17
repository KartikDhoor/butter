# ADR-12: Default no-key search backend — DuckDuckGo Lite

- Status: Superseded by ADR-13
- Date: 2026-12-17
- Session: 4.1
- Spec: Part 2 T7 (`web_search`), Part 3 Section 24.3 ("Search backend: which no-key backend is stable enough in practice? Needs a one-evening experiment in Phase 4 before committing.")

## Context

`web_search` (Part 2 T7) ships with a no-key default backend. Users can add a
keyed backend in config later. The backend must sit behind one interface so the
agent and tool layer do not depend on a specific provider.

Part 3 Section 24.3 asks for a one-evening experiment before committing to a
no-key backend. The experiment ran on 2026-12-17 with HTTP user agent
`Mozilla/5.0 (Windows NT 10.0; Win64; x64)` and one general query per candidate
unless noted. Raw output is in `docs/devlog.md`, Session 4.1.

## Options tested

| Candidate | Request | Result |
| :--- | :--- | :--- |
| DuckDuckGo Lite HTML (`https://lite.duckduckgo.com/lite/?q=...`) | GET | 3/3 queries returned HTTP 200 with 10, 10 and 9 result links; 0.94-1.47s per request. Results appear as `a.result-link` rows with `td.result-snippet` text; links use a redirect (`//duckduckgo.com/l/?uddg=...`) that needs decoding. |
| DuckDuckGo HTML (`https://html.duckduckgo.com/html/?q=...`) | GET | HTTP 202 with a challenge page, 0 result links (`challenge=True`). |
| DuckDuckGo Instant Answer API (`https://api.duckduckgo.com/?q=...&format=json&no_html=1`) | GET | HTTP 200 JSON, empty heading, 0 related topics for a general query. Not a general web search index. |
| Mojeek HTML (`https://www.mojeek.com/search?q=...`) | GET | HTTP 403 with a short user agent; HTTP 200 with a `Captcha` page and no results with the full user agent. |

## Burst-test result (2026-12-17, Session 4.2)

A 15-query burst test with 1.5s spacing returned HTTP 200 with 10 results for
queries 1-3, then HTTP 202 bot challenge pages with 0 results for queries 4-15
(12 of 15 queries). The verbatim output is in `docs/devlog.md`, Session 4.2.

## Decision (superseded by ADR-13)

Use the DuckDuckGo Lite HTML endpoint as the v1.0 default no-key backend.

- The interface is `SearchBackend` in `src/butter/search_backend.py`, with a
  frozen `SearchResult(title, url, snippet)` record and a
  `SearchBackendError` for network or backend failures.
- `DuckDuckGoLiteBackend` fetches `https://lite.duckduckgo.com/lite/` with
  `httpx` and parses results with `beautifulsoup4` (ADR-5).
- `create_search_backend(name)` accepts `"default"` and `"duckduckgo-lite"`.
  Unknown names fail with a message that lists the available names.
- The 4.2 `web_search` tool will call this interface. The agent will not call a
  search backend directly.

## Consequences

- Only 3 queries from one network were tested; no burst or rate-limit test was
  done. DuckDuckGo's HTML endpoint already returned a bot challenge, so Lite may
  be blocked later. Terms of use for automated queries were not reviewed.
- Prerequisites to review at the start of 4.2: a burst test (about 15 spaced
  queries) and a keyed-backend fallback.
- No API key and no new dependency; `httpx` and `beautifulsoup4` are already
  project dependencies.
- The endpoint is an HTML page without a stable API contract. Markup changes or
  rate limits can break parsing. The parser fails with `SearchBackendError`
  when it finds no results, so the 4.2 tool can show the "backend failure"
  message from Part 2 T7.
- Unit tests use saved HTML and `httpx.MockTransport`, never the live network.
  A live check is documented separately for the session.
- The 200-character snippet cap from Part 2 T7 is enforced in the backend.
- Follow-up for 4.2: add the `[web] search_backend` config setting when wiring
  the tool, keep `Risk.NETWORK` so `--offline` and `--no-web` hide and block it,
  and route every `web_search` call through the permission engine.
- Revisit this ADR if the DuckDuckGo Lite endpoint becomes unstable; a keyed
  backend plugs into the same interface without touching the agent.
