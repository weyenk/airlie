# airlie

Python 3.12 with uv; every action is a Taskfile task (`task --list`). Product overview: [`README.md`](README.md).

This file is already in session context for Qwen Code and VS Code chat. Do not re-read it with tools, and do not explore the tree looking for project rules — use the map below, then open only the files the task needs.

## Layout

| Path | What it is |
| --- | --- |
| `src/airlie/` | Python package (serve, workflows, chat, board, …) |
| `web/` | Vue Studio UI (built into `src/airlie/serve/web_next`) |
| `hub/` | Job Bus API (Vercel); Mac bridge claims work for `task serve` |
| `config/` | `models.yaml`, `roles.yaml`, `profiles.yaml`; optional `workflows/*.yaml` |
| `airlie.yaml` | Root config (`includes:`); overrides in gitignored `airlie.local.yaml` |
| `tests/` | Pyramid under `tests/<layer>/`; quarantine in `tests/unit/quarantine.toml` |
| `docs/` | Deep dives — open only when the task needs them |
| `vendor/` | Pinned third-party trees (byte-for-byte; never edit in place) |

## Configuration

Merge order: `includes` → root keys → `airlie.local.yaml` → topology profile. Paths resolve against the root file's directory. Edit the fragment that owns a section.

- Engines are remote HTTP only (`kind: http`). The committed `workflow` engine takes `AIRLIE_WORKFLOW_BASE_URL` / optional `AIRLIE_WORKFLOW_API_KEY` (or the same keys in `airlie.local.yaml`). Airlie never starts an inference server; `task doctor` probes `GET <base_url>/models`. Point at omlx, llama.cpp, or any OpenAI/Anthropic-compatible API — real URLs stay out of git.
- Catalog models are names/labels in [`config/models.yaml`](config/models.yaml); roles pick a model and the engine is derived.
- Workflows (when you have them) live under [`config/workflows/`](config/workflows/) and are pulled in by an `includes:` glob (empty match is an error — omit the include until a file exists). Production ships none; test copies of story/layer are under `tests/fixtures/workflows/`. Four node kinds: `WORK`, `ROUND_ROBIN`, `SUPERVISOR_WORKERS`, `K_INDEPENDENT_TEAMS`, wired by `edges` (`when` / `loop` on the wire). A `WORK` node has exactly one of `prompt` / `prompt_id` / `run`. `GET /v1/workflows/catalog` (and `airlie workflows catalog`) lists them under `node_kinds` (each kind's `fields` / `required`); the catalog's separate `kinds` key is output-field value kinds (`text`, `number`, …), not node kinds.
- Board runs: approving a card on `/v1/board` notifies `RunDispatcher` (`src/airlie/serve/dispatcher.py`, wired in `serve/app.py` via `build_dispatcher` and `board_router(notify=…)`). No timer ticker — the dispatcher pumps on board status changes, run finish, and chat lease release. A card needs a `workflow:<name>` label or the dispatcher moves it to Blocked with comment `missing workflow`; otherwise it runs `start_workflow` locally (not hub-by-default), Doing while in flight, Review on success, Blocked with the error on failure. System-wide cap `runs.max_concurrent` (default 2, `ge=1` in `RunsSpec`); extra Approved cards FIFO-wait; a busy workdir keeps the card Approved without blocking the queue (retried on the next pump). Chat turns claim a slot through `request_chat_slot` (may cooperatively pause a Doing run until the turn ends).
- Chat: `chat.kinds.<plain|repository>.tools` / `ask_first`, `chat.max_steps`, `chat.agents` (roles a person may address with `@name`, validated against `roles`); repository tools only on repository kind. A repository chat's default tools are readonly (`read_file`, `list_dir`, `grep`, plus web, `skill`, `todo` and `task`); writes, the shell and publishing run only when config lists them. `GET /v1/airlie/chat/options` lists engine-served models and `chat.agents`; a turn's `model` picks the model, and an `@name` in the message puts that agent in the prompt's roster and makes `task` reachable so the model routes the question to it.
- Squads (`src/airlie/squads/`): a leader and the agents it hands work to, per person, in `squads.sqlite`. `/v1/squads` CRUD plus `POST /v1/squads/{name}/run`. A run is **per turn** — a member is started for the work it has and returns, the way `task` does; there is no resident agent. The scheduling is Qwen Code's: a member takes the next task that is unowned, unblocked and pending, and its report goes into the others' queues wrapped as an untrusted peer message.
- `task serve`'s manager still owns on-demand resources it registers (repository-chat VMs under `boxes`). SearXNG for `web_search` is outside the manager (`task searxng:up`).

## Test gate

Every change must pass these commands, run in order from the repository root:

```sh
uv sync --frozen
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q -n auto --maxprocesses 8
task web:gate
```

Unit tests over the budget or on the real clock are quarantined in [`tests/unit/quarantine.toml`](tests/unit/quarantine.toml) and left out of that run; `task test:quarantine` runs only them (they must still pass). The budget is opt-in: `tests/unit/conftest.py` only reports when `AIRLIE_TEST_BUDGET_MS` is set, and the gate commands above do not set it, so a slow test passes locally and fails in CI. CI's unit job sets `AIRLIE_TEST_BUDGET_MS=1000` ([`.github/workflows/pipeline.yml`](.github/workflows/pipeline.yml)) and fails on a new test over it: make it fast, or list it there with a `slow:` or `clock:` reason. To check locally before pushing, add the variable to the pytest run.
