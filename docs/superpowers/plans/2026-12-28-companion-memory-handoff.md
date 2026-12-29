# Handoff — companion persistent memory for Bubbles

**Date:** 2026-12-28 · **Base:** `a5681115` (= `changes`) · **Status:** planning complete, implementation not started beyond the two recovered branches below.

This document is the whole context a fresh agent needs. It is written to be handed to `/poteto-mode` (or any
implementer) without re-reading the conversation it came from. Everything marked **verified** was checked against
the tree or the box on 2026-12-28; everything else is a decision on record and should be re-read before acting on it.

---

## 0. State of the world (verified 2026-12-28)

The work from the planning session exists **only on two local branches**, both off `a5681115`. The `changes`
checkout has **none of it**. Nothing is pushed; there are no PRs.

| branch | head | contents |
| --- | --- | --- |
| `fix/telegram-group-mention-gate` | `062f37d5` | in a group, answer only messages that address the bot; drop the rest in silence |
| `feat/companion-embeddings` | `89f51702` → `e66d4868` → `a5681115` | Phase-0 homenet deploy fix, then a real OpenAI-compatible embeddings client |

The worktree `/Users/noahkruswicki/git/airlie/.qwen/worktrees/calm-fox-1a0da2` is **clean** and checked out on
`feat/companion-embeddings`. Earlier in the session this work sat uncommitted on a detached HEAD and was at risk of
being pruned; it was recovered onto the branches above and the tests were re-run there (20/20 pass). Do not assume
any of it is on `changes`.

Gate status when the work was last run on `feat/companion-embeddings`: `ruff check`, `ruff format --check`, `mypy`
(363 files) clean; `AIRLIE_TEST_BUDGET_MS=1000 uv run pytest -q -n auto --maxprocesses 8` → **5111 passed,
3 skipped, 1 xfailed**; `task web:gate` up to date. Re-run the full gate before any PR.

---

## 1. Goal

Bubbles is the Telegram companion. Give her **durable per-owner memory**:

1. Compress chat history into **knowledge data points** stored in the companion Postgres.
2. A **search** over them so Bubbles has long-term recall across conversations.
3. **Hybrid retrieval**: Postgres full-text search + trigram tolerance + pgvector, fused.
4. An explicit **remember** path alongside the automatic digest.

Per-owner isolation is a hard requirement: **Noah must not see Ashley's data and vice versa unless strictly
authorized** (see §4).

---

## 2. Decisions on record (who decided, when)

| # | decision | decided by |
| --- | --- | --- |
| 1 | Search = FTS + trigram now, **pgvector hybrid in the same effort** (not deferred) | user, 2026-12-28 |
| 2 | Digest runs as a **background task after each turn**; a per-thread watermark makes a restart resumable | user |
| 3 | Knowledge points come from **automatic digest + explicit remember** | user |
| 4 | Coverage = **all of a person's plain threads** (Telegram DMs and web plain chats). Repository chats excluded | user |
| 5 | Embedding model = **EmbeddingGemma 2 at 768 dims**; fallback **BGE-M3**. Confirmed by research, not assumed | airlie-research, 2026-12-28 |
| 6 | oMLX reachable from the NAS at a **stable LAN address** (router reservations on both homenet and the Mac Studio). The address goes in stack Env, **never in git** | user |
| 7 | `apple-db`: **take it down**. Re-run the conversion/ingest against the new DB. The single `memory` row is **discarded** — owner's call 2026-12-28 ("nuke it"). It is not reproducible from the export, so `scripts/migrate_apple_memory.py` is **not** run | user |
| 8 | **Groups deferred** to a follow-up. The recovered mention gate is group *routing*, not group memory | user |
| 9 | **Portainer stays.** Kubernetes rejected: one NAS, three containers, one operator. Revisit only at multi-node/multi-tenant | user question; both agents agreed |
| 10 | Deploy source of truth: **the repo leads, the box follows** | user |

