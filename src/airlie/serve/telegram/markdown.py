"""Model Markdown as Telegram renders it.

A chat model writes CommonMark: `**bold**`, `# heading`, tables, fenced code. Telegram understands a
smaller dialect (MarkdownV2) and shows every marker it does not understand as a literal character, so
an unconverted reply arrives as a wall of asterisks. This converts the constructs a reply actually
uses and escapes the rest, so what the model meant is what the person reads.

MarkdownV2's own rules (core.telegram.org/bots/api#markdownv2-style): outside an entity the characters
`_ * [ ] ( ) ~ ` > # + - = | { } . !` must be backslash-escaped; inside `code` only `` ` `` and `\\`;
inside a link's `(...)` only `)` and `\\`.
"""

from __future__ import annotations

import re

# Outside any entity: everything MarkdownV2 treats as markup.
_ESCAPE = re.compile(r"([_*\[\]()~`>#+\-=|{}.!\\])")
_MARKUP = frozenset("_*[]()~`>#+-=|{}.!\\")
# Inside an inline code span or a fenced block: only these two are markup.
_ESCAPE_CODE = re.compile(r"([`\\])")

_FENCE = re.compile(r"^```(\w*)\s*$")
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET = re.compile(r"^(\s*)[-*+]\s+")
_ORDERED = re.compile(r"^(\s*)\d+\.\s+")
_QUOTE = re.compile(r"^>\s?")
_TABLE_SEP = re.compile(r"^\s*\|?[\s:|-]+\|[\s:|-]*$")
_RULE = re.compile(r"^([-*_])(?:\s*\1){2,}$")
"""A horizontal rule: three or more of the same marker. Telegram has no rule, so the line goes."""
_TASK = re.compile(r"^\[([ xX])\]\s*")
"""A task-list box: `- [x] done`, `- [ ] open`."""

# plain_for_speech's stripping set: the inline constructs, marker by marker.
_SPEECH_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_SPEECH_CODE = re.compile(r"`([^`]*)`")
_SPEECH_STRIKE = re.compile(r"~~([^~]*)~~")
_SPEECH_BOLD_STAR = re.compile(r"\*\*([^*]+)\*\*")
_SPEECH_BOLD_UNDER = re.compile(r"__([^_]+)__")
_SPEECH_ITALIC_STAR = re.compile(r"\*([^*]+)\*")
_SPEECH_ITALIC_UNDER = re.compile(r"_([^_]+)_")
_SPEECH_ESCAPE = re.compile(r"\\([_*\[\]()~`>#+\-=|{}.!\\])")


def _escape_text(text: str) -> str:
    return _ESCAPE.sub(r"\\\1", text)


def _escape_code(text: str) -> str:
    return _ESCAPE_CODE.sub(r"\\\1", text)


