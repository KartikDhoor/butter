"""Web context discipline: per-task budgets and turn demotion (Session 8.23)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from butter.core import Message

DEFAULT_MAX_SEARCHES_PER_TASK = 3
DEFAULT_MAX_FETCHES_PER_TASK = 4
DEFAULT_DEMOTE_WEB_AFTER_TURNS = 2

_URL_RE = re.compile(r"https?://[^\s\])>\"']+", re.IGNORECASE)


@dataclass
class WebTaskBudget:
    """Tracks per-task web searches, page fetches, and web context tokens."""

    max_searches: int = DEFAULT_MAX_SEARCHES_PER_TASK
    max_fetches: int = DEFAULT_MAX_FETCHES_PER_TASK
    searches: int = 0
    fetches: int = 0
    web_tokens: int = 0
    fee_usd: float = 0.0

    def allow_search(self) -> tuple[bool, str]:
        """Return `(True, "")` if another search fits the task budget, else `WEB_BUDGET`."""
        if self.searches >= self.max_searches:
            return (
                False,
                f"WEB_BUDGET: per-task search limit ({self.max_searches}) reached; "
                "answer using the collected sources.",
            )
        return True, ""

    def allow_fetch(self) -> tuple[bool, str]:
        """Return `(True, "")` if another fetch fits the task budget, else `WEB_BUDGET`."""
        if self.fetches >= self.max_fetches:
            return (
                False,
                f"WEB_BUDGET: per-task fetch limit ({self.max_fetches}) reached; "
                "answer using the collected sources.",
            )
        return True, ""

    def record_search(self, tokens: int, *, fee_usd: float = 0.0) -> None:
        self.searches += 1
        self.web_tokens += max(0, int(tokens))
        self.fee_usd += max(0.0, float(fee_usd))

    def record_fetch(self, tokens: int, *, fee_usd: float = 0.0) -> None:
        self.fetches += 1
        self.web_tokens += max(0, int(tokens))
        self.fee_usd += max(0.0, float(fee_usd))

    def format_summary(self) -> str:
        """Format e.g. `'web: 2 searches, 1 fetch, ~1.8k tok, $0'`."""
        s_word = "search" if self.searches == 1 else "searches"
        f_word = "fetch" if self.fetches == 1 else "fetches"
        tok_str = (
            f"{self.web_tokens / 1000:.1f}k"
            if self.web_tokens >= 1000
            else str(self.web_tokens)
        )
        cost_str = "$0" if self.fee_usd == 0.0 else f"${self.fee_usd:.4f}"
        return (
            f"web: {self.searches} {s_word}, {self.fetches} {f_word}, "
            f"~{tok_str} tok, {cost_str}"
        )


def _summarize_web_stub(content: str, tool_name: str) -> str:
    urls: list[str] = []
    for match in _URL_RE.findall(content or ""):
        if match not in urls:
            urls.append(match)
        if len(urls) >= 5:
            break
    if urls:
        return f"[{tool_name} demoted after 2 turns — URLs: {', '.join(urls)}]"
    return f"[{tool_name} demoted after 2 turns]"


def demote_old_web_results(
    messages: list[Message], *, keep_recent_turns: int = DEFAULT_DEMOTE_WEB_AFTER_TURNS
) -> list[Message]:
    """Replace web tool results older than `keep_recent_turns` user turns with URL stubs."""
    user_indices = [i for i, m in enumerate(messages) if m.role == "user"]
    if len(user_indices) <= keep_recent_turns:
        return list(messages)
    cutoff = user_indices[-keep_recent_turns]
    out: list[Message] = []
    for idx, msg in enumerate(messages):
        if (
            idx < cutoff
            and msg.role == "tool"
            and (msg.tool_name or "") in ("web_search", "fetch_url")
            and not msg.content.startswith("[web_")
            and "demoted after 2 turns" not in msg.content
        ):
            stub = _summarize_web_stub(msg.content, msg.tool_name or "web")
            out.append(
                Message(
                    role=msg.role,
                    content=stub,
                    tool_calls=msg.tool_calls,
                    tool_call_id=msg.tool_call_id,
                    tool_name=msg.tool_name,
                    meta=dict(msg.meta),
                )
            )
        else:
            out.append(msg)
    return out