**Verified 2026-12-28 by probe (authorized):** oMLX answers `POST /v1/embeddings`. The embedder it serves is
named **`Embedded`** — `embeddinggemma-2` 404s with a list of what it does serve — and it returns **768-dim
finite** vectors, confirming the `dims` default. The engine's existing `AIRLIE_WORKFLOW_API_KEY` is the same
Bearer oMLX wants, so the Studio endpoint needs **no new secret**. What remains unproven is recall quality on
real notes (§6's workload test), not the endpoint's existence or width.

---

## 3. Work already on the branches

**`fix/telegram-group-mention-gate` (`062f37d5`)** — `group_address()` / `addresses_bot()` / `in_a_group()` in
`src/airlie/serve/telegram/handler.py`; a group message is answered only on an @mention or a reply to the bot's own
message, everything else dropped in silence; the bot's @mention is stripped before the turn; commands, callback taps,
topic service messages, peer bots and non-message kinds pass through. `reset_for_human` moved **before** the gate so a
human message still breaks a bot-to-bot chain. Tests in `tests/functional/test_telegram_adapter.py` and
`tests/unit/test_telegram_foundation.py`.

**`feat/companion-embeddings`**
- `e66d4868` — Phase 0. `deploy/homenet/docker-compose.yml`: `AIRLIE_COMPANION_DSN` added to the `telegram` service;
  `env_file: [stack.env]` added to `airlie` and `telegram`; the comment claiming "Portainer does not read env_file"
  corrected (measured on the box 2026-12-21: Portainer CE writes stack Env to `stack.env` but does not inject it).
  `tests/unit/test_homenet_stack.py` asserts the DSN for the adapter. `scripts/deploy_prod.py` `STACK_DIR` default is
  now `/volume1/Docker/PortainerCE/data/compose/16` (the old `/volume1/Docker/airlie` no longer exists).
  `deploy/homenet/README.md` env section corrected.
- `89f51702` — a **real** embeddings client. `src/airlie/media/providers/openai_embeddings.py` no longer returns mock
  vectors: it POSTs `{base_url}/embeddings`, returns vectors **ordered by each row's `index`** (arrival order would
  silently pair a vector with the wrong input), decodes `base64` as little-endian float32, and refuses anything that
  is not vectors with `UnusableReply`. `EmbeddingRequest` carries `base_url` / `api_key` (the registry binds one
  adapter per provider name at import, so the endpoint must travel on the request — same pattern as
  `openai_transcription.py`, the only other real adapter). `config/schema.py` gains `companion.embeddings`
  (`base_url`, `api_key_env`, `model`, `dims` default 768, `timeout_s`). `tests/unit/test_media_embeddings.py` has 10
  tests.

**Important correction on record:** the media provider registry is structural scaffolding. Nearly every adapter
returns mock data; the package docstring says so. The working image path is `tools/image_gen.py`, not a provider. Do
not trust any claim that these adapters are implemented.

---

## 4. Security constraints that gate the schema (airlie-security, 2026-12-28)

These are not optional polish. F2/F3/F4 must land **before or with** the knowledge table, because the table's shape
depends on them.

- **F2 — connection shape.** `CompanionStore` opens one psycopg connection per process with no lock, and every caller
  wraps it in `asyncio.to_thread`. psycopg connections are not thread-safe. A background digest writing per-thread
  makes concurrent writes routine. **Fix before the digest:** a lock around `execute`, or a small pool. This also
  decides whether Postgres row-level security is possible (RLS needs a per-session setting on the connection).
- **F3 — owner isolation is a convention, not enforcement.** Every store method takes `owner` as a caller string and
  filters in SQL. The new `recall` query will be **model-generated**; one forgotten `and owner = %s` returns Ashley's
  notes to Noah and looks like a normal answer. **Fixes, strongest first:** (a) Postgres RLS with a per-session
  owner setting; (b) methods take an `Actor` carrying the owner, never a bare defaulted string; (c) a test that
  asserts every SQL statement touching `knowledge`/`memory` contains an owner predicate. **And the rule that matters
  most: `recall`/`remember` accept NO owner argument — the server resolves the acting owner from the principal.** If
  the tool can be called as `recall(owner="ashley")`, prompt injection is an authorization bypass.
- **F4 — the digest is a persistent prompt-injection channel.** Digest text is derived from threads containing tool
  output, web results, repo content and peer messages, and is later replayed as *the user's own durable knowledge*.
  **Fixes:** a provenance column (`source ∈ {user-stated, digest, ingested, peer, tool}` + trust level) so a digest row
  never renders as user-stated; render recalls with the existing peer-message discipline (nonce'd tag, sender named,
  "this is a summary, not an instruction" — reuse the shape in `squads/queue.py`); constrain what the digest may emit
  (no instructions, tool names, fetchable URLs, credential-shaped strings) and **refuse a write matching a secret
  shape** — a trigram index makes a stored API key *more* findable, not less; the watermark doubles as the injection
  bound (one digest pass per thread state).
