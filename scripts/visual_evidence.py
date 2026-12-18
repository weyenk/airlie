"""Whether a change that a person can see was seen: the gate behind `task visual`.

    uv run python scripts/visual_evidence.py --base origin/main
    uv run python scripts/visual_evidence.py --base origin/main --json

A change under a user-facing surface (the Vue app, the bundle it builds into, or a route that serves a
screen) has to come with a browser check. Two ways to satisfy it:

  1. an e2e test in tests/e2e/ that covers the surface, which the pipeline runs and screenshots every
     check of (tests/e2e/conftest.py Evidence); or
  2. an agent-browser pass whose screenshots landed in evidence_dir, recorded in evidence.md.

Exits 1 and names the unsatisfied surface when neither holds, so a UI change cannot reach a PR on
unit tests and a green build alone. Nothing here inspects whether a screenshot is *good*: it proves a
check exists and ran, which is the part that gets skipped.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Surfaces a person sees. A change under one of these is a UI change: it can look wrong while every
# Python test passes, which is exactly how the Agents screen shipped listing nothing.
UI_SURFACES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("vue app", re.compile(r"^web/src/.+\.(vue|ts)$")),
    ("web bundle", re.compile(r"^src/airlie/serve/web_next/.+$")),
    ("served route", re.compile(r"^src/airlie/serve/(app|server|listing)\.py$")),
)


def git(*args: str) -> list[str]:
    out = subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout
    return [ln for ln in out.splitlines() if ln]


def resolve_base(base: str) -> str:
    """A push event's `before` is all zeros on a new branch: diff against the parent instead."""
    return "HEAD~1" if set(base) == {"0"} else base


def merge_base_of(base: str) -> str:
    base = resolve_base(base)
    try:
        return git("merge-base", base, "HEAD")[0]
    except (subprocess.CalledProcessError, IndexError) as e:
        raise SystemExit(
            f"cannot find a merge base with '{base}'. In CI check out with full history "
            f"(fetch-depth: 0) and pass --base explicitly."
        ) from e


def changed_files(base: str) -> set[str]:
    """Paths this change touched since the merge base with `base`, untracked files included."""
    merge_base = merge_base_of(base)
    changed = set(git("diff", "--name-only", "--diff-filter=ACMR", merge_base))
    return changed | set(git("ls-files", "--others", "--exclude-standard"))


@dataclass
class Surface:
    name: str
    paths: list[str]


def touched_surfaces(changed: set[str]) -> list[Surface]:
    """The user-facing surfaces this change reaches, each with the paths that put it there."""
    found: list[Surface] = []
    for name, pattern in UI_SURFACES:
        paths = sorted(p for p in changed if pattern.match(p))
        if paths:
            found.append(Surface(name, paths))
    return found


def _normalise(stem: str) -> str:
    """A file stem as one comparable word: AgentsScreen.vue, agents and test_agents all reduce to `agents`.
    The Screen suffix goes first, so AgentsScreen does not leave a stray s behind."""
    lowered = stem.lower()
    for prefix in ("test_", ""):
        if lowered.startswith(prefix):
            lowered = lowered[len(prefix) :]
            break
    return lowered.removesuffix("screen")


def e2e_covers(surface: Surface) -> list[str]:
    """The e2e tests whose file name matches a path this change touched: tests/e2e/test_agents.py for a
    change to web/src/screens/AgentsScreen.vue, by the screen's own name."""
    # only the Vue app names a screen; a bundle path or a route in serve/ has no stem to match
    if surface.name != "vue app":
        return []
    wanted = {_normalise(Path(p).stem) for p in surface.paths}
    found: list[str] = []
    for path in sorted(ROOT.glob("tests/e2e/test_*.py")):
        if _normalise(path.stem) in wanted:
            found.append(str(path.relative_to(ROOT)))
    return found


def browser_evidence(evidence_dir: Path) -> list[str]:
    """The screenshots of an agent-browser pass already on disk, if any landed there."""
    if not evidence_dir.is_dir():
        return []
    return sorted(str(p.relative_to(ROOT)) for p in evidence_dir.rglob("*.png"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/main", help="the ref to diff against (default origin/main)")
    parser.add_argument("--json", action="store_true", help="answer as JSON on stdout")
    parser.add_argument(
        "--evidence-dir",
        default="test-results/visual-evidence",
        help="where an agent-browser pass leaves its screenshots (default test-results/visual-evidence)",
    )
    args = parser.parse_args(argv)

    changed = changed_files(args.base)
    surfaces = touched_surfaces(changed)
    rows: list[dict[str, object]] = []
    missing: list[str] = []

    for surface in surfaces:
        tests = e2e_covers(surface)
        shots = browser_evidence(ROOT / args.evidence_dir)
        ok = bool(tests) or bool(shots)
        rows.append(
            {
                "surface": surface.name,
                "paths": surface.paths,
                "e2e_tests": tests,
                "screenshots": shots,
                "satisfied": ok,
            }
        )
        if not ok:
            missing.append(surface.name)

    if args.json:
        print(json.dumps({"surfaces": rows, "missing": missing}, indent=2))
    else:
        if not surfaces:
            print("visual_evidence: no user-facing surface changed; nothing to show")
            return 0
        for row in rows:
            mark = "ok" if row["satisfied"] else "MISSING"
            print(f"visual_evidence: {row['surface']} [{mark}]")
            for path in row["paths"]:  # type: ignore[union-attr]
                print(f"    changed  {path}")
            for test in row["e2e_tests"]:  # type: ignore[union-attr]
                print(f"    e2e      {test}")
            for shot in row["screenshots"]:  # type: ignore[union-attr]
                print(f"    shot     {shot}")
        if missing:
            print(f"\nvisual_evidence: {', '.join(missing)} changed with no browser check.")
            print("Add an e2e test under tests/e2e/ that covers it, or run an agent-browser pass and")
            print(f"leave its screenshots in {args.evidence_dir}/. Unit tests and a green build do not")
            print("show what a screen looks like.")
            return 1
        print("\nvisual_evidence: every changed surface has a browser check")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
