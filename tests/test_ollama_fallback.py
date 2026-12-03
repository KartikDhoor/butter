"""Tests for OllamaProvider fallback tool-call JSON extraction and repair."""

from __future__ import annotations

from butter.providers.ollama import OllamaProvider


def test_fallback_preserves_inner_single_quotes_and_repairs_regex_escapes() -> None:
    """Fenced JSON with Python regex escapes (\\.) and single quotes inside strings must parse."""
    provider = OllamaProvider(model="qwen2.5-coder:3b")
    raw = (
        '```json\n'
        '{\n'
        '  "name": "write_file",\n'
        '  "arguments": {\n'
        '    "path": "validators.py",\n'
        '    "content": "def validate_email(s):\\n    import re\\n'
        "    if not re.match(r'^[a-z]+@[a-z]+\\.[a-z]{2,}$', s):\\n"
        "        raise ValueError('Invalid email format')\\n\"\n"
        '  }\n'
        '}\n'
        '```'
    )
    calls, cleaned = provider._extract_fallback_tool_calls(raw)
    assert len(calls) == 1
    assert calls[0].name == "write_file"
    assert calls[0].arguments["path"] == "validators.py"
    assert "Invalid email format" in calls[0].arguments["content"]
    assert cleaned == ""


def test_fallback_handles_single_quoted_python_dict() -> None:
    """Single-quoted Python-style tool-call dicts are still repaired as fallback."""
    provider = OllamaProvider(model="qwen2.5-coder:3b")
    raw = "{'name': 'read_file', 'arguments': {'path': 'utils.py'}}"
    calls, _ = provider._extract_fallback_tool_calls(raw)
    assert len(calls) == 1
    assert calls[0].name == "read_file"
    assert calls[0].arguments == {"path": "utils.py"}
