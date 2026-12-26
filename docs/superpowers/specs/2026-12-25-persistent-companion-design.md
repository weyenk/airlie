# The persistent companion — design (slice 1–2)

Status: slices 1, 2, 2b, 3a and 3b are landed in code. The NAS cutover — deploying a
release with `persistent.enabled`, proving a logged successful bind, running the migration,
then stopping the old `qwen-telegram` containers — is still operator work. Name undecided
(dots / muse / duets were candidates); the code uses the neutral `persistent` until a name
is chosen.

## What was here before

On the homenet NAS, three containers ran a separate `qwen-telegram` stack (project `qwen-telegram`,
compose project dir `/data/compose/22`, data under `/volume1/Docker/qwen-telegram/`):

- `apple-db` — `postgres:16`, published on the box only (`127.0.0.1:5433`), holding one database
  per person: `health_noah` and `health_ashley`. Each had the same opaque tables:
  `memory(id, chat_id, payload bytea)`, `health_samples` (bytea payloads keyed by export id),
  `health_digest`, `health_exports`, plus `debug_audit`/`debug_grants`. As of 2026-12-25,
  `health_noah` held 1,427 health samples and one memory row; Ashley's was empty.
- `apple-bridge` — a Node helper (`node /helpers/apple-bridge`) sharing the same data volume,
  serving Apple Health/reminders/iCloud access to the bot.
- `qwen-telegram` — a Qwen Code channel bot (`qwen channel start telegram`), one shared
  `TELEGRAM_BOT_TOKEN`, per-person credentials via `APPLE_PERSON` env.