def _inline(text: str) -> str:
    """One line of prose: inline code, bold, italic and links become MarkdownV2; the rest is escaped."""
    out: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "`":  # inline code: to the next backtick, or literal if there is none
            end = text.find("`", i + 1)
            if end != -1:
                # ONE backtick: MarkdownV2's inline code is `x`, and doubling it yields no entity
                # at all — the text arrives unformatted (measured against the API's entities).
                out.append("`" + _escape_code(text[i + 1 : end]) + "`")
                i = end + 1
                continue
            out.append("\\`")
            i += 1
            continue
        if text.startswith("***", i) or text.startswith("___", i):  # ***bold italic***
            # Telegram spells bold+italic `*_text_*`. `__` is its UNDERLINE, so `*__x__*` would
            # render underlined rather than italic (measured against the API's entities).
            marker = text[i : i + 3]
            end = text.find(marker, i + 3)
            if end != -1:
                out.append("*_" + _inline(text[i + 3 : end]) + "_*")
                i = end + 3
                continue
        if text.startswith("**", i):  # **bold** or __bold__
            end = text.find("**", i + 2)
            if end != -1:
                inner = text[i + 2 : end]
                out.append("*" + _inline(inner) + "*")
                i = end + 2
                continue
        if text.startswith("~~", i):  # ~~strike~~: Telegram spells it ~strike~
            end = text.find("~~", i + 2)
            if end != -1:
                out.append("~" + _inline(text[i + 2 : end]) + "~")
                i = end + 2
                continue
        if text.startswith("__", i):
            end = text.find("__", i + 2)
            if end != -1:
                out.append("__" + _inline(text[i + 2 : end]) + "__")
                i = end + 2
                continue
        if ch == "*" or ch == "_":  # *italic* or _italic_
            end = text.find(ch, i + 1)
            if end != -1 and end > i + 1:
                out.append(ch + _inline(text[i + 1 : end]) + ch)
                i = end + 1
                continue
        if ch == "[" and "](" in text[i : i + 200]:  # [label](url)
            close = text.find("]", i)
            if close != -1 and text[close + 1 : close + 2] == "(":
                url_end = text.find(")", close)
                if url_end != -1:
                    url = text[i + close - i + 2 : url_end]
                    out.append("[" + _escape_text(text[i + 1 : close]) + "](" + _escape_url(url) + ")")
                    i = url_end + 1
                    continue
        if ch == "\\" and i + 1 < len(text):
            # A backslash escapes only a punctuation character (CommonMark). `\*` is a literal star;
            # `\ ` is not an escape at all, so only the backslash is consumed and the space follows.
            nxt = text[i + 1]
            if nxt in _MARKUP:
                out.append("\\\\" + _escape_text(nxt))
                i += 2
                continue
            out.append("\\\\")
            i += 1
            continue
        out.append(_escape_text(ch))
        i += 1
    return "".join(out)


def _escape_url(url: str) -> str:
    """Inside a link's (...) only ) and \\ are markup."""
    return url.replace("\\", "\\\\").replace(")", "\\)")


def telegram_markdown(text: str) -> str:
    """CommonMark as MarkdownV2. Constructs Telegram has no equivalent for (headings, tables, rules)
    lose their markup and keep their words, so nothing arrives as a stray marker."""
    lines = text.split("\n")
    out: list[str] = []
    in_fence = False
    fence_lang = ""
    buffer: list[str] = []  # a fenced block's body, escaped as code
    table_rows: list[list[str]] = []  # a table's cells, padded into columns at the end
    for line in lines:
        fence = _FENCE.match(line.strip())
        if fence is not None and not in_fence:
            in_fence = True
            fence_lang = fence.group(1)
            continue
        if in_fence:
            if line.strip() == "```":
                # The language tag renders as the block's label; the delimiter is markup, not body.
                lang = ("." + fence_lang) if fence_lang else ""
                out.append("```" + lang)
                out.extend(_escape_code(body) for body in buffer)
                out.append("```")
                buffer = []
                in_fence = False
                fence_lang = ""
            else:
                buffer.append(line)
            continue
        if _RULE.match(line.strip()):
            # Telegram has no rule entity. A line of dashes stands in for it: dropping the line
            # entirely would erase a break the person wrote on purpose.
            out.append("\\-\\-\\-\\-\\-")
            continue
        heading = _HEADING.match(line)
        if heading is not None:
            # Telegram has no heading entity, so size cannot differ. A level-1 heading is bold and
            # underlined to read as a title; deeper levels stay bold, which at least separates them
            # from body text. Pretending otherwise would hide that the distinction is lost.
            text = heading.group(2).strip()
            if len(heading.group(1)) == 1:
                out.append("*__" + _inline(text) + "__*")
            else:
                out.append("*" + _inline(text) + "*")
            continue
        if _TABLE_SEP.match(line):
            continue  # a table's separator row carries no words
        if line.strip().startswith("|") and line.strip().endswith("|"):
            # No table entity exists: align the cells into columns so the rows read as a grid.
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            table_rows.append(cells)
            continue
        bullet = _BULLET.match(line)
        if bullet is not None:
            rest = line[bullet.end() :]
            task = _TASK.match(rest)  # - [x] / - [ ]: a checkbox, not literal brackets
            if task is not None:
                mark = "✓ " if task.group(1).lower() == "x" else "☐ "
                out.append(bullet.group(1) + "• " + mark + _inline(rest[task.end() :]))
                continue
            out.append(bullet.group(1) + "• " + _inline(rest))
            continue
        ordered = _ORDERED.match(line)
        if ordered is not None:
            # Keep the number — the digits are the person's ordering — but the `.` after it is
            # reserved in MarkdownV2, so it must be escaped or Telegram refuses the whole message.
            digits = ordered.group(0)[len(ordered.group(1)) :].strip()
            out.append(ordered.group(1) + _escape_text(digits) + " " + _inline(line[ordered.end() :]))
            continue
        quote = _QUOTE.match(line)
        if quote is not None:
            out.append("> " + _inline(line[quote.end() :]))
            continue
        if table_rows and line.strip():  # prose after a table ends it
            out.extend(_table_lines(table_rows))
            table_rows = []
        out.append(_inline(line))
    out.extend(_table_lines(table_rows))
    if in_fence:  # an unterminated fence: emit what was collected as code rather than losing it
        out.append("```")
        out.extend(_escape_code(body) for body in buffer)
        out.append("```")
    return "\n".join(out)


