# ADR-13: Search backends — keyed Tavily and Exa, no default backend

- Status: Accepted
- Date: 2026-12-17
- Session: 4.2
- Supersedes: ADR-12
- Spec: Part 2 T7 (`web_search`), Part 2 Section 14 (`[web]` config), Part 3 Section 24.3

## Context

ADR-12 selected DuckDuckGo Lite as the v1.0 default no-key backend after a
3-query experiment. ADR-12 made a burst test and a keyed-backend fallback
prerequisites to review at the start of 4.2.

The 4.2 burst test sent 15 spaced queries (1.5s apart) to DuckDuckGo Lite on
2026-12-17. Queries 1-3 returned HTTP 200 with 10 results. Queries 4-15 (12 of
15) returned HTTP 202 bot challenge pages with 0 results. The full output is in
`docs/devlog.md`, Session 4.2. DuckDuckGo Lite is not reliable enough to be the
default backend.

## Decision

Use keyed search backends behind the existing `SearchBackend` interface.

- **Backends in 4.2:** Tavily (`tavily`) and Exa (`exa`).
- **Default backend:** none. If no backend is configured, `web_search` returns a
  clear error that names the settings to add. No query leaves the machine
  without a configured backend.
- **Configuration:** `[web] search_backend` selects `"tavily"`, `"exa"`, or
  `"duckduckgo-lite"`; when it is unset there is no backend. API keys come from
  `BUTTER_TAVILY_API_KEY` / `BUTTER_EXA_API_KEY` or from `[web]`
  `tavily_api_key` / `exa_api_key` in the config file. Key values are masked in
  `/config`, logs, errors, and `--verbose` output.
- **DuckDuckGo Lite:** `DuckDuckGoLiteBackend` stays in the code and can still be
  selected explicitly, but it is not the default and is documented as
  unreliable (blocked after 3 queries in the burst test). Its tests stay.
- **SearXNG is ON HOLD:** no SearXNG code in 4.2. It is a deferred option. It
  would need a self-hosted instance with `json` enabled in `settings.yml`;
  upstream engines can still block it. It can be added later through the
  existing `SearchBackend` interface and a future `[web] searxng_url` setting.

## API shapes (from official docs)

Tavily Search API docs:
- Endpoint reference: <https://docs.tavily.com/documentation/api-reference/endpoint/search>
- Authentication headers: <https://docs.tavily.com/documentation/api-headers>

- `POST https://api.tavily.com/search`
- Auth: `Authorization: Bearer <API key>`
- Request body: `{"query": "<query>", "max_results": <1..8>}` (`query` is
  required; `max_results` has default 10, max 20 in the API docs).
- Response: JSON object with `results` array. Each result has `title`, `url`,
  and `content` (the short description used as the snippet). Documented error
  codes include 400, 401, 422, 429, 432, 433, 434, and 500. Error bodies use
  `{"detail": {"error": "..."}}`; 429 can include a `Retry-After` header.

Exa Search API docs:
- Endpoint reference: <https://exa.ai/docs/reference/search>
- Quickstart: <https://exa.ai/docs/search/quickstart>

- `POST https://api.exa.ai/search`
- Auth: `x-api-key: <API key>` (the docs also allow `Authorization: Bearer`).
- Request body: `{"query": "<query>", "numResults": <1..8>, "type": "lite", "contents": {"highlights": true}}`
  (`query` is required; `numResults` is 1..100 in the API docs; `contents.highlights: true`
  is shown in the official cURL example). `type` is `"lite"` for cost: the Exa free
  tier is counted in Lite searches. `lite` accepts only these fields, so no other
  parameters are sent.
- Response: JSON object with `results` array. Each result has `title`, `url`,
  `highlights` (array of strings), and `text` (string); `highlights` is used for
  the snippet and `text` is the fallback. Documented error codes include 400,
  401, 402, 403, 429, 500, and 503. Error bodies use
  `{"requestId": "...", "error": "...", "tag": "..."}`.

## Consequences

- No search is sent without an explicit backend and API key. This removes the
  silent-network default from ADR-12.
- Users must get a Tavily or Exa API key and configure `[web] search_backend`.
- Missing keys, bad keys (401/403), rate limits (429 with `Retry-After` when
  present), 5xx errors, timeouts, and malformed JSON return clear errors.
- Existing `web_search` permission rule remains: `Risk.NETWORK`, always prompt,
  exact query and backend name in the preview, hidden and blocked under
  `--offline` and `--no-web`.
- Existing `httpx` and `beautifulsoup4` dependencies are enough; no new
  dependency.
- Deferred: SearXNG (self-hosted, JSON API enabled, engine blocking possible).
- Follow-up tracking: unchecked SearXNG item in `docs/progress.md` under Phase 4.
