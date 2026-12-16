"""`@name` mentions in a chat message: what a person addressed, and the agents the composer may offer.

An agent is either a configured role (`chat.agents`) or one of a person's own stored agents
(`airlie.agents.store`); the chat model may route a question to either, which answers on its own prompt and
model. The menu's ranking and its cap are Qwen Code's own, so the same keystrokes behave the same way here:
a prefix match ranks above a substring match, ties break alphabetically, and at most `MAX_SUGGESTIONS` are
offered."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from airlie.config.schema import AirlieConfig

MAX_SUGGESTIONS = 8
"""How many agents one `@` offers: Qwen Code's own cap, so the menu is the size people expect."""


@dataclass(frozen=True)
class Mention:
    """One `@name` in a message that named an agent."""

    name: str
    """The agent's configured name (always lower case: role names are)."""
    start: int
    end: int
    """Where the `@` and the character after the name sit in the message, so a client can mark it up."""


def _agents(cfg: AirlieConfig, stored: Sequence[str] = ()) -> dict[str, str]:
    """Every name a person may address: the configured roles plus their own stored agents."""
    return {a: a for a in (*cfg.chat.agents, *stored)}


def mentions(cfg: AirlieConfig, text: str, stored: Sequence[str] = ()) -> list[Mention]:
    """Every `@name` in `text` that is one of the addressable agents, in the order they were written, each
    named once. The address must stand as its own word, so `me@example.com` and a path like `src/@docs/x.py`
    are not read as one: the `@` opens the word and nothing but whitespace sits before it."""
    known = _agents(cfg, stored)
    if not known:
        return []
    out: list[Mention] = []
    seen: set[str] = set()
    for hit in re.finditer(r"(?:(?<=\s)|^)\@([a-z0-9_-]+)", text, re.IGNORECASE):
        word = hit.group(1).lower()
        if word not in known or word in seen:
            continue
        seen.add(word)
        out.append(Mention(word, hit.start(), hit.end()))
    return out


def suggestions(cfg: AirlieConfig, pattern: str, stored: Sequence[str] = ()) -> list[str]:
    """The agents to offer for what has been typed after the `@`: prefix matches first, then the rest
    alphabetically, capped at `MAX_SUGGESTIONS`."""
    query = pattern.lower()
    ranked = [(0 if a.startswith(query) else 1, a) for a in _agents(cfg, stored) if query in a]
    return [a for _, a in sorted(ranked)[:MAX_SUGGESTIONS]]
