"""One Agent Skills pack as a library a chat reads: the behaviour SuperpowersLibrary and
StudioStackLibrary share — the skill list, the diagnostics, lookup by name, sibling files — over
`load_pack`. The snapshot is cached against the tree's own fingerprint, so a chat turn does not reparse
the pack on every read, yet a file that changed is reparsed and a skill that broke after startup is
named in the log once per problem text instead of silently vanishing from the catalog."""

from __future__ import annotations

import logging
from pathlib import Path

from airlie.skills.pack import SkillDoc, catalog, load_pack

log = logging.getLogger("airlie.chat.pack_library")


class PackLibrary:
    """A root directory holding `skills/<name>/SKILL.md`, read through `load_pack`. A subclass keeps only
    what the pack alone decides: its bootstrap text."""

    pack_name = "pack"
    """How a skipped file is named in the log ("superpowers skill skipped: ...")."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._cached: tuple[tuple[tuple[Path, int, int], ...], list[SkillDoc], list[str]] | None = None
        self._logged: set[str] = set()

    def _fingerprint(self) -> tuple[tuple[Path, int, int], ...]:
        """What the snapshot was read from: every SKILL.md with its size and mtime. Any change to the tree
        changes the fingerprint, so a cache can never hide a file that appeared or broke since."""
        out: list[tuple[Path, int, int]] = []
        for path in sorted((self.root / "skills").glob("*/SKILL.md")):
            try:
                st = path.stat()
                out.append((path, st.st_mtime_ns, st.st_size))
            except OSError:
                out.append((path, 0, 0))  # gone before it could be read: the parse below will say so
        return tuple(out)

    def _snapshot(self) -> tuple[list[SkillDoc], list[str]]:
        fingerprint = self._fingerprint()
        if self._cached is not None and self._cached[0] == fingerprint:
            return self._cached[1], self._cached[2]
        docs, problems = load_pack(self.root)
        for problem in problems:
            if problem not in self._logged:
                self._logged.add(problem)
                log.warning("%s skill skipped: %s", self.pack_name, problem)
        self._cached = (fingerprint, docs, problems)
        return docs, problems

    def skills(self) -> list[SkillDoc]:
        return self._snapshot()[0]

    def problems(self) -> list[str]:
        """The files in this pack that were skipped, and why. Empty for a sound pack."""
        return self._snapshot()[1]

    def get(self, name: str) -> SkillDoc:
        known = self.skills()
        for doc in known:
            if doc.name == name:
                return doc
        raise KeyError(f"no skill {name!r}; the skills are {', '.join(d.name for d in known)}")

    def read_sibling(self, name: str, rel: str) -> str:
        base = self.get(name).dir.resolve()
        if Path(rel).is_absolute():
            raise ValueError(f"{rel!r} is an absolute path; name a file inside the {name} skill")
        target = (base / rel).resolve()
        if not target.is_relative_to(base):
            raise ValueError(f"{rel!r} leaves the {name} skill directory")
        if not target.is_file():
            raise FileNotFoundError(f"{name} has no file {rel!r}")
        return target.read_text()

    def listing(self) -> str:
        return catalog(self.skills())
