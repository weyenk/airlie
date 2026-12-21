"""Parse `/review` argument strings into a structured verdict (deterministic; not model-parsed)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlparse

Effort = Literal["low", "medium", "high"]
TargetKind = Literal["local", "file", "pr-number", "pr-url"]

EFFORTS: tuple[Effort, ...] = ("low", "medium", "high")
_PR_URL = re.compile(
    r"^https?://(?P<host>[^/]+)/(?P<owner>[^/]+)/(?P<repo>[^/]+)/pull/(?P<number>\d+)/?$",
    re.I,
)


@dataclass(frozen=True)
class Target:
    kind: TargetKind
    path: str | None = None
    number: int | None = None
    url: str | None = None
    host: str = "github.com"
    owner: str | None = None
    repo: str | None = None

    def label(self) -> str:
        if self.kind == "local":
            return "local"
        if self.kind == "file":
            return f"file:{self.path}"
        if self.kind == "pr-number":
            return f"pr:{self.number}"
        return self.url or f"pr:{self.owner}/{self.repo}#{self.number}"


@dataclass(frozen=True)
class ReviewArgs:
    target: Target
    effort: Effort
    effort_source: str
    comment_requested: bool = False
    comment_effective: bool = False
    fix_requested: bool = False
    fix_effective: bool = False
    warnings: tuple[str, ...] = ()
    unknown_flags: tuple[str, ...] = ()
    extra_tokens: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        t = self.target
        target: dict[str, Any] = {"type": t.kind}
        if t.path is not None:
            target["path"] = t.path
        if t.number is not None:
            target["number"] = t.number
        if t.url is not None:
            target["url"] = t.url
        if t.kind in ("pr-number", "pr-url"):
            target["host"] = t.host
        if t.owner is not None:
            target["owner"] = t.owner
        if t.repo is not None:
            target["repo"] = t.repo
        return {
            "target": target,
            "effort": self.effort,
            "effortSource": self.effort_source,
            "comment": {"requested": self.comment_requested, "effective": self.comment_effective},
            "fix": {"requested": self.fix_requested, "effective": self.fix_effective},
            "warnings": list(self.warnings),
            "unknownFlags": list(self.unknown_flags),
            "extraTokens": list(self.extra_tokens),
        }


@dataclass
class _ParseState:
    tokens: list[str]
    effort: Effort | None = None
    effort_source: str = "default"
    comment: bool = False
    fix: bool = False
    unknown_flags: list[str] = field(default_factory=list)
    positionals: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def parse_args(raw: str, *, default_effort: Effort | None = None) -> ReviewArgs:
    """Parse the argument string after `/review`. Empty → local; high for PR, medium for local/file."""
    state = _ParseState(tokens=_tokenize(raw.strip()))
    _consume_flags(state)
    target, extras = _classify_target(state.positionals)
    if default_effort is not None and state.effort is None:
        effort, source = default_effort, "configured"
    elif state.effort is not None:
        effort, source = state.effort, state.effort_source
    else:
        effort = "high" if target.kind in ("pr-number", "pr-url") else "medium"
        source = "default"

    comment_effective = False
    fix_effective = False
    warnings = list(state.warnings)
    if state.comment:
        if target.kind in ("pr-number", "pr-url"):
            warnings.append(
                "--comment is deferred: the first Chat /review release shows findings in Chat only; "
                "GitHub posting lands in a later feature"
            )
        else:
            warnings.append("--comment is ignored on a local or file review")
    if state.fix:
        if target.kind in ("local", "file"):
            warnings.append(
                "--fix is deferred: applying findings lands in a later feature; findings are reported only"
            )
        else:
            warnings.append("--fix is ignored on a pull-request review")

    if effort == "low" and state.fix:
        effort = "medium"
        source = "fix-floor"
        warnings.append("--fix floors effort at medium (low findings are unverified)")

    return ReviewArgs(
        target=target,
        effort=effort,
        effort_source=source,
        comment_requested=state.comment,
        comment_effective=comment_effective,
        fix_requested=state.fix,
        fix_effective=fix_effective,
        warnings=tuple(warnings),
        unknown_flags=tuple(state.unknown_flags),
        extra_tokens=tuple(extras),
    )


def _tokenize(raw: str) -> list[str]:
    if not raw:
        return []
    out: list[str] = []
    buf: list[str] = []
    quote = ""
    for ch in raw:
        if quote:
            if ch == quote:
                quote = ""
            else:
                buf.append(ch)
            continue
        if ch in "\"'":
            quote = ch
            continue
        if ch.isspace():
            if buf:
                out.append("".join(buf))
                buf = []
            continue
        buf.append(ch)
    if buf:
        out.append("".join(buf))
    return out


def _consume_flags(state: _ParseState) -> None:
    tokens = state.tokens
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("--effort", "-e") and i + 1 < len(tokens):
            level = tokens[i + 1].lower()
            if level in EFFORTS:
                state.effort = level
                state.effort_source = "flag"
            else:
                state.warnings.append(f"unknown effort {tokens[i + 1]!r}; use low, medium, or high")
            i += 2
            continue
        if tok.startswith("--effort="):
            level = tok.split("=", 1)[1].lower()
            if level in EFFORTS:
                state.effort = level
                state.effort_source = "flag"
            else:
                state.warnings.append(f"unknown effort {level!r}; use low, medium, or high")
            i += 1
            continue
        if tok == "--comment":
            state.comment = True
            i += 1
            continue
        if tok == "--fix":
            state.fix = True
            i += 1
            continue
        if tok.startswith("--"):
            state.unknown_flags.append(tok)
            i += 1
            continue
        state.positionals.append(tok)
        i += 1


def _classify_target(positionals: list[str]) -> tuple[Target, list[str]]:
    if not positionals:
        return Target(kind="local"), []
    first, *rest = positionals
    if first.isdigit():
        return Target(kind="pr-number", number=int(first), host="github.com"), rest
    m = _PR_URL.match(first)
    if m:
        host = m.group("host").lower()
        if host not in ("github.com", "www.github.com"):
            # First pass is github.com only; still parse so the skill can refuse clearly.
            pass
        return (
            Target(
                kind="pr-url",
                number=int(m.group("number")),
                url=_canonical_pr_url(m.group("host"), m.group("owner"), m.group("repo"), m.group("number")),
                host=m.group("host").lower().removeprefix("www."),
                owner=m.group("owner"),
                repo=m.group("repo"),
            ),
            rest,
        )
    # A token that looks like a URL but is not a PR path stays an extra token, not a file.
    parsed = urlparse(first)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return Target(kind="local"), [first, *rest]
    return Target(kind="file", path=first), rest


def _canonical_pr_url(host: str, owner: str, repo: str, number: str) -> str:
    host = host.lower().removeprefix("www.")
    return f"https://{host}/{owner}/{repo}/pull/{number}"
