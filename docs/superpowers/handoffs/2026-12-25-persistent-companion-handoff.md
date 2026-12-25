# Handoff — persistent companion, next slices (2026-12-25)

Context: the `qwen-telegram` bot stack on the homenet NAS (`apple-db` Postgres +
`apple-bridge` + `qwen-telegram`) is being folded into airlie. Persistence must not be
Telegram-specific: Telegram is one interface for a persistent, per-person bot (name
undecided — dots / muse / duets; code says `persistent` for now). Full design:
`docs/superpowers/specs/2026-12-25-persistent-companion-design.md`.

## Verified state

- **Slice 1 is committed and in PR #338** (`feat/persistent-companion`, `1de5b466`,
  base `be2bc94e`). Gate was green before commit: `uv sync --frozen`, `ruff check`,
  `ruff format --check`, `mypy` (347 files), full pytest with
  `AIRLIE_TEST_BUDGET_MS=1000` (4970 passed, 2 skipped, 1 xfailed), `task web:gate`.
- **A background review of #338 is running** (airlie-reviewer, non-Glimmer model
  grade). Do not edit the reviewed code until it reports; if you must, re-verify
  against `git diff main...HEAD` first.
- **Nothing on the NAS has changed.** Live boxes at handoff time (verified 2026-12-25
  via SSH, read-only): `qwen-telegram` and `apple-bridge` still running on
  `ghcr.io/weyenk/qwen-telegram:latest`; `apple-db` (`postgres:16`, healthy,
  `127.0.0.1:5433`) holds `health_noah` (1427 health samples, 1 memory row) and
  `health_ashley` (0 samples, 0 memory). The airlie stack runs handbuild
  `airlie-handbuild-c0224726` plus a preview container; the new `persistent`
  Postgres service is **not** deployed yet.

## What slice 1 landed (read the code, not this summary)

- `src/airlie/persistent/store.py` — `PersistentStore`: one Postgres database, two
  tables. `identities(channel, external_id → owner)` PK on `(channel, external_id)`;
  `memory(owner, key → bytea)` PK on `(owner, key)`. Connection injected behind a
  two-method protocol (`execute`/`close`, psycopg's shape); `open_persistent(spec,
  env)` returns None when disabled, raises `PersistentError` when enabled with no
  DSN. **No production code calls it yet** — slice 1 is config + library + deploy
  plumbing only.
- `src/airlie/config/schema.py` — `PersistentSpec`: `enabled` (default false),
  `dsn: SecretStr | None`, `dsn_env = "AIRLIE_PERSISTENT_DSN"`, registered as
  `AirlieConfig.persistent`.
- `deploy/homenet/docker-compose.yml` — `persistent` service (`postgres:16`, no
  host port, healthcheck, `persistent-state` volume); serve `depends_on` it
  healthy; `AIRLIE_PERSISTENT_DSN` in serve's environment. `deploy/homenet/airlie.yaml`
  sets `persistent.enabled: true` (DSN comes from the stack Env, never git).
- `scripts/deploy_prod.py` — `set_image` now rewrites only
  `ghcr.io/weyenk/airlie` image lines (`postgres:16` is untouched); new
  `PERSISTENT_SERVICE`, recreated before serve, included in the missing-service
  check.
- Tests: `tests/unit/test_persistent_store.py` (fake-connection unit tests),
  updated `tests/unit/test_homenet_stack.py` and `tests/unit/test_deploy_prod.py`.

## Next slices, in order

### 0. Before anything else on the NAS (operator actions, no code)

1. Set stack Env: `AIRLIE_PERSISTENT_PASSWORD` (new password, not the old
   `apple-db` one) and `AIRLIE_PERSISTENT_DSN=postgresql://airlie:<password>@persistent:5432/airlie_persistent`.
   Never commit either; Portainer stack Env only.
2. Deploy a release built from #338 (`scripts/deploy_prod.py --digest …`); it
   recreates `persistent` first, then serve. Verify with `docker ps -a` (not just
   `docker ps`) plus the `curl /health` check, then confirm serve still answers.

### 1. Slice 2 — Telegram bindings onto the store

- Wire `open_persistent(cfg.persistent)` into `src/airlie/serve/telegram/app.py`
  (`create_app` and `run_polling`) the way `TelegramStore(state_path(cfg))` is
  wired today; pass it into `Handler`.
- On `/link`, after the auth exchange succeeds, record
  `bind("telegram", telegram_user_id, airlie_user_id)`; on `/unlink`, `unbind`.
  Keep the per-user credential, turns, approvals and chat rows in the 0600
  SQLite `TelegramStore` — only identity/memory moves to Postgres.
- The config-provisioned `telegram.users` map becomes the gate for who may link;
  drop it from the hot path once `identities` has rows. Update
  `docs/integrations/telegram.md` to say so.
- Tests: extend `tests/unit/test_telegram_*` with a fake `PersistentStore`
  (same injected-connection pattern); keep the existing suite green.
- **Only after** the adapter logs a successful bind against the deployed
  `persistent` service: stop `qwen-telegram` and `apple-bridge`
  (`docker compose -p qwen-telegram stop qwen-telegram apple-bridge` — project
  dir `/data/compose/22`), leaving `apple-db` alone.

### 2. Slice 2b — migrate the old memory rows

- One-off script (not part of the shipped wheel): read `memory` from both old
  databases (`id`, `chat_id`, bytea payload — Noah has 1 row, Ashley 0), write
  into the new store under key `apple:<id>` (keep the old `chat_id` inside the
  payload mapping, do not invent keys). Verify row counts match before and after.
- Then stop `apple-db` and remove its Portainer stack; back up
  `/volume1/Docker/qwen-telegram/data/postgres` first if unsure.

### 3. Slice 3 — health ingest + second interface

- Replace `apple-bridge` (Apple Health / Reminders / iCloud, env pairs observed
  live: `APPLE_*`, `ECFF_*`, `ICLOUD_*` — secrets stay in stack Env, never
  copied into this repo) with an airlie tool or serve API that writes samples
  through the persistent store. Decide whether `health_samples` bytea rows stay
  opaque or become typed tables before building ingest.
- Prove interface-agnosticism with a web binding (`channel="web"`).
- Settle the name (dots / muse / duets) and rename `persistent` wholesale if so.

## Risks the next agent must not ignore

- The store is **synchronous psycopg** in an async codebase. Opening it at
  startup and calling from async handlers directly will block the event loop;
  use a thread pool or keep calls to startup/shutdown paths until proven safe.
- Unit tests use a fake connection only. There is **no integration test** against
  real Postgres in the suite; `docs/wiki/qa/integration.md` sanctions a small
  number of integration tests after functional coverage — add one (Testcontainers
  or the live `persistent` service) before slice 2 ships.
- The 1,427 health samples stay in `apple-db` until slice 3. Stopping
  `apple-db` before the memory migration is verified loses Noah's only copy.
- `docker ps` proves a container is not running, not that it does not exist —
  always pair with `docker ps -a` before concluding a service is gone.
- Budget: new unit tests must stay under the 1000 ms CI budget or be quarantined
  with a `slow:`/`clock:` reason in `tests/unit/quarantine.toml`.

## How to pick this up

```sh
git checkout feat/persistent-companion      # PR #338; review pending — check first
uv run pytest -q tests/unit/test_persistent_store.py tests/unit/test_homenet_stack.py tests/unit/test_deploy_prod.py
```

Gate before any PR: the five commands in `AGENTS.md`, in order, from the repo
root. Design questions go back to the spec above; do not invent a name or a
second store.
