# airlie on homenet (the only prod environment)

This directory is the deploy scaffold for running `airlie serve` on the homenet NAS as a Portainer
stack. It is the **apply** side of the update-channel runbook
([`docs/wiki/ops/deploying.md`](../../docs/wiki/ops/deploying.md)): airlie itself never pulls or
restarts its own runtime — a human or CI runs `scripts/deploy_prod.py` against the stack.

## What is here

| File | What it is |
| --- | --- |
| `docker-compose.yml` | the Portainer stack: one `airlie` service, digest-pinned image, state volume, health check |
| `airlie.yaml` | the config the container reads (mounted at `/etc/airlie/airlie.yaml`) |
| `../../scripts/deploy_prod.py` | the deploy script: pull → swap → recreate → health-check → rollback |
| `../../.github/workflows/deploy-prod.yml` | the prod-only CI deploy, run after the pipeline's release job |

The image itself is built by the pipeline's `release` job (`.github/workflows/pipeline.yml`) from
`ops/release/Containerfile`, gated on the `release_image` repository variable. That job does a
two-push digest bake and publishes `release.json` as a GitHub Release asset; `deploy-prod.yml`
reads `image.pull_digest` from it and deploys that digest.

## One-time setup on the NAS

1. **Create the stack directory** (already exists if airlie has been running here):
   `/volume1/Docker/airlie/`. Put `docker-compose.yml` and `airlie.yaml` there.
2. **Register the stack in Portainer** as a standalone stack pointing at that directory, or load it
   with `docker compose up -d` from a host shell.
3. **Set the stack Env entries** in Portainer (Portainer does not read `env_file`):
   - `AIRLIE_WORKFLOW_BASE_URL` — the engine's OpenAI-compatible `/v1` URL. The container sits on a
     plain Docker bridge and is **not** Tailscale-aware, so this must be a **LAN address**
     (e.g. `http://192.168.4.34:8000/v1`), not a MagicDNS or tailnet name.
   - `AIRLIE_WORKFLOW_API_KEY` — the engine's Bearer key, if it requires one.
   - `AIRLIE_SERVE_API_KEY` — the serve API key. Serve refuses to start on a routable bind
     (`--host 0.0.0.0`) without a key it will accept.
   - `PORTAINER_API_KEY` — a Portainer API token. Repository chats use `boxes.backend: docker` and
     ask Portainer to create the containers; the airlie container has no Docker socket.
4. **Mount the GitHub App private key** at the path `story.github_app.key_file` names (default
   `~/.config/airlie/github-app.pem` inside the container). Repository chats mirror code through the
   App's installation token into `state_dir/chat/mirrors`; without the key (or a local checkout under
   `story.repos_root`) every turn answers 422. The compose stack bind-mounts `./serve-home` to
   `/home/airlie/.config/airlie` for this.
5. **Log in to GHCR** so the box can pull the private image:
   `docker login ghcr.io` with a read-only PAT scoped to the `airlie` package.

## Deploying a release

The image tag is pinned by digest, and `scripts/deploy_prod.py` is the only writer of that line.

```sh
# From a checkout, after the pipeline's release job has published the image:
python3 scripts/deploy_prod.py --digest sha256:<pull-digest> --host homenet

# Or let CI do it: merge to main with release_image on, and deploy-prod.yml runs the same script.
```

The script pulls the digest, rewrites the compose image line, recreates the container, and checks
`/health`. On failure it rolls back to the digest that was running and recreates again.

**Pin the pull digest** (`release.json`'s `image.pull_digest`), never `image.digest`. The first is
the registry digest of the tag operators pull; the second is the pre-bake build's digest, which the
container cannot report — pinning it deploys an image that reads `unknown` forever.

## Single-writer invariant

The SQLite stores use WAL and one database file, so **only one version may hold the state volume at
a time**. `docker compose up -d` recreates the container (kills the old before the new starts), which
is why the deploy script uses it rather than a rolling update. Never run two copies against
`airlie-state`.

## Reach

AdGuard rewrites `airlie.home.arpa` → Caddy → `127.0.0.1:18090` → the container's `8090`. Caddy owns
TLS; this file publishes a fixed host port and nothing else. There is no public DNS for
`*.home.arpa`, so nothing here is exposed to the internet.