---
kind: steering
roles: [any]
fields: [dropped]
when: A chat turn's engine answered a context-overflow error and the turn compacted its history; the note
  stands in for the dropped messages and is sent once per turn, as the person, before the retry.
governs:
  reading: now
  writing: now
why: |
  Added 2026-12-15: a chat turn whose generation failed on a context-overflow error (engine 400 "maximum
  context length", vLLM/TGI overflow text) drops the oldest whole exchanges and retries once, mirroring the
  team loop's on_context_full "trim" and Qwen Code's shrinkAfterOverflow retry. Without this note the model
  would see a gap in the conversation and could repeat work the dropped exchanges had already done.
---
This conversation is too long for the model's context window, so the {dropped} oldest exchanges were dropped
to make room. They are gone; do not redo them. Continue from what remains.