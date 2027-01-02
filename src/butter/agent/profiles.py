"""Dynamic ModelProfile, runtime preflight, compact RepoMap, and cache-ordered prompts."""

from __future__ import annotations

import ast
import fnmatch
import os
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from butter.agent.prompts import estimate_tokens
from butter.permissions import is_sensitive_path
from butter.tools.read_tools import IGNORED_DIRS


@dataclass(frozen=True)
class ModelProfile:
    """Per-model context window, compaction threshold, and budget settings."""

    provider: str
    model: str
    effective_window_tokens: int = 8192
    compact_at_ratio: float = 0.65
    repo_map_budget_tokens: int = 400
    plan_state_budget_tokens: int = 200
    supports_prompt_cache: bool = False
    tool_reliability: str = "medium"
    supports_images: bool = False
    supports_pdf: bool = False
    attachment_mode: Literal["extract", "native"] = "extract"
    max_attachment_tokens: int = 2000
    supports_native_search: bool = False


PROVIDER_CAPABILITY_TABLE: dict[str, dict[str, Any]] = {
    "gemini": {
        "supports_images": True,
        "supports_pdf": True,
        "attachment_mode": "native",
        "supports_native_search": True,
        "max_cap": 32000,
    },
    "anthropic": {
        "supports_images": True,
        "supports_pdf": True,
        "attachment_mode": "native",
        "supports_native_search": True,
        "max_cap": 32000,
    },
    "claude": {
        "supports_images": True,
        "supports_pdf": True,
        "attachment_mode": "native",
        "supports_native_search": True,
        "max_cap": 32000,
    },
    "openai": {
        "supports_images": True,
        "supports_pdf": False,
        "attachment_mode": "extract",
        "supports_native_search": False,
        "max_cap": 16000,
    },
    "deepseek": {
        "supports_images": False,
        "supports_pdf": False,
        "attachment_mode": "extract",
        "supports_native_search": False,
        "max_cap": 8000,
    },
}


