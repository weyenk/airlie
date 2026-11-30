# Off Vercel — Coolify on DigitalOcean (design)

Date: 2026-11-22. Brainstormed with Noah the same day.
**Revised 2026-11-28** — tailnet-only scope split (Phase 0). `lhr-mcp-server` and
**lhr-office** (`apps/lhr-office`) move to homenet instead of the Droplet, and Vercel
Blob is gone. The original text said these two stayed on Vercel and that Blob was
deliberately retained; both are superseded below.
**Verified 2026-11-30 against lhr `origin/main` (e7e4946)** — Phase 0 has shipped
(merge `6d66e56` #93, then #94/#96/#97/#98 corrected its assumptions). Two details below are
deliberately **not** what the first draft of this revision claimed: the images are **private**
GHCR packages, not public, and Caddy owns TLS at its own edge while the containers serve plain
HTTP.

## What this is

Split Noah’s Vercel Hobby workloads **except ecff** by who has to reach them:

- **Droplet (publicly accessible):** `lhr` (the loveheatrelationship.com Astro site),
  **openhand** (`project-y1zt3`) and **airlie-hub** move onto a **DigitalOcean Droplet**
  running **Coolify** (open-source git-deploy + ops GUI).
- **homenet (tailnet-only, Phase 0 — shipped 2026-11-30):** `lhr-mcp-server` and
  **lhr-office** moved to the **fnOS NAS** instead. They will only ever be used by people on
  the tailnet/LAN, so a container on homenet behind AdGuard DNS + Caddy is cheaper and simpler
  than a Droplet slot. This shrinks the remaining Droplet scope and is a step *of* this plan,
  not a separate effort. `openhand` is the same app as **openhanded** in other notes, Vercel
  project `project-y1zt3`.

Keep managed SaaS (Supabase, Clerk, R2, etc.), leave **airlie** on
**nas.home.apra**, and keep **Mac Studio** reachable via Tailscale / tunnel —
not hairpinned through the old Vercel hub or the new VPS.

## Why

- Hobby plan paused everything together; always-on APIs (especially
  **airlie-hub**) are a poor fit.
- **lhr-mcp-server** and **lhr-office** are tailnet-only consumers — hosting them on the
  NAS avoids paying for a public box and a public TLS surface they never need.
- Need a Vercel-like GUI: **git push → deploy** and an **ops console** (env,
  logs, SSL, start/stop).
- Coolify is OSS and free to self-host; cost is the Droplet, not a PaaS license.
- Start small on DO (account already exists); stay portable to another host later.

## Inventory leaving Vercel (keep ecff)

| Project | Production signal | Stack | Destination | Keep off-box |
| --- | --- | --- | --- | --- |
| **airlie-hub** | `airlie-hub.vercel.app` | Express (`airlie/hub`) | **Droplet** | Supabase `DATABASE_URL`, bridge secrets |
| **openhand** (`project-y1zt3`) | `openhand.help` | Next.js (`apps/web`) | **Droplet** | Clerk; existing API / InstantDB |
| **lhr** | `lhr-nine.vercel.app` | Astro (+ Vercel adapter → drop for Node/Docker) | **Droplet** | Postgres, Umami, ConvertKit (no Vercel Blob usage in this repo) |
| **lhr-mcp-server** | ~~`lhr-mcp-server.vercel.app`~~ (shut down) | Express | **homenet (shipped)** | Cloudflare R2 (uploads unchanged); `MCP_AUTH_TOKEN` gates `/mcp`, `GITHUB_TOOL_TOKEN` / `AUTHOR_GITHUB_TOKEN` commit — deliberately separate tokens. GitHub OAuth **and** Vercel Blob are both gone (see Open notes) |
| **lhr-office** | ~~`lhr-office-….vercel.app` / `office.loveheatrelationship.com`~~ (shut down) | Node (`apps/lhr-office`) | **homenet (shipped)** | Supabase, OpenRouter; **new hub URL**; no cron driver after moving (see Cutover order) |
| **ecff-website** | `www.ecff.club` | — | **Stays on Vercel** (transfer in progress) | — |

## Topology

```
Internet
   │
   ▼
Cloudflare DNS  →  DigitalOcean Droplet
                      ├── Coolify (control plane)
                      ├── airlie-hub
                      ├── openhand.help
                      ├── lhr
                      ├── node_exporter (+ other exporters)
                      └── scraped by home Prometheus (Tailscale)

tailnet / LAN only (no internet exposure, no public DNS for *.home.arpa)
   homenet: AdGuard rewrite → Caddy (:80, owns TLS at its edge) → container port
                      ├── lhr-mcp.home.arpa   → :3100   (lhr-mcp-server, plain HTTP)
                      └── lhr-office.home.arpa → :3101   (lhr-office SPA + API)
                      managed as a Portainer stack ("lhr-homenet"), like the rest of the NAS

homenet (fnOS NAS, nas.home.apra) → airlie, lhr-mcp-server, lhr-office
                                      (office keeps Supabase as its database — no new
                                       Postgres on the NAS)
Mac Studio        → Tailscale / optional CF tunnel (not via Droplet)
ecff              → Vercel (unchanged)
Vercel Blob       → deleted on lhr main (blobStore/clientStore/oauthStore/githubOAuth removed)
```

**Portability rule:** apps are Docker images from Git; secrets live in Coolify
(plus a password-manager export); durable data stays on managed SaaS. Moving
hosts = new VM → install Coolify → re-add apps → flip DNS.

## Provider and sizing

- **Provider:** DigitalOcean (existing account).
- **Droplet:** Basic **4 GB / 2 vCPU / 80 GB** (~$24/mo). Cheaper 1–2 GB boxes
  fight Coolify + the three remaining Node apps on the Droplet; resize upward later if needed.
- **Region:** pick closest to users / Supabase region for hub latency; document
  the choice in the runbook.
- **Builds:** prefer **GitHub Actions → GHCR**, Coolify pulls images — avoid
  compiling Next/Astro on the Droplet (OOM risk). The homenet services (Phase 0) ship
  the same way: GitHub Actions on merge to `main` (`build-homenet-images.yml`), **pulled**
  by the NAS — no image is ever built on the Droplet or on the NAS.

## Coolify

- Install Coolify on the Droplet (official install script).
- One Coolify “server” = this Droplet initially; multi-server later if needed.
- Each app: Git repo (or GHCR image), env from Vercel export, healthcheck,
  domain, Let’s Encrypt (or Cloudflare proxy — pick one TLS path).
- Dashboard on `coolify.<domain>`; restrict access (password + Cloudflare Access
  and/or firewall / Tailscale-only).

## DNS, TLS, secrets

- Point app hostnames at the Droplet (low TTL during cutover).
- **homenet services (Phase 0, shipped) are not DNS-published.** `lhr-mcp.home.arpa` →
  container port **3100** and `lhr-office.home.arpa` → **3101**, via an **AdGuard rewrite** and
  a **Caddy `reverse_proxy` per name** — the same shape as `airlie.home.arpa`, with **Caddy
  owning TLS** and the containers serving plain HTTP. Nothing is internet-exposed and there is
  no public DNS for `*.home.arpa`. Two consequences that bite: **passkeys / WebAuthn do not
  work over plain HTTP**, and a container on the docker bridge cannot resolve a `.home.arpa`
  name (use the compose service name, e.g. `http://lhr-office:3101`).
- Copy env vars from each Vercel project into Coolify; do not commit secrets. The homenet
  pair does not use Coolify env — they read `deploy/homenet/*.env` on the NAS.
- Point airlie's bridge at the new hub origin: `bridge.job_bus_url`
  (`src/airlie/config/schema.py:464`; unset raises `bridge.job_bus_url is not set`),
  and office's hub URL via `AIRLIE_HUB_URL` (`src/bridge/config.ts:7`).
- Keep Supabase, Clerk, R2, Umami, ConvertKit as-is for v1.
- Hub env is small and verified: `DATABASE_URL` + `BRIDGE_WORKER_SECRET` required,
  `TENANT_SERVICE_KEYS` / `ALLOWED_ORIGINS` optional; it already starts outside Vercel
  (`src/index.ts` listens when `VERCEL` is unset) and pulls no Clerk/Blob/JWT deps.

## Cutover order

0. **Phase 0 — homenet. Shipped (lhr `origin/main` `6d66e56`, #93).** `lhr-mcp-server` and
   `lhr-office` run as containers on the NAS, deployed as the **Portainer stack**
   `lhr-homenet` from `deploy/homenet/docker-compose.yml`. Images come from
   `build-homenet-images.yml` on merge to `main` → `ghcr.io/weyenk/lhr-mcp-server` and
   `ghcr.io/weyenk/lhr-office` (`latest` + SHA tags), **private** packages the NAS pulls with its
   existing GHCR login. AdGuard + Caddy front them at `*.home.arpa`. Both are out of Droplet
   scope entirely, and Vercel no longer hosts them — **Vercel shut these services down itself**,
   so there is no project to pause and no Vercel rollback path. Office keeps Supabase as its
   database; no new Postgres on the NAS.
1. Droplet + Coolify + firewall + exporters healthy.
2. **airlie-hub** — then point airlie bridge and the homenet office container at it
   (`bridge.job_bus_url`, `AIRLIE_HUB_URL`). Office reaching the hub is a tailnet→public
   hop, so its env must carry the public hub origin, not a `*.home.arpa` name.
3. **lhr** (Astro). Office is **not** in this step — it left Vercel in step 0.
4. **openhand** (`openhand.help`).
5. Scheduled jobs are **deliberately off, and this is not a no-op**. Vercel cron was the only
   caller of `/api/cron/orchestrator` and Vercel is gone; the app has no in-process scheduler, so
   all **8 registered jobs** stop firing on a schedule — the Agents & Jobs tabs go visibly stale,
   because they render rows those jobs write. The Droplet does not host office, so no Droplet step
   drives them. **All scheduled/cron work is deferred to the very end of the plan for reassessment**
   (operator decision, 2026-11-30) — whether these jobs keep a schedule at all is open, so nothing in the migration
   pass installs a driver. A driver exists as one documented *candidate*, not a decision: **one root-crontab
   line** on the NAS hitting `/api/cron/orchestrator` with `Authorization: Bearer <CRON_SECRET>`;
   no app change needed. Two cautions if that candidate is ever taken — **one hit runs exactly one due job**, so a
   daily hit cannot keep up with the four daily-cadence jobs (go hourly or revisit cadences), and
   these pipelines really commit to the repo and spend Job Bus LLM budget. Until the reassessment lands, treat
   "the jobs ran today" as false, and build no alert that assumes an orchestrator clock.
6. Soak with Vercel still up; then pause/remove Vercel projects except **ecff** — `lhr-mcp`
   and `lhr-office` leave Vercel in step 0, not here.
7. Rollback = DNS back to Vercel until soak passes.

## Monitoring — wire into existing Prometheus / Grafana

Do **not** stand up a parallel Uptime Kuma / DO-only dashboard as the primary
signal. The Droplet joins the **existing Prometheus/Grafana** stack.

**Reachability:** put the Droplet on **Tailscale** (recommended). Home (or NAS)
Prometheus scrapes private Tailscale IPs so metrics ports stay off the public
internet. If Tailscale on the Droplet is deferred, scrape only via authenticated
tunnel — never expose node_exporter publicly without auth.

**Targets on the Droplet (v1):**

| Exporter / probe | Purpose |
| --- | --- |
| **node_exporter** | CPU, RAM, disk, systemd basics |
| **cAdvisor** or Docker engine metrics (if already used at home) | container CPU/mem per Coolify app |
| **blackbox_exporter** (from the existing Prometheus host, or on-Droplet) | HTTPS probes for hub, openhand.help, lhr hostnames |
| App `/metrics` or `/health` | where an app already exposes them (hub `/health`-style); do not invent heavy instrumentation in this migration |

The two homenet services are probed **from home Prometheus over the tailnet** (they have no
public hostname for blackbox to reach), the same way the NAS is scraped today.

**Grafana:** reuse existing dashboards or add a short “DO Coolify” row: node
RAM/disk, blackbox up, per-container mem. Alerting stays in the existing
Alertmanager / Grafana contact points (disk >80%, blackbox down, hub down).

**Coolify healthchecks** remain for deploy/restart behavior; they are not a
replacement for Prometheus.

**Retention:** set Prometheus `--storage.tsdb.retention.time` and point its data
directory at a persistent volume, or the TSDB grows until it fills the Droplet disk.

**Out of scope for monitoring v1:** full APM, log shipping to Loki unless the
home stack already expects it — can follow once scrapes are green.

## Day-2 ops

- **Backups:** DO Droplet snapshots on a weekly schedule; optional Coolify backup
  to Spaces. Recovers Coolify + config, not Supabase/Clerk data or the NAS Postgres the
  apps use — that needs a nightly dump shipped off-host (R2), plus a **restore drill**
  before cutover: an untested backup is not a backup.
- **Security:** SSH keys only; firewall 22 (admin), 80/443 public; Coolify UI
  restricted; unattended upgrades.
- **Resize / migrate:** document “snapshot → larger Droplet” and “new host +
  Coolify re-add apps + DNS” in a one-page runbook.

## Non-goals

- Moving **ecff** off Vercel.
- Self-hosting Postgres/Redis on the Droplet (v1).
- Running **airlie** on the VPS (stays on NAS).
- Hosting `lhr-mcp-server` or `lhr-office` on the Droplet — they are homenet services
  (Phase 0), and they need no public ingress.
- Kubernetes / EKS.
- Replacing Clerk, Supabase, or R2.

## Done when

1. Three apps green on the Droplet with production DNS; two on homenet reachable at
   `lhr-mcp.home.arpa` and `lhr-office.home.arpa` from the tailnet.
2. Airlie bridge / local config use the new hub URL; Studio does not depend on
   `*.vercel.app` for the hub.
3. Prometheus scrapes Droplet exporters over Tailscale; Grafana shows up/down
   for the public hostnames and the two homenet services.
4. `lhr_hub_vercel`, `jcp_server_app` and `lhr_vercel_app` paused or removed only after a soak
   window long enough that DNS TTL plus one full cron cycle has elapsed, so rollback is still
   available when the trigger for a revert appears; `www_ecff_club` stays. `lhr-mcp-server` and
   `lhr-office` are already gone from Vercel — Vercel shut them down in Phase 0, so there is
   nothing to pause and no Vercel rollback for them (roll back to the previous `:sha` image tag).
5. Runbook exists: deploy, DNS rollback, resize, move host, scrape config.

## Open implementation notes

- **Vercel Blob is deleted, not retained** (verified on lhr `origin/main` `e7e4946`: no
  `@vercel/blob` reference outside `package-lock.json`, and `blobStore.ts` / `clientStore.ts` /
  `oauthStore.ts` / `githubOAuth.ts` were removed in #93). The authoring MCP server's two-legged
  GitHub OAuth bridge existed only to let claude.ai register as a dynamic downstream OAuth client;
  with airlie/Qwen Code on the tailnet as the sole consumer it collapsed to a static bearer gate
  (`MCP_AUTH_TOKEN`), and OAuth client registrations / pending sessions / issued tokens were the
  only thing Blob stored. Photo uploads stay in public R2, unchanged. The gate and the write
  credential stay **separate on purpose**: `MCP_AUTH_TOKEN` is checked and discarded, tools commit
  with `GITHUB_TOOL_TOKEN` falling back to `AUTHOR_GITHUB_TOKEN` — merging them would let a client's
  own secret become a repo write credential. The three OAuth-era names
  (`GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `BLOB_READ_WRITE_TOKEN`) must **not** be carried over
  into the homenet env.
- **No Dockerfile exists for hub or lhr** (checked both app dirs), so
  "repository / Dockerfile" is work, not a choice. Hub already starts outside Vercel
  (`hub/src/index.ts:12`, guarded by `process.env.VERCEL`).
- **lhr-office already runs outside Vercel** (this supersedes the earlier "library-only,
  needs a real entry" note): `apps/lhr-office/src/listen.ts` binds `PORT ?? 3001` on
  `0.0.0.0` and runs the same orphan-reaper the Vercel handler did; there is a Dockerfile and a
  GHCR image. Its database stays Supabase via `DATABASE_URL` — no NAS Postgres. Note the image
  bundles every dependency into one self-contained file with esbuild (`bundle-container.mjs`),
  which took six failed strategies to get `packages/*` resolving at runtime — copy that shape for
  any future container here rather than assuming a plain `node_modules` runtime works.
- **Scheduled jobs have no driver after Phase 0, by decision** (see Cutover order step 5). `registry.ts`
  registers 8 jobs; all 8 lost their schedule when Vercel stopped hosting the app. A crontab driver is documented but
  deliberately **not installed**, and the whole area is deferred to the end of the plan for reassessment (2026-11-30),
  so "keep a schedule at all" is still an open question rather than a task. Until then, treat "the jobs ran today" as
  false and do not add a freshness alert that presumes they will.
- Confirm exact Prometheus host (NAS vs Mac) and whether blackbox already exists
  before adding a second copy.
- Astro **@astrojs/vercel** adapter must be swapped for a Node/Docker-friendly
  adapter when containerizing **lhr**.
