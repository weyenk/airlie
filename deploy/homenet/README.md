# airlie on homenet (the only prod environment)

This directory is the deploy scaffold for running airlie on the homenet NAS as a Portainer stack:
`airlie serve` and the two Telegram adapters on one digest-pinned image, plus a `companion` Postgres
for the companion store. It is the **apply** side of the update-channel runbook
([`docs/wiki/ops/deploying.md`](../../docs/wiki/ops/deploying.md)): airlie itself never pulls or
restarts its own runtime — a human or CI runs `scripts/deploy_prod.py` against the stack.

## What is here

| File | What it is |
| --- | --- |
| `docker-compose.yml` | the Portainer stack: an `airlie` service and the two Telegram adapter services on one digest-pinned image, a `companion` Postgres on `pgvector/pgvector:pg16`, state volumes (the second adapter gets its own), a health check on serve |
| `airlie.yaml` | the config all three airlie containers read (mounted at `/etc/airlie/airlie.yaml`) |
| `../../scripts/deploy_prod.py` | the deploy script: pull → swap → recreate → health-check → rollback |
| `../../.github/workflows/deploy-prod.yml` | the prod-only CI deploy, run after the pipeline's release job |
| [`../integrations/telegram.md`](../../docs/integrations/telegram.md) | the adapter's own guide: linking people, what the bot answers, voice notes |

The image itself is built by the pipeline's `release` job (`.github/workflows/pipeline.yml`) from
`ops/release/Containerfile`, gated on the `release_image` repository variable. That job does a
two-push digest bake and publishes `release.json` as a GitHub Release asset; `deploy-prod.yml`
reads `image.pull_digest` from it and deploys that digest.

## One-time setup on the NAS

1. **Register the stack in Portainer** as a standalone stack. Portainer creates the stack's project
   directory under its app data — on homenet, `/volume1/Docker/PortainerCE/data/compose/<stack-id>/`
   (prod is stack `16`). That directory is the stack directory: it is where
   `scripts/deploy_prod.py` looks for `docker-compose.yml` by default, and `--stack-dir` overrides
   it for any other box or stack. The old hand-made `/volume1/Docker/airlie/` is no longer the
   stack directory — on the prod box it survives as the config and state directories the running
   stack mounts.
2. **Put the stack's files in that directory**: `docker-compose.yml` and `airlie.yaml`, **and a copy
   of the release's `prompts/` directory beside them** — the wheel carries neither config nor
   prompts, both services bind-mount `./prompts`, and config load refuses a role whose prompt file
   is missing. Also create `airlie.local.yaml` beside them: both services bind-mount it read-only,
   and config load deep-merges it over `airlie.yaml`. It carries the per-box values that never go
   in git — today, `companion.embeddings.base_url`, the engine's LAN address. Create it before the
   first `up`; if it is missing, Docker bind-mounts the path as a directory and the loader skips
   it, so the override simply is not there. Without Portainer, load the stack with
   `docker compose up -d` from a host shell instead — any directory works, and `--stack-dir` points
   the deploy script at it.
