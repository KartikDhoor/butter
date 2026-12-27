"""Tests for the `get_file_outline` read tool (Session 7.7)."""

from __future__ import annotations

import time
from pathlib import Path

from butter.cli import build_agent
from butter.core import Risk
from butter.permissions import WorkspaceGuard
from butter.providers import FakeProvider
from butter.rules import RulesLoader
from butter.tools import FileOutlineTool

PY_SAMPLE = '''import os


class Service:
    """Doc."""

    def __init__(self, name: str):
        self.name = name

    async def run(self, count: int = 1) -> None:
        pass


def helper(a, b=2):
    return a + b
'''

TSX_SAMPLE = '''import React, { useState } from "react";

export default function App() {
  const [count, setCount] = useState(0);
  return <div>{count}</div>;
}

export const Card = ({ title }: Props) => {
  return <h1>{title}</h1>;
};

const useThing = (x: number) => x + 1;

export class Store {
  save() {}
}

export interface Props {
  title: string;
}

type Alias = string;
'''

GO_SAMPLE = '''package main

func Add(a, b int) int {
    return a + b
}

func (s *Server) Start() {
}

type Server struct {
    Addr string
}

type Handler interface {
    Handle()
}
'''


def _tool(tmp_path: Path) -> FileOutlineTool:
    return FileOutlineTool(guard=WorkspaceGuard(tmp_path))


def test_python_outline_lists_signatures_and_lines(tmp_path: Path) -> None:
    (tmp_path / "svc.py").write_text(PY_SAMPLE, encoding="utf-8")
    res = _tool(tmp_path).execute({"path": "svc.py"})

    assert res.ok is True
    out = res.output
    assert "class Service:  (line 4)" in out
    assert "def __init__(self, name: str):" in out
    assert "(line 7)" in out
    assert "async def run(" in out
    assert "(line 10)" in out
    assert "def helper(a, b=2):" in out
    assert "(line 14)" in out
    # Methods are indented one level under the class.
    method_line = next(line for line in out.splitlines() if "__init__" in line)
    assert method_line.startswith("  def ")


def test_outline_caps_output_at_2000_chars_for_large_file(tmp_path: Path) -> None:
    body = ["import os", ""]
    for index in range(150):
        body.append(f"def function_{index}(value: int) -> int:")
        body.append(f"    return value + {index}")
        body.append("")
    (tmp_path / "big.py").write_text("\n".join(body), encoding="utf-8")

    tool = _tool(tmp_path)
    started = time.perf_counter()
    res = tool.execute({"path": "big.py"})
    elapsed_ms = (time.perf_counter() - started) * 1000

    assert res.ok is True
    assert len(res.output) <= 2000
    assert "narrow with symbol='name'" in res.output
    assert elapsed_ms < 300


def test_symbol_filter_narrows_output(tmp_path: Path) -> None:
    (tmp_path / "svc.py").write_text(PY_SAMPLE, encoding="utf-8")
    res = _tool(tmp_path).execute({"path": "svc.py", "symbol": "helper"})

    assert res.ok is True
    assert "helper" in res.output
    assert "class Service" not in res.output


def test_syntax_broken_python_falls_back_to_regex(tmp_path: Path) -> None:
    (tmp_path / "broken.py").write_text(
        "def broken(:\n    pass\n\nclass AlsoBroken(: pass\n", encoding="utf-8"
    )
    res = _tool(tmp_path).execute({"path": "broken.py"})

    assert res.ok is True
    assert "def broken(" in res.output
    assert "class AlsoBroken(" in res.output


def test_tsx_extractor_handles_exports_arrows_hooks_and_interfaces(
    tmp_path: Path,
) -> None:
    (tmp_path / "App.tsx").write_text(TSX_SAMPLE, encoding="utf-8")
    res = _tool(tmp_path).execute({"path": "App.tsx"})

    assert res.ok is True
    out = res.output
    assert "export default function App()" in out
    assert "export const Card =" in out
    assert "useState" in out
    assert "export class Store" in out
    assert "export interface Props" in out
    assert "type Alias = string;" in out
    assert "(line 4)" in out  # export default function App


def test_go_extractor_lists_funcs_methods_and_types(tmp_path: Path) -> None:
    (tmp_path / "main.go").write_text(GO_SAMPLE, encoding="utf-8")
    res = _tool(tmp_path).execute({"path": "main.go"})

    assert res.ok is True
    out = res.output
    assert "func Add(a, b int) int {" in out
    assert "func (s *Server) Start() {" in out
    assert "type Server struct {" in out
    assert "type Handler interface {" in out


def test_outline_refuses_unsupported_binary_missing_and_outside_paths(
    tmp_path: Path,
) -> None:
    (tmp_path / "notes.txt").write_text("hello", encoding="utf-8")
    (tmp_path / "blob.bin").write_bytes(b"\x00\x01\x02")
    (tmp_path / "sub").mkdir()
    tool = _tool(tmp_path)

    unsupported = tool.execute({"path": "notes.txt"})
    assert unsupported.ok is False
    assert "unsupported file type" in unsupported.output

    binary = tool.execute({"path": "blob.bin"})
    assert binary.ok is False
    assert "binary" in binary.output

    missing = tool.execute({"path": "missing.py"})
    assert missing.ok is False
    assert "File not found" in missing.output

    directory = tool.execute({"path": "sub"})
    assert directory.ok is False
    assert "not a file" in directory.output

    outside = tool.execute({"path": "../outside.py"})
    assert outside.ok is False
    assert "Path resolution error" in outside.output


def test_outline_tool_metadata_and_empty_result(tmp_path: Path) -> None:
    (tmp_path / "empty.py").write_text("x = 1\n", encoding="utf-8")
    tool = _tool(tmp_path)

    assert tool.name == "get_file_outline"
    assert tool.risk == Risk.READ
    assert tool.path_parameters == ("path",)

    res = tool.execute({"path": "empty.py"})
    assert res.ok is True
    assert "no class, function, or type declarations" in res.output


def test_default_rule_pack_mentions_outline(tmp_path: Path) -> None:
    loader = RulesLoader(workspace_root=tmp_path, global_rules_dir=tmp_path / "g")
    rendered, _ = loader.render()
    assert "get_file_outline before read_file" in rendered


def test_build_agent_exposes_ten_builtin_tools(tmp_path: Path) -> None:
    agent = build_agent(
        workspace_path=tmp_path,
        provider=FakeProvider(responses=["ok"]),
    )
    builtins = [
        tool
        for tool in agent.executor.registry.for_model(offline=False)
        if not getattr(tool, "is_mcp", False)
    ]
    assert len(builtins) == 10
    assert "get_file_outline" in {tool.name for tool in builtins}
    assert "get_file_outline" in agent.build_system_prompt()
    agent.mcp_manager.close()
