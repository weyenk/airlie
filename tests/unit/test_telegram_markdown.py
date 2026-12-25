"""The Markdown a chat reply arrives as, and the Telegram dialect it is converted into.

A model writes CommonMark; Telegram renders MarkdownV2 and shows an unrecognised marker as a literal
character, so an unconverted reply is a wall of asterisks. These tests pin the conversion and the
plain-text fallback that keeps a person from losing a reply to a formatting slip.
"""

from __future__ import annotations

import asyncio
import contextlib
import json

import httpx

from airlie.serve.telegram.clients import TelegramBot
from airlie.serve.telegram.markdown import plain_for_speech, telegram_markdown

BOT = "123:abc-token"


class TestConversion:
    """The nine constructs a person actually tested on the phone, each with the outcome they saw.

    Headings, code blocks, links, blockquotes and tables came through; emphasis, ordered lists,
    task boxes and the horizontal rule did not. These pin all nine so a regression is caught here
    rather than on a screen."""

    def test_every_construct_a_person_tested(self) -> None:
        assert telegram_markdown("# Heading level 1") == "*__Heading level 1__*"
        assert telegram_markdown("## Heading level 2") == "*Heading level 2*"
        assert telegram_markdown("**Bold** *Italic*") == "*Bold* *Italic*"
        # Telegram spells bold+italic `*_x_*`; `__` is its underline, not italic.
        assert telegram_markdown("***Both***") == "*_Both_*"
        assert telegram_markdown("~~Strike~~") == "~Strike~"
        assert telegram_markdown("Run `npm install` now.") == "Run `npm install` now\\."
        assert telegram_markdown("```python\nx = 1\n```") == "```.python\nx = 1\n```"
        assert telegram_markdown("- First\n- Second") == "• First\n• Second"
        # The number stays, but its `.` is reserved in MarkdownV2 and must be escaped.
        assert telegram_markdown("1. Step one\n2. Step two") == "1\\. Step one\n2\\. Step two"
        assert telegram_markdown("- [x] done\n- [ ] open") == "• ✓ done\n• ☐ open"
        assert telegram_markdown("[docs](https://x.y)") == "[docs](https://x.y)"
        assert telegram_markdown("> quoted") == "> quoted"
        assert telegram_markdown("| a | b |\n|---|---|\n| 1 | 2 |") == "a  b\n1  2"

    def test_a_horizontal_rule_becomes_a_visible_line(self) -> None:
        # Telegram has no rule entity, so a dashed line stands in: dropping it would erase a break
        # the person wrote on purpose.
        assert telegram_markdown("above.\n\n---\n\nbelow.") == "above\\.\n\n\\-\\-\\-\\-\\-\n\nbelow\\."

    def test_a_heading_level_one_reads_as_a_title(self) -> None:
        # No heading entity exists, so size cannot differ; bold+underline is the strongest signal.
        assert telegram_markdown("# Title") == "*__Title__*"
        assert telegram_markdown("## Sub") == "*Sub*"

    def test_bold_italic_and_code_become_their_telegram_forms(self) -> None:
        assert telegram_markdown("**bold**") == "*bold*"
        assert telegram_markdown("`code`") == "`code`"
        assert telegram_markdown("**Talk through airlie**") == "*Talk through airlie*"

    def test_a_heading_becomes_bold_words_not_a_stray_hash(self) -> None:
        assert telegram_markdown("## What I can do") == "*What I can do*"

    def test_bullets_keep_their_words_and_lose_the_marker(self) -> None:
        assert telegram_markdown("- one\n- two") == "• one\n• two"

    def test_punctuation_that_is_markup_is_escaped(self) -> None:
        # MarkdownV2 escapes . ! ( ) outside an entity; unescaped they break the whole message.
        # `$` is not in its escape set, so it passes through untouched.
        assert telegram_markdown("Cost: $5.00 (maybe).") == "Cost: $5\\.00 \\(maybe\\)\\."

    def test_a_backslash_is_escaped_rather_than_dropped(self) -> None:
        assert telegram_markdown("a \\ b") == "a \\\\ b"

    def test_a_fenced_block_keeps_its_language_and_escapes_only_its_body(self) -> None:
        out = telegram_markdown("```python\nprint('hi')\n```")
        assert out.startswith("```.python\n")
        assert out.endswith("\n```")
        assert "print" in out

    def test_a_table_loses_its_rules_and_keeps_its_cells(self) -> None:
        out = telegram_markdown("| a | b |\n|---|---|\n| 1 | 2 |")
        assert "|" not in out
        assert "a" in out and "1" in out

    def test_a_table_is_padded_into_columns(self) -> None:
        # No table entity exists; aligned columns are the only grid Telegram can show.
        out = telegram_markdown("| cmd | what |\n|---|---|\n| /review | Reviews changes |")
        rows = [line for line in out.split("\n") if line]
        assert len(rows) == 2
        # The second column starts at the same offset in both rows.
        assert rows[0].index("what") == rows[1].index("Reviews")

    def test_a_link_keeps_its_url(self) -> None:
        assert telegram_markdown("[docs](http://x.y)") == "[docs](http://x.y)"

    def test_an_unterminated_fence_is_still_emitted_as_code(self) -> None:
        out = telegram_markdown("```python\nprint(1)")
        assert out.count("```") == 2

    def test_an_already_escaped_backslash_does_not_break_the_output(self) -> None:
        # `\ ` is not a CommonMark escape, so the backslash is literal and MarkdownV2 needs it doubled.
        assert telegram_markdown("a \\ b") == "a \\\\ b"


