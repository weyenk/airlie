"""Agent Skills packs: a directory holding `skills/<name>/SKILL.md`, read the way the agentskills.io client
guide says to read one.

Two rules here come from that guide and are worth naming, because the flat `library.split_frontmatter` next
door deliberately does neither. The frontmatter is real YAML, so a folded or literal block scalar reads as
the text it holds instead of as `>` or `|`, and a CRLF file parses. And a file that cannot serve is skipped
and reported, never raised: one unreadable skill must not cost a chat its whole skill surface. Role prompts
and chat slash commands keep the flat reader; they are not Agent Skills."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

_FIELD = re.compile(r"^([A-Za-z][\w-]*):(\s+)(.+)$")
"""A frontmatter line holding a simple `key: value`, the shape the colon fallback below repairs."""

_UNSAFE_NAME = re.compile(r"[\s\x00-\x1f\x7f]")
"""Whitespace and control characters a skill directory's name must not hold: such a name cannot be carried
in a skill reference, and interpolated into the catalog it could forge an entry, so the file is skipped and
named rather than served under a made-up name."""


@dataclass(frozen=True)
class SkillDoc:
    name: str
    description: str
    text: str
    dir: Path
    model_invocable: bool = True
    """False when the frontmatter carries `disable-model-invocation: true`. The person may still run the
    skill by name; the model must not pick it for itself, so it stays out of the catalog."""


def _repair(line: str) -> str:
    """One frontmatter line whose value holds an unquoted colon, quoted so YAML will take it. The guide names
    this shape as the commonest way a skill written for another client fails to parse."""
    found = _FIELD.match(line)
    if found is None or ":" not in found.group(3):
        return line
    value = found.group(3).replace("'", "''")
    return f"{found.group(1)}:{found.group(2)}'{value}'"


def _parse(block: str) -> Any:
    """A frontmatter block as YAML, or None when it will not be. The repair runs only after a failure, so a
    well-formed block is never rewritten."""
    try:
        return yaml.safe_load(block)
    except yaml.YAMLError:
        pass
    try:
        return yaml.safe_load("\n".join(_repair(line) for line in block.split("\n")))
    except yaml.YAMLError:
        return None


def skill_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """A SKILL.md's frontmatter as a string map, and its body. Frontmatter that is absent or will not parse
    is an empty map with the whole text as the body, so the caller decides what a missing field means. The
    policy for values, pinned by the tests: scalars arrive as the text of PyYAML's reading of them — a
    yes/no becomes True/False, a number keeps its digits — and a value the string map cannot represent
    faithfully, a date for instance, is dropped rather than misconverted."""
    lines = text.split("\n")
    if lines[0].strip() != "---":
        return {}, text
    # The closing delimiter is recognized only at column zero: an indented "---" inside a block scalar is
    # content the block holds, not the end of the frontmatter.
    close = next((n for n in range(1, len(lines)) if lines[n].rstrip("\r") == "---"), None)
    if close is None:
        return {}, text
    meta: dict[str, str] = {}
    parsed = _parse("\n".join(line.rstrip("\r") for line in lines[1:close]))
    if isinstance(parsed, dict):
        for key, value in parsed.items():
            if isinstance(key, str) and value is not None and isinstance(value, str | int | float | bool):
                meta[key] = str(value)
    return meta, "\n".join(lines[close + 1 :]).lstrip("\n")


def load_pack(root: Path) -> tuple[list[SkillDoc], list[str]]:
    """Every `skills/<name>/SKILL.md` under `root` in directory order, plus a diagnostic for each file that
    could not serve. A file is skipped, and named in the diagnostics, when it cannot be read, when its
    frontmatter will not parse, or when it carries no description: a description is what the catalog shows,
    so a skill without one cannot be disclosed and must not be invented."""
    docs: list[SkillDoc] = []
    problems: list[str] = []
    for path in sorted((root / "skills").glob("*/SKILL.md")):
        name = path.parent.name
        if _UNSAFE_NAME.search(name):
            problems.append(
                f"{path} sits in a directory named {name!r}, which no skill reference can carry; skipped"
            )
            continue
        try:
            meta, body = skill_frontmatter(path.read_text())
        except (OSError, UnicodeDecodeError) as e:
            problems.append(f"{path} could not be read: {type(e).__name__}; skipped")
            continue
        description = meta.get("description", "").strip()
        if not description:
            problems.append(f"{path} has no description: in its frontmatter; skipped")
            continue
        docs.append(
            SkillDoc(
                name,
                description,
                body,
                path.parent,
                meta.get("disable-model-invocation", "").strip().lower() != "true",
            )
        )
    return docs, problems


def _one_line(value: str) -> str:
    """A value flattened to a single line. A block scalar holds real newlines, and a catalog entry is one
    line: a description that spans lines must not forge the entries below it."""
    return " ".join(value.split())


def catalog(docs: list[SkillDoc]) -> str:
    """Tier one of progressive disclosure: name and description, and nothing else. A skill that opted out of
    model invocation is hidden outright rather than listed and then refused, so the model never spends a turn
    on a skill it cannot use. Names and descriptions are rendered as single lines whatever the source held."""
    return "\n".join(f"- {_one_line(d.name)}: {_one_line(d.description)}" for d in docs if d.model_invocable)