def _table_lines(rows: list[list[str]]) -> list[str]:
    """A table's rows padded into columns. Telegram has no table entity, so alignment is the only
    grid available; each cell is converted as prose first."""
    if not rows:
        return []
    widths = [max(len(row[i]) for row in rows if i < len(row)) for i in range(max(len(r) for r in rows))]
    lines = []
    for row in rows:
        cells = [_inline(c) for c in row]
        padded = [c + " " * (widths[i] - len(row[i])) for i, c in enumerate(cells)]
        lines.append("  ".join(padded).rstrip())
    return lines


def plain_for_speech(text: str) -> str:
    """Model Markdown as words a voice engine reads: every marker taken out, every word kept.

    A TTS engine speaks Markdown literally — ``**bold**`` comes out as "double star bold double star"
    — so a reply about to be synthesized is stripped first. Fenced code keeps its body (a model
    quoting a command means it to be read), a table becomes its cells in order, and constructs with no
    words of their own (rules, list markers, task boxes) go quietly. What is left is the answer's
    words and nothing else.
    """
    out: list[str] = []
    in_fence = False
    for line in text.split("\n"):
        if _FENCE.match(line.strip()) is not None:
            in_fence = not in_fence
            continue
        if in_fence:
            out.append(line)  # code is read as written; only the delimiter is markup
            continue
        stripped = line.strip()
        if not stripped:
            out.append("")
            continue
        if _RULE.match(stripped) or _TABLE_SEP.match(line):
            continue  # a rule or a table's separator row carries no words
        heading = _HEADING.match(line)
        if heading is not None:
            out.append(_speech_inline(heading.group(2).strip()))
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            out.append(_speech_inline(", ".join(cells)))
            continue
        bullet = _BULLET.match(line)
        if bullet is not None:
            rest = line[bullet.end() :]
            task = _TASK.match(rest)
            out.append(_speech_inline(rest[task.end() :] if task else rest))
            continue
        ordered = _ORDERED.match(line)
        if ordered is not None:
            out.append(_speech_inline(line[ordered.end() :]))
            continue
        quote = _QUOTE.match(line)
        if quote is not None:
            out.append(_speech_inline(line[quote.end() :]))
            continue
        out.append(_speech_inline(line))
    return "\n".join(out)


def _speech_inline(text: str) -> str:
    """One line of prose with its inline markers taken out: what is left is the words. Bold goes
    before italic, or the single-marker pass would eat the double markers' middles."""
    text = _SPEECH_LINK.sub(r"\1", text)
    text = _SPEECH_CODE.sub(r"\1", text)
    text = _SPEECH_STRIKE.sub(r"\1", text)
    text = _SPEECH_BOLD_STAR.sub(r"\1", text)
    text = _SPEECH_BOLD_UNDER.sub(r"\1", text)
    text = _SPEECH_ITALIC_STAR.sub(r"\1", text)
    text = _SPEECH_ITALIC_UNDER.sub(r"\1", text)
    return _SPEECH_ESCAPE.sub(r"\1", text)