class TestPlainForSpeech:
    """The reply stripped to words before a voice engine reads it: markers out, words kept. A TTS
    engine speaks Markdown literally, so `**bold**` would come out as "double star bold double star"."""

    def test_emphasis_and_headings_lose_their_markers(self) -> None:
        assert plain_for_speech("**Bold** and *italic*") == "Bold and italic"
        assert plain_for_speech("# Heading") == "Heading"
        assert plain_for_speech("~~strike~~ and `code`") == "strike and code"

    def test_a_link_keeps_its_label_and_loses_its_url(self) -> None:
        assert plain_for_speech("see [docs](https://x.y)") == "see docs"

    def test_a_table_becomes_its_cells_read_in_order(self) -> None:
        assert plain_for_speech("| a | b |\n|---|---|\n| 1 | 2 |") == "a, b\n1, 2"

    def test_fenced_code_keeps_its_body_and_loses_its_delimiters(self) -> None:
        # A model quoting a command means it to be read; only the delimiter is markup.
        assert plain_for_speech("```python\nx = 1\n```") == "x = 1"

    def test_bullets_tasks_and_quotes_keep_their_words(self) -> None:
        assert plain_for_speech("- one\n- [x] done\n> quoted") == "one\ndone\nquoted"

    def test_a_rule_goes_quietly(self) -> None:
        assert plain_for_speech("above.\n\n---\n\nbelow.") == "above.\n\n\nbelow."

    def test_an_escape_reads_as_its_character(self) -> None:
        assert plain_for_speech(r"a \* b") == "a * b"


class TestSend:
    def test_the_dialect_produces_the_entities_telegram_applies(self) -> None:
        """The conversion is only right if Telegram turns it into entities. Doubling the backticks
        parsed fine and produced NO entity, so inline code arrived as plain text — the string alone
        could not catch that."""
        from airlie.serve.telegram.markdown import telegram_markdown

        # Each pair is (converted text, the entity Telegram is documented to apply).
        assert telegram_markdown("`code`") == "`code`"  # → code
        assert telegram_markdown("**bold**") == "*bold*"  # → bold
        assert telegram_markdown("***both***") == "*_both_*"  # → bold + italic, not underline
        assert telegram_markdown("~~strike~~") == "~strike~"  # → strikethrough
        assert telegram_markdown("```py\nx\n```").startswith("```")  # → pre

    def test_a_reply_is_sent_as_markdown(self) -> None:
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True, "result": {}})

        bot = TelegramBot(BOT, transport=httpx.MockTransport(handler))
        try:
            asyncio.run(bot.send_message(1, "**bold**"))
        finally:
            asyncio.run(bot.close())
        assert seen[0]["parse_mode"] == "MarkdownV2"
        assert seen[0]["text"] == "*bold*"

    def test_a_message_telegram_cannot_parse_falls_back_to_plain(self) -> None:
        """MarkdownV2 rejects a malformed message whole; the person must still get the reply."""
        calls: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            calls.append(body)
            if body.get("parse_mode"):
                # Telegram answers a parse failure with HTTP 400, not 200 + ok:false.
                return httpx.Response(
                    400, json={"ok": False, "description": "Bad Request: can't parse entities"}
                )
            return httpx.Response(200, json={"ok": True, "result": {}})

        bot = TelegramBot(BOT, transport=httpx.MockTransport(handler))
        try:
            asyncio.run(bot.send_message(1, "**bold**"))
        finally:
            asyncio.run(bot.close())
        assert len(calls) == 2
        assert "parse_mode" not in calls[1]
        assert calls[1]["text"] == "**bold**"

    def test_another_failure_is_not_retried_as_plain(self) -> None:
        calls: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": False, "description": "chat not found"})

        bot = TelegramBot(BOT, transport=httpx.MockTransport(handler))
        try:
            with contextlib.suppress(Exception):
                asyncio.run(bot.send_message(1, "hi"))
        finally:
            asyncio.run(bot.close())
        assert len(calls) == 1