def resolve_model_profile(
    provider: str,
    model: str,
    *,
    num_ctx: int | None = None,
    config_path: Path | None = None,
) -> ModelProfile:
    """Build a ``ModelProfile`` with config overrides from ``~/.butter/config.toml``."""
    prov = provider.strip().lower()
    mod = model.strip()
    is_cloud = prov in ("deepseek", "gemini", "openai")
    if prov == "ollama" and num_ctx is not None and num_ctx > 0:
        win = int(num_ctx)
    elif prov == "deepseek":
        win = 65536
    elif prov == "gemini":
        win = 131072
    elif prov == "openai":
        win = 128000
    else:
        win = int(num_ctx or 8192)

    compact_ratio = 0.85 if is_cloud else 0.65
    repo_budget = 1024 if is_cloud or win >= 32768 else 400
    plan_budget = 800 if is_cloud or win >= 32768 else 200
    size_m = re.search(r"(?:^|[:\-_/])(\d+(?:\.\d+)?)b\b", mod.lower())
    param_b = float(size_m.group(1)) if size_m else None
    reliability = (
        "high"
        if is_cloud
        else ("low" if param_b is not None and param_b <= 3.0 else "medium")
    )

    cfg_file = config_path if config_path is not None else (Path.home() / ".butter" / "config.toml")
    if cfg_file.is_file():
        try:
            with cfg_file.open("rb") as fh:
                data = tomllib.load(fh)
            ctx_tbl = data.get("context")
            if isinstance(ctx_tbl, dict):
                if "repo_map_budget_tokens" in ctx_tbl:
                    repo_budget = int(ctx_tbl["repo_map_budget_tokens"])
                if "plan_state_budget_tokens" in ctx_tbl:
                    plan_budget = int(ctx_tbl["plan_state_budget_tokens"])
            models_tbl = data.get("models")
            if isinstance(models_tbl, dict):
                m_entry = models_tbl.get(f"{prov}:{mod}")
                if isinstance(m_entry, dict):
                    if "context_window_tokens" in m_entry:
                        win = int(m_entry["context_window_tokens"])
                    if "compact_at_ratio" in m_entry:
                        compact_ratio = float(m_entry["compact_at_ratio"])
                    if "repo_map_budget_tokens" in m_entry:
                        repo_budget = int(m_entry["repo_map_budget_tokens"])
                    if "plan_state_budget_tokens" in m_entry:
                        plan_budget = int(m_entry["plan_state_budget_tokens"])
        except (OSError, tomllib.TOMLDecodeError, ValueError, TypeError):
            pass

    eff_win = max(1024, win)
    cap_row = PROVIDER_CAPABILITY_TABLE.get(prov)
    if cap_row is not None:
        sup_images = bool(cap_row["supports_images"])
        sup_pdf = bool(cap_row["supports_pdf"])
        att_mode = cap_row["attachment_mode"]
        sup_native_search = bool(cap_row["supports_native_search"])
        max_att_tok = min(int(cap_row["max_cap"]), max(2000, eff_win // 4))
    else:
        sup_images = False
        sup_pdf = False
        att_mode = "extract"
        sup_native_search = False
        max_att_tok = max(400, int(eff_win * 0.15))

    return ModelProfile(
        provider=prov,
        model=mod,
        effective_window_tokens=eff_win,
        compact_at_ratio=max(0.3, min(0.95, compact_ratio)),
        repo_map_budget_tokens=max(100, min(2048, repo_budget)),
        plan_state_budget_tokens=max(80, min(2000, plan_budget)),
        supports_prompt_cache=prov in ("deepseek", "gemini"),
        tool_reliability=reliability,
        supports_images=sup_images,
        supports_pdf=sup_pdf,
        attachment_mode=att_mode,
        max_attachment_tokens=max_att_tok,
        supports_native_search=sup_native_search,
    )


def detect_runtime_preflight(workspace_root: Path) -> str:
    """Probe available CLI runtimes once and render a compact ``<runtime>`` block."""
    parts: list[str] = [
        "Use paths relative to the workspace (for example src/app.py). Never use absolute paths."
    ]
    py_exe = "python" if shutil.which("python") else (
        "python3" if shutil.which("python3") else Path(sys.executable).name
    )
    has_pytest = False
    try:
        chk = subprocess.run(
            [sys.executable, "-m", "pytest", "--version"],
            capture_output=True,
            timeout=1.5,
        )
        has_pytest = chk.returncode == 0
    except Exception:
        has_pytest = False
    test_cmd = f"{py_exe} -m pytest -q" if has_pytest else f"{py_exe} -m unittest discover"
    parts.append(f"python={py_exe}, test='{test_cmd}'")

    if (workspace_root / "package.json").is_file():
        node_ok = bool(shutil.which("node"))
        npm_ok = bool(shutil.which("npm"))
        tsx_ok = bool(shutil.which("tsx")) or (
            workspace_root / "node_modules" / ".bin" / "tsx"
        ).exists()
        parts.append(f"node={node_ok}, npm={npm_ok}, tsx={tsx_ok}")

    if (workspace_root / ".git").exists():
        parts.append("git=yes")
    return "<runtime>" + " | ".join(parts) + "</runtime>"


_ACTION_VERBS = frozenset({
    "create", "write", "edit", "update", "modify", "add", "implement", "fix",
    "run", "test", "verify", "check", "install", "build", "refactor", "delete",
    "remove", "rename", "read", "inspect", "list", "search",
})


def needs_plan(prompt: str) -> bool:
    """Return False for greetings, questions, or explanations needing no file/command work."""
    p = prompt.strip()
    if not p:
        return False
    low = p.lower()
    has_file_or_cmd = bool(
        re.search(r"[\w.-]+\.(?:py|ts|tsx|js|jsx|json|toml|md|txt|html|css)\b", p)
        or re.search(r"\b(pytest|unittest|npm|npx|pip|git|mkdir)\b", low)
    )
    if has_file_or_cmd:
        return True
    action_words = {
        "create", "write", "edit", "update", "modify", "implement", "fix",
        "refactor", "delete", "remove", "rename", "build", "install", "run",
    }
    words = set(re.findall(r"[a-z]+", low))
    return bool(words & action_words)


def filter_plan_steps(raw_steps: list[str]) -> list[str]:
    """Keep only actionable steps (verb + file/command target); drop prose/code-only steps."""
    kept: list[str] = []
    for raw in raw_steps:
        s = raw.strip().rstrip(".")
        if not s:
            continue
        low = s.lower()
        if low.startswith(("if all tests pass", "ensure everything works", "once all tests")):
            continue
        words = re.findall(r"[a-z]+", low)
        has_verb = any(w in _ACTION_VERBS for w in words[:4])
        has_target = bool(
            re.search(r"[\w.-]+\.(?:py|ts|tsx|js|jsx|json|toml|md|txt|html|css)\b", s)
            or re.search(r"\b(pytest|unittest|python|npm|npx|node|pip|git|mkdir)\b", low)
        )
        if not has_target and "`" in s:
            continue
        if has_verb and (has_target or len(words) <= 6):
            kept.append(raw.strip())
    return kept


def plan_missing_verify_step(prompt: str, steps: list[str]) -> bool:
    """Return True if prompt asks to run/test/fix but no step runs a command."""
    p_low = prompt.lower()
    wants_verify = bool(re.search(r"\b(run|test|tests|pytest|unittest|fix)\b", p_low))
    if not wants_verify:
        return False
    has_cmd_step = any(
        re.search(r"\b(run|test|pytest|unittest|python|npm|npx|node)\b", st.lower())
        for st in steps
    )
    return not has_cmd_step


def looks_like_multistep(prompt: str) -> bool:
    """Return True if a prompt appears to ask for 2+ distinct actions."""
    low = prompt.lower()
    verbs = set(
        re.findall(
            r"\b(create|write|edit|update|fix|test|run|install|build)\b",
            low,
        )
    )
    return len(verbs) >= 2


def is_broad_workspace_question(prompt: str) -> bool:
    """Return True if prompt asks for a broad overview of the workspace or project files."""
    low = " ".join(prompt.lower().split())
    patterns = (
        r"\bwhat(?:'s| is) in (?:this |the )?(?:workspace|project|repo|folder|directory)\b",
        r"\bwhat files (?:are|do we have) in (?:this |the )?(?:workspace|project|repo|folder)\b",
        (
            r"\b(?:describe|summarize|explain|overview of) "
            r"(?:this |the )?(?:workspace|project|repo|codebase)\b"
        ),
        (
            r"\bwhat do(?:es)? (?:these|all|the) files "
            r"(?:in (?:this |the )?(?:workspace|project) )?do\b"
        ),
    )
    return any(re.search(p, low) for p in patterns)


def build_broad_workspace_snapshot(
    workspace_root: Path,
    profile: ModelProfile | None = None,
) -> tuple[str, set[str]]:
    """Build a real disk snapshot (list_files + repo_map + outlines) for broad questions."""
    from butter.core import ToolCall
    from butter.permissions import PermissionEngine, WorkspaceGuard
    from butter.tools.executor import ToolExecutor
    from butter.tools.outline import SUPPORTED_SUFFIXES, FileOutlineTool
    from butter.tools.read_tools import ListFilesTool
    from butter.tools.registry import ToolRegistry

    root = workspace_root.resolve()
    guard = WorkspaceGuard(root)
    reg = ToolRegistry()
    reg.register(ListFilesTool(guard=guard))
    reg.register(FileOutlineTool(guard=guard))
    snap_exec = ToolExecutor(
        registry=reg,
        policy=PermissionEngine(mode="trusted"),
        guard=guard,
    )
    list_res = snap_exec.run(ToolCall(id="snap_list", name="list_files", arguments={"path": "."}))

    is_large = bool(
        profile is not None
        and (profile.tool_reliability == "high" or profile.effective_window_tokens > 16384)
    )
    max_files = 15 if is_large else 6
    map_budget = profile.repo_map_budget_tokens if profile is not None else 400

    repo_map = build_repo_map(root, budget_tokens=map_budget)

    code_files: list[str] = []
    for rdir, dirs, fnames in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS)
        for fn in sorted(fnames):
            fp = Path(rdir) / fn
            if fp.suffix.lower() not in SUPPORTED_SUFFIXES:
                continue
            rel = fp.relative_to(root).as_posix()
            if is_sensitive_path(rel):
                continue
            code_files.append(rel)
            if len(code_files) >= max_files:
                break
        if len(code_files) >= max_files:
            break

    outlines: list[str] = []
    outlined_names: set[str] = set()
    for idx, rel in enumerate(code_files):
        ores = snap_exec.run(
            ToolCall(id=f"snap_out_{idx}", name="get_file_outline", arguments={"path": rel})
        )
        if ores.ok and ores.output.strip():
            outlines.append(f"--- {rel} ---\n{ores.output.strip()}")
            outlined_names.add(rel)
            outlined_names.add(Path(rel).name)

    parts: list[str] = ["<workspace_snapshot>"]
    if list_res.ok and list_res.output.strip():
        parts.append(f"Files:\n{list_res.output.strip()}")
    if repo_map:
        parts.append(repo_map)
    if outlines:
        note = "Outlines only (call read_file for full contents if needed):"
        parts.append(note + "\n" + "\n\n".join(outlines))
    parts.append("</workspace_snapshot>")
    return "\n\n".join(parts), outlined_names


def extract_exports(target: Path) -> list[str]:
    """Deterministically extract top-level functions/classes from .py or .js/.ts."""
    if not target.is_file():
        return []
    suf = target.suffix.lower()
    try:
        src = target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out: list[str] = []
    if suf == ".py":
        try:
            tree = ast.parse(src)
        except SyntaxError:
            return []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = [a.arg for a in node.args.args[:4]]
                if len(node.args.args) > 4:
                    args.append("...")
                out.append(f"{node.name}({','.join(args)})")
            elif isinstance(node, ast.ClassDef):
                out.append(f"class {node.name}")
    elif suf in (".js", ".ts", ".jsx", ".tsx"):
        for m in re.finditer(
            r"^(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(([^)]*)\)",
            src,
            re.M,
        ):
            params = ",".join(
                p.strip().split(":")[0].split("=")[0].strip()
                for p in m.group(2).split(",")
                if p.strip()
            )
            out.append(f"{m.group(1)}({params})")
        for m in re.finditer(r"^(?:export\s+)?class\s+([A-Za-z_$][\w$]*)", src, re.M):
            out.append(f"class {m.group(1)}")
    return out[:12]


_ERR_HINTS: dict[str, str] = {
    "NameError": "Check imports and spelling in the file named in the traceback.",
    "ModuleNotFoundError": "Check the module name and that the file exists.",
    "ImportError": "Check the module name and that the file exists.",
    "SyntaxError": "Fix the syntax on that line.",
    "IndentationError": "Fix the indentation on that line.",
    "AttributeError": "Check the object's actual names (see plan_state).",
}


def triage_command_failure(output: str) -> str:
    """Return a compact failure summary (error type, file:line, first failing test, hint)."""
    lines = [ln.rstrip() for ln in output.splitlines()]
    err_type = ""
    err_msg = ""
    file_line = ""
    first_fail = ""
    for ln in lines:
        tb_m = re.search(r'File "([^"]+)", line (\d+)', ln)
        if tb_m:
            file_line = f"{Path(tb_m.group(1)).name}:{tb_m.group(2)}"
        fail_m = re.match(r"^(?:FAILED|FAIL:)\s+(.+)$", ln.strip())
        if fail_m and not first_fail:
            first_fail = fail_m.group(1).strip()[:80]
        err_m = re.match(
            r"^([A-Za-z_]*Error|AssertionError|Exception):\s*(.+)$",
            ln.strip(),
        )
        if err_m:
            err_type = err_m.group(1)
            err_msg = err_m.group(2).strip()[:120]

    parts: list[str] = []
    if err_type:
        loc = f" in {file_line}" if file_line else ""
        parts.append(f"{err_type}{loc}: {err_msg}")
    elif file_line:
        parts.append(f"Failed at {file_line}")
    if first_fail:
        parts.append(f"First failing test: {first_fail}")
    if err_type in _ERR_HINTS:
        parts.append(f"Hint: {_ERR_HINTS[err_type]}")
    if not parts:
        tail = [ln.strip() for ln in lines if ln.strip() and not ln.startswith("[")][-3:]
        return "\n".join(tail)[:320]
    return "\n".join(parts)


def _summary_contradicts_facts(
    summary: str,
    goal: str,
    files_changed: list[dict[str, Any]],
    commands_run: list[dict[str, Any]],
) -> bool:
    """Return True if model_summary names a command or file not in facts/goal."""
    s = summary.strip()
    if not s:
        return True
    known_files = {str(f.get("path", "")) for f in files_changed}
    known_basenames = {Path(p).name for p in known_files if p}
    known_cmds = [str(c.get("command", "")) for c in commands_run]
    cmd_blob = " ".join(known_cmds).lower()

    # Check mentioned code/config filenames against the run log
    for fname in re.findall(r"\b[\w.-]+\.(?:py|ts|tsx|js|jsx|json|toml)\b", s):
        if fname not in known_files and fname not in known_basenames:
            if fname.lower() not in cmd_blob:
                return True

    # Check common test/run command mentions (with args or standalone) against known_cmds
    for m in re.finditer(r"\b(python3?|pytest|npm|npx|unittest)\s+([^\s,;)`'\"]+)", s, re.I):
        phrase = f"{m.group(1).lower()} {m.group(2).lower()}"
        if not any(phrase in c.lower() for c in known_cmds):
            return True
    for m in re.finditer(r"\b(python3?|pytest|npm|npx|unittest)\b", s, re.I):
        tok = "python" if m.group(1).lower() == "python3" else m.group(1).lower()
        if not any(tok in c.lower() for c in known_cmds):
            return True

    # Check if summary contradicts last command pass/fail state or claims runs when none happened
    s_low = s.lower()
    if not commands_run and re.search(
        r"\b(ran |tested|all tests pass|pytest|unittest|exit code)\b", s_low
    ):
        return True
    if commands_run:
        last_ok = int(commands_run[-1].get("exit_code", 1)) == 0
        has_negated_fail = bool(
            re.search(r"\b(?:no|0|zero)\s+(?:errors?|failures?|failed)\b", s_low)
        )
        claims_fail = (
            bool(re.search(r"\b(failed|failing|did not pass|errors?)\b", s_low))
            and not has_negated_fail
        )
        claims_pass = bool(re.search(r"\b(passed|all tests pass|succeeded)\b", s_low))
        if last_ok and claims_fail and not claims_pass:
            return True
        if not last_ok and claims_pass and not claims_fail:
            return True

    return False


def build_fact_report(
    *,
    goal: str,
    steps: list[tuple[str, str]],
    files_changed: list[dict[str, Any]],
    commands_run: list[dict[str, Any]],
    failures: list[dict[str, Any]],
    file_write_counts: dict[str, int] | None = None,
    model_summary: str = "",
) -> str:
    """Build a deterministic Markdown final report from recorded tool facts."""
    # Deterministic Outcome line from last run of verify commands + earlier failures/rewrites
    outcome_parts: list[str] = []
    if commands_run:
        last_cmd = commands_run[-1]
        last_ec = int(last_cmd.get("exit_code", 1))
        last_out = str(last_cmd.get("output", ""))
        passed_m = re.search(r"(\d+\s+passed|Ran\s+\d+\s+tests?\b[^|]*OK)", last_out, re.I)
        detail = f" ({passed_m.group(1)})" if passed_m else f" (exit {last_ec})"
        if last_ec == 0:
            outcome_parts.append(f"Command/tests pass on the last run{detail}.")
        else:
            outcome_parts.append(f"Last run failed{detail}.")
    else:
        done_n = sum(1 for st, _ in steps if st == "done")
        outcome_parts.append(f"Completed {done_n}/{len(steps)} plan steps.")

    earlier: list[str] = []
    failed_cmds = sum(1 for c in commands_run[:-1] if int(c.get("exit_code", 0)) != 0)
    if failed_cmds:
        earlier.append(f"{failed_cmds} failed run" + ("s" if failed_cmds > 1 else ""))
    if file_write_counts:
        for fp, cnt in file_write_counts.items():
            if cnt > 1:
                earlier.append(f"{cnt} writes of {fp}")
    if earlier:
        outcome_parts.append("Earlier: " + ", ".join(earlier) + ".")
    outcome_line = " ".join(outcome_parts)

    summary = model_summary.strip()
    if _summary_contradicts_facts(summary, goal, files_changed, commands_run):
        summary = outcome_line

    lines: list[str] = [
        "### Outcome",
        outcome_line,
        "",
        "### Summary",
        summary,
        "",
        "### Plan vs Result",
    ]
    for st, title in steps:
        lines.append(f"- [{st}] {title}")

    lines.extend(["", "### Files Changed"])
    if files_changed:
        for f in files_changed:
            kind = f.get("kind", "modified")
            added = int(f.get("added", 0))
            removed = int(f.get("removed", 0))
            lines.append(f"- `{f.get('path', '')}` ({kind}, +{added} -{removed})")
    else:
        lines.append("- (none)")

    lines.extend(["", "### Commands Run"])
    if commands_run:
        for c in commands_run:
            ec = c.get("exit_code", "?")
            dur = c.get("duration_s", 0.0)
            out = str(c.get("output", "")).strip()
            out_part = f" — `{out}`" if out else ""
            lines.append(f"- `{c.get('command', '')}` (exit {ec}, {dur:.1f}s){out_part}")
    else:
        lines.append("- (none)")

    if failures:
        lines.extend(["", "### Failures"])
        for fail in failures:
            lines.append(f"- `{fail.get('tool', 'tool')}`: {fail.get('reason', 'failed')}")

    return "\n".join(lines)


def _extract_symbols(path: Path) -> list[str]:
    """Return compact top-level class/function signatures for ``path``."""
    try:
        txt = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    syms: list[str] = []
    if path.suffix == ".py":
        try:
            tree = ast.parse(txt)
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    args = [a.arg for a in node.args.args[:4]]
                    syms.append(f"def {node.name}({', '.join(args)})")
                elif isinstance(node, ast.ClassDef):
                    syms.append(f"class {node.name}")
            return syms[:12]
        except SyntaxError:
            pass
    for ln in txt.splitlines():
        m = re.match(r"^\s*(?:export\s+)?(?:async\s+)?(?:def|function|class)\s+([A-Za-z0-9_]+)", ln)
        if m:
            syms.append(m.group(1))
            if len(syms) >= 12:
                break
    return syms


def build_repo_map(
    workspace_root: Path,
    *,
    focus_paths: tuple[str, ...] = (),
    budget_tokens: int = 400,
) -> str:
    """Build a deterministic compact symbol map within ``budget_tokens``."""
    root = workspace_root.resolve()
    gi_pats: list[str] = []
    gi_file = root / ".gitignore"
    if gi_file.is_file():
        try:
            gi_pats = [
                ln.strip().rstrip("/")
                for ln in gi_file.read_text(encoding="utf-8", errors="replace").splitlines()
                if ln.strip() and not ln.strip().startswith("#")
            ]
        except OSError:
            gi_pats = []

    exts = {".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs"}
    candidates: list[tuple[int, str, Path]] = []
    focus_set = {p.replace("\\", "/") for p in focus_paths}
    for rdir, dirs, fnames in os.walk(root):
        dirs[:] = sorted(
            d
            for d in dirs
            if d not in IGNORED_DIRS and not any(fnmatch.fnmatch(d, p) for p in gi_pats)
        )
        for fn in sorted(fnames):
            fp = Path(rdir) / fn
            if fp.suffix.lower() not in exts:
                continue
            rel = fp.relative_to(root).as_posix()
            if is_sensitive_path(rel) or any(
                fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(fn, p) for p in gi_pats
            ):
                continue
            rank = 0 if rel in focus_set else 1
            candidates.append((rank, rel, fp))

    candidates.sort(key=lambda t: (t[0], t[1]))
    lines: list[str] = []
    used = 0
    for _, rel, fp in candidates:
        syms = _extract_symbols(fp)
        row = f"{rel}: {', '.join(syms)}" if syms else rel
        tok = estimate_tokens(row) + 1
        if used + tok > budget_tokens and lines:
            break
        lines.append(row)
        used += tok
    if not lines:
        return ""
    return "<repo_map>\n" + "\n".join(lines) + "\n</repo_map>"


@dataclass
class PlanStateTracker:
    """Compact rolling state across multi-step plans."""

    files_created: list[str] = field(default_factory=list)
    files_edited: list[str] = field(default_factory=list)
    file_exports: dict[str, list[str]] = field(default_factory=dict)
    last_command: str = ""

    def record_write(
        self,
        path: str,
        *,
        created: bool = False,
        exports: list[str] | None = None,
    ) -> None:
        if created:
            if path not in self.files_created:
                self.files_created.append(path)
        elif path not in self.files_edited and path not in self.files_created:
            self.files_edited.append(path)
        if exports:
            self.file_exports[path] = exports

    def record_command(self, cmd: str, exit_code: int, first_err: str = "") -> None:
        suffix = f": {first_err}" if first_err else ""
        self.last_command = f"{cmd} -> exit={exit_code}{suffix}"

    def render(self, *, budget_tokens: int = 200) -> str:
        parts: list[str] = []
        if self.files_created:
            parts.append("created=" + ", ".join(self.files_created[-10:]))
        if self.files_edited:
            parts.append("edited=" + ", ".join(self.files_edited[-10:]))
        if self.file_exports:
            exp_items = [
                f"{fp}: {', '.join(names[:8])}"
                for fp, names in list(self.file_exports.items())[-5:]
            ]
            parts.append("exports=(" + "; ".join(exp_items) + ")")
        if self.last_command:
            parts.append("last_cmd=" + self.last_command)
        body = " | ".join(parts)
        if not body:
            return ""
        max_chars = max(120, int(budget_tokens * 3.5))
        if len(body) > max_chars:
            body = body[:max_chars] + "..."
        return f"<plan_state>{body}</plan_state>"


def build_static_prefix(
    *,
    system_prompt: str,
    tools_block: str,
    rules: list[dict[str, Any]],
    skills: list[dict[str, Any]],
    repo_map: str,
    runtime_block: str,
) -> str:
    """Build deterministic static prefix (system, tools, rules, skills, repo_map, runtime)."""
    ordered_rules = sorted(
        rules,
        key=lambda r: (int(r.get("priority", 50)), str(r.get("name", ""))),
    )
    ordered_skills = sorted(skills, key=lambda s: str(s.get("name", "")))
    rules_txt = "\n".join(
        f"[{r.get('name', '')}]\n{r.get('text', '')}"
        for r in ordered_rules
        if r.get("enabled", True) and r.get("text")
    )
    skills_txt = "\n".join(
        f"[{s.get('name', '')}]\n{s.get('text', '')}"
        for s in ordered_skills
        if s.get("text")
    )
    sections = [
        system_prompt.strip(),
        tools_block.strip(),
        f"<rules>\n{rules_txt}\n</rules>" if rules_txt else "",
        f"<skills>\n{skills_txt}\n</skills>" if skills_txt else "",
        repo_map.strip(),
        runtime_block.strip(),
    ]
    return "\n\n".join(sec for sec in sections if sec)


def build_cache_ordered_prompt(
    *,
    static_prefix: str,
    plan_state: str,
    attached_files: str,
    user_message: str,
) -> str:
    """Append variable sections AFTER ``static_prefix`` to preserve prefix prompt caching."""
    tail = [s.strip() for s in (plan_state, attached_files, user_message) if s and s.strip()]
    if not static_prefix.strip():
        return "\n\n".join(tail)
    return static_prefix.strip() + "\n\n" + "\n\n".join(tail)
