# AGENTS.md

Operating manual for coding agents in this repo. Lead rules first; the map and reference sections follow so
you can open only the file a task needs.

**Prime directive: work from the code, not from memory.** Every fact below was true when written but may
have drifted. `read_file` or `grep` the code before you describe, change or rely on behaviour. Never state
behaviour you have not seen in the current tree.

## Prime directives

1. **Verify before you assert.** Read the code you are about to document or change. A recalled fact, a
   memory, a plan written days ago — all can be stale. Re-read the real file before acting on it.
2. **Never describe behaviour you have not seen.** If a doc, comment or memory contradicts the code, the
   code wins. Fix the doc or flag the contradiction; do not paper over it.
3. **One change per task.** The smallest coherent change that passes the test gate. No drive-by refactors,
   no "while I'm here" renames.
4. **The gate is the contract.** A change is done when the Test gate below passes in order from the repo
   root. Not before.
5. **Real endpoints, URLs, keys and tokens never go in git.** They live in the environment or in
   `airlie.local.yaml` (gitignored). If you find a secret in a tracked file, stop and report it.

## Before you start

- **Do not explore the tree hunting for project rules.** Use the Layout map below, then open only the
  files the task needs. (This file is injected automatically for Qwen Code and VS Code chat — it is
  **not** auto-loaded for Claude Code; read it once at session start there.)
- If a task depends on a document (a plan, a spec, a handoff note), re-read the actual file — do not trust
  a recalled summary of it.

## What airlie is (one paragraph)

An agentic workflow platform: board, chat, roles, topologies and a Job Bus around work you want done. It
hosts no models — every engine is a remote HTTP endpoint (`kind: http`) the operator points at. `task serve`
is the product: a web app (chat, board, workflows, metrics, admin) plus an OpenAI-compatible API on
`127.0.0.1:8090`. Full product overview: [`README.md`](README.md) (humans), [`README.dev.md`](README.dev.md)
(everything: task table, API routes, topologies, configuration reference, prompts hub, repository-chat VMs).

## Layout

| Path | What it is |
| --- | --- |
| `src/airlie/` | Python package (serve, workflows, chat, board, squads, …) |
| `web/` | Vue Studio UI (built into `src/airlie/serve/web_next`; node 26, pinned in `web/package.json`) |
| `hub/` | Job Bus API (Vercel); the Mac bridge claims work for `task serve` |
| `config/` | `models.yaml`, `roles.yaml`, `profiles.yaml`; optional `workflows/*.yaml` |
| `airlie.yaml` | Root config (`includes:`); overrides in gitignored `airlie.local.yaml` |
| `tests/` | Pyramid under `tests/<layer>/`; quarantine in `tests/unit/quarantine.toml` |
| `docs/` | Deep dives — open only when the task needs them |
| `vendor/` | Pinned third-party trees (byte-for-byte; **never edit in place**) |

## Do not

- **Never edit `vendor/` in place.** It is pinned byte-for-byte; updating means re-copying a release and
  regenerating the pin manifest.
- **Never commit secrets, real base URLs, API keys or tokens.** Environment or `airlie.local.yaml` only.
- **Never bypass the test gate**, and never run tests selectively and call a change done.
- **Never add a new test that exceeds the unit budget** (see Test gate) without quarantining it with a
  `slow:` or `clock:` reason.
- **Never edit `README.dev.md`'s or `docs/` claims about behaviour without checking the code** — the docs
  are written from code, and a wrong doc is worse than none.
- **Never start an inference server.** Airlie is the agent/workflow layer; inference is the operator's.
- **Never use a timer ticker or polling loop for board runs** — the dispatcher pumps on events (see below).
- **Never drop the always-ask approvals** (`push_branch`, `open_pr`, `build_image`): a config without them
  fails to load, and the server must hold the call until a person approves.

## Configuration

Merge order (later wins, deep-merged): `includes` → root keys → `airlie.local.yaml` → topology profile.
Paths in a fragment resolve against the **root** config file's directory (`airlie.yaml`'s parent).
Edit the fragment that owns a section. Unknown keys are errors, and every error names the key path.

- Engines are remote HTTP only. The committed `workflow` engine takes `AIRLIE_WORKFLOW_BASE_URL` /
  optional `AIRLIE_WORKFLOW_API_KEY` (or the same keys in `airlie.local.yaml`). `task doctor` probes
  `GET <base_url>/models`; a 401/403 counts as reachable.
- Catalog models are names/labels in [`config/models.yaml`](config/models.yaml); roles pick a model and
  the engine is derived from it — swapping endpoints never touches the roles.
- Workflows live under [`config/workflows/`](config/workflows/), pulled in by an `includes:` glob — an
  empty glob match is an error, so omit the include until a file exists. Production ships the two image
  workflows (`text-to-image`, `image-to-image`); test copies are under `tests/fixtures/workflows/`. Four
  node kinds: `WORK`, `ROUND_ROBIN`, `SUPERVISOR_WORKERS`, `K_INDEPENDENT_TEAMS`, wired by `edges`
  (`when` / `loop` on the wire). A `WORK` node has exactly one of `prompt` / `prompt_id` / `run` / `tool`;
  `tool` names a chat tool and renders `{name}` `args` for it, and the tool's answer becomes the node's
  output. A workflow starts one of five ways, all through `workflow.trigger.start_workflow`: an approved
  board card's `workflow:<name>` label (see **Board runs** below), a story (`POST /v1/airlie/stories` with
  `workflow`, which creates such a card), `task run` / `airlie run <name>`, `POST /v1/workflows/<name>/run`,
  or a chat's `run_workflow` tool. `GET /v1/workflows/catalog` lists kinds under `node_kinds` (the
  catalog's separate `kinds` key is output-field value kinds, not node kinds).
