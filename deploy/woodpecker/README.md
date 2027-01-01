# Woodpecker CI for airlie

Woodpecker replaces the custom NAS poller as CI. GitHub is the forge;
the merge to `main` is the only prod gate. No inbound webhook is used:
a small outbound trigger starts Woodpecker manual pipelines.

```
push to a PR branch -> trigger polls GitHub -> manual pipeline on the branch
  -> preview.yml matches (CI_COMMIT_BRANCH != "main")
  -> build airlie-handbuild-<sha8> -> deploy to airlie-preview (:18091)
     -> push <registry>:<sha8> to GHCR (for promotion)
merge to main       -> trigger polls GitHub -> manual pipeline on main
  -> prod.yml matches (CI_COMMIT_BRANCH == "main")
  -> pull <registry>:<sha8> from GHCR (no rebuild)
     -> deploy Portainer stack 16 (:18090)
```

The build-once promotion flow: the image is built once during the PR's
preview pipeline, pushed to GHCR, and then that same image is pulled and
deployed to prod — no rebuild on main. The trigger.py tracks which PR head
SHA was last preview-tested and writes it to a file the prod pipeline reads:
`/state/promote.sha` inside the trigger container (the trigger-state bind
mount), which prod's `pull-and-tag` step mounts read-only at `/promote`.

The branch is the gate, not a variable: the same manual pipeline can be
started by hand from the Woodpecker UI (pick the branch, leave the workflow
on **All**, no variables needed), and a `DEPLOY_TARGET` variable can no
longer spoof a prod deploy from a PR branch. Selecting `preview` on its own
is rejected: its `depends_on: [ci]` is dropped when `ci` is not in the
pipeline, which would skip the gate. `prod` carries no dependency — on main
its pipeline is deploy-only by design (the merge is the gate; the preview
pipeline gated the image), and on a PR branch prod does not match.

## Files

| File | What it is |
| --- | --- |
| `portainer.yml` | The Woodpecker stack body in Portainer (endpoint 3): server + Docker agent + trigger. Secrets enter as stack `Env`; each service loads them via `env_file: stack.env`. |
| `woodpecker.env.example` | Secrets template for the stack `Env`; keep a `chmod 600` reference copy on the NAS as `woodpecker.env`. |
| `trigger.py` | Outbound poller: new main HEAD -> prod pipeline; new open-PR head -> preview pipeline. |
| `trigger.Dockerfile` | Python image for the trigger. |
| `deploy.py` | Preview/prod deploy steps used by `.woodpecker/*.yml` (Portainer API for prod, compose swap for preview). |
| `.woodpecker/ci.yml` | The test gate, migrated from `.github/workflows/pipeline.yml`: static checks, web/hub gates, test-image layers, and e2e. PR branches only — main matches nothing here (deploy-only). |
| `.woodpecker/preview.yml`, `.woodpecker/prod.yml` | Pipelines, gated on `event: manual` + branch (`!= "main"` / `== "main"` via `CI_COMMIT_BRANCH`). Preview `depends_on: [ci]` so a preview deploy starts only after the gate is green; prod carries no dependency — main's pipeline is deploy-only, the PR's preview pipeline having already gated the image. Preview builds the image, deploys to airlie-preview, then pushes it to GHCR (`:<sha8>`, secrets `release_registry` + `registry_token`). Prod pulls that same image from GHCR (no rebuild) and deploys it to Portainer stack 16. |

## One-time setup (operator)

1. Create a GitHub **OAuth app** (Settings -> Developer Settings -> OAuth Apps
   -> New). Homepage and callback: `http://woodpecker.home.arpa/authorize`.
   Put the client id/secret in the stack `Env`. (Do not use a GitHub App —
   Woodpecker needs the OAuth2 app because it refreshes user tokens itself.)
2. Generate `WOODPECKER_AGENT_SECRET` (`openssl rand -hex 32`) and
   `WOODPECKER_GRPC_SECRET` into the stack `Env`; build the trigger image
   on the NAS (`docker build -t woodpecker-trigger:latest -f
   trigger.Dockerfile .` in `deploy/woodpecker/`), then create the
   Portainer stack from `portainer.yml`. Add the Caddy route and AdGuard
   rewrite for `woodpecker.home.arpa` -> `host.docker.internal:18093`.
   Env entries alone are not injected into containers — the stack body
   loads them with `env_file: stack.env`. The previous plain
   `docker compose up -d` setup was retired by this migration; its state
   now lives in bind mounts under `/volume1/Docker/woodpecker/`
   (`data/`, `agent-conf/`, `trigger-state/`), copied from the old named
   volumes before the cutover.
3. Log in to Woodpecker once (admin: `weyenk`) to sync `weyenk/airlie`,
   then mark it trusted for **Volumes** (repo Settings -> Trusted ->
   Volumes). Steps that mount `/var/run/docker.sock` are rejected with
   "Insufficient trust level to use `volumes`" until this is on.
   Then: Account -> personal access token -> add it to the stack `Env` as
   `WOODPECKER_TOKEN` (the trigger cannot start a pipeline without it).
   No repo id to copy: the trigger resolves
   Woodpecker's internal id for `weyenk/airlie` by name
   (`GET /api/repos/lookup/weyenk/airlie`). GitHub's numeric id
   (`1415896749`) is not the Woodpecker id.
4. Create repo secret `portainer_api_key` in Woodpecker (UI or
   `woodpecker-cli repo secret add --repository weyenk/airlie --name
   portainer_api_key --value <key> --event manual`). It is only used by the
   prod deploy step. The agent also needs the Docker socket — root-equivalent,
   same trade-off as the old poller.
5. Create repo secrets `release_registry` and `registry_token` the same way
   (`--event manual`), used by both the preview `push-image` step (which
   publishes the built image to GHCR) and the prod `pull-and-tag` step (which
   pulls that same image for deployment). `release_registry` is the full image
   reference operators pull (the GHCR path for this repo — a secret on purpose,
   so no real endpoint sits in git); `registry_token` is a GitHub token with
   `write:packages` (a classic PAT, or a fine-grained one with Packages write
   on this repo). The steps log in as `CI_REPO_OWNER`. GHCR creates the package
   **private** on the first push: make it public afterwards (package page ->
   Package Settings -> Change visibility) if it should be pullable without
   credentials.

## Safety

- Preview deploys only the `airlie` service and restores the previous compose
  file if the health check fails. Prod goes through the Portainer API with
  the stack's `Env` round-tripped verbatim, waits for both containers to
  report the new image **and** `/health`, and rolls back on failure.
- The trigger records a SHA only after Woodpecker accepts the run; failed
  triggers retry on the next poll. It never deploys anything itself.
- The old `deploy/nas-poller/` flow is retired once Woodpecker passes a
  preview smoke test; until then prod stays on the last known-good image.
- The build-once promotion flow relies on trigger.py tracking the last
  preview-tested PR head SHA and writing it to a file the prod pipeline reads.
  The file is written before the pipeline is triggered, so the prod step can
  never start without it. If the file is missing or stale, the prod pipeline
  will fail to pull the image — this is intentional (fail closed, not deploy
  the wrong image).