3. **Set the stack Env entries** in Portainer. Portainer CE writes them to `stack.env` beside the
   stack's compose file but does **not** inject them into the container, so the compose body reads
   them with `env_file: [stack.env]` — measured on this box 2026-12-21, a stack without that line
   came up holding only the variables declared under `environment:`:
   - `AIRLIE_WORKFLOW_BASE_URL` — the engine's OpenAI-compatible `/v1` URL. The container sits on a
     plain Docker bridge and is **not** Tailscale-aware, so this must be a **LAN address**
     (e.g. `http://192.168.4.34:8000/v1`), not a MagicDNS or tailnet name.
   - `AIRLIE_WORKFLOW_API_KEY` — the engine's Bearer key, if it requires one.
   - `AIRLIE_SERVE_API_KEY` — the serve API key. Serve refuses to start on a routable bind
     (`--host 0.0.0.0`) without a key it will accept.
   - `PORTAINER_API_KEY` — a Portainer API token. Repository chats use `boxes.backend: docker` and
     ask Portainer to create the containers; the airlie container has no Docker socket.
   - `AIRLIE_TELEGRAM_BOT_TOKEN` — the first adapter's bot token, and it has to be **a bot of airlie's own**.
     Telegram lets one bot be polled by one client: a second long-poller on a token some other channel
     already uses gets a 409 and the updates split between them, so each half of the conversation
     answers only what the other missed. Create one at @BotFather and add it to whatever chats it should
     serve.
   - `AIRLIE_ASHLEY_TELEGRAM_BOT_TOKEN` — the second adapter's bot token: another bot of airlie's own,
     a different one from the entry above. Two pollers on one token is not a thing Telegram allows, so
     the two adapters must never share a token.
   - `AIRLIE_TELEGRAM_AUDIO_API_KEY` — only if the transcription engine needs a key; one on the LAN
     usually does not. Leave it unset to mean "none".
   - `AIRLIE_COMPANION_PASSWORD` — the companion Postgres's password. Required, on purpose: a
     default password in git would be the key to every person's memory. It applies **only on the
     first initialization** of the `companion-state` volume — changing it later does not change the
     database's password (same for `AIRLIE_COMPANION_USER` / `AIRLIE_COMPANION_DB`, which default
     to `airlie` / `airlie_companion`: an existing volume keeps what it was first created with). To
     rotate: `docker exec airlie-companion psql -U airlie -c "ALTER USER airlie PASSWORD '<new>'"`
     and update `AIRLIE_COMPANION_DSN` to match — or drop the volume, which loses every owner's
     memories. Generate it alphanumeric (`openssl rand -hex 32`) so the same raw value pastes safely
     into the DSN below.
   - `AIRLIE_COMPANION_DSN` —
     `postgresql://airlie:<password>@companion:5432/airlie_companion`. The password in the URI must
     be percent-encoded if it contains URI-special characters — a raw `@`, `/` or `%` makes libpq
     misparse the host; an alphanumeric password pastes as-is. Unset or empty with
     `companion.enabled: true` is a startup error for whatever opens the store. The stack reads it
     from `stack.env` through `env_file`; there is deliberately **no** `${AIRLIE_COMPANION_DSN}`
     passthrough under `environment:` — compose would interpolate that blank when `.env` lacks the
     variable, and `environment` overrides `env_file`, blanking the real DSN.

   **Keep a `.env` beside the compose file with the same entries** (`chmod 600`).
   `scripts/deploy_prod.py` runs `docker compose` over SSH in the stack's directory, and compose
   interpolates `${VAR}` from `.env` and the shell — never from Portainer's `stack.env`: a variable
   set only in Portainer is blank in every container the script recreates. Portainer's own copy is
   `stack.env`, which the compose body reads through `env_file`. `AIRLIE_COMPANION_DSN` is the one
   entry that needs no `.env` copy: with no passthrough to interpolate, `stack.env` reaches the
   container whatever `.env` holds.

   The two `AIRLIE_WORKFLOW_*` entries are needed by the adapter containers too, even though they never
   call the engine: all three airlie containers load the same `airlie.yaml`, and an unexpanded `${VAR}`
   in an engine's `base_url` is a load error, not a warning.

   Voice notes ship switched off: `telegram.audio.provider` and `base_url` are empty in `airlie.yaml`,
   so the bot tells a sender they are not configured. Turning them on means pointing it at your
   transcription engine **on the box** — that endpoint does not belong in this file any more than the
   chat engine's URL does, which is why that one arrives from the environment. Same LAN-address rule,
   same `/v1` root: see
   [`../integrations/telegram.md`](../../docs/integrations/telegram.md) §Voice notes.
4. **Mount the GitHub App private key** at the path `story.github_app.key_file` names (default
   `~/.config/airlie/github-app.pem` inside the container). Repository chats mirror code through the
   App's installation token into `state_dir/chat/mirrors`; without the key (or a local checkout under
   `story.repos_root`) every turn answers 422. The compose stack bind-mounts `./serve-home` to
   `/home/airlie/.config/airlie` for this.
5. **Log in to GHCR** so the box can pull the private image:
   `docker login ghcr.io` with a read-only PAT scoped to the `airlie` package.
6. **Link each person** who may use the bot. Put their Telegram account id and their airlie user id in
   `airlie.yaml`'s `telegram.users`, then mint a one-time code and have them spend it in the chat. The
   adapter keeps a credential per person, so every turn runs as them — their agents, squads and chats —
   never as the admin who minted the code.

   ```sh
   # on the NAS: who is who, then a single-use code (it expires in 24h)
   curl -s http://127.0.0.1:18090/v1/auth/users \
     -H "Authorization: Bearer $AIRLIE_SERVE_API_KEY"
   curl -sX POST http://127.0.0.1:18090/v1/auth/telegram/links \
     -H "Authorization: Bearer $AIRLIE_SERVE_API_KEY" \
     -H 'Content-Type: application/json' -d '{"user_id":"<that id>"}'
   ```

   The adapter reads `telegram.users` once, at startup, so restart it after every edit:
   `docker restart airlie-telegram`. Until then `/link` answers that the account is not in
   `telegram.users`.

   Then, in the Telegram chat with the new bot: `/link <code>`. The credential lives in
   `telegram.sqlite` in the state volume, so it survives every redeploy, and a move to a different bot
   too — it is kept by Telegram account, not by bot. Clear that volume and people link again.

