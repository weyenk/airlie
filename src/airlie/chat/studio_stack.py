"""Studio Stack: Airlie's opt-in engineering skills, loaded beside the vendored superpowers library.

A pack is a directory with `skills/<name>/SKILL.md` and `airlie-tools.md`. The chat lists the entry
skills and can load any other skill in the pack by name. A missing pack is skipped; a present pack
that cannot be read stops chat the same way a damaged superpowers tree does."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Protocol

from airlie.chat.superpowers import SkillDoc, SuperpowersLibrary, check_library
from airlie.config.schema import AirlieConfig
from airlie.skills.library import split_frontmatter

log = logging.getLogger("airlie.chat.studio_stack")

TOOLS_FILE = "airlie-tools.md"
ENTRY_SKILLS = frozenset({"studio-mode", "studio-help", "setup-studio"})


class SkillLibrary(Protocol):
    def skills(self) -> list[SkillDoc]: ...
    def get(self, name: str) -> SkillDoc: ...
    def read_sibling(self, name: str, rel: str) -> str: ...
    def listing(self) -> str: ...
    def bootstrap(self) -> str: ...


class StudioStackLibrary:
    def __init__(self, root: Path) -> None:
        self.root = root

    def skills(self) -> list[SkillDoc]:
        out: list[SkillDoc] = []
        for path in sorted((self.root / "skills").glob("*/SKILL.md")):
            meta, body = split_frontmatter(path.read_text())
            description = meta.get("description")
            if not description:
                raise ValueError(f"{path} has no description: in its frontmatter")
            out.append(SkillDoc(name=path.parent.name, description=description, text=body, dir=path.parent))
        return out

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

    def bootstrap(self) -> str:
        tools = (self.root / TOOLS_FILE).read_text()
        return (
            "# studio-stack\n\n"
            "Studio Stack is opt-in. When the person asks for Studio Mode, a rigorous engineering "
            "pass, or `/studio-mode`, load the `studio-mode` skill and follow it. Load any other "
            "Studio Stack skill by name when that skill or Studio Mode asks for it.\n\n"
            f"# How Studio Stack actions map to airlie's tools\n\n{tools}"
        )

    def listing(self) -> str:
        listed: list[str] = []
        hidden: list[str] = []
        for path in sorted((self.root / "skills").glob("*/SKILL.md")):
            meta, _body = split_frontmatter(path.read_text())
            description = meta.get("description")
            if not description:
                raise ValueError(f"{path} has no description: in its frontmatter")
            name = path.parent.name
            invoked = meta.get("disable-model-invocation", "").lower() != "true" or name in ENTRY_SKILLS
            if invoked:
                listed.append(f"- {name}: {description}")
            else:
                hidden.append(name)
        lines = listed
        if hidden:
            lines.append("Other Studio Stack skills, load by name: " + ", ".join(hidden))
        return "\n".join(lines)


class ChatLibrary:
    """Superpowers and Studio Stack as one library the skill tool and the prompt can read."""

    def __init__(
        self,
        superpowers: SuperpowersLibrary | None,
        studio: StudioStackLibrary | None,
    ) -> None:
        if superpowers is None and studio is None:
            raise ValueError("a chat library needs at least one skill pack")
        self.superpowers = superpowers
        self.studio = studio
        if superpowers is not None and studio is not None:
            clash = {d.name for d in superpowers.skills()} & {d.name for d in studio.skills()}
            if clash:
                names = ", ".join(sorted(clash))
                raise ValueError(f"skill names used by both packs: {names}")

    def skills(self) -> list[SkillDoc]:
        out: list[SkillDoc] = []
        if self.superpowers is not None:
            out.extend(self.superpowers.skills())
        if self.studio is not None:
            out.extend(self.studio.skills())
        return out

    def get(self, name: str) -> SkillDoc:
        for pack in (self.studio, self.superpowers):
            if pack is None:
                continue
            try:
                return pack.get(name)
            except KeyError:
                continue
        known = ", ".join(d.name for d in self.skills())
        raise KeyError(f"no skill {name!r}; the skills are {known}")

    def read_sibling(self, name: str, rel: str) -> str:
        self.get(name)
        if self.studio is not None:
            try:
                self.studio.get(name)
            except KeyError:
                pass
            else:
                return self.studio.read_sibling(name, rel)
        if self.superpowers is None:
            raise KeyError(name)
        return self.superpowers.read_sibling(name, rel)

    def listing(self) -> str:
        parts: list[str] = []
        if self.superpowers is not None:
            parts.append(self.superpowers.listing())
        if self.studio is not None:
            studio = self.studio.listing()
            parts.append(studio if self.superpowers is None else f"## Studio Stack\n\n{studio}")
        return "\n\n".join(parts)

    def bootstrap(self) -> str:
        parts: list[str] = []
        if self.superpowers is not None:
            parts.append(self.superpowers.bootstrap().rstrip())
        if self.studio is not None:
            parts.append(self.studio.bootstrap().rstrip())
        return "\n\n".join(parts)


def check_studio_stack(root: Path) -> str | None:
    """Why the Studio Stack pack at `root` cannot serve a chat, or None when it can."""
    try:
        library = StudioStackLibrary(root)
        if not library.skills():
            return f"the Studio Stack pack at {root} has no skills"
        library.listing()
        library.bootstrap()
    except Exception as e:
        return f"the Studio Stack pack at {root} cannot be read: {type(e).__name__}: {e}"
    return None


def open_chat_library(cfg: AirlieConfig) -> tuple[SkillLibrary | None, str | None]:
    """The library chat should use, and why chat cannot serve, if a configured pack is damaged."""
    superpowers: SuperpowersLibrary | None = None
    studio: StudioStackLibrary | None = None
    errors: list[str] = []
    if cfg.chat.superpowers.enabled:
        problem = check_library(cfg.chat.superpowers.path)
        if problem is not None:
            errors.append(problem)
        else:
            superpowers = SuperpowersLibrary(cfg.chat.superpowers.path)
    if cfg.chat.studio_stack.enabled:
        path = cfg.chat.studio_stack.path
        if not path.is_dir():
            log.warning("Studio Stack is enabled but %s is missing; chat continues without it", path)
        else:
            problem = check_studio_stack(path)
            if problem is not None:
                errors.append(problem)
            else:
                studio = StudioStackLibrary(path)
    if errors:
        return None, "; ".join(errors)
    if superpowers is None and studio is None:
        return None, None
    try:
        return ChatLibrary(superpowers, studio), None
    except ValueError as e:
        return None, str(e)
