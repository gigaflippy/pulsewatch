# Pulsewatch: the project guide

This guide explains the whole project in plain language. Read it from top to bottom once, and you will know what every part does, why it is there, and why it is built that way. The [README](../README.md) is the reference. This file is the story.

**Contents**

1. [What Pulsewatch is](#1-what-pulsewatch-is)
2. [The big picture](#2-the-big-picture)
3. [The life of one probe, from HTTP request to Telegram](#3-the-life-of-one-probe)
4. [The ideas that make it more than a pinger](#4-the-ideas-that-make-it-more-than-a-pinger)
5. [Where everything lives](#5-where-everything-lives)
6. [Four ways to run it, and when to use each](#6-four-ways-to-run-it)
7. [What CI proves on every change](#7-what-ci-proves-on-every-change)
8. [Honest limits](#8-honest-limits)
9. [Lessons learned and common questions](#9-lessons-learned-and-common-questions)
10. [Glossary](#10-glossary)

---

## 1. What Pulsewatch is

Pulsewatch watches websites and APIs and tells you when they break.

On a fixed interval (every 30 seconds by default) it sends an HTTP request to each **target** (for example `https://example.com`). It records whether the target answered with the expected status code and how long the answer took. From those results it produces:

- a REST API with uptime and latency numbers,
- Prometheus **metrics**,
- the **Pulsewatch dashboard**, a page anyone can read: one card per target, green, yellow or red, with one plain sentence,
- a Grafana **dashboard** for the details,
- **alerts** that go to an inbox and, if you switch it on, to your phone through Telegram.

The Python code is small (about 1,400 lines, including the alert inbox, its dead man's switch and the dashboard's backend), plus a small React frontend for the dashboard. The value of the project is everything around it: the same service runs in Docker Compose, in Kubernetes, in several simulated **regions** at once, created by Terraform and kept in sync by Argo CD. CI tests all of it on every pull request, on a real cluster. This is the work a DevOps or SRE team does every day, at a size one person can understand fully.

Everything runs on your own machine. There is no cloud account, no registry and no cost.

---

## 2. The big picture

```mermaid
flowchart LR
    subgraph regions["Probe agents (one per region)"]
        EU["pulsewatch<br/>region eu-sim"]
        US["pulsewatch<br/>region us-sim"]
    end
    T(("Targets<br/>websites / APIs"))
    EU -- "HTTP probe" --> T
    US -- "HTTP probe" --> T

    P["Prometheus<br/>scrapes /metrics<br/>evaluates rules"]
    EU -- "/metrics" --> P
    US -- "/metrics" --> P

    G["Grafana<br/>dashboard"]
    P --> G

    D["Pulsewatch dashboard<br/>one card per target"]
    P --> D

    AM["Alertmanager<br/>routes, groups,<br/>inhibits"]
    P -- "firing alerts" --> AM

    SINK["Alert sink<br/>(local inbox)"]
    TG["Telegram<br/>(optional)"]
    AM --> SINK
    AM -.-> TG
```

Six components, each doing one job:

| Component | Job | Where the code or config is |
|---|---|---|
| **Pulsewatch agent** | Probes targets, stores results in SQLite, serves the API and `/metrics` | `src/pulsewatch/` |
| **Prometheus** | Collects metrics from every agent, computes uptime, latency and SLO numbers, decides which alerts fire | `deploy/prometheus/` |
| **Alertmanager** | Decides who gets told about each alert, and how often | `deploy/alertmanager/` |
| **Alert sink** | A tiny inbox that receives every notification, so alerting can be tested without any account. It also watches the `Watchdog` heartbeat (dead man's switch) | `src/pulsewatch/alertsink.py` |
| **Grafana** | Shows all of it as a dashboard | `deploy/grafana/` |
| **Pulsewatch dashboard** | One card per target for people who don't read graphs: green, yellow or red, from the same conditions as the alerts, across every region (section 4.6) | `src/pulsewatch/dashboard.py` (backend), `frontend/` (page) |

---

## 3. The life of one probe

Follow one request through the whole system. Every step names the file that does it.

```mermaid
sequenceDiagram
    participant S as Scheduler (scheduler.py)
    participant T as Target
    participant DB as SQLite (storage.py)
    participant M as Metrics (metrics.py)
    participant P as Prometheus
    participant AM as Alertmanager
    participant K as Alert sink / Telegram
    S->>T: GET https://example.com (probe.py)
    T-->>S: 503, or timeout
    S->>DB: store result (up=false, error)
    S->>M: pulsewatch_up{target,region} = 0
    P->>M: scrape /metrics every 15s
    Note over P: rules.yml: down from EVERY region for 2m?
    P->>AM: TargetDown fires (severity=page)
    Note over AM: alertmanager.yml: route by severity,<br/>group by target, hold back duplicates
    AM->>K: one notification, receiver "page"
```

1. **Schedule.** `scheduler.py` starts one loop per target. Each loop waits a short random time first, so targets do not all fire at the same moment. Then it probes every `interval_seconds`.
2. **Probe.** `probe.py` sends the request with a timeout. It never raises an exception. A timeout or connection error becomes a result with `up=false` and an `error` string, so one broken target cannot stop the loop. The string says what went wrong: `timeout`, `unexpected status 503`, or for a connection or protocol failure the httpx error class plus the underlying reason, e.g. `ConnectError: Name or service not known` (DNS), `ConnectError: Connection refused` or `ConnectError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: …` (TLS), capped at 200 characters.
3. **Store.** `storage.py` writes the result to SQLite. The `/status` API endpoint reads from here and calculates uptime % and p50/p95 latency. Old rows are deleted every hour (default retention: 72 hours).
4. **Expose.** `metrics.py` updates three series after each probe: `pulsewatch_up` (1 or 0), a latency histogram, and a counter of probes by result. After a failed probe it also sets `pulsewatch_last_error_timestamp_seconds`, whose `error` label says why (the dashboard's "last error"). Another, `pulsewatch_slo_objective`, is set once at startup from `targets.yaml`. Every series has `target` and `region` labels.
5. **Collect.** Prometheus scrapes `/metrics` every 15 seconds. In Kubernetes it finds the agents by itself through the Kubernetes API (service discovery), so a new region needs no config change.
6. **Decide.** Prometheus evaluates `deploy/prometheus/rules.yml` every 15 seconds. If the rule condition stays true for long enough (the `for:` time), the alert fires.
7. **Route.** Alertmanager receives the alert and follows `deploy/alertmanager/alertmanager.yml`: `severity=page` goes to the `page` receiver and `severity=warn` to `warn`. It groups by target, so one broken target gives one message, and it holds back alerts that only repeat what a bigger alert already said (inhibition).
8. **Deliver.** Every receiver delivers to the alert sink. If you created a Telegram bot token on your machine, `page` and `warn` also go to Telegram.
9. **Heartbeat.** One rule, `Watchdog`, fires all the time. Alertmanager sends it to the sink's `heartbeat` receiver every minute. The sink only remembers when it last arrived; if that is too long ago, the alerting path itself is broken (section 4.2).

---

## 4. The ideas that make it more than a pinger

Anyone can write a script that pings a URL. These six ideas are what a reviewer will ask about.

### 4.1 Consensus alerting across regions

One probe location can be wrong: its network can break while the target is fine. So `TargetDown` only pages when the target is down **from every region**:

```promql
max by (target) (pulsewatch_up) == 0
```

`max` over the regions is 0 only when all of them see the target down. If only some regions fail, `TargetDownInSomeRegions` sends a **warning**, not a page. That points to a network-path problem or a bad probe location.

### 4.2 Meta-monitoring: who watches the watchers?

Consensus has a blind spot. A dead agent does not report "down", it reports **nothing**. It silently drops out of the vote, and if every agent dies, `TargetDown` can never fire. Two alerts close the gap:

- `ProbeRegionMissing` (warn): a region that reported in the last hour has stopped.
- `ProbeAgentsAbsent` (page): no agent reports at all, so alerting is blind.

A third, `AlertmanagerNotificationsFailing`, catches a broken delivery path, for example a revoked Telegram token.

That still leaves the alerting machinery itself. If Alertmanager is down, nothing delivers any alert, including the alert that says Alertmanager is down. If Prometheus is down, no rule is evaluated at all. Neither can report its own death, so the check is turned around: a **dead man's switch**. Something sends "still alive" all the time, and the alarm is the *silence*.

- `Watchdog` (in `rules.yml`) is `vector(1)`: always firing, with `severity: none`.
- Alertmanager routes it first, to the `heartbeat` receiver, and resends it every minute (`repeat_interval: 1m`). It never pages and never goes to Telegram.
- The alert sink records the time of each heartbeat instead of storing it (one a minute would push real alerts out of the inbox). `GET /heartbeat` shows `waiting`, `ok` or `missing`.
- **Alertmanager down:** heartbeats stop. After `ALERTSINK_HEARTBEAT_TIMEOUT` (300s, a few missed heartbeats) the sink logs an error and files a firing `HeartbeatMissing` notification under receiver `deadman`; a resolved one follows when heartbeats return.
- **Prometheus down:** Alertmanager keeps the last `Watchdog` until it expires (about 4 minutes) and then sends it as *resolved*. The sink treats a resolved `Watchdog` as "Prometheus stopped" right away.

The CI `kind` job proves both: it stops Alertmanager and waits for `HeartbeatMissing`, starts it and waits for the resolve, then does the same with Prometheus.

The honest limit: the switch lives in the same stack. The sink has no egress (NetworkPolicy), so its alarm stays in its own log and inbox and can't reach your phone, and if the whole machine or cluster dies, the sink dies with it. Production points the same `Watchdog` route at an external heartbeat service (for example Healthchecks.io or PagerDuty's dead man's snitch), which pages when the pings stop. That needs an account, so this project stops here (section 8).

### 4.3 SLOs and error budgets

An **SLO** (service level objective) is a promise such as "this target is up 99.5% of the time over 7 days". The remaining 0.5% is the **error budget**: about 50 minutes of allowed downtime a week.

The **burn rate** says how fast you spend that budget. Burn rate 1 spends it in exactly 7 days. Burn rate 14.4 spends it in about 12 hours.

Why this matters: `TargetDown` needs 2 minutes of *continuous* downtime. A target that fails every third probe never trips it, but users still see errors. `ErrorBudgetBurnFast` catches that. Each burn alert checks a long window (enough budget really spent) and a short window (still failing now), so it fires on real problems and stops soon after recovery. This method comes from the Google SRE Workbook, chapter 5.

### 4.4 Inhibition: one page per outage

During a full outage, many alerts are true at the same time: down, slow, burning budget. Two mechanisms keep this to one page. Alertmanager's `inhibit_rules` hold back the smaller alerts (`TargetDownInSomeRegions`, `TargetSlow`, `ErrorBudgetBurnSlow`) while `TargetDown` fires for the same target. The dashboard shows this: an active alert that Alertmanager holds back says so on its card ("Not sent: TargetDown is firing for the same target"), and only what was really delivered lands in the alert inbox. `ErrorBudgetBurnFast` is kept quiet by its own rule instead: it does not fire for a target where `TargetDown` fired in the last 10 minutes.

### 4.5 One set of manifests, three ways to apply them

The Kubernetes manifests are written once, as Kustomize **overlays** (`deploy/k8s/overlays/`). Three tools apply exactly the same files:

- `kubectl apply -k` (through `make kind-up`), the manual way,
- Terraform (`infra/terraform/`), which also creates the cluster,
- Argo CD (`deploy/argocd/`), which reads them from GitHub and keeps the cluster in sync with Git.

Nothing is copied between them, so they cannot drift apart. Tests enforce that.

### 4.6 A dashboard that gets the colours right across regions

Grafana is for people who read graphs. The Pulsewatch dashboard (http://localhost:8090) is for everyone else, and big enough for a NOC wall. From top to bottom:

- a header with the logo, the regions, a pulsing **Live** dot, the date and time, a **Pause updates** button, a light/dark switch (dark is the default) and **Open Grafana**;
- one summary banner, tinted by the worst state: "All 3 sites are up", or "1 site is down, 1 is slow" and a sentence naming which and where;
- four big numbers: targets responding (with a ring gauge), the median latency now, the slowest p95 (which target, from which region) and the active alerts (page / warning);
- one tile per target: a colour, a word (OK, Slow, Partial, Down), one sentence such as "Up in every region, 120 ms" or "Down in us-sim for 29 min", a live latency chart of the last 10 minutes (one line per region: solid blue, dashed, dotted, so regions differ by more than colour), each region's latest latency and the uptime over 24 hours. The tile is a button: select it (click, or Enter/Space from the keyboard) and its **details** open under the grid;
- the details panel (D-006 step 2): a range switch (1 h, 24 h, 7 d), then one card per region with what is true now (up or down and for how long, latency and p95 now) and over the range (uptime, mean latency, p95, checks and how many failed), and the **last error** with its time ("ConnectError: Connection refused, 14:02, 29 min ago"). Below that, links to Grafana (the overview dashboard filtered to this target and range), to this target's probe results in the agent API, and to the raw JSON, plus a **Show raw response** toggle that prints that JSON in place. Opening the panel moves focus to its heading; **Close details**, Escape or the tile again close it and put focus back on the tile. The range numbers refresh with the page and stop when it is paused;
- on the right, the alerts Prometheus is firing now as cards (Watchdog, the heartbeat, is left out; a card whose alert Alertmanager holds back says why it wasn't sent), and a **Live events** feed: each new chart point ("example responded in 120 ms from eu-sim", "no response from us-sim"), state changes and alerts that start or end, newest first;
- under both columns, the **alert inbox** (D-006 step 3): the dead man's switch in one line ("Alerting path OK: last heartbeat 12s ago", or red "Heartbeat missing") and every notification Alertmanager delivered, one card per alert, newest first: Page (red), Warning (yellow) or Resolved (green), the alert's summary, and in words where, to which receiver, when it arrived and when it started or ended. The newest 8 show; **Show all** opens the rest (up to 50). Links go to the sink's own page on :9095 and to the raw JSON.

The page polls every 5 seconds; the data moves with Prometheus' 15-second scrapes. Accessibility is built in: Pause stops everything that updates on its own, and with `prefers-reduced-motion` the page starts paused and drops its animations; every control works from the keyboard with a visible focus ring and is at least 44 px tall; each tile has a spoken label with its state and sentence; the feed is a `role="log"` that screen readers don't announce row by row; `palette.test.ts` checks WCAG contrast (4.5:1 for text) in both themes.

The hard part is the colour, because **each agent only knows its own region**. A page served by the eu agent can't know that us is failing. Only Prometheus sees every region, so the dashboard is its own small service (`pulsewatch-dashboard`, decision D-006) that asks Prometheus, with the alerts' own conditions:

| Colour | Condition | The alert with that condition |
|---|---|---|
| Red | down in every region: `max by (target) (pulsewatch_up) == 0` | `TargetDown` |
| Yellow | down in some regions but not all, or slow | `TargetDownInSomeRegions`, `TargetSlow` |
| Green | up in every region, not slow | none |

The dashboard reads the conditions as they are now and skips the alerts' `for:` wait, so a tile turns yellow or red a few minutes before the alert fires. "For 29 min" comes from the last change in `pulsewatch_up` over the last 24 hours, at one-minute steps; the uptime is the share of those minutes that were up. The chart is the mean latency per 2-minute window, every 15 seconds; the p95 is the recording rule `TargetSlow` uses; the active alert cards come from Prometheus' `/api/v1/alerts`. The "Open Grafana" link points at `http://localhost:3000` (compose and `make k8s-forward`); set `DASHBOARD_GRAFANA_URL` to change it, or to an empty value to hide it.

The details come from `GET /api/targets/{name}?range=1h|24h|7d`, also from Prometheus: `avg_over_time(pulsewatch_up[range])` for uptime (the same query as Grafana's uptime panel), the latency histogram for the mean and p95, and `increase(pulsewatch_probes_total[range])` for checks and failures. Seven days is the longest range because Prometheus keeps 8. The last error needed one new series, because the reason a probe failed used to live only in each agent's SQLite, which the dashboard may not reach: every agent now exports `pulsewatch_last_error_timestamp_seconds{target, region, error="..."}`, the time of its last failed probe with the reason as a label. There is at most one such series per target and region (a new reason replaces the old one, and reasons are capped at 200 characters), so the label can't grow without bound. The "probe results" link points at `http://localhost:8000` (`DASHBOARD_API_URL`, empty hides it); like Grafana's, it is an address for your browser, not a connection the dashboard makes. The CI `chaos` job checks the colours end to end: when us-sim loses its path to example.com, the card must turn yellow naming us-sim, and green again after the heal.

The alert inbox comes from `GET /api/alerts`, the only part of the dashboard that reads something other than Prometheus. It asks the alert sink for what was delivered (`/notifications`) and its dead man's switch (`/heartbeat`), and Alertmanager for the alerts it holds back (`/api/v2/alerts`, the suppressed ones, with the alert that inhibits them). Those are the two new connections D-006 planned, and the NetworkPolicy allows exactly them (dashboard to Alertmanager :9093 and to the sink :9095); `make netpol-check` proves both are open on a real cluster and that the dashboard still can't reach Grafana or the agents. If one source can't be read, the other still shows, and the inbox names the one that failed. What a card says is decided once, in `pulsewatch/alertcards.py` (standard library only), and used twice: by the dashboard's backend, and by the alert sink itself. Open http://localhost:9095 in a browser and the sink answers with the same cards as a plain page (filters by receiver, no script, light or dark from your system setting); `curl`, scripts and CI still get JSON from `/notifications`, and `?format=json` gives a browser the JSON too. The sink's page doesn't refresh itself: reload it, or use the dashboard, which updates (and pauses) with everything else.

The backend is Python (FastAPI) in the same package and image as the agent. The page is React and TypeScript, built by Vite in a Node stage of the Dockerfile, so the final image carries only the built files and no Node. The fonts (Space Grotesk for names and big numbers, Inter for text, both SIL OFL) and the logo are bundled, so the page works with no internet. The page sends no request anywhere but its own server (a Content-Security-Policy header enforces that).

---

## 5. Where everything lives

```
src/pulsewatch/        the Python service
  config.py              targets.yaml format and PULSEWATCH_* settings
  probe.py               one HTTP probe -> ProbeResult
  scheduler.py           one loop per target, hourly pruning
  storage.py             SQLite: results, uptime %, percentiles
  metrics.py             Prometheus series
  api.py                 FastAPI app: /healthz /targets /status /results /check /metrics, with response models so /docs shows every field; /docs and /redoc carry the Pulsewatch favicon and tab title
  alertsink.py           the local alert inbox (standard library only); JSON for scripts, alert cards for browsers
  alertcards.py          what an alert card says, shared by the sink's page and the dashboard's inbox
  static/inbox.css       the sink page's styles: the dashboard's palette (a test keeps the colours equal)
  dashboard.py           `pulsewatch-dashboard`: reads Prometheus, decides each target's colour, serves the page, /api/status, /api/targets/{name} and /api/alerts (Alertmanager + sink)
  main.py                `pulsewatch` command

deploy/                everything that runs the service
  prometheus/            rules.yml (all alerts), rules.test.yml (their tests), scrape configs
  alertmanager/          routing, Telegram variant, start.sh (chooses which one at start)
  grafana/               datasource + dashboard JSON
  k8s/base/              the agent: Deployment, Service, PVC, NetworkPolicy, targets
  k8s/monitoring/        Prometheus, Alertmanager, alert sink, Grafana, RBAC, NetworkPolicies
  k8s/components/default-deny/  the default-deny NetworkPolicy every overlay namespace includes
  k8s/overlays/kind/           one region, everything in one namespace
  k8s/overlays/multi-region/   eu + us agents in their own namespaces, monitoring shared
  argocd/                Argo CD install (pinned) + the ApplicationSet that deploys the overlays

frontend/              the dashboard page: React + TypeScript, built by Vite into src/pulsewatch/web/
  src/describe.ts        the one sentence on each card
  src/Inbox.tsx          the alert inbox: delivered alerts as cards, the heartbeat line
  src/styles.css         light and dark palette (brand colours from docs/brand); palette.test.ts checks contrast
  package-lock.json      exact npm versions, installed with `npm ci` (install scripts off in .npmrc)

infra/terraform/       creates the kind cluster, loads the image, applies an overlay
scripts/chaos_check.py checks used by the chaos experiments and the Prometheus restart check
scripts/pin_images.py  finds images referenced by tag only, and pins them by digest; syncs image copies from docker-compose.yml
scripts/trivy_gate.py  image-scan policy: fail on fixable critical vulnerabilities, report the rest
scripts/release_meta.py release rules: tag must be v + the code's version; image name; release notes
scripts/release_push.sh push the release image, pull it back by digest, check it runs the right version
scripts/netpol_check.py proves on a live cluster that the NetworkPolicies are enforced
scripts/dashboard_assets.py checks that a running dashboard serves its page, fonts and logo marks (CI)
tests/                 351 tests: code, dashboard, configs, manifests, alerting, Terraform, Argo CD, pins, image scan, NetworkPolicy, releases
requirements*.txt      hash-locked dependencies: runtime, build backend, dev (make lock)
.github/workflows/     CI (16 jobs, plus `release` on version tags; section 7)
.github/dependabot.yml weekly update PRs for every pin (pip, npm, images, actions, Terraform)
Makefile               every command you type: kind-up, argocd-up, chaos-*, alerts-*, frontend
docker-compose.yml     the quickest way to run everything
DECISIONS.md           the decisions you made, with options and reasons
LICENSE                MIT (D-004)
```

When you change something, this table tells you where:

| You want to... | Edit |
|---|---|
| Watch a new website | `targets.yaml` (compose: copy it from `targets.example.yaml` and set `PULSEWATCH_TARGETS=./targets.yaml` in `.env`, or compose keeps probing the example) or `deploy/k8s/base/targets.yaml` (Kubernetes) |
| Change when an alert fires | `deploy/prometheus/rules.yml`, then add a case to `rules.test.yml` |
| Change who gets notified | `deploy/alertmanager/alertmanager.yml` **and** `alertmanager-telegram.yml` (a test fails if they differ) |
| Add a region | copy `deploy/k8s/overlays/multi-region/region-us/`, rename it, list it in the parent `kustomization.yaml` (the copy keeps the default-deny component) |
| Let a workload make a new connection | `deploy/k8s/base/networkpolicy.yaml` (agent) or `deploy/k8s/monitoring/networkpolicy.yaml`, plus the expected flows in `tests/test_networkpolicy.py`. Everything not allowed there is blocked |
| Change the dashboard page | `frontend/src/` (the sentence: `describe.ts`, colours: `styles.css`), then `make frontend-check`. `cd frontend && npm run dev` reloads as you type, against a backend on :8090 |
| Change when a card is green, yellow or red | `classify()` in `src/pulsewatch/dashboard.py` and its tests in `tests/test_dashboard.py`. Keep it in step with `rules.yml` |
| Add an API endpoint | `src/pulsewatch/api.py` (give it a response model, so `/docs` shows real fields) and `tests/test_api.py` |
| Add or upgrade a Python dependency | `pyproject.toml`, then `make lock` (needs `pip install pip-tools`) and commit the `requirements*.txt` it changes |
| Change an image version | the tag in `docker-compose.yml` (the source of truth). Delete the old `@sha256:…`, run `make pin-images`, then `make sync-images` to copy the new ref into `deploy/k8s/monitoring/` and the `env:` block of `ci.yml` |
| Change the version number | `version` in `pyproject.toml` **and** `__version__` in `src/pulsewatch/__init__.py` (the release job refuses a tag if they differ) |
| Take a Dependabot image PR | Dependabot only bumps `docker-compose.yml`, so the `pins` job fails with an annotation on each stale copy. Check out its branch (`gh pr checkout <n>`), run `make sync-images`, commit, push. Then the full CI (stack, kind, chaos) tests the new version |

---

## 6. Four ways to run it

**Before you start**, install what the way you pick needs. Versions that CI uses are the safe choice:

| Tool | Version | Needed for |
|---|---|---|
| Docker (with Compose) | any recent | everything |
| [kind](https://kind.sigs.k8s.io/docs/user/quick-start/#installation) | **v0.31.x** (matches the pinned node image `kindest/node:v1.35.0`) | Kubernetes, Terraform, Argo CD |
| [kubectl](https://kubernetes.io/docs/tasks/tools/) | 1.30 or newer | Kubernetes, Argo CD |
| [Terraform](https://developer.hashicorp.com/terraform/install) | 1.6 or newer (CI uses 1.9.8) | Terraform |
| Python | 3.11 or newer | running tests or the service without Docker |
| Node.js | 22.12 or newer | only for working on the dashboard frontend (the Docker image builds it by itself) |

Optional, for `make k8s-validate`: `kubeconform`, `promtool` (comes with Prometheus) and `amtool` (comes with Alertmanager).

| Way | Command | Use it when | Needs |
|---|---|---|---|
| **Docker Compose** | `docker compose up --build` | You want to see it working in two minutes | Docker |
| **kind + kubectl** | `make kind-up` (add `OVERLAY=deploy/k8s/overlays/multi-region` for two regions), then `make k8s-forward` | You want to see it on Kubernetes and poke at pods | Docker, kind, kubectl |
| **Terraform** | `cd infra/terraform && terraform init && terraform apply` | You want the whole platform from one command, and gone with `terraform destroy` | + Terraform |
| **Argo CD** | `make argocd-up`, then `make argocd-ui` | You want GitOps: merge a change on GitHub and watch the cluster follow | Docker, kind, kubectl |

After any of them, these addresses work (Kubernetes needs `make k8s-forward` running):

| What | Address |
|---|---|
| Pulsewatch dashboard (a card per target and the alert inbox; raw data at `/api/status` and `/api/alerts`) | http://localhost:8090 |
| API docs (every endpoint's fields and types, the 404 for an unknown target, and a "Try it out" button) | http://localhost:8000/docs |
| Prometheus | http://localhost:9090 |
| Grafana | http://localhost:3000 |
| Alertmanager | http://localhost:9093 |
| Alert inbox (alert cards in a browser; JSON at `/notifications`) | http://localhost:9095 |

**A first session that shows everything** (about 15 minutes):

```bash
make kind-up OVERLAY=deploy/k8s/overlays/multi-region
make k8s-forward API_NS=pulsewatch-eu          # leave this running, use a second terminal
make chaos-partition                           # cut region "us" off from example.com
# wait 5 minutes, then:
make chaos-alerts                              # expect TargetDownInSomeRegions, no TargetDown
make alerts-inbox                              # the warning arrived in the "warn" inbox
make chaos-heal
make kind-down
```

Take a screenshot of Grafana while the partition is active. It is the best picture of the project to put in the README. A screenshot of the Pulsewatch dashboard (http://localhost:8090) at the same moment shows the same story for non-technical readers: a yellow tile naming us-sim.

**When something goes wrong:**

| Symptom | Likely cause | What to do |
|---|---|---|
| A target you added to `targets.yaml` never shows up (compose) | Compose probes `targets.example.yaml` unless `PULSEWATCH_TARGETS` is set | Put `PULSEWATCH_TARGETS=./targets.yaml` in `.env` (see `.env.example`), then `docker compose up -d`. `docker compose logs pulsewatch \| grep loaded` lists the targets the agent loaded |
| `docker compose up` fails with "port is already allocated" | Something else uses 8000, 9090, 9093, 9095 or 3000 | Stop the other program, or change the left port number in `docker-compose.yml` |
| Pods stay in `ErrImagePull` / `ImagePullBackOff` | The `pulsewatch:dev` image is not inside the kind cluster | Run `make kind-up` again (it builds and loads the image), or `kind load docker-image pulsewatch:dev --name pulsewatch` |
| `kind load` fails with a containerd error | Your `kind` CLI does not match the node image | Use kind v0.31.x (table above) |
| `make k8s-forward` says "unable to forward" | The pod is not ready yet, or the service is in another namespace | `make k8s-status`. For two regions, add `API_NS=pulsewatch-eu` |
| Grafana panels say "No data" | Prometheus has not scraped yet, or the time range is too short | Wait one minute. Check http://localhost:9090/targets: every target must be `UP` |
| Argo CD apps stay `OutOfSync` or `Missing` | Argo CD polls GitHub every 60 seconds, or the branch does not exist | Wait one minute, then `make argocd-status`. `ARGOCD_REVISION` must be a pushed branch or commit |
| No Telegram message | Token or chat id is wrong, or you did not message the bot first | `make alerts-inbox` shows what Alertmanager sent. Alertmanager logs show the Telegram error (they contain the token, so do not paste them anywhere) |
| `image-scan` fails in CI | A critical vulnerability with a fix is in the image. The job summary lists each CVE, its package and the version that fixes it | A Debian package: merge Dependabot's `python:3.13-slim` digest bump (or pin the newer digest yourself). A Python package: `make lock-upgrade`. Then `make scan` to confirm |
| The `release` job fails with "tag … does not match" | The tag is not `v` + the version in the code | Delete the tag, set the version in both files, merge, tag again (section 7) |
| The dashboard says "Can't load the status: Prometheus is unreachable" | Prometheus is still starting, or `DASHBOARD_PROMETHEUS_URL` is wrong | Wait half a minute. Compose and kind set it to `http://prometheus:9090` |
| The dashboard shows "No probe agent is reporting yet" | Prometheus has no `pulsewatch_up` yet: the agents are starting, or none runs | Wait 30 seconds. Then check http://localhost:9090/targets |
| The dashboard page says the frontend is not built | `pulsewatch-dashboard` runs from a source checkout without a build | `make frontend`, or use the Docker image, which builds it |
| A test fails after you edit a config | The tests check that files agree with each other | Read the assertion message. It names the two things that differ |

---

## 7. What CI proves on every change

CI (`.github/workflows/ci.yml`) runs 16 jobs on every push, and a 17th, `release`, on version tags. Most finish in 1 to 3 minutes. `chaos` takes about 20.

| Job | What it proves |
|---|---|
| `lint` | Code style (ruff, at the locked version) |
| `typecheck` | The code, scripts and tests pass mypy in strict mode (the service code is fully annotated and ships a `py.typed` marker) |
| `frontend` | The dashboard frontend passes ESLint, the TypeScript compiler (strict) and its Vitest tests (sentences, summary and numbers, the live events feed, charts, rendering, polling, the details panel (open, close, focus, ranges, raw response), the alert inbox (cards, heartbeat, show all, a source that can't be read, held-back notes), pause and reduced motion, themes, errors, and WCAG contrast of the palette). It runs in the Dockerfile's `frontend-check` stage, so it uses the same pinned Node image and `npm ci` lockfile install as the image build |
| `test` | 351 unit and config tests on Python 3.11, 3.12 and 3.13, installed from the hash-locked `requirements-dev.txt`, with a coverage gate: the run fails if any line or branch of `src/pulsewatch` is not covered (100%; a line that can't be tested needs an explicit `# pragma: no cover`) |
| `pins` | Every image the repo pulls is pinned by digest (if not, the job prints the pinned refs to commit), and every copy of a `docker-compose.yml` image matches it (if not, an annotation on each stale line says to run `make sync-images`). The lockfiles install with `--require-hashes` and satisfy `pyproject.toml` (`pip check`) |
| `docker` | The image builds and the container answers `/healthz`. The same image started as `pulsewatch-dashboard` serves the built page with its scripts, fonts and logo marks, and the final image has no Node |
| `image-scan` | Trivy scans the image (Debian packages and Python wheels). It fails on a **critical vulnerability that has a fix**, and reports everything else in the job summary. The SBOM (`sbom.cdx.json`, CycloneDX: every package in the image with its version) and the full report are saved as the `image-scan` build artifact. Run the same scan locally with `make scan` |
| `stack` | The full compose stack runs, probing the targets file that `PULSEWATCH_TARGETS` names (its log line lists them). Alert rules pass their unit tests (`promtool test rules`). Routing goes to the right receiver (`amtool`). A target that is always down produces `TargetDown`, and it arrives in the `page` inbox. The `Watchdog` heartbeat reaches the sink. The dashboard serves its page and colours the always-down target red and `example` green; its details report the always-down target's failure reason and failed checks, and refuse an unknown target (404) or range (422); its alert inbox shows the delivered page and warning as cards, marks the warning Alertmanager inhibited as held back by `TargetDown`, and reports the heartbeat OK; the sink answers a browser with the same cards as HTML and scripts with JSON |
| `k8s-manifests` | Every overlay renders and is valid Kubernetes (kubeconform, strict) |
| `kind` | One region on a real kind cluster: API, scrape, Grafana dashboard, the Pulsewatch dashboard reading Prometheus, Alertmanager and the alert sink through the NetworkPolicy (status, details and the alert inbox), results survive a pod restart, the SLO history survives a Prometheus restart (once a newly started Prometheus answers, the same samples are there for the same moment as before), alert routing, Telegram on/off with a fake token, and the dead man's switch: with Alertmanager stopped, then Prometheus, the sink reports `HeartbeatMissing`, and the heartbeat returns when each comes back. `make netpol-check`: forbidden connections are blocked from inside the pods, and a temporary allow rule opens one and closes it again (proof that the CNI enforces NetworkPolicy) |
| `kind-multi-region` | Two regions: Prometheus discovers both and sees two distinct `region` labels across namespaces, and the dashboard shows one card per target with both regions on it. `make netpol-check`: the agents can't reach each other or the monitoring stack |
| `chaos` | All three chaos experiments: the right alert fires, reaches the right receiver, and the wrong alerts stay quiet. The dashboard card turns yellow naming us-sim during the partition, and green again after the heal |
| `argocd` | Argo CD deploys the commit under test, all apps reach Synced/Healthy, and a deleted Deployment comes back by itself |
| `terraform-lock` | The provider lockfile is complete for every platform |
| `terraform` | `terraform apply` builds the whole platform, a second `plan` shows no changes, `destroy` cleans up |
| `release-dry-run` | The release pipeline works, without publishing: the same build, scan and SBOM as a real release, a push to a throwaway registry on the runner, then the image is pulled back by digest and must start and report the code's version. The release notes it would publish are in the job summary. Skipped on tags |
| `release` | Only on a `vX.Y.Z` tag, after every other job passed: publishes the image to ghcr.io and creates the GitHub release (below). Skipped everywhere else |

Failing Kubernetes jobs print pod status, events and logs as **annotations** on the PR, so you can debug from the checks page.

### Releasing a version

A release is a git tag; nothing is published from a branch. To release the code as it is on the default branch:

1. Pick the version and make the code say it: `version` in `pyproject.toml` and `__version__` in `src/pulsewatch/__init__.py`. For the first release the code already says `0.1.0`, so `v0.1.0` needs no change. Otherwise change both in a PR and merge it.
2. Tag the merged commit and push the tag:
   ```bash
   git switch <default branch> && git pull
   git tag -a v0.1.0 -m "Pulsewatch v0.1.0"
   git push origin v0.1.0
   ```
3. Watch the CI run for the tag in the Actions tab. When every job is green, `release` publishes `ghcr.io/gigaflippy/pulsewatch:v0.1.0` and the GitHub release with `sbom.cdx.json` and `trivy.txt` attached.
4. The first time only: open the package (your GitHub profile, Packages, `pulsewatch`) and check its visibility. Set it to public if you want anyone to `docker pull` it.

The release job stops, before publishing anything, if the tag is not exactly `v` + the code's version (it says which version it expected), if the tagged commit is not on the default branch, or if any other job fails. To retry after a fix: delete the tag (`git push --delete origin v0.1.0`, `git tag -d v0.1.0`), merge the fix, tag again. Re-running a release that already published only refreshes its attached files. Versions are never overwritten with `latest`.

---

## 8. Honest limits

These are deliberate trade-offs for a local, zero-cost project. Each one says what a production setup would do instead.

- **The regions are simulated.** "eu-sim" and "us-sim" run on the same laptop, so they show the design (discovery, labels, consensus) and not real geographic diversity. Real regions are the same manifests on clusters in different places, with Prometheus federation or remote-write on top.
- **SQLite allows one writer.** Each region therefore runs exactly one agent (`replicas: 1`, `strategy: Recreate`). You scale out by adding regions, not replicas. `storage.py` is the place to swap in Postgres.
- **Prometheus keeps its data on one local volume.** The TSDB lives on a 2Gi PersistentVolumeClaim (`prometheus-data`), so a pod restart keeps the 7-day SLO history; CI restarts Prometheus and checks that it does. On kind the volume is a directory on the node (the `local-path` provisioner), so deleting the cluster still deletes the history, and a fresh cluster starts with a short history in which a short failure counts for a lot (`ErrorBudgetBurnSlow` can warn early). `--storage.tsdb.retention.size=1536MB` keeps it below the volume size. Production would use replicated storage, or remote-write to long-term storage (Thanos, Mimir), and run two Prometheus replicas.
- **The dead man's switch is inside the stack.** The alert sink notices when Alertmanager or Prometheus stops, but it can only log it and file it in its own inbox: it has no route to your phone, and it goes down with the machine. Production sends the `Watchdog` heartbeat to an external service that pages when the pings stop (section 4.2).
- **Images are scanned when they are built, not afterwards.** A CVE published next week is only caught by the next CI run (Dependabot's weekly PRs trigger one). Production would also rescan the images that are deployed, on a schedule, or let the registry do it. Critical vulnerabilities with no fix yet pass the gate on purpose; they show up in the job summary.
- **NetworkPolicies are by address and port, not by name.** The agent may reach any public address on any port (a target can be anywhere), and Prometheus reaches the Kubernetes API by port on private ranges, because the API server's address differs per cluster. Policies can't say "only api.telegram.org"; production would add an egress proxy or a CNI with DNS-aware policies (Cilium, Calico Enterprise). Traffic from a pod to its own node is outside NetworkPolicy, so on single-node kind every pod can still open a connection to the API server and the kubelet. Only Prometheus has an API token, and it can only read pods.
- **The dashboard shows the conditions, not the alerts.** A tile turns yellow or red as soon as the regions disagree or all fail, while the alert waits its `for:` time (2 to 10 minutes) before it fires. A short blip can therefore turn a tile yellow and back without any alert. "For 29 min" is accurate to the minute and looks back 24 hours; an older change reads "for over 24 hours". The active alert cards show what Prometheus fires; the alert inbox below shows what Alertmanager delivered. The inbox lives in the sink's memory (the last 500 notifications), so it is empty again after the sink restarts, and the dashboard shows the newest 50. The sink's page on :9095 uses your system font: the dashboard's bundled fonts are not copied into the sink. The live events feed is built in the browser from successive polls, so it starts empty-ish on each page load and has no history. The "last error" is what each agent has seen since it last started: a restarted agent shows "none" until its next failure, and the details' check counts are Prometheus' estimates (`increase()`), so they can be off by one. The "probe results" link opens one region's agent, whichever `:8000` is forwarded to.
- **No authentication anywhere.** It is a local stack. Compose publishes every port on `127.0.0.1` only, and in Kubernetes you reach things through `kubectl port-forward`. Grafana's `admin/admin` is a local default.
- **The image is side-loaded, not pulled.** `kind load` puts the image into the cluster directly, so no registry is needed. Argo CD therefore syncs manifests but not image versions. Released versions are on ghcr.io (section 7), but the manifests keep the local image so the stack runs with no registry and no network.
- **Reproducible, not bit-for-bit identical.** Every input is pinned (Python packages with hashes, base and monitoring images by digest, actions by commit SHA, Terraform providers by lockfile), but `apt` packages inside the base image and file timestamps are not, so two builds of the same commit give the same software, not the same image digest. Argo CD's own install manifests are pinned by version, not digest. Dependabot bumps `docker-compose.yml` on its own, so its PR for a monitoring image stays red until `make sync-images` copies the new ref into `deploy/k8s/monitoring/` and `ci.yml` on the same branch. The other route, letting Dependabot's Kubernetes support bump the manifests too, would open a second PR per image, and nothing updates the CI env copy, so one source plus a sync command is simpler.
- **Releases are by hand.** The version number is still `0.1.0`, and nothing bumps it or tags it for you: you decide when a version is ready (section 7, *Releasing a version*). Release images are signed by nothing but the registry's digest; production would also sign them (cosign) and attach build provenance.

---

## 9. Lessons learned and common questions

**Real problems from building this, and what fixed them:**

1. **The pod that crashed for no reason.** On Kubernetes, the agent crashed at startup with "PULSEWATCH_PORT: unable to parse `tcp://10.96.x.x:8000` as an integer". Cause: Kubernetes injects Docker-link style environment variables for every Service, and a Service named `pulsewatch` produces `PULSEWATCH_PORT`, which collides with the app's own `PULSEWATCH_*` settings. Fix: `enableServiceLinks: false` on every pod, and a regression test that fails if anyone removes it.
2. **CI went red overnight with no change in the repo.** The Terraform job failed one morning. Cause: there was no provider lockfile, so `terraform init` picked up a new `tehcyx/kind` provider release that broke `kind load`. Fix: commit `.terraform.lock.hcl`, pin the kind node image, and a CI job that fails if the lockfile is incomplete. Lesson: an unpinned dependency is a change you did not review. The same lesson later went everywhere: Python lockfiles with hashes, images by digest, actions by commit SHA, and Dependabot so that pins don't rot.
3. **Argo CD stuck in ImagePullBackOff.** Argo CD's Redis image comes from `public.ecr.aws`, which rate-limits, and upstream sets `imagePullPolicy: Always`. Fix: pre-pull the images with retries in CI, and patch the policy to `IfNotPresent`.
4. **CI went red overnight again, and pinning didn't help.** One morning the `argocd` job failed on every branch, including ones nobody had touched, with every image pinned by digest. `docker pull` worked; `kind load docker-image` failed with `ctr: content digest …: not found`. Cause: GitHub's runners changed overnight, and their Docker now stores images in containerd, which keeps only this machine's platform of a multi-platform image. `kind load` tried to export all platforms and found layers missing. Fix: export only `linux/amd64` (`docker save --platform`) and load that archive, with the kind node pulling the image itself as a fallback; both paths print their real error. Lessons: pinning your own inputs doesn't pin the CI machine, and a step that fails with only "exit code 1" should be made to say why before you guess.

**Common questions about the design:**

- *Why not just alert when a probe fails?* One location can be wrong. Consensus across regions removes false pages from a bad vantage point, and the partial case still produces a warning.
- *What if the monitoring itself dies?* `ProbeRegionMissing` and `ProbeAgentsAbsent` cover lost probe agents, and `AlertmanagerNotificationsFailing` covers a broken receiver. Alertmanager being down is not covered (section 4.2).
- *Why SLO burn rates on top of TargetDown?* TargetDown misses intermittent failures. A burn rate measures how fast the error budget goes, with a long and a short window so it is neither noisy nor slow to clear.
- *Why is the dashboard a separate service, not a page in the agent?* Each agent only knows its own region, so a page in the agent could never say "down in us-sim, up elsewhere". Letting the agents query Prometheus would break the NetworkPolicy rule that agents can't reach the monitoring stack. A separate service in the monitoring namespace reads Prometheus, and the agents stay as they are (D-006).
- *Why React, and why a build step for a few cards?* D-006 chose a real frontend stack (React or Svelte with Vite and TypeScript). React is proposed because it is the most widely used, and component tests with Testing Library are standard practice. The cost is contained: one lockfile installed with `npm ci`, Dependabot for npm, a build stage in the existing Dockerfile and one CI job, and no Node in the shipped image.
- *Why Kustomize and not Helm?* There is one app with small differences per environment. Overlays express that directly, and kubectl and Argo CD support them with no extra tool.
- *Is the build reproducible?* Every input is pinned: Python packages by version and hash (`requirements*.txt`, installed with `--require-hashes`, so a tampered or unlisted package fails the build), images by digest (a tag can be re-pushed; a digest can't), GitHub Actions by commit SHA, Terraform providers by lockfile. Dependabot opens a weekly PR per ecosystem, and CI decides whether it's safe. So nothing changes unless a reviewed PR changes it.
- *How do you know the image is safe to ship?* CI scans every build with Trivy and fails on a critical vulnerability that has a fix. Lower severities and criticals with no fix yet are reported, not blocking, because a gate nobody can make green gets ignored. Each run keeps an SBOM (CycloneDX), so when a new CVE is announced you can check which builds contain the package without rebuilding anything.
- *What can a compromised pod reach?* Very little. Every namespace is default-deny, and each workload has only the connections in the table in the README ("Network isolation"). A compromised probe agent can reach the internet (that is its job) but not Prometheus, Grafana, Alertmanager or another region, and it has no Kubernetes API token. CI checks this on a real cluster, including a control that proves the CNI enforces the policies at all, because on a CNI that ignores NetworkPolicy the YAML would apply cleanly and do nothing.
- *How do you keep secrets out of Git?* The Telegram token only exists on the owner's machine. It goes into a git-ignored `.env` or a Kubernetes Secret created from your shell, and Alertmanager reads it from a 0600 file, never from a config file.
- *What would you change for production?* Real clusters per region, a registry with signed images, replicated Prometheus storage or remote-write, authentication in front of the UIs, and Postgres instead of SQLite.

---

## 10. Glossary

| Term | Meaning here |
|---|---|
| **Target** | A URL that Pulsewatch probes |
| **Probe** | One HTTP request to a target, with a timeout |
| **Agent** | One running Pulsewatch process. There is one per region |
| **Region** | A label (`eu-sim`, `us-sim`) that says where a probe came from |
| **Scrape** | Prometheus fetching `/metrics` from an agent |
| **Recording rule** | A Prometheus query saved as a new series, for example `pulsewatch:target_up` |
| **Alert rule** | A query that fires an alert when it stays true for the `for:` time |
| **Pulsewatch dashboard** | The page at :8090 with one card per target, colours from Prometheus. Not the same as the Grafana dashboard |
| **Vite** | The tool that builds the dashboard's TypeScript and CSS into a few static files |
| **Dead man's switch** | An alarm that goes off when an "I'm alive" signal stops, for parts that can't report their own failure (here: the `Watchdog` heartbeat) |
| **Severity** | `page` (wake someone up) or `warn` (look at it during the day) |
| **Receiver** | Where Alertmanager sends a notification: `page`, `warn`, `default` |
| **Inhibition** | Alertmanager holding back an alert because a bigger one already covers it |
| **SLO / error budget / burn rate** | The availability promise / the downtime it allows / how fast that allowance is being spent (section 4.3) |
| **Meta-monitoring** | Alerts about the monitoring system itself |
| **kind** | "Kubernetes in Docker": a real cluster that runs as containers on your laptop |
| **Kustomize overlay** | A folder that takes the base manifests and changes a few things (namespace, region, image tag) |
| **GitOps** | The cluster follows what is in Git. Argo CD makes that happen |
| **ApplicationSet** | An Argo CD object that creates one Application per folder it finds |
| **IaC** | Infrastructure as code. Here: Terraform describes the cluster and what runs on it |
| **Lockfile** | A file listing the exact version (and here the hash) of every dependency, so every install gets the same packages: `requirements*.txt`, `.terraform.lock.hcl` |
| **Digest** | The `sha256:…` content hash of an image. Unlike a tag, it always means the same bytes |
| **Dependabot** | GitHub's bot that opens PRs to update pinned versions |
| **Chaos experiment** | Breaking something on purpose to prove the alerts work |
