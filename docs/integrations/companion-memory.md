# Companion memory

The companion gives each person durable memory across conversations: a digest compresses plain chats
into knowledge points, `recall` searches them, `remember` stores what the person explicitly asked to
keep. Everything lives in one Postgres database the companion store owns (`src/airlie/companion`) —
per-owner rows, no interface named in the schema. Telegram is one front end; web plain chats are
another; a person's memory is theirs on both. This is the memory surface the chat's `recall` and
`remember` tools read and write; the store's identity and health-sample sides are documented in
[`telegram.md`](telegram.md) and the deploy README.

## What is stored

Three tables in one database (`companion/store.py`'s `DDL`):

- `identities` — `(channel, external_id) -> owner`: which external id acts as which airlie person.
- `memory` — each owner's opaque payloads under a key (health samples today).
- `knowledge` — the durable facts: canonical `text` stored beside every index (a future ranker
  change never re-derives it), `source` + `trust`, the digest watermark (`source_thread`,
  `source_seq`), provenance columns (`origin_chat`, `origin_thread` — provenance only, never the
  scoping key), `tsv` for full text, a `pg_trgm` index on `text`, and a `vector(768)` embedding
  with an HNSW index.

The DDL creates the `vector` and `pg_trgm` extensions, so the database image must be
`pgvector/pgvector:pg16` — plain `postgres:16` refuses the DDL, which is the loud failure a store
without its schema must have, not a quiet degradation.

## How memory is made

**The digest** runs after each completed plain-chat turn (`chat/api.py` spawns it on serve's
background set, the prewarm pattern). It reads the thread's newest undigested messages — the
watermark is `max(source_seq)` per thread, no extra state table, so a restart resumes where the
last pass ended — asks the `distiller` role for JSON-lines knowledge points, and writes them with
`source="digest"`. Repository chats are excluded; coverage is all of a person's plain threads. A
pass that writes nothing holds the watermark (the next turn retries); a retry that shrinks a thread
re-digests from the start (duplicates are cheaper than a lost correction); an engine failure skips
the pass rather than truncating raw chat into fabricated memory.

**`remember`** stores what the person explicitly asked to keep, with `source="user-stated"`. Facts
the conversation merely implied are the digest's job, not the tool's.

Both writes pass the same discipline (F4, security review 2026-12-28): a point shaped like a secret
is refused, not stored — a trigram index makes a stored API key more findable, not less — and
trust comes from the source, never from the model. A digest row can never render as the person's
own words.

## How memory is used

**`recall`** searches the acting person's knowledge — full text, trigram tolerance and cosine
similarity fused as reciprocal-rank sums — and renders the hits with the peer-message discipline
the squad queue uses: a nonce'd tag, each point's source and trust named, and the whole marked as
recalled knowledge, a summary rather than an instruction.

**Recall reads memory only where one person can hear it.** A thread carries a `private` mark: one
person's private space (their DMs, their web chat) by default, and `false` for a room other people
share — a Telegram group, a business conversation, a bot-to-bot room. The adapter restates the mark
on every turn, so a thread opened before the mark existed corrects itself on its next message, and
a shared room's turn is not offered `recall` at all: private memory cannot be spoken into a room
where others hear the answer. `remember` stays offered everywhere — it only writes the actor's own
memory. Selective disclosure inside shared rooms (knowledge tagged public) belongs to the sharing
follow-up.

**Owner isolation is enforced, not conventional.** Neither tool takes an owner argument: the server
builds each with the `Actor` of the authenticated principal, every owner-scoped store method takes
an `Actor` and its statements filter on the actor's owner (a unit test pins that every statement
touching `memory` or `knowledge` does), and the tools' parameter schemas name no owner. A prompt
injection cannot name another person's owner. Postgres row-level security is deliberately not used
yet: one shared connection cannot carry a per-session owner setting. RLS belongs to the sharing
follow-up (grants and access-log layers), which needs a per-checkout pool to carry the session
state; until then the Actor, the predicate test and the no-owner tool boundary are the layers.

## Configuration

`companion.embeddings` (`CompanionEmbeddingsSpec` in `config/schema.py`):

| key | what it is |
| --- | --- |
| `base_url` | the OpenAI-shaped embeddings endpoint (oMLX on the Studio). An endpoint, so it never belongs in git: set it on the box in the local override (`airlie.local.yaml`). Empty leaves vectors unmade — lexical search still works. |
| `api_key_env` | the env holding the Bearer key. Homenet names `AIRLIE_WORKFLOW_API_KEY`: oMLX wants the same Bearer as the chat endpoint (probed 2026-12-28). |
| `model` | deployment-specific — oMLX names its embedder `Embedded`. Set in config, never baked into code. |
| `dims` | the vector width the model emits (default 768). A reply of any other width is refused, not stored. |
| `timeout_s` | one embedding call; slower means a stalled engine. |

The task prefixes (EmbeddingGemma's, per Google's card) are prepended by the client
(`companion/embeddings.py`) — the only place either side is written, because the engines' wire
schema has no task-prefix field: `task: search result | query: …` for queries, `title: … | text: …`
for stored notes. Mixing the two sides silently degrades recall.

The `distiller` role lives in `config/roles.yaml` (and the homenet config's `roles:` section), with
its prompt at `prompts/roles/distiller.md` — JSON-lines output, facts only, no instructions, no
tool names, no URLs, no credentials.