# Manual test run — 13 December 2026

The first time Georgi ran the whole stack on his own machine and broke it on purpose. He ran every step and took every photo below. This page was written up with Claude from those photos.

| | |
|---|---|
| **Who** | Georgi Georgiev (run and photos) |
| **Machine** | Acer Nitro 5, Ubuntu, Docker Compose |
| **Code** | default branch on 2026-12-13, before #40–#42 were merged |
| **How** | `docker compose up --build`, then `PULSEWATCH_TARGETS=./targets.yaml docker compose up` for the custom target |
| **Result** | The full loop worked: **break → detect → alert → recover → resolved**. Found 4 issues (listed at the end). |

Times in the alert payloads are UTC (Sofia is UTC+2).

## 1. Start the stack

All five services came up: pulsewatch, prometheus, alertmanager, alert-sink and grafana. The probes started logging `GET https://example.com/ "HTTP/1.1 200 OK"`.

![docker compose logs after start-up](01-stack-up-logs.jpg)

## 2. Break it: add a target that can't exist

A fourth target, `luitenica`, pointed at `https://luitenica.invalid`, a domain that can never resolve, and was checked every 30 s.

![targets.yaml with the luitenica target](02-targets-yaml-luitenica.jpg)

## 3. Detect: Grafana shows it down

Grafana showed **Targets down: 1** and luitenica **DOWN**, while the other three stayed **UP**.

![Grafana with luitenica down](03-grafana-luitenica-down.jpg)

## 4. Alert: `TargetDown` fires

`TargetDown` (severity `page`, "luitenica is down from every region") reached the alert inbox at http://localhost:9095/notifications.

- `startsAt` 11:42:04Z
- received 11:42:14Z

![TargetDown firing in the alert inbox](04-alert-targetdown-firing.jpg)

About 45 minutes later the slower SLO alert also fired: **`ErrorBudgetBurnSlow`** (severity `warn`, "luitenica will run out of its 7d error budget at this rate").

- `startsAt` 12:25:19Z
- received 12:25:49Z

![ErrorBudgetBurnSlow firing](13-alert-errorbudgetburnslow-firing.jpg)

## 5. The API

All checks went through the interactive docs at http://localhost:8000/docs, except the 422 check, which used curl.

| Check | Result |
|---|---|
| `GET /status?window=3600` | luitenica: uptime 0, latency `null`, last result down |
| `POST /targets/luitenica/check` | `up: false`, `status_code: null`, `error: "ConnectError"` |
| `POST /targets/example/check` | `up: true`, `status_code: 200` |
| `POST /targets/banana/check` | **404** `unknown target 'banana'` |
| `GET /status?window=10` | The docs page refused it in the browser (client-side). With `curl -i` the server answered **422**: "Input should be greater than or equal to 60". |

![/status over the last hour](06-api-status-window-3600.jpg)
![On-demand check of luitenica](09-check-luitenica-connecterror.jpg)
![On-demand check of example](10-check-example-up.jpg)
![Unknown target returns 404](11-check-banana-404.jpg)
![Client-side validation in the docs page](07-api-docs-client-validation.jpg)
![Server-side validation with curl: 422](08-curl-status-422.jpg)

## 6. Recover

After luitenica was removed from `targets.yaml`, Grafana went back to **Targets down: 0**.

"Uptime (selected range)" still showed 75% in red, because the 30-minute window still included luitenica's failures (issue 4 below).

![Grafana after recovery](12-grafana-recovered.jpg)

## 7. Resolved

The inbox received `"status": "resolved"` for `TargetDown` with `notification_reason: "all alerts resolved"`.

- `endsAt` 12:27:34Z
- received 12:31:59Z

The ~4.5-minute delay is expected: Alertmanager batches resolved notifications by its group interval, so a flapping site doesn't spam anyone.

This resolved alert has `startsAt` 12:26:49Z, not 11:42:04Z, so it was a second firing of the alert. It is probably from the stack restart when the target was removed; not confirmed.

Removing a target makes its alerts resolve because the data stops, not because the site came back. A real recovery resolves them the same way.

![TargetDown resolved](14-alert-targetdown-resolved.jpg)

## Also observed

- A p95 latency spike on `github-api` (about 4.5 s for about 3 minutes) did **not** alert. That's by design: `TargetSlow` needs p95 above 2 s for 10 minutes.

## Issues found

1. **`targets.yaml` edits are silently ignored.** The README says `cp targets.example.yaml targets.yaml`, but `docker-compose.yml` mounts `${PULSEWATCH_TARGETS:-./targets.example.yaml}`. The edits only took effect with `PULSEWATCH_TARGETS=./targets.yaml`.
2. **The API docs show `additionalProp1`.** Responses have no response models, so the docs show placeholder fields, and the 404 is listed as "Undocumented".
   ![additionalProp1 in the API docs](05-api-docs-additionalprop1.jpg)
3. **Probe errors don't say why.** `"error": "ConnectError"` keeps only the exception type; the reason (DNS failure, refused, TLS…) is lost.
4. **The Grafana "Uptime (selected range)" panel is misleading** right after a target is removed (75% red with every target up).

## Not covered in this run

`TargetSlow`, restart persistence of the SQLite history, kind and multi-region, Telegram delivery, the chaos test, and the Watchdog / dead man's switch (#42 was merged after this run).

## Georgi's notes
##
- **Surprised me:** I opened Grafana a minute after `docker compose up` and it already showed live data. Until now I had only seen the project through CI and PRs, so seeing it run on my own laptop was a different feeling.
- **Learned:** I thought the docs page rejecting `window=10` was the API answering. With `curl -i` I saw the real server response (422). The browser check and the server check are two different things.
- **Like my NOC job:** This is the loop I work in every day: dashboard, alert, recovery. This time I broke it myself and watched every step. Waiting about 4 minutes for the "resolved" message showed me how Alertmanager batches notifications better than any doc did.
- **As a user:** It works, but the raw JSON alert inbox and the Swagger page are not something a non-technical person could use. That's why the next step is hopfuelly Pulsewatch's own dashboard with a clear green/yellow/red status.
- **Next time:** a slow target to trigger `TargetSlow`, restart the API to check the history survives, the Watchdog, and Telegram alerts to my phone.