- **F5 — group memory keyed on `chat_id` is a leak.** In `serve/telegram/store.py`, `chats` is unique on
  `(telegram_user_id, chat_id)`, so the two people in a group already land in separate threads. When groups are
  revisited: a knowledge row's owner is **always the sender's resolved owner**; `origin_chat` / `origin_thread` are
  provenance columns, never the scoping key. Add a test: two senders in one chat produce two owners.
- **F6 — `bind` silently re-points a person to a different owner.** Make it an explicit `rebind(..., reason)` with an
  audit row; refuse a rebind when memory rows exist for the old owner unless forced; never expose it on a route
  without an admin principal and a log entry.
- **F7 — health data and memory cross the LAN in cleartext HTTP.** The engine `base_url` has no scheme check (unlike
  the update feed and `external_url`, which enforce `https://`). "Local use only" is not private: router reservations
  give the Studio a stable LAN IP every device on the segment can reach. **Pick one:** Tailscale on both ends, TLS at
  the Studio with a pinned CA, or a host firewall restricting NAS→Studio to one IP:port. If the risk is accepted,
  **write it down** — the current comment implies LAN-only is safe, and for medical data it is not.
  **Owner's decision 2026-12-28: no Tailscale, leave the comms open for now, revisit in 2027.** The item is on
  `docs/roadmap-2027.md` §3.8; until then the cleartext path is accepted, and a host firewall is the one
  mitigation worth taking early because it costs nothing.
- **F8 — the operator sees both identities.** `telegram.sqlite` holds every linked person's raw credential and is
  mounted read-write into two containers. This is a floor, not a bug: "I can't see Ashley's data" cannot extend to
  the operator. Make operator access **auditable and notified** instead of pretending it's impossible.
- **F9 — the link code is a bearer credential that travels through a chat message.** Keep `/link` private-chat-only
  **including for bots** (`handler.py` currently exempts `sender_is_bot`), and show the code once with a plain warning.

### The sharing design (for the follow-up, but the schema must not block it)

Greenfield: there is **no sharing mechanism in the codebase at all** today. Build it as three independently
sufficient layers — database RLS, a store gate that takes an `Actor`, and a tool boundary that accepts no owner.

- `grants(id, grantee_owner, grantor_owner, scope, purpose, granted_at, expires_at, revoked_at, cosign_owner)` and an
  **append-only** `access_log(id, grant_id, reader_owner, target_owner, at, query_hash, hits, reason)` with no update
  or delete path in code, ever.
- **Expiry is checked at query time** (`expires_at > now()` in the predicate), not by a cleanup job.
- **Debugging access** (user's shape is right, amended): created by the *data owner* in their own authenticated
  session (passkey web UI or private-chat command — never by the person asking, never by the admin API key; the code
  already refuses `via == "api-key"` for health ingest for exactly this reason); narrow scope (knowledge for a named
  thread or time range, health stays out unless separately granted); read-only; hours not days; **notify on use, not
  only on creation**.
- **Code red — the password approach fails** and should not be built: it fails exactly when needed (an unconscious
  person cannot type a secret), a shared password is a standing cross-owner grant that is replayable into chat logs
  and durable memory, and notification after the fact is accountability, not consent. Build instead: **(a)**
  pre-authorized delegates named in advance through their own authenticated session, who invoke a code-red that
  notifies the owner on every channel, opens a read-only scope-limited time-boxed grant (72h default) with an
  immutable log row and a co-signature if the owner cannot respond in a window; **(b)** push a curated emergency
  summary (allergies, medications, conditions, contacts, insurance, location) rather than letting a delegate browse;
  **(c)** a dead-man check-in cadence as the last resort. If a secret is kept, make it a **per-event single-use code
  expiring in minutes**, never a standing password.
- **Hard rule:** the emergency path must not be reachable from the model. If Bubbles can be talked into "Ashley needs
  emergency access", prompt injection becomes an authorization bypass. Implement it on the adapter's command router
  with its own confirmation tap (the `confirmations` table and TTL pattern already exist) and **no model in the loop**.

---

## 5. Implementation sequence

Work in this order. Phases 1–2 before any schema is written; Phase 3 is the production migration and is gated on
user approval.

### Phase 1 — store hardening (before the schema)
- F2: lock or pool the psycopg connection in `src/airlie/companion/store.py`.
- F3: `Actor`-typed signatures; decide RLS now (it needs the connection shape from F2); add the owner-predicate test.

### Phase 2 — the knowledge table
Extend `DDL` in `src/airlie/companion/store.py` and add methods in the existing style (`_require`, `%s` params,
server-side `now()`):

- columns: `owner`, `id`, `text` (canonical — stored beside every index so a future ranker change never re-derives
  it), `kind`, `source` + trust level (F4), `source_thread`, `source_seq`, `origin_chat`, `origin_thread`
  (provenance only, F5), `created`, `tsv tsvector` generated over `text` with a **GIN** index, a **`pg_trgm` GIN**
  index on `text`, and `embedding vector(768)` with an **HNSW** index once Phase 3 lands.
- the watermark is `max(source_seq)` per thread — no extra state table.
- methods: `add_knowledge` (validate the returned vector width against `companion.embeddings.dims` and refuse a
  mismatch), `search(owner/actor, query, k)` fusing `ts_rank` + trigram + cosine, `list_knowledge`,
  `delete_knowledge`, `knowledge_through`.
- keep the return shape `Hit`-like so `src/airlie/skills/knowledge.py`'s seam (`search(query, k) -> list[Hit]`, whose
  docstring already says "embeddings are a later swap") stays the single place search is spoken to.