## Deploying a release

The image tag is pinned by digest, and `scripts/deploy_prod.py` is the only writer of those lines.

```sh
# From a checkout, after the pipeline's release job has published the image:
python3 scripts/deploy_prod.py --digest sha256:<pull-digest> --host homenet

# Or let CI do it: merge to main with release_image on, and deploy-prod.yml runs the same script.
```

The script pulls the digest, points the three airlie `image:` lines in the compose file at it, recreates
companion, recreates serve and checks its `/health`, then recreates the two adapters. The `companion`
service's `pgvector/pgvector:pg16` line is outside the script's scope — it never takes a release
digest, and it is edited by hand when the database itself changes (the pgvector swap, 2026-12-29). Before
recreating anything, the script verifies that all three airlie lines name the new reference: on a box whose
image lines it does not recognise (a handbuild, a quoted value, a foreign registry) the deploy fails
loudly instead of printing ok while the box runs the previous release. When serve does not come up —
unhealthy, or a command on the way failed — it rolls back to the airlie digest the file named before
and recreates all three on that.

All three airlie services take the same digest, because serve and the adapters are the same wheel: a stack
running a new serve beside a stale adapter has shipped half a release. That also means the stack
directory's `docker-compose.yml` must define all four services: the script refuses, before it changes
anything, when one is missing.

**On a box that already runs airlie, add the Telegram adapter services and `companion` to its compose
file; do not replace the file.** This one keeps state in the named volume `airlie-state` and reads
`./airlie.yaml`. A stack that bind-mounts other paths would come up on an empty volume, with its
accounts, threads and board out of sight. Give each new airlie-image service the same config, prompts
and state mounts that box's `airlie` service has — except the second adapter, which gets a state volume
of its own: two adapters sharing one state root would write the same `telegram.sqlite` file name over
each other's store; `companion` brings its own volume. A box whose
airlie image lines name a handbuild (no `ghcr.io/weyenk/airlie` prefix) is refused too: the script
can neither rewrite nor roll back to a reference it does not recognise — point those lines at a
registry reference first.

The adapters hold no port, so there is no `/health` to poll for them. The script watches
`airlie-telegram` and `airlie-telegram-ashley` for a few seconds, says whether each stayed up without
restarting, and does not gate
the deploy on the answer: a release is judged on serve
answering `/health`, and rolling a healthy serve back because the bots are down would trade a working
product for a working bot. When a line reports one down: `docker logs airlie-telegram` (or
`airlie-telegram-ashley`) on the NAS.

**Pin the pull digest** (`release.json`'s `image.pull_digest`), never `image.digest`. The first is
the registry digest of the tag operators pull; the second is the pre-bake build's digest, which the
container cannot report — pinning it deploys an image that reads `unknown` forever.

## Single-writer invariant

The SQLite stores use WAL and one database file, so **only one version may hold the state volume at
a time**. `docker compose up -d` recreates the container (kills the old before the new starts), which
is why the deploy script uses it rather than a rolling update. Never run two copies against
`airlie-state`.

Two services do share that volume, and that is a different thing: each writes its own files inside it —
serve the threads, board, auth and chat stores, the first adapter `telegram.sqlite` — so neither opens a
database the other holds. What must never run twice is two copies of the *same* service. The second
adapter does not share it: it keeps its own `telegram.sqlite` in a volume of its own, so the two bots
never write the same file name over each other's store.

## Reach

AdGuard rewrites `airlie.home.arpa` → Caddy → `127.0.0.1:18090` → the container's `8090`. Caddy owns
TLS; this file publishes a fixed host port and nothing else. There is no public DNS for
`*.home.arpa`, so nothing here is exposed to the internet.

The Telegram services are not reachable at all, which is why they need no port, no Caddy route and no
certificate: each long-polls `api.telegram.org` outbound. Making one take a webhook instead
(`telegram.public_url`) is what would require all three.