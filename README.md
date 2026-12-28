<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/pulsewatch-logo-dark.svg">
    <img src="docs/brand/pulsewatch-logo.svg" alt="Pulsewatch" height="64">
  </picture>
</p>

# Pulsewatch

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Distributed uptime and latency monitor. Probes HTTP endpoints on a schedule, stores results, serves uptime/latency stats over a REST API, and exposes Prometheus metrics. It is built to run entirely on local infrastructure (Docker, local Kubernetes) at zero cost.

> Status: **v0.1 core, Grafana, Kubernetes (kind), multi-region agents, Terraform, Argo CD GitOps, alert routing (Alertmanager, Telegram-ready), SLOs with error-budget burn-rate alerts, chaos experiments with meta-monitoring; the Pulsewatch dashboard (status page, details on click and the alert inbox; a matching `/docs` comes next, D-006).** The original [roadmap](#roadmap) is complete; extras are listed under it.

**New here?** Read [docs/GUIDE.md](docs/GUIDE.md) first. It explains the whole project in plain language: what each part does, how a probe becomes an alert, how to run it, and what went wrong along the way.

## Quick start

```bash
docker compose up --build              # probes the targets in targets.example.yaml
```

To probe your own targets, copy the example and tell compose to use the copy. Compose reads `.env` by itself, so this is a one-time step:

```bash
cp targets.example.yaml targets.yaml   # edit to taste
cp .env.example .env                   # if you don't have a .env yet
# in .env: PULSEWATCH_TARGETS=./targets.yaml
docker compose up --build
```

`docker compose logs pulsewatch | grep loaded` shows which targets the agent loaded. The agent reads the file at startup, so after editing `targets.yaml` recreate it: `docker compose up -d --force-recreate pulsewatch` (a plain `restart` can keep the old file, because many editors save by replacing it).

- **Dashboard: http://localhost:8090**: a NOC-wall status page. A summary banner, four big numbers, one tile per target (green, yellow or red, one plain sentence such as "Up in every region, 120 ms" or "Down in us-sim for 29 min", and a live latency chart per region), the firing alerts, a live events feed and the alert inbox (every alert Alertmanager delivered, as a card). Select a tile for its details: per-region uptime over 1 h, 24 h or 7 d, latency, checks, the last error, links to Grafana and the API, and the raw JSON. See [Dashboard](#dashboard).
- API: http://localhost:8000/docs
- Metrics: http://localhost:8000/metrics
- Prometheus: http://localhost:9090 (try `pulsewatch_up` or `pulsewatch:latency_p95_seconds`)
- Grafana: http://localhost:3000 (opens on the Pulsewatch dashboard; anonymous read-only, `admin`/`admin` to edit)
- Alertmanager: http://localhost:9093, and every notification it sends lands in the alert sink: open http://localhost:9095 in a browser for alert cards (scripts get JSON from `/notifications`)

Without Docker:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
cp targets.example.yaml targets.yaml
pulsewatch
```

The dashboard needs a Prometheus that scrapes the agents, so it is easiest in compose or kind. To run it by hand: `make frontend` (Node 22.12+), then `DASHBOARD_PROMETHEUS_URL=http://localhost:9090 pulsewatch-dashboard`.

## Configuration

Targets live in a YAML file:

```yaml
targets:
  - name: my-api                # unique, [a-zA-Z0-9_.-]
    url: https://api.example.com/health
    interval_seconds: 30        # >= 1
    timeout_seconds: 5
    method: GET                 # GET or HEAD
    expected_status: [200]      # anything else counts as down
    slo_objective: 0.995        # optional: availability objective over 7d (see SLOs below)
```

Runtime settings come from environment variables:

| Variable | Default | Meaning |
|---|---|---|
| `PULSEWATCH_TARGETS_FILE` | `targets.yaml` | Path to the targets file |
| `PULSEWATCH_DB_PATH` | `pulsewatch.db` | SQLite database path |
| `PULSEWATCH_REGION` | `local` | Region label attached to every result and metric |
| `PULSEWATCH_RETENTION_HOURS` | `72` | Results older than this are pruned hourly |
| `PULSEWATCH_HOST` / `PULSEWATCH_PORT` | `0.0.0.0` / `8000` | Bind address |
| `PULSEWATCH_SCHEDULER_ENABLED` | `true` | Set `false` to serve the API without probing |

## API

| Method | Path | Description |
|---|---|---|
| GET | `/healthz` | Liveness, with region and version |
| GET | `/targets` | Configured targets |
| GET | `/status?window=3600` | Per-target uptime %, p50/p95 latency and last result over the window (60s to 7d) |
| GET | `/targets/{name}/results?limit=50` | Most recent raw results |
| POST | `/targets/{name}/check` | Run one probe now |
| GET | `/metrics` | Prometheus exposition |

## Metrics

| Metric | Type | Labels |
|---|---|---|
| `pulsewatch_up` | gauge | `target`, `region` |
| `pulsewatch_probe_latency_seconds` | histogram | `target`, `region` |
| `pulsewatch_probes_total` | counter | `target`, `region`, `result` (`up`/`down`); both start at 0 |
| `pulsewatch_slo_objective` | gauge | `target`, `region`: `slo_objective` from the targets file |
| `pulsewatch_last_error_timestamp_seconds` | gauge | `target`, `region`, `error`: time of the last failed probe, `error` says why (one series per target and region) |

`deploy/prometheus/rules.yml` holds recording rules for 1h uptime ratio and p95 latency, plus these alerts:

| Alert | Fires when | Severity |
|---|---|---|
| `TargetDown` | the target is down from **every** region for 2m | page |
| `TargetDownInSomeRegions` | the target is down from some regions but up from others for 5m (regional or network-path issue) | warn |
| `TargetSlow` | p95 latency is above 2s for 10m | warn |
| `ErrorBudgetBurnFast` | the target burns its 7d error budget at 14.4× on both 1h and 5m windows for 5m (flapping, partial failures) | page |
| `ErrorBudgetBurnSlow` | 6× on 6h and 30m, or 1× on 3d and 6h, for 15m | warn |
| `AlertmanagerNotificationsFailing` | Alertmanager failed to deliver to a receiver (e.g. a wrong Telegram token) for 10m | warn |
| `ProbeRegionMissing` | a region that reported in the last hour has no series for 5m (agent gone, crashlooping or unscrapable) | warn |
| `ProbeAgentsAbsent` | no agent reports `pulsewatch_up` at all for 5m: uptime alerting is blind | page |

Requiring every region to agree is what keeps a single bad probe location from paging anyone. With one region, `TargetDown` behaves like a plain "down" alert.

The consensus has a blind spot that the two `Probe*` alerts close: it only counts the regions that report. A dead agent doesn't page by itself, it quietly shrinks the consensus, and if every agent dies there is no `pulsewatch_up` left, so `TargetDown` can never fire. `ProbeRegionMissing` warns when a region drops out (after an hour it counts as decommissioned and resolves), and `ProbeAgentsAbsent` pages when none is left. The rules have unit tests in `rules.test.yml`; run them with `promtool test rules deploy/prometheus/rules.test.yml`. CI runs them too.

### SLOs and error budgets

Every target has an availability objective (`slo_objective`, default **99.5%**) over a rolling **7-day** window. Prometheus keeps 8 days of data, one day more than the window, so the oldest part of the window is never already deleted. At 99.5% the budget is about 50 minutes of downtime a week.

- **SLI: up from at least one region.** The rules use the same consensus as `TargetDown`: `pulsewatch:target_up = max by (target) (pulsewatch_up)`. A broken probe location never spends budget, so it can't page through the SLO alerts either. That case is a `TargetDownInSomeRegions` warning.
- **Recording rules:** `pulsewatch:slo_error_ratio:{5m,30m,1h,6h,3d,7d}`, `pulsewatch:slo_burn_rate:{1h,6h}` and `pulsewatch:slo_error_budget_remaining:7d` (1 = untouched, 0 = spent, below 0 = SLO missed).
- **Multiwindow, multi-burn-rate alerts**, as in the Google SRE workbook. Each alert needs a long window, so enough budget has really been spent, and a short window, so the target is still failing now and the alert resolves soon after recovery. Burn rate 1 spends the budget in exactly 7 days; 14.4 spends it in about 12 hours.
- **What the burn alerts add:** `TargetDown` needs 2 minutes of continuous downtime, so a target that flaps or fails every third probe never trips it, but it still burns budget. `ErrorBudgetBurnFast` pages for that.
- **One page per outage:** a hard outage already pages as `TargetDown`. Fast burn waits 5m, longer than `TargetDown`'s 2m, and stays quiet for 10m after `TargetDown` last fired, because its 5m window keeps burning for a few minutes after recovery. In Alertmanager, `TargetDown` holds back `ErrorBudgetBurnSlow` for the same target, and so does `ErrorBudgetBurnFast`. Slow burn can still warn after a long outage has ended, because by then that outage really has spent much of the week's budget.
- **Tested:** `rules.test.yml` covers a flapping target (fast burn pages, `TargetDown` doesn't), a hard outage including the minutes after recovery (only `TargetDown`), one bad region (no budget spent), a steady 5% failure rate (slow burn warns, no page) and per-target objectives. The CI stack job checks that the always-down fixture target ends up with a negative budget. The fast-burn suppression during an outage is proven by `rules.test.yml`; the CI check for it runs too early in the outage to fail on its own.

## Alert routing

Prometheus sends alerts to **Alertmanager** (`deploy/alertmanager/`, same files for compose and Kubernetes), which routes them by severity:

```
Prometheus rules ──► Alertmanager ──┬─ Watchdog ──────► receiver "heartbeat" (every minute, never paged)
                                    ├─ severity=page ─► receiver "page" (group_wait 10s, repeat 1h)
                                    ├─ severity=warn ─► receiver "warn" (group_wait 30s, repeat 12h)
                                    └─ anything else ─► receiver "default"
   each receiver ─► alert sink (always, no account needed)
                 └► Telegram (page + warn, only if you add a bot token locally)
```

- **Grouping:** by `alertname` and `target`. One notification per broken target, and the regions of one target are batched into it.
- **Inhibition:** while `TargetDown` fires for a target (down from every region, paged), `TargetDownInSomeRegions`, `TargetSlow` and `ErrorBudgetBurnSlow` for the same target are held back. `ErrorBudgetBurnFast` holds back `ErrorBudgetBurnSlow` too, and `ProbeAgentsAbsent` holds back every `ProbeRegionMissing`. One page, not several messages about the same outage.
- **Alert sink:** `pulsewatch-alertsink` is a tiny webhook inbox from the Pulsewatch image (standard library only). It logs one line per alert and serves `GET /notifications?receiver=page` as JSON, and the same inbox as readable alert cards when a browser opens http://localhost:9095. It makes routing visible, and testable, without any credential.
- **Delivery is watched:** Prometheus scrapes Alertmanager, and `AlertmanagerNotificationsFailing` warns when a receiver keeps failing. A revoked token doesn't go unnoticed until the next real outage.
- **The watcher is watched (dead man's switch):** `Watchdog` always fires, and Alertmanager sends it to the sink's `heartbeat` receiver every minute. If it stops for `ALERTSINK_HEARTBEAT_TIMEOUT` (300s), or Alertmanager reports it resolved because Prometheus stopped sending it, the sink logs an error and files a firing `HeartbeatMissing` under receiver `deadman` (`make alerts-inbox`, `curl localhost:9095/heartbeat`). CI stops Alertmanager, then Prometheus, on kind and checks that the sink notices each time. The limit: the sink runs in the same stack and has no way out (no egress), so it can't reach your phone, and losing the whole machine stops it too. That needs an external heartbeat service, which this zero-cost local stack does not use.

### Telegram

Telegram is switched on only by credentials that exist on your machine. Nothing secret is in the repo. `start.sh` writes the token to a 0600 file (`bot_token_file`) and removes it from the environment of the Alertmanager process, so it is never in a config file. The container's own environment still holds it (`docker inspect`, `kubectl exec ... env`), so anyone with Docker or cluster access can read it. That is acceptable for a local stack.

1. Message [@BotFather](https://t.me/BotFather), `/newbot`, copy the token.
2. Send your bot any message, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` and read `"chat":{"id":...}`.
3. Turn it on:

```bash
# docker compose: put both values in .env (git-ignored; see .env.example), then
docker compose up -d alertmanager

# Kubernetes: creates the optional Secret "alertmanager-telegram" from your shell and restarts Alertmanager
read -rs TELEGRAM_BOT_TOKEN && export TELEGRAM_BOT_TOKEN   # paste the token; it is not echoed or kept in shell history
make alerts-telegram TELEGRAM_CHAT_ID=123456789
make alerts-test SEVERITY=page    # synthetic alert; arrives in Telegram and the sink within ~10s
make alerts-inbox                 # what the sink received
make alerts-telegram-off          # back to the sink only
```

`start.sh` picks the config at container start: `alertmanager.yml` with no credentials, or `alertmanager-telegram.yml` (the same file plus `telegram_configs`; a test keeps them in sync) with both set. One of the two without the other is an error, not a silent fallback. Alertmanager prints the Telegram API URL, token included, when a send fails, so treat its logs as sensitive once Telegram is on.

**CI** tests all of this without a token: `amtool check-config` on both configs, `amtool config routes test` for every severity, inhibition with synthetic alerts, and a real outage end to end in compose (an always-down target → `TargetDown` → Alertmanager → `page` in the sink). The kind job sends a test alert through the in-cluster Alertmanager and switches Telegram on and off with a fake token.

## Grafana dashboard

`docker compose up` also starts Grafana with the Prometheus datasource and the **Pulsewatch overview** dashboard provisioned from `deploy/grafana/`. Nothing to click through.

| Panel | Query basis |
|---|---|
| Targets up / down, current status per target | `pulsewatch_up` |
| Average uptime over the time range (history, not current state; targets no longer monitored are left out) | `avg_over_time(pulsewatch_up[$__range]) and on (target) pulsewatch_up` |
| Up/down history (state timeline) | `pulsewatch_up` |
| Latency p95 / p50 | `pulsewatch:latency_p95_seconds`, `histogram_quantile(0.5, …)` |
| Uptime last 1h | `pulsewatch:uptime_ratio_1h` |
| Failed probes per minute | `rate(pulsewatch_probes_total{result="down"}[5m])` |
| Firing alerts | `ALERTS{alertname=~"Target.*\|ErrorBudget.*\|Probe.*"}` |
| Error budget left (7d), availability vs objective, burn rate 1h/6h | `pulsewatch:slo_*` recording rules (all regions combined, so the `Region` filter doesn't apply) |

`Region` and `Target` dropdowns filter every panel, so the same dashboard works once several regions report into one Prometheus.

The dashboard is provisioned read-only. To change it, edit it in the UI, export the JSON, and replace `deploy/grafana/dashboards/pulsewatch.json`. `tests/test_deploy_config.py` fails if a panel queries a metric that the code or the recording rules don't produce, so renames can't silently blank a panel. The average-uptime query has a `promtool` unit test in `rules.test.yml` (a removed target no longer drags it down), and `test_deploy_config.py` checks that the test uses the panel's exact query.

## Dashboard

The Pulsewatch dashboard is for people who don't read PromQL, and big enough for a wall screen: http://localhost:8090 (compose), or `make k8s-forward` on kind. A summary banner ("1 site is down, 1 is slow", naming which and where), four big numbers (responding, median latency, slowest p95, active alerts), one tile per target, worst first, and on the right the firing alerts and a live events feed. Under it, the **alert inbox**: whether the alerting path is alive (the dead man's switch heartbeat), and every alert Alertmanager delivered, as a card (Page, Warning or Resolved, with its summary, target, region and times). A firing alert that Alertmanager holds back (inhibition or a silence) says so on its card. Dark by default, with a light theme; **Pause updates** stops everything that moves, and with reduced motion the page starts paused.

<!-- Screenshot for Georgi to add: docs/img/dashboard.png, taken during `make chaos-partition`. -->

Each tile has a colour, a word (OK, Slow, Partial, Down), one sentence, a live latency chart of the last 10 minutes (one line per region: solid, dashed, dotted), each region's latest latency and the uptime over 24 hours:

| Colour | When | Example sentence |
|---|---|---|
| Green | up in every region | "Up in every region, 120 ms" |
| Yellow | down in some regions but not all, or `TargetSlow` fires | "Down in us-sim for 29 min", "Slow in eu-sim, 2.4 s" |
| Red | down in every region | "Down in every region for 29 min" |

These are the conditions of `TargetDown`, `TargetDownInSomeRegions` and `TargetSlow`, read from Prometheus as they are now (without the alerts' `for:` delay), so the colours are right for one region or many: a single agent only knows its own region. The latency is the mean round trip of the last 5 minutes, "for 29 min" counts from when that region's state last changed (to the minute, looked up over the last 24 hours), and the alert cards are what Prometheus fires now (`/api/v1/alerts`, without the Watchdog heartbeat). The page polls every 5 seconds. "Open Grafana" points at http://localhost:3000; `DASHBOARD_GRAFANA_URL` changes it (empty hides it). The data behind it is one click away at `/api/status`.

Select a tile (click, or Tab and Enter) to open its details under the grid: one card per region with its state now, uptime, mean latency, p95 and checks over the range you pick (1 h, 24 h or 7 d), and the last error and when it happened. **Open in Grafana** opens the overview dashboard filtered to that target and range, **Probe results (API)** opens the agent's `/targets/{name}/results` (http://localhost:8000; `DASHBOARD_API_URL` changes it), and **Show raw response** prints the JSON of `/api/targets/{name}?range=…`. Escape closes the panel.

The alert inbox reads the alert sink and Alertmanager (`GET /api/alerts`, raw data linked from the page). The sink shows the same cards itself: open http://localhost:9095 in a browser, filter by receiver, or add `?format=json` for the raw list. `curl localhost:9095/notifications` and the CI checks still get JSON. One module, `src/pulsewatch/alertcards.py`, decides what a card says for both.

How it is built (D-006): `pulsewatch-dashboard` is a small FastAPI service from the same package and image as the agent (`src/pulsewatch/dashboard.py`). It reads the Prometheus HTTP API (and, for the alert inbox, Alertmanager and the alert sink) and serves a React + TypeScript frontend (`frontend/`, built with Vite). The image builds the frontend in a Node stage and keeps only the static files, so the final image has no Node, and the fonts (Space Grotesk and Inter, both SIL OFL) and logo are bundled: the page works offline. The palettes use the `docs/brand` colours (signal blue for the charts and links), with separate green, yellow and red status colours, and `palette.test.ts` checks WCAG contrast in both themes.

Working on the frontend:

```bash
make frontend-check            # npm ci, then ESLint, TypeScript and Vitest (the CI frontend job)
docker compose up -d --build   # a backend on :8090 to develop against
cd frontend && npm run dev     # hot reload on http://localhost:5173, data proxied to :8090
make frontend                  # build into src/pulsewatch/web, served by pulsewatch-dashboard
```

npm dependencies are pinned to exact versions in `package.json`, locked in `package-lock.json`, installed with `npm ci` with install scripts off (`frontend/.npmrc`), and kept current by Dependabot like the Python ones.

Compose publishes every port on `127.0.0.1` only, because Alertmanager, Prometheus, the alert sink and the dashboard have no login. If you change that, set `GRAFANA_ADMIN_PASSWORD` too.

## Kubernetes (kind / k3d)

The same stack runs on a local cluster: Pulsewatch, Prometheus, Alertmanager (with the alert sink), Grafana and the dashboard in the `pulsewatch` namespace. It's built with Kustomize, so you only need `kubectl` and nothing has to be installed in the cluster.

```bash
make kind-up        # create kind cluster, build + load image, apply, wait for rollouts
make k8s-forward    # dashboard :8090, API :8000, Prometheus :9090, Grafana :3000, Alertmanager :9093, sink :9095
make kind-down
```

Needs `docker`, [`kind`](https://kind.sigs.k8s.io/) and `kubectl`. The image is built locally and loaded into the cluster with `kind load`, so no registry and no account are needed. For **k3d**, replace the load step with `k3d image import pulsewatch:dev -c <cluster>` and run `kubectl apply -k deploy/k8s/overlays/kind`.

```
deploy/k8s/
  base/                 Pulsewatch Deployment, Service, PVC, targets ConfigMap (targets.yaml)
  monitoring/           Prometheus (TSDB on a PVC), Alertmanager, alert sink, Grafana, dashboard Deployments/Services
  overlays/kind/        single region: everything in one namespace, region=kind-local
  overlays/multi-region/ one namespace per region (eu-sim, us-sim) + shared monitoring namespace
  kind-config.yaml
deploy/argocd/
  install/              Argo CD, pinned release (kubectl apply --server-side -k)
  bootstrap/            AppProject + ApplicationSet: one Application per overlays/multi-region/* dir
deploy/prometheus/      rules.yml shared by compose and k8s; prometheus.yml (compose) / prometheus-k8s.yml (k8s SD)
deploy/grafana/         shared by compose and k8s
deploy/alertmanager/    routing config, Telegram variant, start.sh; shared by compose and k8s
```

- **One config, two runtimes.** Compose and Kubernetes share the alert rules, Grafana provisioning and the dashboard. The only difference is scraping: compose scrapes `pulsewatch:8000`, while in-cluster Prometheus uses Kubernetes service discovery (`prometheus-k8s.yml`, with a read-only ClusterRole) to find every Pulsewatch pod in any namespace.
- **Targets** for the cluster live in `deploy/k8s/base/targets.yaml`. The ConfigMap name carries a content hash, so editing the file and re-applying rolls out the pod automatically.
- **Storage:** SQLite on a 1Gi PVC with `replicas: 1` and `strategy: Recreate`, so there is only ever one writer. You scale Pulsewatch by adding regions, not replicas (roadmap item 4). Prometheus keeps its TSDB on a 2Gi PVC the same way (one replica, `Recreate`), with `--storage.tsdb.retention.size=1536MB` so it trims old data before the volume fills; compose uses a named volume, `prometheus-data`.
- **Hardening:** every container runs non-root with a read-only root filesystem, all capabilities dropped, `RuntimeDefault` seccomp, no service-account token and memory limits.
- **CI:** `k8s-manifests` renders the overlay and validates it with `kubeconform -strict` against Kubernetes 1.30. `kind` deploys the overlay to a real kind cluster and checks the API, the Prometheus scrape, the Grafana dashboard and datasource, and that results survive a pod restart, and that the SLO history survives a Prometheus restart (`chaos_check.py history-save` / `history-check`).

### Multi-region

```bash
make kind-up OVERLAY=deploy/k8s/overlays/multi-region
make k8s-forward API_NS=pulsewatch-eu
```

Each region is a Pulsewatch agent in its own namespace (`pulsewatch-eu`, `pulsewatch-us`) with its own `PULSEWATCH_REGION`, probing the same targets. One Prometheus in `pulsewatch` discovers all agents through the Kubernetes API. Adding a region is a copy of `region-us/` with a new name, and Prometheus needs no changes. The Grafana `Region` dropdown and the alerts above use the `region` label.

These "regions" all share one machine, so they show the multi-region design (discovery, labelling, consensus alerting) rather than real geographic diversity. Real regions are the same manifests applied to clusters in different places, with Prometheus federation or remote-write on top.

### Chaos experiments

Three failure modes, each with a make target and an expected alert. They run against the multi-region overlay deployed with `make kind-up` or Terraform. Under Argo CD, self-heal reverts them within a minute.

| Experiment | What it does | Expected |
|---|---|---|
| `make chaos-partition` | `pulsewatch-us` resolves `example.com` to `127.0.0.1` (a `hostAliases` entry), so only that region loses its path to the target | `TargetDownInSomeRegions` (warn) after 5m. No `TargetDown`, no page, no error budget spent |
| `make chaos-kill-region` | scales the `pulsewatch-us` agent to zero | `ProbeRegionMissing` (warn); `eu` alone keeps alerting |
| `make chaos-kill-region CHAOS_NS=pulsewatch-eu` (after the above) | the last agent goes too | `ProbeAgentsAbsent` (page); the region warnings are inhibited behind it |

`make chaos-heal` (with the same `CHAOS_NS`) undoes the partition and scales the agent back up. `make chaos-alerts` lists what Prometheus has pending and firing, and `make alerts-inbox` shows what was delivered. Change the region with `CHAOS_NS`, the host with `CHAOS_HOST`.

The partition uses `/etc/hosts` instead of a NetworkPolicy, so it cuts one host off from one region and touches nothing outside one Deployment.

**CI** (`chaos` job) runs all three on a fresh kind cluster and checks each one end to end with `scripts/chaos_check.py`. For every experiment it checks that the expected alert fires in Prometheus, reaches the right Alertmanager receiver in the alert sink, and that the alerts which must stay quiet do: no `TargetDown` and no budget burn during the partition, and the region warnings show as inhibited in Alertmanager's API while `ProbeAgentsAbsent` pages. Then it heals everything and waits for the meta alerts to clear.

### Terraform

The whole local platform as code: the kind cluster, the Pulsewatch image built and loaded into it, and the overlay applied (monitoring plus probe regions).

```bash
cd infra/terraform
terraform init
terraform apply                        # overlay=multi-region by default
terraform apply -var overlay=kind      # single region instead
export KUBECONFIG=$(terraform output -raw kubeconfig_path)
terraform destroy
```

- **Providers:** `tehcyx/kind` creates the cluster and `kbst/kustomization` applies the same Kustomize overlays that `kubectl apply -k` uses. There's one source of manifests, applied in priority order (namespaces and RBAC, then workloads).
- **Image:** rebuilt and reloaded only when `src/`, the `Dockerfile` or `pyproject.toml` change (content hash), so a second `terraform apply` changes nothing.
- **Node image** is pinned (`node_image`, kind v0.31's `kindest/node:v1.35.0`, by tag and digest) so the cluster always matches the `kind` CLI that loads the image. Left to the provider default, a provider release moved it to a node `kind load` can't talk to.
- **State** stays local and is git-ignored, along with the generated `kubeconfig`. No backend or account is needed.
- **Provider lockfile.** `.terraform.lock.hcl` is committed and pins exact provider versions with checksums for Linux, macOS (Intel and Apple silicon) and Windows. Every `terraform init` gets the same providers. Without it, `init` picked up a new `tehcyx/kind` release overnight and broke `kind load` with no change in this repo. `make tf-upgrade` moves to the newest versions the constraints allow; review the diff and commit it. `make tf-lock` only adds missing platform checksums. CI's `terraform-lock` job fails if the committed file is missing a provider or a platform and prints the regenerated file. The `terraform` job runs `init -lockfile=readonly`.
- **Needs** `terraform`, `docker` and `kind` (for `kind load`).
- **CI** (`terraform` job): `fmt -check`, `validate`, a real `apply` to a fresh kind cluster, a health check that Prometheus sees both regions, a `plan -detailed-exitcode` that must show no changes, then `destroy`.
- Also runs unchanged on **OpenTofu** (`tofu init && tofu apply`). OpenTofu resolves providers from its own registry, so its first `init` adds `registry.opentofu.org` entries to the lockfile. Don't commit those unless you switch for good.

### GitOps with Argo CD

Argo CD runs in the cluster and deploys the multi-region stack **from Git**. A commit to the default branch is live within about a minute, and anything changed by hand in the cluster is put back.

```bash
make argocd-up                        # kind cluster + image, Argo CD, then Argo CD syncs from GitHub
make argocd-status                    # Applications, sync/health, deployed commit
make argocd-ui                        # http://localhost:8080, prints the admin password
make argocd-up ARGOCD_REVISION=my-branch   # deploy a branch or commit instead of HEAD
```

```
GitHub (this repo) ──poll 60s──► argocd-repo-server ──► ApplicationSet "pulsewatch"
                                                          │ git directory generator:
                                                          │ deploy/k8s/overlays/multi-region/*
                         ┌────────────────────────────────┼─────────────────────────┐
                         ▼                                ▼                         ▼
              pulsewatch-monitoring          pulsewatch-region-eu       pulsewatch-region-us
              (Prometheus, Grafana)          (agent, eu-sim)            (agent, us-sim)
              automated sync · prune · self-heal · AppProject "pulsewatch"
```

- **Same manifests, third way to apply them.** Argo CD runs the same Kustomize overlays as `kubectl apply -k` and Terraform. Nothing is duplicated for GitOps.
- **ApplicationSet, not hand-written Applications.** Each directory under `overlays/multi-region/` becomes an Application. To add a region, copy `region-us/`, rename it, list it in the overlay and push. Argo CD creates the new Application on its own.
- **Least privilege.** The `pulsewatch` AppProject allows one source repo, `pulsewatch*` namespaces and only the cluster-scoped kinds the overlays contain (Namespace, ClusterRole, ClusterRoleBinding). `tests/test_argocd.py` fails if a manifest needs more or the project allows more than it needs.
- **Image.** Argo CD syncs manifests; the image is still built locally and side-loaded with `kind load` (no registry, no account). The repo is public, so Argo CD needs no Git credentials.
- **Local tweaks** (`deploy/argocd/install`): plain HTTP for port-forwarding, 60s Git polling instead of ~3m, and no Dex since there's no SSO.
- **CI** (`argocd` job): installs Argo CD on kind, points the ApplicationSet at the **commit under test**, waits until every Application is Synced and Healthy at that exact SHA, checks Prometheus sees both regions, then deletes a Deployment by hand and checks Argo CD puts it back.

## Design

```
targets.yaml ─► Scheduler ──(one asyncio loop per target, jittered start)──► probe()
                    │                                                         │
                    │                                         ProbeResult (up, status, latency, error)
                    ▼                                                         │
               Storage (SQLite) ◄───────────────────────┬────────────────────┘
                    │                                    ▼
             FastAPI /status, /results          Metrics ─► /metrics ─► Prometheus
```

- Probes never raise: timeouts and connection errors become `up=false` results with an `error` string.
- Latency is measured only for responses that came back; failed connections record no latency, so failures don't skew the percentiles.
- SQLite keeps v0.1 dependency-free. The `Storage` class is the seam for swapping in Postgres later.

## Development

```bash
pip install -e '.[dev]'
ruff check . && ruff format --check .
mypy                          # strict; scope and settings in pyproject.toml
pytest                        # add --cov=pulsewatch for the coverage report CI gates on
```

To get exactly what CI and the image use, install from the hash-locked files instead:
`pip install --require-hashes -r requirements-dev.txt && pip install --no-deps --no-build-isolation -e .`

### Reproducible builds

Every input to a build is pinned, so nothing changes unless a reviewed PR changes it:

- **Python:** `requirements.txt` (runtime), `requirements-build.txt` (hatchling) and `requirements-dev.txt` are pip-compile lockfiles with a hash for every package. The image and CI install with `--require-hashes`, so an unlisted or tampered package fails the build. After editing `pyproject.toml`, run `make lock` (needs `pip install pip-tools`).
- **Images:** the base image and the Prometheus, Alertmanager, Grafana and kind node images are pinned by digest (`name:tag@sha256:…`). The `pins` CI job fails on a tag-only reference and prints the pinned ref; `make pin-images` does the same locally. `docker-compose.yml` is the source of truth for the monitoring images: the `pins` job also fails when a copy in `deploy/k8s/monitoring/` or `ci.yml` differs from it, and `make sync-images` fixes that (the one step a Dependabot image PR needs).
- **CI:** every GitHub Action is pinned to a commit SHA, with its version as a comment.
- **Terraform:** providers come from the committed `.terraform.lock.hcl`.
- **Dependabot** (`.github/dependabot.yml`) opens weekly PRs for pip, the Dockerfile, docker-compose, GitHub Actions and Terraform, and CI vets each one.

### Image scanning

The `image-scan` CI job scans the built image with [Trivy](https://trivy.dev) (Debian packages and Python wheels) on every push:

- **Fails** on a critical vulnerability that has a fix, because that one can be acted on now: a newer base-image digest or `make lock-upgrade`. Everything else (lower severities, criticals with no fix yet) is reported in the job summary but does not block. The policy lives in `scripts/trivy_gate.py`.
- **SBOM:** `sbom.cdx.json` (CycloneDX) lists every package in the image with its version. It is kept, with the full vulnerability report, as the `image-scan` build artifact of each run.
- **Locally:** `make scan` builds the image and runs the same scan (same pinned Trivy, same policy) into `scan/`.

Trivy itself is pinned by digest. Its 0.69.4 to 0.69.6 images were briefly replaced with malicious ones in March 2026 ([GHSA-69fq-xp46-6x23](https://github.com/aquasecurity/trivy/security/advisories/GHSA-69fq-xp46-6x23)), which is the kind of thing a digest pin protects against.

### Releases

A release is a git tag. Pushing `vX.Y.Z` runs the whole CI pipeline on the tagged commit, and only when every job passes does the `release` job publish (version tags only, never `latest`, D-005):

- the image to `ghcr.io/gigaflippy/pulsewatch:vX.Y.Z`, with OCI labels linking it to this repository and the commit;
- a GitHub release with the SBOM (`sbom.cdx.json`) and the Trivy report attached, the pull command pinned by digest, and GitHub's generated changelog.

Before publishing it checks that the tag is exactly `v` + the version in `pyproject.toml` and `src/pulsewatch/__init__.py` (which must agree), that the tagged commit is on the default branch, and that the image has no fixable critical vulnerability. After pushing, it deletes its local copy, pulls the image back by digest and checks that it starts and reports the right version on `/healthz`. It is the only CI job with write access, and it uses the built-in `GITHUB_TOKEN`, no other secret.

Every branch push and pull request runs the same steps as `release-dry-run`: the image goes to a throwaway registry on the runner instead of ghcr.io, and the release notes it would publish appear in the job summary. How to cut a release: [docs/GUIDE.md](docs/GUIDE.md#releasing-a-version).

### Network isolation

Every Pulsewatch namespace starts from a **default-deny** NetworkPolicy (`deploy/k8s/components/default-deny`, included by every overlay), and each workload gets only the connections it needs:

| From | To | Why |
|---|---|---|
| Grafana | Prometheus :9090 | dashboards |
| Pulsewatch dashboard | Prometheus :9090, Alertmanager :9093, alert sink :9095 | target colours; the alert inbox |
| Prometheus | every probe agent :8000 (any namespace), Alertmanager :9093, the Kubernetes API | scraping, alerts, pod discovery |
| Alertmanager | alert sink :9095, public HTTPS | notifications (Telegram) |
| Probe agent | DNS, public internet | probing targets |

Nothing else flows: an agent can't reach Prometheus, Grafana, Alertmanager or another region's agent, the alert sink can't connect anywhere, and the dashboard reaches only Prometheus, Alertmanager and the alert sink (read-only GETs). (Traffic from a pod to its own node is outside NetworkPolicy, and on kind the API server runs on the node, so that one stays reachable; the agent has no API token, `automountServiceAccountToken: false`.) The probe agents' internet rule excludes private ranges, so to probe something on your LAN add its CIDR in `deploy/k8s/base/networkpolicy.yaml`. `kubectl port-forward` still works, since it doesn't go through the pod network.

kind's default CNI (kindnet) enforces NetworkPolicy, and CI proves it: the `kind` and `kind-multi-region` jobs run `make netpol-check` (`scripts/netpol_check.py`), which opens real connections from inside the pods. Forbidden paths must time out or be refused, the agent must still reach the internet, and a temporary allow rule must open one forbidden path and close it again when deleted, so "blocked" can't just mean "the network is broken". `tests/test_networkpolicy.py` checks the whole connection matrix statically as well.

CI (GitHub Actions) runs lint, strict type checking (mypy), tests on Python 3.11 to 3.13 with a 100% coverage gate, the frontend's ESLint, TypeScript and Vitest checks, a Docker build with a smoke test (the image serves the built dashboard and contains no Node), an image vulnerability scan with an SBOM, a release dry run (see [Releases](#releases)), and a full-stack job that runs `promtool check config`, brings up the compose stack, and checks that Prometheus is scraping Pulsewatch and Alertmanager, Grafana serves the provisioned dashboard and a healthy datasource, and an alert travels from a failing probe to the alert sink (see [Alert routing](#alert-routing)).

## How this was built

Pulsewatch is built by Georgi Georgiev with [Claude](https://claude.com/claude-code) as a pair programmer.

- **Georgi** chose the project, the stack and the constraints (zero cost, local infrastructure only), and made the design calls recorded in [DECISIONS.md](DECISIONS.md): what to build (D-001), Terraform over OpenTofu (D-002) and the alert-routing approach (D-003). He reviews and merges every pull request.
- **Claude** wrote most of the code, manifests and CI from that direction. Most of it was done in scheduled overnight runs, each one delivered as a pull request with a description of what changed, why, and how to test it.
- **Every change** passes the full CI suite before merge: lint, unit tests, rule tests, and real deployments to throwaway kind clusters.
- **Manual test runs** by Georgi on his own machine, with photos, are in [docs/testing](docs/testing/). The first one, [13 December 2026](docs/testing/2026-12-13-local-run/README.md), breaks a target on purpose and follows it all the way to the resolved alert.

The pull request history and DECISIONS.md show the work step by step.

## License

MIT, see [LICENSE](LICENSE). Copyright (c) 2026 Georgi Georgiev.

## Roadmap

1. ~~**v0.1:** core probe service, REST API, Prometheus metrics, Docker, CI~~ ✅
2. ~~Grafana dashboard provisioned in compose~~ ✅
3. ~~Kubernetes manifests (Kustomize) running on kind/k3d~~ ✅ (a Helm chart can come later if it's needed; Kustomize is already enough for ArgoCD)
4. ~~Multi-region: probe agents in separate namespaces with distinct `region` labels, one Prometheus discovering all of them, consensus alerting~~ ✅
5. ~~Terraform for the local platform (kind cluster, image, monitoring stack, regions)~~ ✅
6. ~~ArgoCD GitOps deploys (ApplicationSet over the multi-region overlay, automated sync with self-heal, tested on kind in CI)~~ ✅
7. ~~Alert routing (Alertmanager with page/warn routing and inhibition, local alert sink, Telegram from a locally created Secret, tested end to end in CI)~~ ✅

Beyond the original roadmap:

- ~~Committed Terraform provider lockfile, enforced in CI~~ ✅
- ~~Per-target availability SLOs: error-budget recording rules, multiwindow burn-rate alerts, dashboard row~~ ✅
- ~~Chaos experiments (regional partition, lost region, all agents lost), CI-tested on kind, plus meta-monitoring alerts for lost probe agents~~ ✅
- ~~Project guide with architecture diagrams ([docs/GUIDE.md](docs/GUIDE.md))~~ ✅
- Pulsewatch dashboard (D-006), one step per PR: status page, details on click and the alert inbox (also on :9095) in review; `/docs` in the same palette next

### This week (26 Oct – 1 Nov 2026)

Nightly runs take these in order, one per night. A run skips ahead if an item is blocked on a decision.

1. ~~**Reproducible builds:** pinned Python dependency lockfile with hashes, base images pinned by digest, Dependabot for pip, Docker, GitHub Actions and Terraform.~~ ✅
2. ~~**Image scanning:** Trivy scan in CI that fails on fixable critical vulnerabilities, plus an SBOM (list of everything in the image) saved as a build artifact.~~ ✅
3. ~~**NetworkPolicy:** default-deny in every Pulsewatch namespace, with explicit allow rules. CI proves a blocked connection is really blocked.~~ ✅
4. ~~**Persistent Prometheus:** Prometheus on a PersistentVolumeClaim instead of emptyDir. CI proves SLO data survives a pod restart.~~ ✅
5. ~~**Type checking and coverage:** mypy and a test-coverage report in CI.~~ ✅
6. ~~**Watching the watcher:** an always-firing Watchdog alert, and the alert sink reports when the heartbeat stops (Alertmanager or Prometheus down).~~ ✅
7. ~~**Release pipeline:** on a `v*` tag, CI builds the image and creates a GitHub release with the SBOM. On the same tag the image goes to `ghcr.io/gigaflippy/pulsewatch` (version tags only, D-005).~~ ✅

Later: k6 load test of the API, a Helm chart, TCP/DNS/TLS-expiry probes, logs with Loki. Major-version upgrades that Dependabot proposed, each in its own reviewed PR with CI proof: Prometheus v2 → v3 (#23; v3 changed config and UI defaults) and Grafana 11 → 13 (#24; two majors, dashboard and provisioning changes).
