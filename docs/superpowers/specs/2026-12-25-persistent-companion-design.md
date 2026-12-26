# The persistent companion — design (slice 1)

Status: slice 1 landed. Name undecided (dots / muse / duets were candidates); the code uses the
neutral `persistent` until a name is chosen.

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

## Slice 2 (next)

Telegram as one consumer of the store:

- Bind/unbind in the adapter goes through `PersistentStore` identities with `channel="telegram"`
  instead of the config-provisioned map, keeping the 0600 SQLite file for per-user credentials and
  turn state only.
- Cutover: stop the `qwen-telegram` stack's bot containers (`apple-bridge`, `qwen-telegram`) once
  the airlie adapter proves live against the new `persistent` service; keep `apple-db` read-only
  until a migration script has copied `memory` rows into the new store (health samples are not
  migrated by default — they need an ingest path, slice 3).

## Slice 3 (later)

Health/Apple ingest as airlie tools or a serve API, replacing `apple-bridge`; web chat binding
(`channel="web"`) proving the interface-agnostic claim. Naming gets settled here or before.

## Invariants

- Persistence belongs to airlie (serve); adapters are transports. A second interface must add a
  `channel` value, never a new store.
- One Postgres database, row-level owner isolation. No per-person databases, no shared admin
  credentials in adapters.
- DSNs and passwords live in the environment / stack Env only; `airlie config show` never prints
  them. The store refuses to open when enabled with no DSN anywhere.
- The deploy script never rewrites a non-airlie image line.
