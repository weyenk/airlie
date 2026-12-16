---
name: verify-airlie
description: Drive the real airlie app (task serve's HTTP API and Vue UI) on an isolated instance with a scripted fake engine, to prove user-facing behavior works — board moves, chat turns, workflow views — without models, secrets or the user's state. Use when a change to serve/board/chat/workflows needs proof beyond unit tests.
---

# Verify airlie

Airlie is a FastAPI app (`airlie serve`, port 8090 by default) fronting a Vue UI at `/`. This skill launches
an **isolated** instance — its own port, its own state dir, a fake OpenAI-compatible engine — so an agent can
drive the real app and capture evidence without touching models, Jira tokens, GitHub or `~/.local/state/airlie`.

All commands run from the repository root. The helper is `scripts/airlie_verify.py`; every invocation below
is exactly what to run.

## Launch

```sh
uv run --quiet python .opencode/skills/verify-airlie/scripts/airlie_verify.py up
```

It writes a throwaway config (roles + one http engine pointing at a fake engine process that answers every
completion with `ok`), starts `airlie serve -c <tmp>/airlie.yaml --port <free> --api-key verify-admin-key`,
waits for `GET /health`, and prints JSON:

```json
{"url": "http://127.0.0.1:<port>", "state_dir": "...", "root": "...", "api_key": "verify-admin-key",
 "serve_pid": N, "engine_pid": M, "log": "..."}
```

Ready means `GET <url>/health` returns `{"status": "ok", ...}` — not just that the process exists. Startup
takes a few seconds (`uv run` resolves the env first). The Vue app is served at `<url>/` from
`src/airlie/serve/web_next` (built by `task web:build`; if `/` 404s, run that first).

Every `/v1` route needs `Authorization: Bearer verify-admin-key`. The board is empty at launch; chat threads
start empty. There are no seeded cards — create what a journey needs through the API, as its user would.

To make the fake engine say something specific: `... up --reply "the answer"`.

## Doctor

When anything looks off, first:

```sh
uv run --quiet python .opencode/skills/verify-airlie/scripts/airlie_verify.py doctor --url <url>
```

It prints status, commit and role count from `/health`, or `DOWN` with the error. A DOWN instance is not
worth driving: re-run `up` (a fresh port and state dir) rather than debugging the old one.

## Drive

The real user paths, all over HTTP with the bearer key:

- **Board**: `POST /v1/board/items` (create; body `{"level":"story","title":"...","labels":[...]}`) →
  `GET /v1/board/items` → `POST /v1/board/items/<key>/move` (`{"status":"approved"}`) → read back with
  `GET /v1/board/items/<key>` (status + comments are the observable state; comment text is under `text`).
  Approving a **story** card whose workflow is not in the config answers 422 `no workflow named '<name>'`
  (the approval-time guard); a card at another level with the same label reaches the dispatcher, which moves
  it to Blocked commented with the run's error — both are proof the respective guard ran. See
  `features/board-card.md`.
- **Chat**: `POST /v1/airlie/chat/turn` with body `{"id":"<thread>","kind":"plain","messages":[{"role":"user",
  "parts":[{"type":"text","text":"..."}]}]}` — an SSE stream (`data:` frames, ends `data: [DONE]`). The fake
  engine's reply arrives as a `text-delta` frame. `GET /v1/airlie/chat/options` lists models and personas.
- **UI**: the Vue app at `<url>/board`, `/chat`, `/workflows` — sign in by setting `localStorage['airlie.key']`
  to the api key (as `tests/e2e/conftest.py:signed_in` does), or drive the API directly when the proof is
  about server behavior. For rendered-UI proof, `task test:e2e -- -k <name>` runs the Playwright suite in a
  container with its own evidence trail; this skill's instance is for API-level and quick manual drives.
- **Workflows**: `GET /v1/workflows/catalog` lists node kinds; a run needs a workflow in the config — the
  throwaway config has none, so prove catalog listing and board-dispatcher behavior, not a full run (a full
  story run needs a real engine; that is `task test:live` territory, not this skill).

## Evidence

- Capture the **action and the resulting state**: the request, its response body, then a second read-only
  call showing what changed (card status, comment text, streamed frames). Never only the final screen.
- Verify side effects where they exist: `GET /v1/board/items/<key>` after a move; the thread's messages via
  `GET /v1/airlie/chat/threads/<id>` after a turn.
- Save artifacts under `test-results/verify/<feature>/` in the repo (request + response files, a short
  `NOTES.md` naming the feature and what was proven). `test-results/` is gitignored.
- The fake engine answers everything with one canned string: this proves **plumbing and state transitions**,
  not model behavior. Do not report a canned-reply chat turn as proof the agent reasons well — say what it
  proves. Anything needing a real model belongs to `task test:live` / `task doctor`, and this skill should
  say so in its report.

## Cleanup

```sh
uv run --quiet python .opencode/skills/verify-airlie/scripts/airlie_verify.py down --serve-pid <N> --engine-pid <M>
rm -rf <root>            # the tmp dir `up` printed; removes config, state and serve.log
```

Kill only the pids `up` printed — never by process name, and never touch port 8090 (the user's own serve may
be running there; this skill always uses an ephemeral port). Evidence under `test-results/verify/` survives
cleanup; the tmp state dir does not, so copy anything from it into the evidence folder first.

## Helpers

- `scripts/airlie_verify.py` — the only helper; `up`, `doctor`, `down` as shown above. Run it with
  `uv run --quiet python <path>` from the repo root (it needs the project's venv for `yaml`).
- Pattern source: this skill's config mirrors `tests/e2e/conftest.py:_config` and its fake engine mirrors
  `conftest.Upstream`. When the e2e conftest changes (new required roles, new config keys), update
  `_write_config` here to match — a drift makes `up` fail with a 503 logged in `serve.log`.