Airlie meanwhile already had a proper Telegram adapter (`src/airlie/serve/telegram/`, merged in
#333/#334/#337): polling, per-person `/link` credentials in a 0600 SQLite file, and owner-keyed chat
threads in serve's `ThreadStore`. What it did not have was the Postgres-backed, per-person
persistence the old stack accumulated — and nothing in airlie named a persistent identity that was
not Telegram-shaped.

## Slice 1 (this change)

The store and its deployment, nothing that changes a live bot's behaviour:

- `src/airlie/persistent/` — `PersistentStore` over psycopg: one database, two tables.
  `identities(channel, external_id → owner)` and `memory(owner, key → bytea)`. The per-person
  databases collapse into owner-keyed rows (one Postgres user, one DSN; no health/Apple tables).
  The connection is injected behind a two-method protocol so unit tests run against a fake.
- `persistent:` config (`enabled`, `dsn` SecretStr, `dsn_env` = `AIRLIE_PERSISTENT_DSN`, off by
  default). Environment wins over the SecretStr, as with the bot token.
- `deploy/homenet/docker-compose.yml` — a `persistent` Postgres service (no host port, healthcheck,
  persistent volume), serve waits on it being healthy. `deploy/homenet/airlie.yaml` enables
  `persistent:`; the DSN and password are stack Env entries, never in git.
- `scripts/deploy_prod.py` — the rewrite now matches only `ghcr.io/weyenk/airlie` image lines, so
  `postgres:16` rides out releases untouched; the persistent service is recreated before serve.
- Design location for future work: slice 2, below. No Telegram adapter behaviour changed.

## Slice 2 (landed in code; cutover pending)

Telegram as one consumer of the store:

- Bind/unbind in the adapter goes through `PersistentStore` identities with `channel="telegram"`,
  keeping the 0600 SQLite file for per-user credentials and turn state only. `create_app` and
  `run_polling` open the store from `persistent:` config (injected in tests); bind/unbind run via
  `asyncio.to_thread` because the store is synchronous psycopg. A failed bind logs and does not
  undo a link serve already accepted.
- The config-provisioned `telegram.users` map gates the first link; once an identity row exists,
  `/link` resolves through the store, so the map is dropped from the hot path.
- Cutover (operator, not done): deploy a release with `persistent.enabled` and a DSN in stack Env,
  prove a logged successful bind against the new `persistent` service, then stop the
  `qwen-telegram` stack's bot containers (`apple-bridge`, `qwen-telegram`); keep `apple-db`
  read-only until a migration script has copied `memory` rows into the new store (health samples
  are not migrated by default — they need an ingest path, slice 3). A real-Postgres integration
  test (`tests/integration/test_persistent_store.py`) runs only when `AIRLIE_PERSISTENT_TEST_DSN`
  is set against a throwaway database.

## Slice 2b (landed in code; run pending)

`scripts/migrate_apple_memory.py` — a one-off, operator-run script (not part of the wheel) that
copies the old per-person `memory` tables out of `apple-db` into the new store:

- Each source database is mapped to an airlie owner explicitly on the command line
  (`--source <owner>:<ENV_NAME>`); the script never guesses a database's owner. DSNs come from
  the environment only (`AIRLIE_PERSISTENT_DSN` for the destination, one env per source).
- Rows land under key `apple:<id>` for their owner. The destination payload is a JSON envelope
  `{"chat_id": ..., "payload_b64": ...}`: the original bytea byte-for-byte in base64, with the old
  `chat_id` inside it, so nothing the row carried is dropped. Re-runs are idempotent upserts.
- Only the `memory` table is read; `health_samples` and everything else in `apple-db` is untouched
  (slice 3). After writing, every row is read back and decoded — the run passes only when each
  destination payload decodes to exactly the source `chat_id` and payload, with counts matching.
  `--dry-run` counts source rows without opening the destination.
- Operator steps after a verified run (not done): back up
  `/volume1/Docker/qwen-telegram/data/postgres` if unsure, then stop `apple-db` and remove its
  stack. Stopping it before a verified migration loses Noah's only copy of the memory row.

## Slice 3a (landed in code)

The ingest path airlie owns, replacing `apple-bridge`'s write side:

- `src/airlie/persistent/api.py` — mounted by `create_app` (store opened from `persistent:`,
  injectable in tests, closed at shutdown; routes answer 503 while `persistent:` is off).
  `POST /v1/airlie/health/samples?export_id=…` stores the raw body as opaque bytea under
  `health:<export_id>` for the authenticated person (re-ingesting an export id replaces it);
  `GET /v1/airlie/health/samples` lists that person's export ids. The owner always comes from
  the principal, never the body; the shared admin key is refused (403) — health belongs to a
  person. Store calls run via `asyncio.to_thread`.
- Decision recorded: `health_samples` stays opaque bytea behind the `memory` key/value seam,
  not typed tables — the store is not a health database, and no query shape has been asked for
  yet. A typed shape can come later without changing ingest.
- Web binding: an ingest records `bind("web", user_id, user_id)` beside the Telegram row, and
  `GET /v1/airlie/persistent/identity` resolves it — two channels, one owner-keyed store, no
  second store. Naming is still unsettled (dots / muse / duets); `persistent` stays the code name.

## Slice 3b (landed in code; live proof pending)

`scripts/ingest_health.py` — the client that pushes an Apple Health export file into the ingest
endpoint: the file's bytes go as-is (unparsed) with a per-person bearer from the environment
(`--token-env`, never the admin key), keyed by an explicit `--export-id`. One file per call;
re-running the same id replaces the copy. The old bridge's iCloud read side (`APPLE_*` /
`ECFF_*` / `ICLOUD_*` secrets, stack Env only) is not replicated — the export file is the
handoff point, and the script's unparsed-byte stance keeps that true.

Still open: proving the client live against a deployed `persistent:` serve, stopping
`apple-bridge` once it does, and the name (dots / muse / duets — an operator's pick, not an
engineer's guess; `persistent` stays the code name until then).

## Invariants

- Persistence belongs to airlie (serve); adapters are transports. A second interface must add a
  `channel` value, never a new store.
- One Postgres database, row-level owner isolation. No per-person databases, no shared admin
  credentials in adapters.
- DSNs and passwords live in the environment / stack Env only; `airlie config show` never prints
  them. The store refuses to open when enabled with no DSN anywhere.
- The deploy script never rewrites a non-airlie image line.
