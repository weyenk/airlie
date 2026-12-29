"""Studio Stack: Airlie's opt-in engineering skills, loaded beside the vendored superpowers library.

A pack is a directory with `skills/<name>/SKILL.md` and `airlie-tools.md`. The chat lists the entry
skills and can load any other skill in the pack by name. A missing pack is skipped; a present pack with
no loadable skills is skipped too — it has nothing to bootstrap and nothing to list; a pack that cannot
be read stops chat the same way a damaged superpowers tree does."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Protocol

from airlie.chat.pack_library import PackLibrary
from airlie.chat.superpowers import SuperpowersLibrary, check_library
from airlie.config.schema import AirlieConfig
from airlie.skills.pack import SkillDoc

log = logging.getLogger("airlie.chat.studio_stack")

TOOLS_FILE = "airlie-tools.md"


class SkillLibrary(Protocol):
    def skills(self) -> list[SkillDoc]: ...
    def get(self, name: str) -> SkillDoc: ...
    def read_sibling(self, name: str, rel: str) -> str: ...
    def listing(self) -> str: ...
    def bootstrap(self) -> str: ...


class StudioStackLibrary(PackLibrary):
    pack_name = "studio-stack"

    def bootstrap(self) -> str:
        tools = (self.root / TOOLS_FILE).read_text()
        return (
            "# studio-stack\n\n"
            "Studio Stack is opt-in. When the person asks for Studio Mode, a rigorous engineering "
            "pass, or `/studio-mode`, load the `studio-mode` skill and follow it. Load any other "
            "Studio Stack skill by name when that skill or Studio Mode asks for it.\n\n"
            f"# How Studio Stack actions map to airlie's tools\n\n{tools}"
        )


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
            superpowers = self.superpowers.listing()
            if superpowers:  # a pack with nothing the model may pick contributes no listing, blank lines and all
                parts.append(superpowers)
        if self.studio is not None:
            studio = self.studio.listing()
            if studio:  # a pack with nothing the model may pick contributes no section, header or not
                parts.append(studio if self.superpowers is None else f"## Studio Stack\n\n{studio}")
        return "\n\n".join(parts)

    def bootstrap(self) -> str:
        parts: list[str] = []
        # a pack with no loadable skills contributes no bootstrap: its text would tell the model to
        # load skills that do not exist
        if self.superpowers is not None and self.superpowers.skills():
            parts.append(self.superpowers.bootstrap().rstrip())
        if self.studio is not None and self.studio.skills():
            parts.append(self.studio.bootstrap().rstrip())
        return "\n\n".join(parts)


def check_studio_stack(root: Path) -> str | None:
    """Why the Studio Stack pack at `root` cannot serve a chat, or None when it can. As with superpowers, a
    skill file that cannot serve is skipped and logged rather than fatal — and a pack with no loadable
    skills at all is skipped outright, before its bootstrap reads anything."""
    try:
        library = StudioStackLibrary(root)
        if not library.skills():
            log.info("the Studio Stack pack at %s has no skills; chat continues without it", root)
            return None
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
