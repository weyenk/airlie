"""The vendored superpowers skills (vendor/superpowers, pinned and never edited) as a library a chat reads:
the skill list for the system prompt, a skill's body, its sibling files, and the bootstrap text. Also
the manifest check that keeps the vendored tree byte-for-byte what was pinned."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

from airlie.chat.pack_library import PackLibrary

MANIFEST = "MANIFEST.sha256"
TOOLS_FILE = "airlie-tools.md"
BOOTSTRAP_SKILL = "using-superpowers"


class SuperpowersLibrary(PackLibrary):
    pack_name = "superpowers"

    def bootstrap(self) -> str:
        """The bootstrap skill's text, then the tools mapping. A bootstrap skill that cannot serve is
        skipped like any other: its section is omitted — the scan already named the file in the log — and
        the mapping still serves, so one bad file does not cost a chat its whole skill surface."""
        parts: list[str] = []
        try:
            skill = self.get(BOOTSTRAP_SKILL)
        except KeyError:
            pass
        else:
            parts.append(f"# {BOOTSTRAP_SKILL}\n\n{skill.text.rstrip()}")
        tools = (self.root / TOOLS_FILE).read_text()
        parts.append(f"# How the skills' actions map to airlie's tools\n\n{tools}")
        return "\n\n".join(parts)


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_manifest(root: Path) -> list[str]:
    """The problems with the vendored tree: a file whose hash differs, one missing, one the manifest lacks."""
    problems: list[str] = []
    listed: dict[str, str] = {}
    for line in (root / MANIFEST).read_text().splitlines():
        digest, _, rel = line.partition("  ")
        listed[rel] = digest
    for rel, digest in sorted(listed.items()):
        path = root / rel
        if not path.is_file():
            problems.append(f"missing: {rel}")
        elif _hash(path) != digest:
            problems.append(f"changed: {rel}")
    for path in sorted(p for p in root.rglob("*") if p.is_file() and p.name != MANIFEST):
        rel = path.relative_to(root).as_posix()
        if rel not in listed:
            problems.append(f"not in the manifest: {rel}")
    return problems


def check_library(root: Path) -> str | None:
    """Why the library at `root` cannot serve a chat, or None when it can: the manifest holds and the
    bootstrap text builds. Run once at startup, so a damaged tree is one clear error.

    A skill file that cannot serve is not this. The scan names it in the log, once per problem text, and
    the chat goes on without it: one bad file among eighty-four is a smaller loss than a chat that answers
    nothing."""
    try:
        problems = verify_manifest(root)
        if problems:
            return f"the superpowers tree at {root} does not match its manifest: " + "; ".join(problems[:5])
        library = SuperpowersLibrary(root)
        library.skills()  # the scan names every skipped file in the log
        library.bootstrap()
    except Exception as e:
        return f"the superpowers library at {root} cannot be read: {type(e).__name__}: {e}"
    return None


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: python -m airlie.chat.superpowers <vendor/superpowers>", file=sys.stderr)
        return 2
    problems = verify_manifest(Path(argv[0]))
    for p in problems:
        print(p)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
