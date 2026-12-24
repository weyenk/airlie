This file provides guidance to AI agents (Claude Code, Copilot) when working with code in this repository.

Never include sensitive information (API keys, tokens) in code or commits.

## Read AGENTS.md first

[`AGENTS.md`](AGENTS.md) is the canonical agent manual for this repo and is auto-loaded for Qwen Code and VS
Code chat — it is **not** auto-loaded for Claude Code. Read it once at the start of a session: it holds the
prime directives, the layout table, the configuration merge order, the Do-Not list, the prompts-hub rules, the
full test gate, and the *Done means* checklist. Do not duplicate its content here or in commits to it; keep
this file to commands and orientation.

## Commands

Everything is a Taskfile task (`task --list` for all of them). Python 3.12 via uv — never pip, never a manual
venv. Node deps are `npm ci` under `web/` and `hub/` (both invoked from tasks).

| Task | What it does |
| --- | --- |
| `task setup` | First run: uv sync + build the web app. After pull: `task web:build && task restart` |
| `task serve` | Run Studio at http://localhost:8080 (dev mode, Vite at 5173 proxies `/v1` to a fresh backend) |
| `task restart` | Restart the running Studio service (use instead of bare `task serve` when one is already running) |
| `task unit` | Unit tests only (the fast layer) |
| `task web:gate` | Studio gate: vue-tsc, eslint, `npm run test`, Vite build — required for any `web/` change |
| `task static` | ruff + mypy; also runs as the `.githooks/pre-push` hook on pushes to `main` |
| `task test:e2e` | Drives Studio in Chromium inside the e2e container (`e2e:live` marker is the version against a running server) |
| `task doctor` | Validate config (engine totals, role model allowlist vs `AIRLIE_ALLOWED_MODEL` prefix) |

Single test: `uv run pytest tests/unit/test_foo.py::test_bar` (test tree is `tests/<layer>/` with the same
pyramid as CI: unit → functional → integration → contract → live → e2e). Markers: `live` needs a running server
and real engine, `mac` is macOS/mlx-only — both skip by default.

The full merge gate on every change (from the repo root, in order, per AGENTS.md):

```sh
uv sync --frozen
uv run pytest tests/unit -n auto --maxprocesses 8
task web:gate
task doctor
```

## Architecture orientation

airlie is an agentic workflow platform that **does not host models** — inference is always a remote HTTP
endpoint (`kind: http`) speaking OpenAI- or Anthropic-compatible API (omlx, llama.cpp, cloud API). airlie is the
agent/workflow layer only.

- `src/airlie/` — the Python package. `serve/` is the FastAPI Studio server (`app.py` wires routes;
  `dispatcher.py`'s `RunDispatcher` is notified when board cards are approved via `board_router(notify=…)`).
  `workflow/` holds the four-kind generic workflow engine (`WORK`, `ROUND_ROBIN`, `SUPERVISOR_WORKERS`,
  `K_INDEPENDENT`); `teams/` + `topology/` run agent teams; `manager/` owns on-demand resources (repository-chat
  Tart VMs under `boxes`, Ollama) and must stay topology-agnostic.
- `web/` — Vue 3 + TS + Tailwind Studio UI, built into `src/airlie/serve/web_next` (served by `task serve`;
  not deployed separately). No UI framework; icons are inline SVG.
- `hub/` — the Job Bus API, a separate Vercel (Node + Vitest) app. The Mac bridge claims work from it for
  `task serve`; it has its own `package.json` and tests, independent of the Python gate.
- `config/` — fragments pulled in via `includes:` in root `airlie.yaml`: `models.yaml` (names/labels only, never
  URLs), `roles.yaml` (each role's model must start with `AIRLIE_ALLOWED_MODEL`), `profiles.yaml`, optional
  `workflows/*.yaml`. Overrides go in gitignored `airlie.local.yaml` (start from `airlie.local.example.yaml`).
  Merge order: includes → root keys → `airlie.local.yaml` → topology profile. Edit the fragment that owns a section.
- `vendor/` — byte-for-byte pinned third-party trees, never edited in place; fixes go in `vendor_patches/` as
  patches that `apply_vendor_patches.py` replays into venv copies.
- Role prompts are Markdown: `prompts/roles/<role>.md`, selected by `roles.<role>.prompt` in `airlie.yaml`;
  standing system rule text ships in-code under `src/airlie/prompts/rules/` (loaded via
  `from airlie.prompts import text`), with no config key or override directory.

## House rules (full list in AGENTS.md)

- Do not create branches — commit directly to `main`; branch only if explicitly asked.
- Do not commit unless explicitly asked; don't add files the task didn't require.
- Tests must assert general properties over seeded inputs, never hand-computed expected values, and must not
  depend on incident-specific names from the bug report.
- New unit tests go in an existing matching module when one exists.
- Never edit the mutation corpus under `tests/fixtures/corpus/` (its own gate); never change `models.dev.json`
  by hand; use `npm run i18n:sync` instead of adding language keys by hand.
