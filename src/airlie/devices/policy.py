"""What a Mac will run. Standing rules live only on the Mac. A server that says a request was approved
still cannot add a rule, push, or open a pull request."""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

CHAIN = set(";&|`$()<>\n")
PUSH = {("git", "push"), ("gh", "pr")}


def rules_path(home: Path) -> Path:
    return home / "rules.json"


def load_rules(home: Path) -> list[dict[str, Any]]:
    path = rules_path(home)
    if not path.exists():
        return []
    raw = json.loads(path.read_text())
    return raw if isinstance(raw, list) else []


def save_rule(home: Path, program: str, args: list[str], repo: str) -> None:
    rules = load_rules(home)
    rule = {"program": program, "args": args, "repo": repo}
    if rule not in rules:
        rules.append(rule)
    home.mkdir(parents=True, exist_ok=True)
    rules_path(home).write_text(json.dumps(rules, indent=2) + "\n")


def argv_of(command: str | list[str]) -> tuple[list[str] | None, str | None]:
    """The program and arguments, or why the command must ask. A shell chain always asks."""
    if isinstance(command, list):
        parts = [str(p) for p in command]
        return (parts, None) if parts else (None, "empty command")
    text = command.strip()
    if any(ch in text for ch in CHAIN):
        return None, "a shell chain always asks"
    try:
        parts = shlex.split(text)
    except ValueError:
        return None, "the command could not be read"
    return (parts, None) if parts else (None, "empty command")


def refused(parts: list[str]) -> str | None:
    """Pushes and pull requests are a separate approval, never a normal command."""
    if len(parts) >= 2 and (parts[0], parts[1]) in PUSH:
        return "pushing and opening a pull request wait for approval on the Mac"
    if parts and parts[0] == "git" and "push" in parts[1:]:
        return "pushing and opening a pull request wait for approval on the Mac"
    return None


def matches(rule: dict[str, Any], parts: list[str], repo: str) -> bool:
    return (
        rule.get("repo") == repo
        and rule.get("program") == parts[0]
        and list(rule.get("args") or []) == parts[1:]
    )


def decide(
    command: str | list[str],
    repo: str,
    *,
    home: Path,
    approved: bool,
    approved_command: str | list[str] | None = None,
) -> tuple[str, str]:
    """`allow`, `ask` or `deny`, and why. `approved` is a one-time yes from the server for this exact
    command: it does not add a standing rule, and a changed command is still asked."""
    parts, why = argv_of(command)
    if parts is None:
        if approved and approved_command == command:
            return "allow", "approved once"
        return "ask", why or "asks"
    no = refused(parts)
    if no:
        return "deny", no
    if any(matches(rule, parts, repo) for rule in load_rules(home)):
        return "allow", "standing rule"
    if approved and approved_command == command:
        return "allow", "approved once"
    return "ask", "not on this Mac's rules"
