"""Discovery, tiered rendering (compact/full), and caching for SKILL.md."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from butter.agent.prompts import estimate_tokens
from butter.permissions import WorkspaceGuard
from butter.rules.loader import parse_front_matter

_HASH_RE = re.compile(r"^<!--\s*source_hash:\s*([a-f0-9]+)\s*-->", re.I)
_SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-_]{0,63}$")
BUILTIN_SKILLS_DIR = Path(__file__).resolve().parent / "defaults"


@dataclass(frozen=True)
class Skill:
    """One parsed skill with optional compact and full tiers."""

    name: str
    description: str
    triggers: tuple[str, ...]
    compact: str
    full: str
    source: str  # "workspace" | "global" | "builtin"
    source_path: Path
    source_hash: str
    enabled: bool = True


def validate_skill_name(name: str) -> str:
    """Validate a skill slug (a-z0-9-_, no path separators or traversal)."""
    cleaned = name.strip()
    if not _SKILL_NAME_RE.match(cleaned):
        raise ValueError(
            "Invalid skill name. Use 1-64 lowercase letters, digits, '-' or '_' "
            "starting with a letter or digit."
        )
    return cleaned


def _skills_state_path(workspace_root: Path) -> Path:
    return workspace_root / ".butter" / "skills_state.json"


def load_disabled_skills(workspace_root: Path | None) -> set[str]:
    """Return set of disabled skill names from ``<workspace>/.butter/skills_state.json``."""
    if workspace_root is None:
        return set()
    p = _skills_state_path(workspace_root)
    if not p.is_file():
        return set()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        disabled = data.get("disabled", [])
        if isinstance(disabled, list):
            return {str(x).strip().lower() for x in disabled if str(x).strip()}
    except (OSError, json.JSONDecodeError, TypeError):
        pass
    return set()


def set_skill_enabled(workspace_root: Path, name: str, enabled: bool) -> dict[str, Any]:
    """Persist per-workspace on/off state for a skill (workspace or built-in)."""
    slug = validate_skill_name(name)
    disabled = load_disabled_skills(workspace_root)
    if enabled:
        disabled.discard(slug)
    else:
        disabled.add(slug)
    p = _skills_state_path(workspace_root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"disabled": sorted(disabled)}, indent=2), encoding="utf-8")
    return {"name": slug, "enabled": enabled}


def save_workspace_skill(
    workspace_root: Path,
    *,
    name: str,
    description: str,
    instructions: str,
    overwrite: bool = False,
) -> Path:
    """Validate and save a workspace skill under ``<workspace>/.butter/skills/<name>/SKILL.md``."""
    slug = validate_skill_name(name)
    desc = " ".join(description.strip().splitlines()).strip()
    body = instructions.strip()
    if not desc:
        raise ValueError("Skill description is required.")
    if not body:
        raise ValueError("Skill instructions cannot be empty.")
    tok = estimate_tokens(body)
    if tok > 2000:
        raise ValueError(
            f"Skill instructions too large ({tok} est. tokens; max 2000)."
        )
    guard = WorkspaceGuard(workspace_root)
    target = guard.resolve_inside(f".butter/skills/{slug}/SKILL.md")
    if target.exists() and not overwrite:
        raise FileExistsError(f"Skill '{slug}' already exists. Confirm overwrite to replace it.")
    target.parent.mkdir(parents=True, exist_ok=True)
    compact = distill_compact(body, max_tokens=200)
    md = (
        f"---\nname: {slug}\ndescription: {desc}\n---\n\n"
        f"## compact\n{compact}\n\n"
        f"## full\n{body}\n"
    )
    target.write_text(md, encoding="utf-8")
    return target


def delete_workspace_skill(workspace_root: Path, name: str) -> bool:
    """Delete a workspace skill directory from ``<workspace>/.butter/skills/<name>``."""
    slug = validate_skill_name(name)
    guard = WorkspaceGuard(workspace_root)
    target_dir = guard.resolve_inside(f".butter/skills/{slug}")
    if not target_dir.is_dir():
        return False
    shutil.rmtree(target_dir, ignore_errors=True)
    return True


def _split_tiers(body: str) -> tuple[str, str]:
    """Split markdown body on `## compact` and `## full` headings."""
    compact_lines: list[str] = []
    full_lines: list[str] = []
    other_lines: list[str] = []
    bucket = "other"
    for line in body.splitlines():
        low = line.strip().lower()
        if low == "## compact":
            bucket = "compact"
            continue
        if low == "## full":
            bucket = "full"
            continue
        if bucket == "compact":
            compact_lines.append(line)
        elif bucket == "full":
            full_lines.append(line)
        else:
            other_lines.append(line)
    compact = "\n".join(compact_lines).strip()
    full = "\n".join(full_lines).strip()
    other = "\n".join(other_lines).strip()
    if not compact and not full:
        return "", other
    return compact, full or other


def distill_compact(full_text: str, max_tokens: int = 400) -> str:
    """Distill a full skill into headings, bullets, and code recipes within budget."""
    if not full_text.strip():
        return ""
    if estimate_tokens(full_text) <= max_tokens:
        return full_text.strip()
    kept: list[str] = []
    in_code = False
    for line in full_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            kept.append(line)
            continue
        if in_code or stripped.startswith("#") or stripped.startswith(("-", "*", "•")):
            kept.append(line)
        elif re.match(r"^\d+[.)]\s+", stripped):
            kept.append(line)
        if estimate_tokens("\n".join(kept)) >= max_tokens:
            break
    if not kept:
        kept = full_text.splitlines()[:8]
    out = "\n".join(kept).strip()
    while estimate_tokens(out) > max_tokens and "\n" in out:
        out = out.rsplit("\n", 1)[0].strip()
    return out


def _load_or_build_compact_cache(skill_path: Path, full_text: str, src_hash: str) -> str:
    cache_path = skill_path.parent / "SKILL.compact.cache.md"
    if cache_path.is_file():
        try:
            raw = cache_path.read_text(encoding="utf-8")
            lines = raw.splitlines()
            if lines:
                m = _HASH_RE.match(lines[0].strip())
                if m and m.group(1).lower() == src_hash.lower():
                    return "\n".join(lines[1:]).strip()
        except OSError:
            pass
    distilled = distill_compact(full_text, max_tokens=400)
    try:
        cache_path.write_text(f"<!-- source_hash: {src_hash} -->\n{distilled}\n", encoding="utf-8")
    except OSError:
        pass
    return distilled


def _parse_skill_file(path: Path, source: str) -> Skill | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    src_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    meta, body = parse_front_matter(raw)
    name = str(meta.get("name") or path.parent.name).strip()
    desc = str(meta.get("description") or "").strip()
    raw_trig = meta.get("triggers", ())
    triggers = (
        tuple(str(x).strip().lower() for x in raw_trig if str(x).strip())
        if isinstance(raw_trig, list)
        else ((str(raw_trig).strip().lower(),) if raw_trig else ())
    )
    compact, full = _split_tiers(body)
    if not compact and full:
        compact = _load_or_build_compact_cache(path, full, src_hash)
    elif not full and compact:
        full = compact
    return Skill(
        name=name,
        description=desc,
        triggers=triggers,
        compact=compact,
        full=full,
        source=source,
        source_path=path,
        source_hash=src_hash,
    )


def load_skills(
    workspace_root: Path | None,
    global_skills_dir: Path | None = None,
    *,
    include_builtins: bool = True,
) -> list[Skill]:
    """Load builtin, global, and workspace skills (workspace overrides global/builtin)."""
    merged: dict[str, Skill] = {}
    if include_builtins and BUILTIN_SKILLS_DIR.is_dir():
        for skill_md in sorted(BUILTIN_SKILLS_DIR.glob("*/SKILL.md")):
            sk = _parse_skill_file(skill_md, "builtin")
            if sk is not None:
                merged[sk.name] = sk
    gdir = global_skills_dir or (Path.home() / ".butter" / "skills")
    if gdir.is_dir():
        for skill_md in sorted(gdir.glob("*/SKILL.md")):
            sk = _parse_skill_file(skill_md, "global")
            if sk is not None:
                merged[sk.name] = sk
    if workspace_root is not None:
        wdir = workspace_root / ".butter" / "skills"
        if wdir.is_dir():
            for skill_md in sorted(wdir.glob("*/SKILL.md")):
                sk = _parse_skill_file(skill_md, "workspace")
                if sk is not None:
                    merged[sk.name] = sk
    disabled = load_disabled_skills(workspace_root)
    out: list[Skill] = []
    for sk in sorted(merged.values(), key=lambda s: s.name.lower()):
        is_on = sk.name.lower() not in disabled
        out.append(
            Skill(
                name=sk.name,
                description=sk.description,
                triggers=sk.triggers,
                compact=sk.compact,
                full=sk.full,
                source=sk.source,
                source_path=sk.source_path,
                source_hash=sk.source_hash,
                enabled=is_on,
            )
        )
    return out


def select_skills_for_prompt(
    skills: list[Skill],
    prompt: str,
    *,
    window_tokens: int = 8192,
    max_skills: int = 3,
) -> tuple[list[dict[str, Any]], str]:
    """Select up to `max_skills` matching skills and render within 15% budget."""
    low = prompt.lower()
    matched: list[tuple[int, Skill]] = []
    for sk in skills:
        if not sk.enabled:
            continue
        if sk.name.lower() in low:
            matched.append((0, sk))
            continue
        hits = sum(1 for t in sk.triggers if t and t in low)
        if hits > 0:
            matched.append((-hits, sk))
    matched.sort(key=lambda pair: (pair[0], pair[1].name.lower()))
    chosen = [pair[1] for pair in matched[: (1 if window_tokens < 5000 else max_skills)]]

    total_budget = max(256, int(window_tokens * 0.15))
    used = 0
    selected_meta: list[dict[str, Any]] = []
    blocks: list[str] = []

    for idx, sk in enumerate(chosen):
        if window_tokens <= 8192:
            tier = "compact"
            per_cap = 400
            raw_text = sk.compact
        elif window_tokens < 32768:
            tier = "full" if idx == 0 else "compact"
            per_cap = 800 if idx == 0 else 400
            raw_text = sk.full if idx == 0 else sk.compact
        else:
            tier = "full"
            per_cap = 1500
            raw_text = sk.full

        text = distill_compact(raw_text, max_tokens=per_cap)
        tok = estimate_tokens(text)
        if used + tok > total_budget:
            continue
        used += tok
        selected_meta.append(
            {"name": sk.name, "tier": tier, "tokens": tok, "source": sk.source}
        )
        blocks.append(f'<skill name="{sk.name}" tier="{tier}">\n{text}\n</skill>')

    return selected_meta, "\n\n".join(blocks)
