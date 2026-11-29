"""Reading the tests of a TS/JS test file, with no TypeScript toolchain (the web-tests design, 2026-10-27).

The story meeting and the layer packages knew pytest only, so a story whose layers live in a Vue app could
not be planned (the wiki benchmark's run B blocked on it). A test is an `it(...)` or `test(...)` call whose
title is a literal string, named as Vitest names it inside `describe(...)` blocks
("Wiki screen > a page > renders its title"). Strings, template literals and comments are skipped as a
tokenizer skips them; brackets are matched for each extent.

`harvest` uses it to name and keep a try's tests, `package` to read a reply's test blocks. What used to sit
here beside the reader — running a Vitest file red on a layer's base, its typecheck pass, and the changed /
unparseable-file scans those needed — went with `story/package_checks.py`, the readiness check the
2026-11-21 engine swap (d264d04c) orphaned; nothing runs Vitest from Python any more."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

TEST_CALLS = frozenset({"it", "test"})
GROUP_CALLS = frozenset({"describe", "suite"})
_MODIFIERS = frozenset({"skip", "only", "todo", "concurrent", "sequential", "fails", "runIf", "skipIf"})
_OPEN, _CLOSE = "([{", ")]}"


class JsParseError(ValueError):
    """A test file whose tests cannot be read: a title that is not a literal string, or brackets that do not
    close. Its text says where."""


@dataclass(frozen=True)
class JsTest:
    """One Vitest test: its name (describe titles and its own, joined by " > "), its source (the whole call)
    and whether it holds an `expect` (or `assert`)."""

    name: str
    source: str
    asserts: bool


@dataclass(frozen=True)
class _Token:
    kind: str  # "ident", "string", "template", "punct"
    text: str
    start: int
    end: int


def _tokens(text: str) -> list[_Token]:
    """Identifiers, string and template literals, and single punctuation characters; comments and space
    dropped. A template literal is one token; its `${...}` parts are kept as its text."""
    out: list[_Token] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
        elif text.startswith("//", i):
            i = text.find("\n", i)
            i = n if i < 0 else i
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        elif c in "'\"":
            j, value = i + 1, []
            while j < n and text[j] != c:
                if text[j] == "\\" and j + 1 < n:
                    value.append(text[j + 1])
                    j += 2
                    continue
                value.append(text[j])
                j += 1
            out.append(_Token("string", "".join(value), i, min(j + 1, n)))
            i = j + 1
        elif c == "`":
            j, depth = i + 1, 0
            while j < n and not (text[j] == "`" and depth == 0):
                if text[j] == "\\":
                    j += 2
                    continue
                if text.startswith("${", j):
                    depth += 1
                    j += 2
                    continue
                if text[j] == "}" and depth:
                    depth -= 1
                j += 1
            out.append(_Token("template", text[i + 1 : j], i, min(j + 1, n)))
            i = j + 1
        elif c.isalpha() or c in "_$":
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in "_$"):
                j += 1
            out.append(_Token("ident", text[i:j], i, j))
            i = j
        else:
            out.append(_Token("punct", c, i, i + 1))
            i += 1
    return out


def _closing(tokens: list[_Token]) -> dict[int, int]:
    """Each opening bracket's index with its closing bracket's index; JsParseError when they do not match."""
    pairs: dict[int, int] = {}
    stack: list[int] = []
    for k, t in enumerate(tokens):
        if t.kind != "punct":
            continue
        if t.text in _OPEN:
            stack.append(k)
        elif t.text in _CLOSE:
            if not stack or _OPEN.index(tokens[stack[-1]].text) != _CLOSE.index(t.text):
                raise JsParseError("its brackets are unbalanced")
            pairs[stack.pop()] = k
    if stack:
        raise JsParseError("its brackets are unbalanced: one never closes")
    return pairs


def _line(text: str, at: int) -> int:
    return text.count("\n", 0, at) + 1


def js_tests(text: str) -> list[JsTest]:
    """The Vitest tests of a TS/JS test file, in file order, each named with its describe titles."""
    tokens = _tokens(text)
    closing = _closing(tokens)
    found: list[JsTest] = []
    groups: list[tuple[str, int]] = []  # (describe title, index of its closing parenthesis)
    k = 0
    while k < len(tokens):
        while groups and k > groups[-1][1]:
            groups.pop()
        t = tokens[k]
        prev = tokens[k - 1] if k else None
        if t.kind != "ident" or t.text not in TEST_CALLS | GROUP_CALLS or (prev and prev.text == "."):
            k += 1
            continue
        j = k + 1  # it.skip(...), describe.only(...)
        while j + 1 < len(tokens) and tokens[j].text == "." and tokens[j + 1].text in _MODIFIERS:
            j += 2
        if j >= len(tokens) or tokens[j].text != "(":
            k += 1
            continue
        end = closing[j]
        title = tokens[j + 1] if j + 1 < end else None
        literal = title is not None and (
            title.kind == "string" or (title.kind == "template" and "${" not in title.text)
        )
        if not literal:
            raise JsParseError(
                f"line {_line(text, t.start)}: the title of {t.text}() is not a literal string; "
                "name each test with a plain string"
            )
        assert title is not None
        if t.text in GROUP_CALLS:
            groups.append((title.text, end))
            k = j + 2
            continue
        body = tokens[j + 2 : end]
        name = " > ".join([g for g, _ in groups] + [title.text])
        asserts = any(b.kind == "ident" and b.text in ("expect", "assert") for b in body)
        found.append(JsTest(name, text[t.start : tokens[end].end], asserts))
        k = end + 1
    return found


# ---- the package check for a layer's Vitest files (the web-tests design, D4) ----

NO_EXPECT = "it has no expect(...) or assert, so only a crash can fail it"
"""Why a Vitest test with no check is a finding (the pytest kind's text names pytest's checks)."""


TYPE_ERRORS_IN_TESTS = frozenset({2304, 2552, 6133, 6192, 6196, 6198})
"""TypeScript errors a test file holds whatever code the layer adds: a name it never imports or declares
(2304, 2552), and an import or local it never uses (6133, 6192, 6196, 6198: the gate's noUnusedLocals).
Syntax errors (TS1xxx) are such errors too. A module or export that is not there yet (2307, 2305) is the
red a new test is expected to be, so it is not one. Wiki run B (2026-10-27): Vitest runs a test without
type-checking it, so a locked test missing an import passed the red check and failed the gate's typecheck."""
TYPE_ERROR = "the gate's typecheck refuses this test file, and no code the layer adds can fix it"
_TSC_LINE = re.compile(r"^(?P<path>[^(]+)\((?P<line>\d+),\d+\): error TS(?P<code>\d+): (?P<text>.*)$")


def _lock(directory: Path) -> str | None:
    lock = directory / "package-lock.json"
    return hashlib.sha256(lock.read_bytes()).hexdigest() if lock.is_file() else None