- **Board runs**: approving a card on `/v1/board` notifies `RunDispatcher`
  (`src/airlie/serve/dispatcher.py`, wired in `serve/app.py` via `build_dispatcher` and
  `board_router(notify=…)`). It pumps on board status changes, run finish, and chat lease release —
  there is **no timer ticker**. A card needs a `workflow:<name>` label or it moves to Blocked with
  comment `missing workflow`; otherwise it runs `start_workflow` locally, Doing while in flight, Review
  on success, Blocked with the error on failure. System-wide cap `runs.max_concurrent` (default 2);
  extra Approved cards FIFO-wait; a busy workdir keeps the card Approved without blocking the queue.
  Chat turns claim a slot through `request_chat_slot` (may cooperatively pause a Doing run).
- **Chat**: `chat.kinds.<plain|repository>.tools` / `ask_first`, `chat.max_steps`, `chat.agents` (roles a
  person may address with `@name`, validated against `roles`). A plain chat's tools are readonly; a
  repository chat has the full set (writes, shell, publishing). `GET /v1/airlie/chat/options` lists
  engine-served models and agents.
- **Squads** (`src/airlie/squads/`): a leader and the agents it hands work to, per person, in
  `squads.sqlite`. `/v1/squads` CRUD plus `POST /v1/squads/{name}/run`. A run is **per turn** — a member
  is started for the work it has and returns; there is no resident agent. A member takes the next task
  that is unowned, unblocked and pending; its report goes into the others' queues wrapped as an untrusted
  peer message.
- `task serve`'s manager owns on-demand resources it registers (repository-chat VMs under `boxes`).
  SearXNG for `web_search` is outside the manager (`task searxng:up`).

Full configuration reference (every key, the prompts hub, profiles, LTS): [`README.dev.md`](README.dev.md).

## Test gate

Every change must pass these commands, **run in order from the repository root**:

```sh
uv sync --frozen
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q -n auto --maxprocesses 8
task web:gate
```

- Unit tests over the budget or on the real clock are quarantined in
  [`tests/unit/quarantine.toml`](tests/unit/quarantine.toml) and left out of that run;
  `task test:quarantine` runs only them (they must still pass).
- The budget is opt-in: `tests/unit/conftest.py` only reports when `AIRLIE_TEST_BUDGET_MS` is set, and the
  gate above does not set it — so a slow test passes locally and fails in CI. CI's unit job sets
  `AIRLIE_TEST_BUDGET_MS=1000` ([`.github/workflows/pipeline.yml`](.github/workflows/pipeline.yml)) and
  fails on a new test over it. **Before pushing, run pytest with the variable set**: a new test over the
  budget must be made fast or quarantined with a `slow:` or `clock:` reason.
- `uv run mypy` checks `packages=['airlie']` only — tests are not type-checked by the gate.

## Prompts hub (when you touch prompt text)

What a model is told lives in Markdown files, not Python: `prompts/roles/<role>.md` per role, plus hub
files under `src/airlie/prompts/rules/` and `src/airlie/prompts/steering/` (front matter, then the exact
text sent). The contradiction gate (`tests/unit/test_prompt_contradictions.py`) fails when two texts reach
the same role with different stances on one `governs` subject, unless one `yields_to` the other or the
conflict is listed in that test's `ACCEPTED`. A new rule or nudge needs a non-empty `governs`. After a
wording change, regenerate the golden snapshot:
`AIRLIE_WRITE_PROMPT_TEXTS=1 uv run pytest tests/unit/test_prompt_texts.py` (that run fails on purpose
after writing; rerun without the flag and review the JSON diff). Details: [`README.dev.md`](README.dev.md),
*Prompts*.

## Skills (when you touch a skill file)

The QA skill library (`docs/wiki/qa/` — the `architect` role's `skills:` and what the studio router folds into
a test brief) is authored to the Agent Skills best practices,
<https://agentskills.io/skill-creation/best-practices>, and its
[specification](https://agentskills.io/specification), as this repo's standard for skill authoring unless a
file states otherwise: valid `name`/`description` frontmatter (what it does and when), under 500 lines,
progressive disclosure through explicit pointers, defaults and procedures over menus and declarations, gotchas
as keyed rules. The stated deviations are in [`docs/wiki/qa/README.md`](docs/wiki/qa/README.md) (*Standards*):
flat files (the loader globs `*.md`), the `summary:` router key, and the `version:`/changelog discipline.
`skills/chat/` slash commands are airlie's own mechanism (`summary:`/`action:`), not agentskills-format skills.
After changing a `docs/wiki/qa/` file, regenerate its Qwen Code mirror — a byte copy — so the two cannot drift.

## When you change code

1. Read the code and the tests that cover it. If none cover it, the change is not safe — say so.
2. Make the smallest coherent change. Match the surrounding voice and structure.
3. Run the Test gate in full, in order. Fix what it reports; do not delete or skip a failing test to get
   green — quarantine it with a reason if it is genuinely a budget or clock problem.
4. Docs are part of the change: if behaviour changed, update the owning doc (this file, `README.dev.md`,
   the relevant `docs/` page) in the same change.
5. Report what you changed, what the gate said, and anything you could not verify.

## Done means

- [ ] The full Test gate passes, in order, from the repo root (with `AIRLIE_TEST_BUDGET_MS=1000` for the
      pytest run, if you are pre-pushing).
- [ ] No secrets, endpoints or tokens added to tracked files.
- [ ] Behaviour claims in changed docs were read from the code, not recalled.
- [ ] `vendor/` untouched unless the task was a vendor re-pin.
- [ ] The change is the smallest one that does the job.