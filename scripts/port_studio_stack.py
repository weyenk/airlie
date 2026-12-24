#!/usr/bin/env python3
"""Copy the Qwen Code pstack install into skills/studio-stack and rebrand it.

The generated tree is Airlie's Studio Stack pack. Re-run this script to refresh
from the Qwen install; then re-apply the Airlie harness notes the script writes
into setup-studio, studio-models, and airlie-tools.md.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

SKIP_NAMES = {
    "qwenify.mjs",
    "qwen-extension.json",
    ".qwen-extension-install.json",
    "PSTACK-CONTEXT.md",
    "README.md",
}
SKIP_DIRS = {"automations", "__pycache__", "node_modules"}
TEXT_SUFFIXES = {
    ".md",
    ".json",
    ".txt",
    ".yml",
    ".yaml",
    ".ts",
    ".js",
    ".mjs",
    ".cjs",
    ".html",
    ".css",
    ".sh",
    ".py",
    ".toml",
    ".svg",
    ".out",
    ".lock",
    ".tla",
    ".cfg",
}
DIR_RENAMES = {
    "poteto-mode": "studio-mode",
    "poteto-help": "studio-help",
    "setup-pstack": "setup-studio",
    "pstack-models": "studio-models",
}
FILE_RENAMES = {
    "poteto-agent.md": "studio-agent.md",
}

# Longest keys first. Applied to every text file after the path renames.
REPLACEMENTS: list[tuple[str, str]] = [
    ("~/.qwen/skills/pstack-models/SKILL.md", "the studio-models skill"),
    ("~/.qwen/skills/pstack-models", "the studio-models skill"),
    ("~/.qwen/extensions/pstack", "skills/studio-stack"),
    ("~/.qwen/extensions/", "the Airlie checkout "),
    (".qwen/automations/benny", "skills/studio-stack"),
    ("https://github.com/cursor/plugins/blob/main/pstack/", "the Studio Stack skill "),
    ("https://github.com/cursor/plugins/tree/main/pstack", "Studio Stack"),
    ("https://github.com/cursor/plugins", "Studio Stack"),
    ("cursor/plugins", "studio-stack"),
    ("pstack@cursor-plugins", "studio-stack"),
    ("poteto-agent", "studio-agent"),
    ("poteto-help", "studio-help"),
    ("poteto-mode", "studio-mode"),
    ("setup-pstack", "setup-studio"),
    ("pstack-models", "studio-models"),
    ("Poteto mode", "Studio Mode"),
    ("Poteto help", "Studio help"),
    ("Poteto subagent", "Studio subagent"),
    ("poteto's", "studio's"),
    ("Poteto", "Studio"),
    ("poteto", "studio"),
    ("POTATO", "STUDIO"),
    ("Potato", "Studio"),
    ("potato", "studio"),
    ("PSTACK", "STUDIO STACK"),
    ("pstack", "studio-stack"),
    ("Lauren Tan", "the Studio Stack authors"),
    ("lauren tan", "the studio stack authors"),
    ("the automated reviewer (in Qwen, `/review`)", "the automated reviewer"),
    ("@cursor-skill", "@studio-skill"),
    ("plugins/pstack", "studio-stack"),
    (".cursor-plugin/plugin.json", "the pack manifest"),
    ("~/.qwen/projects", "Airlie chat history"),
    ("~/.qwen/skills", "skills"),
    (".qwen/skills", "skills"),
    ("~/.qwen/settings.json", "airlie.yaml"),
    (".qwen/settings.json", "airlie.yaml"),
    (".qwen/benny", "skills/benny"),
    ("~/.qwen/model-registry.json", "the model catalog"),
    ("Qwen Code", "Airlie"),
    ("Qwen studio-stack", "Studio Stack"),
    ("this Qwen", "this"),
    ("in Qwen", "in Airlie"),
    ("Cursor's built-in babysit skill", "a host babysit skill"),
    ("Cursor's built-in `new-skill`", "the authoring playbook"),
    ("Cursor's `/loop` command", "a repeated check loop"),
    ("Cursor's Plan Mode", "a written plan"),
    ("Cursor's own skill", "another skill"),
    ("Cursor's docs list Custom Modes in the Agents Window and the CLI. Elsewhere, start", "Start"),
    ("Cursor browser MCP", "a browser MCP"),
    ("Cursor Team Kit", "an upstream kit"),
    ("Cursor automations", "host automations"),
    ("Cursor Slack actions", "configured Slack actions"),
    ("Cursor model picker", "Airlie model list"),
    ("Cursor protocol deep link", "host protocol deep link"),
    ("pointing Cursor at", "pointing the agent at"),
    ("Application Support/Cursor", "Application Support"),
    ("cursor.com/docs/skills", "the skill docs"),
    ("api2.cursor.sh", "the webhook host"),
    ("$HOME/.qwen/projects", "Airlie chat history"),
    (".qwen/worktrees", "git worktrees"),
]

BRAND = re.compile(
    r"(?i:pstack|poteto|potato|lauren tan)|cursor/plugins|cursor\.com|"
    r"api2\.cursor|\bCursor\b|~/\.cursor|\.cursor-plugin"
)
# LICENSE keeps the upstream copyright notice the MIT license requires.
BRAND_SKIP = {"LICENSE"}


def is_text(path: Path) -> bool:
    if path.suffix.lower() in TEXT_SUFFIXES or path.suffix == "":
        return True
    return path.name in {"SKILL.md", "LICENSE", "Makefile"}


def copy_tree(src: Path, dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)

    def ignore(directory: str, names: list[str]) -> set[str]:
        skipped = {name for name in names if name in SKIP_NAMES or name in SKIP_DIRS}
        return skipped

    for item in src.iterdir():
        if item.name in SKIP_NAMES or item.name in SKIP_DIRS:
            continue
        target = dest / item.name
        if item.is_dir():
            shutil.copytree(item, target, ignore=ignore, symlinks=False)
        elif item.is_file():
            shutil.copy2(item, target)


def rename_paths(root: Path) -> None:
    paths = sorted(root.rglob("*"), key=lambda p: len(p.parts), reverse=True)
    for path in paths:
        new_name = DIR_RENAMES.get(path.name) or FILE_RENAMES.get(path.name)
        if new_name and path.name != new_name:
            path.rename(path.with_name(new_name))


def rewrite_text(text: str) -> str:
    for old, new in REPLACEMENTS:
        text = text.replace(old, new)
    return text


def rewrite_tree(root: Path) -> None:
    for path in root.rglob("*"):
        if not path.is_file() or path.name in BRAND_SKIP or not is_text(path):
            continue
        original = path.read_text(encoding="utf-8")
        updated = rewrite_text(original)
        if updated != original:
            path.write_text(updated, encoding="utf-8")


def promote_agents(root: Path) -> None:
    agents = root / "agents"
    if not agents.is_dir():
        return
    skills = root / "skills"
    for agent in sorted(agents.glob("*.md")):
        dest = skills / agent.stem
        dest.mkdir(parents=True, exist_ok=True)
        target = dest / "SKILL.md"
        if not target.exists():
            shutil.copy2(agent, target)


def brand_hits(root: Path) -> list[str]:
    hits: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name in BRAND_SKIP or not is_text(path):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if BRAND.search(line):
                hits.append(f"{path.relative_to(root)}:{n}:{line.strip()}")
    return hits


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--source",
        type=Path,
        default=Path.home() / ".qwen" / "extensions" / "pstack",
    )
    parser.add_argument(
        "--dest",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "skills" / "studio-stack",
    )
    args = parser.parse_args(argv)
    if not (args.source / "skills").is_dir():
        print(f"source has no skills/: {args.source}", file=sys.stderr)
        return 2
    copy_tree(args.source, args.dest)
    rename_paths(args.dest)
    rewrite_tree(args.dest)
    promote_agents(args.dest)
    rewrite_tree(args.dest)
    hits = brand_hits(args.dest)
    if hits:
        print(f"{len(hits)} brand leftovers:", file=sys.stderr)
        print("\n".join(hits[:80]), file=sys.stderr)
        return 1
    skills = list((args.dest / "skills").glob("*/SKILL.md"))
    print(f"wrote {args.dest} ({len(skills)} skills)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
