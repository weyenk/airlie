# airlie NAS poller

A local build/deploy loop for `weyenk/airlie` on the homenet NAS. It replaces
the (disabled) GitHub Actions release pipeline and the manual
`airlie-handbuild-*` swaps:

```
push to main → poller polls the GitHub API outbound (60 s)
  → uv build + docker buildx build (ops/release/Containerfile)
  → image airlie-handbuild-<sha8>:latest, deployed to airlie-preview (:18091)
  → health check → BLOCKED, pending approval
  → you click Approve on the approval page → same image to prod (stack 16, :18090)
```

GitHub is code storage plus trigger source only. There is no inbound webhook,
no tunnel, and no GitHub Actions. The poller (a container) is the only thing
that talks to GitHub, and it only ever calls out.

## Why a container, not a NAS script

The host has no `python3`, `uv`, `bash`, or systemd (BusyBox `sh` only). The
poller therefore runs as a container with the Docker socket mounted — the same
root-equivalent trade-off already accepted for the `lhr-nas-runner`. Treat it
like any other privileged host service; its `poller.env` is the sensitive
artifact here, not the compose file.

## Files

| File | What it is |
| --- | --- |
| `poller.py` | Poll loop, build, preview/prod deploys, approval server + CLI. Stdlib only. |
| `Dockerfile` | Python 3.12 slim + git + uv + Docker CLI (with the compose plugin). |
| `docker-compose.yml` | `airlie-poller`, host networking, socket + stack-dir mounts. |
| `poller.env.example` | Secrets template — copy to `poller.env` on the NAS, `chmod 600`. Never commit the real one. |

## First run

```sh
cp poller.env.example poller.env   # fill in the three secrets
chmod 600 poller.env
docker compose up -d --build
docker compose logs -f poller
```

Add the approval route to the host Caddyfile (LAN-only, like the other
`*.home.arpa` sites; there is no public DNS for it):

```
http://airlie-approve.home.arpa {
    reverse_proxy host.docker.internal:18092
}
```

Approve/reject on `http://airlie-approve.home.arpa` (enter the
`POLLER_APPROVE_TOKEN`), or from the box:

```sh
docker exec airlie-poller python poller.py status   # what's pending, last good builds
docker exec airlie-poller python poller.py approve  # deploy pending image to prod
docker exec airlie-poller python poller.py reject   # drop pending; prod untouched
```

## State and safety

- `poller-state` volume holds `state.json`: `last_built_sha`,
  `last_good_preview`, `last_good_prod`, `pending` (`{sha, image, created_at}`).
- A new push supersedes any pending entry. Preview deploys only the `airlie`
  service and restores the previous compose file if the health check fails.
  Prod deploys go through the Portainer API (`PUT /api/stacks/16`) with the
  stack's `Env` read from Portainer and round-tripped verbatim in memory —
  never logged, never written to disk. If the prod health check fails, the
  poller restores the previous compose content and re-checks.
- A failed preview build records a failure and retries after 10 minutes; the
  poller never builds the same SHA twice in a row.
- Keep current + previous `airlie-handbuild-*` images; older handbuild tags
  are pruned only after a successful deploy (`docker image prune` is out of
  scope for v1 — prune by hand).

## Disable

Remove the container; GitHub Actions stay disabled and nothing else changes:

```sh
docker compose down
```
