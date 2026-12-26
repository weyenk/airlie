# Handoff — persistent companion, next slices (2026-12-25)

Context: the `qwen-telegram` bot stack on the homenet NAS (`apple-db` Postgres +
`apple-bridge` + `qwen-telegram`) is being folded into airlie. Persistence must not be
Telegram-specific: Telegram is one interface for a persistent, per-person bot (name
undecided — dots / muse / duets; code says `persistent` for now). Full design:
`docs/superpowers/specs/2026-12-25-persistent-companion-design.md`.

## Verified state

- **Slice 1 is committed and in PR #338** (`feat/persistent-companion`, base `be2bc94e`).
  Gate was green before the slice-1 commit: `uv sync --frozen`, `ruff check`,
  `ruff format --check`, `mypy` (347 files), full pytest with
  `AIRLIE_TEST_BUDGET_MS=1000` (4970 passed, 2 skipped, 1 xfailed), `task web:gate`.
- **The background review of #338 reported (2026-12-26)** — 15 findings (R1-1…R1-15), each
  triaged in its thread; the fixes are committed on this branch with the gate re-run over them.
  Fixed here: the deploy preflight's unguarded ssh call (clean refusal, not a traceback), the
  image rewrite's silent no-op (a postcondition now verifies both airlie lines name the new
  reference), the rollback read's dependence on service order (airlie-prefix scoped, with a clean
  refusal when the box names no airlie line), serve's hard gate on persistent (dropped until
  slice 2 wires a consumer), the store's dead `now` seam, the missing `connect_timeout`,
  field-blind validation errors, the stale compose/README/test claims about "two services, one
  image" and "rewrites every image: line", and the test gaps the review named (the persistent
  recreate WARNING, the DSN precedence, the emitted SQL's conflict clauses). Triaged to slice 2:
  the telegram service's DSN entry (a prerequisite for the wiring below) and the real-Postgres
  integration test (Risks).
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

1. **Hand-add the `persistent` service block and the `persistent-state` volume to the box's own
   compose file** (`/volume1/Docker/airlie/docker-compose.yml`), copying them from this release's
   `deploy/homenet/docker-compose.yml` — keeping the box file's own mounts, ports and image lines
   (the box runs a handbuild plus a preview container that a wholesale copy would clobber). This is
   the one hand edit the compose header's "do not edit by hand" rule does not forbid: that rule
   covers the two airlie image lines the script owns; the persistent block, like its `postgres:16`
   line, is hand-maintained. The deploy script's preflight refuses with exit 2, before any
   mutation, while the file defines no `persistent` service — the deploy below fails as written
   without this step.
2. Set the stack Env **in both places**: Portainer's stack Env *and* a `.env` beside the box's
   compose file (`chmod 600`). The two have different reach: a Portainer-managed stack starts with
   Portainer's Env, but `deploy_prod.py` runs compose over SSH, which reads `.env` and the shell —
   a variable set only in Portainer is blank in every container the script recreates, and the first
   compose command dies on `${AIRLIE_PERSISTENT_PASSWORD:?}`. Entries:
   `AIRLIE_PERSISTENT_PASSWORD` (new password, not the old `apple-db` one) and
   `AIRLIE_PERSISTENT_DSN=postgresql://airlie:<password>@persistent:5432/airlie_persistent`.
   Never commit either. Generate the password alphanumeric (`openssl rand -hex 32`): the DSN
   template pastes it verbatim into the URI, and a raw `@`, `/` or `%` makes libpq misparse the
   host (percent-encoding is the alternative only if you insist on a special character).
   `POSTGRES_PASSWORD` applies **only on the volume's first initialization** — rotating it later
   does not change the database's password. To rotate: `docker exec airlie-persistent psql -U
   airlie -c "ALTER USER airlie PASSWORD '<new>'"`, then update the DSN to match (dropping the
   volume loses every owner's memories).
3. Deploy a release built from #338 (`scripts/deploy_prod.py --digest …`); it
   recreates `persistent` first, then serve. Verify with `docker ps -a` (not just
   `docker ps`) plus the `curl /health` check, then confirm serve still answers. If the box's
   airlie image lines name a handbuild (no `ghcr.io/weyenk/airlie` prefix), the script refuses —
   it can read no rollback target and cannot rewrite a line it does not recognise; point them at a
   registry reference first. Note the first hop off a handbuild has no meaningful rollback: the
   handbuild is not in the registry.

### 1. Slice 2 — Telegram bindings onto the store

- **Prerequisite — compose:** the `telegram` service needs `AIRLIE_PERSISTENT_DSN` in its
  environment before this wiring lands (`deploy/homenet/docker-compose.yml`, as a `${…}` stack Env
  entry — never a literal). An empty passthrough is not enough: with `persistent.enabled: true`,
  `dsn_from_config` raises, and `PersistentStore` connects in its constructor — the adapter would
  refuse to boot and crash-loop under `restart: unless-stopped`, while a deploy is judged on serve's
  `/health` alone. Nothing calls the store today, which is why the gap is inert until the wiring
  lands; revisit serve's own `depends_on` on persistent at the same time (dropped in slice 1: a
  healthy-gate over a store nothing opens would make one unhealthy database a whole-product outage).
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
git checkout feat/persistent-companion      # PR #338; review reported and addressed — Verified state
uv run pytest -q tests/unit/test_persistent_store.py tests/unit/test_homenet_stack.py tests/unit/test_deploy_prod.py
```

Gate before any PR: the five commands in `AGENTS.md`, in order, from the repo
root. Design questions go back to the spec above; do not invent a name or a
second store.
