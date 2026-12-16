# Airlie verification map

This directory is the maintained source for verifying airlie's user-facing behavior on an isolated instance.
Read the index before driving, then use the matching feature file as the recipe. Every drive follows the
Launch / Doctor / Drive / Evidence / Cleanup sections of `../SKILL.md`.

## Baseline preconditions

- Launch with `uv run --quiet python .opencode/skills/verify-airlie/scripts/airlie_verify.py up`; it prints
  `url`, `api_key`, `serve_pid`, `engine_pid`, `root`.
- The instance is on an ephemeral port with its own state dir; the user's serve on 8090 is never touched.
- `doctor --url <url>` reports `status=ok` before any drive.
- The board starts empty and chat threads start empty: create what a journey needs through the API.
- The fake engine answers every completion with `ok` (or `--reply "<text>"`): proofs cover plumbing and
  state transitions, not model reasoning.

## Driving conventions

- Every `/v1` route carries `Authorization: Bearer <api_key>`.
- Prefer the API for server-behavior proofs; use `task test:e2e` (Playwright in a container) for rendered-UI
  proofs — it has its own evidence trail and is out of scope here.
- Capture action + resulting state: the request, its response, then a second read-only call showing the change.
- Artifacts go under `test-results/verify/<feature>/` with a `NOTES.md` naming the feature and what was proven.
- Never drive an instance this run did not start; never kill by process name.

## Proof and skip reporting

- A story card approved with a missing workflow answers 422 at the API (the approval-time guard); another
  level's card with the same label goes through and the dispatcher blocks it with a `dispatcher` comment.
  Both are proofs — of different guards; name which one you observed.
- Do not report a canned-reply chat turn as proof of agent reasoning; name what it proves instead.
- Report an unreachable path with the attempted command and the unmet precondition; never substitute a
  different entry point and call it verified.

## Features

- [Board card lifecycle](./board-card.md) covers create, move, the approval-time workflow precheck and the
  dispatcher's block-with-error path.
- [Chat turn](./chat-turn.md) covers a streamed plain-kind turn, thread persistence and options listing.