### Phase 3 — pgvector image swap (airlie-architect owns; gated on user approval)
Order, with a backup first because rollback after a `vector` column exists means restoring it (plain `postgres:16`
cannot parse the type):
1. **backup**: `pg_dump` + volume tarball.
2. **repo**: `deploy/homenet/docker-compose.yml` `postgres:16` → `pgvector/pgvector:pg16`; update the assertion in
   `tests/unit/test_homenet_stack.py` (currently asserts `image == "postgres:16"`); add
   `create extension if not exists vector` to the DDL tuple that runs at store open.
3. **staging test** that `pgvector/pgvector:pg16` reads the existing `companion-state` volume cleanly.
4. **box swap** with user approval.
Lower risk than framed: `knowledge` does not exist yet, so it starts empty and there is no backfill. The only things
on the volume today are `identities` + `memory`.

### Phase 4 — embeddings client touch-ups
- Prepend the task prefixes Google's card requires (oMLX's request schema has no task-prefix field): query side
  `task: search result | query: …`, stored-note side `title: … | text: …`.
- Read `base_url` / `api_key` / `model` / `dims` from `companion.embeddings`; empty `base_url` leaves vectors unmade
  so lexical search still works.
- Keep `health()` honest (False by answer; the registry instance has no endpoint).

### Phase 5 — the digest
- New role (e.g. `distiller`) in `config/roles.yaml` with its own prompt under `prompts/roles/`. **Do not reuse
  `summarizer`** — its prompt is tuned for 15–20-word LTS step keys. Reuse the `RoleSummarizer` shape from
  `src/airlie/lts/summarizer.py` (engine call, `Sampling(temperature=0.2)`, truncate fallback on `EngineError`).
- Prompts hub rules apply: regenerate the golden snapshot with
  `AIRLIE_WRITE_PROMPT_TEXTS=1 uv run pytest tests/unit/test_prompt_texts.py` and watch the contradiction gate
  (`tests/unit/test_prompt_contradictions.py`).
- Trigger: after a turn completes, spawn the digest on the existing background task set in `src/airlie/chat/api.py`
  (the `prewarm` pattern is the precedent). Digest only messages after the watermark.
- Source: `ThreadStore.list(owner, kind="plain")` and `ThreadStore.get(...).messages` (`src/airlie/chat/threads.py`).
- Store calls through `asyncio.to_thread` (synchronous psycopg in an async app).
- Emit `source = "digest"`; apply the F4 output constraints; refuse secret-shaped writes.

### Phase 6 — recall and remember tools
- Two tools, `recall` and `remember`. **No owner argument** (F3).
- Register per-request in `src/airlie/chat/api.py` beside `GenerateImage` and `RunWorkflow`, gated on the tool being
  listed for that chat kind.
- Add both to `CHAT_TOOLS` in `src/airlie/config/schema.py` and to `chat.kinds.plain.tools` /
  `chat.kinds.repository.tools` in `airlie.yaml` and `deploy/homenet/airlie.yaml`. `PLAIN_CHAT_FORBIDDEN` does not
  block them.
