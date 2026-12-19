"""Tests for Session 4.6: per-domain (host and port) grants for fetch_url.

No test opens a socket: `fetch_url` runs over `httpx.MockTransport` with a fake
resolver.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from butter.cli import build_agent, handle_grants_command
from butter.core import Message, ToolCall
from butter.permissions.engine import (
    NeedsAsk,
    PermissionEngine,
    grant_key_for_url,
    normalize_grant_host,
)
from butter.permissions.guard import WorkspaceGuard
from butter.permissions.prompt_ui import format_choices_line, format_plain_panel
from butter.providers import FakeProvider
from butter.tools import FetchUrlTool, ToolExecutor, ToolRegistry

PUBLIC_IP = "93.184.216.34"


def make_fetch_tool(requests: list[str] | None = None) -> FetchUrlTool:
    seen = requests if requests is not None else []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(
            200,
            headers={"Content-Type": "text/plain; charset=utf-8"},
            content=b"page body",
        )

    return FetchUrlTool(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        resolver=lambda host: (PUBLIC_IP,),
    )


def make_executor(
    tool: FetchUrlTool,
    engine: PermissionEngine | None = None,
    prompt: Any = None,
    root: Path | None = None,
) -> tuple[ToolExecutor, list[NeedsAsk]]:
    asks: list[NeedsAsk] = []

    def prompt_fn(ask: NeedsAsk) -> str:
        asks.append(ask)
        return str(prompt(ask)) if prompt is not None else "n"

    registry = ToolRegistry()
    registry.register(tool)
    executor = ToolExecutor(
        registry=registry,
        policy=engine or PermissionEngine(mode="ask"),
        guard=WorkspaceGuard(root=root or Path.cwd()),
        prompt_fn=prompt_fn,
    )
    return executor, asks


# ---------------------------------------------------------------------------
# Key normalization
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://example.com/x", "example.com:443"),
        ("http://example.com", "example.com:80"),
        ("https://www.example.com/", "example.com:443"),
        ("https://WWW.Example.COM./path", "example.com:443"),
        ("https://example.com:8080/", "example.com:8080"),
        ("http://example.com:443/", "example.com:443"),
        ("https://bücher.example/", "xn--bcher-kva.example:443"),
        ("https://[2606:4700::1111]/", "[2606:4700::1111]:443"),
        ("ftp://example.com/file", None),
        ("not-a-url", None),
        ("https://example.com:notaport/", None),
    ],
)
def test_grant_key_for_url(url: str, expected: str | None) -> None:
    assert grant_key_for_url(url) == expected


def test_normalize_grant_host_lowercases_ids_and_strips_www_and_dot() -> None:
    assert normalize_grant_host(" WWW.Example.COM. ") == "example.com"
    assert normalize_grant_host("bücher.example") == "xn--bcher-kva.example"
    assert normalize_grant_host("example.com.") == "example.com"
    assert normalize_grant_host("   ") == ""
    # A name the IDNA codec rejects is kept lower-cased, not dropped
    assert normalize_grant_host("exa mple.com") == "exa mple.com"


def test_grant_key_for_url_rejects_an_empty_host() -> None:
    assert grant_key_for_url("https://./path") is None


def test_grant_key_host_splits_all_key_shapes() -> None:
    from butter.permissions.engine import grant_key_host

    assert grant_key_host("example.com:443") == "example.com"
    assert grant_key_host("[2606:4700::1111]:443") == "2606:4700::1111"
    assert grant_key_host("plain-host") == "plain-host"
    assert grant_key_host("[broken") == "[broken"


# ---------------------------------------------------------------------------
# A grant covers one host and one port
# ---------------------------------------------------------------------------


def test_grant_covers_only_the_same_host_and_port() -> None:
    engine = PermissionEngine(mode="ask")
    tool = make_fetch_tool()
    engine.record("a", tool, domain="docs.python.org:443")

    allowed = engine.decide(tool, {"url": "https://docs.python.org/3/library/"})
    assert not isinstance(allowed, NeedsAsk)
    assert allowed.allowed is True
    assert allowed.reason == "allowed by domain grant: docs.python.org:443"

    for url in (
        "http://docs.python.org/3/library/",  # http is port 80
        "https://docs.python.org:8080/x",  # different port
        "https://www2.docs.python.org/",  # different host
        "https://python.org/",  # parent domain
        "https://evil.docs.python.org/",  # subdomain
        "https://docs.python.org.evil.com/",  # suffix trick
        "https://other.example/",  # different site
    ):
        assert isinstance(engine.decide(tool, {"url": url}), NeedsAsk), url


def test_www_forms_share_one_grant() -> None:
    engine = PermissionEngine(mode="ask")
    tool = make_fetch_tool()
    engine.record("a", tool, domain=grant_key_for_url("https://www.example.com/"))
    for url in ("https://example.com/a", "https://www.example.com/b", "https://WWW.example.com./c"):
        decision = engine.decide(tool, {"url": url})
        assert not isinstance(decision, NeedsAsk)
        assert decision.allowed is True


def test_idn_and_trailing_dot_forms_share_one_grant() -> None:
    engine = PermissionEngine(mode="ask")
    tool = make_fetch_tool()
    engine.record("a", tool, domain=grant_key_for_url("https://bücher.example/"))
    for url in (
        "https://bücher.example/",
        "https://xn--bcher-kva.example/",
        "https://BÜCHER.example./",
    ):
        decision = engine.decide(tool, {"url": url})
        assert not isinstance(decision, NeedsAsk), url
        assert decision.allowed is True


# ---------------------------------------------------------------------------
# Prompt label
# ---------------------------------------------------------------------------


def test_prompt_option_names_host_and_port() -> None:
    engine = PermissionEngine(mode="ask")
    tool = make_fetch_tool()
    ask = engine.decide(tool, {"url": "https://docs.python.org/3/"})
    assert isinstance(ask, NeedsAsk)
    assert ask.domain == "docs.python.org:443"
    assert "a" in ask.options
    choices = format_choices_line(ask.options, ask.domain)
    assert "[a] always allow fetch from docs.python.org:443 for this session" in choices
    panel = format_plain_panel(ask)
    assert "always allow fetch from docs.python.org:443 for this session" in panel
    assert "always allow fetch_url" not in panel


def test_web_search_keeps_no_always_allow_option() -> None:
    from butter.tools import WebSearchTool

    engine = PermissionEngine(mode="ask")
    ask = engine.decide(WebSearchTool(), {"query": "butter"})
    assert isinstance(ask, NeedsAsk)
    assert "a" not in ask.options
    assert "[a]" not in format_choices_line(ask.options, ask.domain)


def test_no_always_allow_option_without_a_usable_url() -> None:
    engine = PermissionEngine(mode="ask")
    tool = make_fetch_tool()
    ask = engine.decide(tool, {"url": "not-a-url"})
    assert isinstance(ask, NeedsAsk)
    assert ask.domain is None
    assert "a" not in ask.options


# ---------------------------------------------------------------------------
# Grants never override a hard deny or a mode
# ---------------------------------------------------------------------------


def test_grant_never_overrides_plan_or_locked_mode() -> None:
    engine = PermissionEngine(mode="ask")
    tool = make_fetch_tool()
    engine.record("a", tool, domain="example.com:443")

    engine.set_mode("plan")
    plan = engine.decide(tool, {"url": "https://example.com/"})
    assert getattr(plan, "allowed", None) is False
    assert "plan mode" in getattr(plan, "reason", "")

    engine.set_mode("locked")
    locked = engine.decide(tool, {"url": "https://example.com/"})
    assert isinstance(locked, NeedsAsk)
    assert locked.domain == "example.com:443"


# ---------------------------------------------------------------------------
# The [a] flow, audit events, and session isolation
# ---------------------------------------------------------------------------


def test_grant_created_by_choice_a_then_used_without_a_prompt() -> None:
    engine = PermissionEngine(mode="ask")
    tool = make_fetch_tool()

    def prompt(ask: NeedsAsk) -> str:
        return "a" if ask.domain == "docs.python.org:443" else "n"

    executor, asks = make_executor(tool, engine, prompt=prompt)

    first = executor.run(
        ToolCall(id="c1", name="fetch_url", arguments={"url": "https://docs.python.org/3/"})
    )
    assert first.ok is True
    assert len(asks) == 1
    created = executor.audit_log[-1].decision
    assert created is not None
    assert created.reason == "user-allowed: created domain grant docs.python.org:443"
    assert engine.domain_grants == {"docs.python.org:443"}

    second = executor.run(
        ToolCall(
            id="c2",
            name="fetch_url",
            arguments={"url": "https://docs.python.org/3/library/os.html"},
        )
    )
    assert second.ok is True
    assert len(asks) == 1  # no second prompt
    granted = executor.audit_log[-1].decision
    assert granted is not None
    assert granted.reason == "allowed by domain grant: docs.python.org:443"

    third = executor.run(
        ToolCall(id="c3", name="fetch_url", arguments={"url": "https://example.org/"})
    )
    assert third.ok is False
    assert len(asks) == 2
    assert asks[-1].domain == "example.org:443"


def test_http_grant_does_not_cover_https() -> None:
    engine = PermissionEngine(mode="ask")
    tool = make_fetch_tool()
    engine.record("a", tool, domain="example.com:80")
    assert not isinstance(engine.decide(tool, {"url": "http://example.com/"}), NeedsAsk)
    assert isinstance(engine.decide(tool, {"url": "https://example.com/"}), NeedsAsk)


def test_grants_do_not_leak_into_a_new_session(tmp_path: Path) -> None:
    def provider() -> FakeProvider:
        return FakeProvider(responses=[Message(role="assistant", content="ok")])

    first = build_agent(workspace_path=tmp_path, provider=provider(), prompt_fn=lambda a: "n")
    first.executor.policy.domain_grants.add("example.com:443")

    second = build_agent(workspace_path=tmp_path, provider=provider(), prompt_fn=lambda a: "n")
    assert second.executor.policy.domain_grants == set()
    tool = make_fetch_tool()
    ask = second.executor.policy.decide(tool, {"url": "https://example.com/"})
    assert isinstance(ask, NeedsAsk)


# ---------------------------------------------------------------------------
# /grants list, revoke, clear
# ---------------------------------------------------------------------------


def _agent_with_grants(tmp_path: Path) -> Any:
    agent = build_agent(
        workspace_path=tmp_path,
        provider=FakeProvider(responses=[Message(role="assistant", content="ok")]),
        prompt_fn=lambda ask: "n",
    )
    policy = agent.executor.policy
    policy.domain_grants.update({"docs.python.org:443", "example.com:80", "example.com:443"})
    return agent


def test_grants_command_lists_domains(tmp_path: Path) -> None:
    import io

    agent = _agent_with_grants(tmp_path)
    out = io.StringIO()
    assert handle_grants_command(agent, "", output=out) is True
    text = out.getvalue()
    assert "docs.python.org:443" in text
    assert "example.com:80" in text
    assert "example.com:443" in text


def test_grants_command_revoke_exact_host_and_port(tmp_path: Path) -> None:
    import io

    agent = _agent_with_grants(tmp_path)
    out = io.StringIO()
    assert handle_grants_command(agent, "revoke docs.python.org:443", output=out) is True
    assert "Revoked domain grant(s): docs.python.org:443" in out.getvalue()
    assert agent.executor.policy.domain_grants == {"example.com:80", "example.com:443"}


def test_grants_command_revoke_bare_host_removes_all_ports(tmp_path: Path) -> None:
    import io

    agent = _agent_with_grants(tmp_path)
    out = io.StringIO()
    assert handle_grants_command(agent, "revoke example.com", output=out) is True
    assert "example.com:80" in out.getvalue()
    assert "example.com:443" in out.getvalue()
    assert agent.executor.policy.domain_grants == {"docs.python.org:443"}


def test_grants_command_revoke_url_and_unknown_target(tmp_path: Path) -> None:
    import io

    agent = _agent_with_grants(tmp_path)
    out = io.StringIO()
    assert handle_grants_command(agent, "revoke https://www.docs.python.org/3/", output=out)
    assert "docs.python.org:443" not in agent.executor.policy.domain_grants

    out = io.StringIO()
    assert handle_grants_command(agent, "revoke nothing.example", output=out) is False
    assert "No matching domain grant" in out.getvalue()

    out = io.StringIO()
    assert handle_grants_command(agent, "revoke", output=out) is False
    assert "Usage: /grants revoke" in out.getvalue()


def test_grants_command_clear_removes_everything(tmp_path: Path) -> None:
    import io

    agent = _agent_with_grants(tmp_path)
    out = io.StringIO()
    assert handle_grants_command(agent, "clear", output=out) is True
    assert "Cleared all session grants" in out.getvalue()
    assert agent.executor.policy.domain_grants == set()
    assert agent.executor.policy.grants == {}


def test_revoke_domain_handles_ipv6_and_empty_targets() -> None:
    engine = PermissionEngine(mode="ask")
    engine.domain_grants.update({"[2606:4700::1111]:443", "plain-host", "example.com:443"})

    assert engine.revoke_domain("") == []
    assert engine.revoke_domain("   ") == []
    assert engine.revoke_domain(".") == []
    assert engine.revoke_domain("ftp://example.com/") == []

    assert engine.revoke_domain("[2606:4700::1111]") == ["[2606:4700::1111]:443"]
    assert engine.revoke_domain("[2606:4700::1111]:8443") == []
    assert engine.revoke_domain("plain-host") == ["plain-host"]
    # A non-numeric tail is not a port, so it is treated as a bare host name
    assert engine.revoke_domain("example.com:abc") == []
    assert engine.domain_grants == {"example.com:443"}
    assert engine.revoke_domain("https://example.com/") == ["example.com:443"]
    assert engine.domain_grants == set()


def test_revoked_grant_prompts_again_on_the_next_call() -> None:
    engine = PermissionEngine(mode="ask")
    tool = make_fetch_tool()
    executor, asks = make_executor(tool, engine, prompt=lambda ask: "a")
    executor.run(
        ToolCall(id="c1", name="fetch_url", arguments={"url": "https://docs.python.org/3/"})
    )
    assert len(asks) == 1
    assert executor.run(
        ToolCall(id="c2", name="fetch_url", arguments={"url": "https://docs.python.org/4/"})
    ).ok is True
    assert len(asks) == 1

    removed = engine.revoke_domain("docs.python.org")
    assert removed == ["docs.python.org:443"]

    executor.run(
        ToolCall(id="c3", name="fetch_url", arguments={"url": "https://docs.python.org/5/"})
    )
    assert len(asks) == 2