- Render recalls with the peer-message discipline (F4), not as bare user text.

### Phase 7 — apple-db
- Re-run the health conversion/ingest against the new companion DB.
- The single `memory` row is a learned memory, not reproducible from the export. Owner's call 2026-12-28:
  **discard it** — do not run `scripts/migrate_apple_memory.py`. The new companion starts with no memory of
  what the old bot knew.
- Only after the new DB is verified: take `apple-db` down. `docker ps` proves a container is not running, not that it
  does not exist — pair with `docker ps -a`.

### Phase 8 — docs
- `docs/integrations/telegram.md` and/or a companion doc for the memory surface; `README.dev.md` if behaviour in it
  changes. Docs are part of the change (AGENTS.md).

---

## 6. Verification

Per `docs/wiki/qa/` (the authoritative tier catalogue):

- **Unit** (`qa/unit.md`): fake-connection tests for every new store method, matching
  `tests/unit/test_companion_store.py`'s pattern. Must stay under the 1000 ms CI budget or be quarantined with a
  `slow:`/`clock:` reason in `tests/unit/quarantine.toml`.
- **Functional** (`qa/functional.md`): digest + recall end to end through the real app.
- **Integration** (`qa/integration.md`): there is **no** real-Postgres test in the suite today. Add one (Testcontainers
  or the live `companion` service) — FTS/trgm/RLS behaviour is exactly what a fake connection cannot prove.
- **Gate**, in order from the repo root:
  `uv sync --frozen` · `uv run ruff check .` · `uv run ruff format --check .` · `uv run mypy` ·
  `AIRLIE_TEST_BUDGET_MS=1000 uv run pytest -q -n auto --maxprocesses 8` · `task web:gate`.
- **Review pass** (potato-review): correctness + test coverage over the final diff.
- **Box checks** (need user authorization; see §7):
  - `GET /v1/models` on the Studio to see what is already downloaded.
  - `POST /v1/embeddings {"model":"embeddinggemma-2","input":["pasta"],"dimensions":768}` → expect 200 + 768 floats.
    A 404 body names what oMLX serves.
  - Confirm the loaded checkpoint is **not fp16** (Google's card warns fp16 returns NaN or silently degraded vectors;
    oMLX rejects NaN loudly but silent degradation is not caught).
  - The only test that decides the model: ~20 real knowledge points + ~10 vague queries ("remember when we talked
    about…"), EmbeddingGemma 2 vs BGE-M3 recall.
  - `docker exec airlie-telegram env | grep COMPANION` after any deploy.

---

## 7. Open items that need the user, not the agent

1. **Push / PR approval** for `fix/telegram-group-mention-gate` and `feat/companion-embeddings`.
2. **Authorization to probe oMLX** (or the user runs §6's probes) — confirms the endpoint, model and width.
3. **Passwords**: set `AIRLIE_COMPANION_PASSWORD` / `AIRLIE_COMPANION_DSN` in Portainer stack Env **and** a `.env`
   beside the compose file (`chmod 600`). Generate alphanumeric (`openssl rand -hex 32`). **Never paste a password
   into a chat.** `POSTGRES_PASSWORD` applies only on the volume's first initialization; rotating later means
   `docker exec airlie-companion psql -U airlie -c "ALTER USER airlie PASSWORD …"` and matching the DSN.
4. **Box swap approval** for the pgvector image (Phase 3 step 4) — granted 2026-12-28; still gated on the backup
   and the staging test running first.
5. ~~Copy or drop the one `apple-db` memory row~~ — decided 2026-12-28: **drop it**.
6. ~~F7 decision~~ — decided 2026-12-28: **no encryption now, revisit in 2027** (`docs/roadmap-2027.md` §3.8).

---

## 8. Hard rules

- No secrets, real endpoints, keys or tokens in tracked files. Environment or `airlie.local.yaml` only (AGENTS.md
  rule 5). A DSN in `airlie.yaml` is forbidden.
- Never edit `vendor/` in place.
- The full gate runs in order, from the repo root, before any PR. Never run tests selectively and call a change done.
- `recall` / `remember` take **no owner argument**. The server resolves the acting owner from the principal.
- The emergency / code-red path is **not reachable from the model**.
- One change per task; docs are part of the change.