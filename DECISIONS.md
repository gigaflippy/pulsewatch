# Decisions

Open questions from nightly runs. Answer under **Georgi's answer** (one line is enough) and the next run acts on it first.

> Note (2026-10-24): the repository was renamed from `Firstproject` to `pulsewatch`. D-001 below keeps the old name because it records what was true when it was written.

---

## D-001 — What should nightly runs work on? (opened 2026-10-19)

**Status:** resolved — Pulsewatch v0.1 core built on `nightly/2026-10-19-pulsewatch-core`

**Context.** The nightly task is pointed at `gigaflippy/Firstproject`. That repo currently holds only `HELLO.md` (the push test from 2026-10-19). There is no code, no tests, no `main` branch (the default branch is `claude/hello-test`), and no description of what it is for. None of the side projects you've been working on (Pulsewatch, CharmMatch, Хранко, Огледалото, Canary, the drone project) exist as repos under `gigaflippy`. Picking a project and a stack for an empty repo would be guessing, so this run stopped here.

**Options.**

1. **Point the nightly task at a real project repo (recommended).** Push one of your top-priority projects (Pulsewatch or CharmMatch) to its own GitHub repo, even if it's rough, and change the scheduled task to target it.
   - + Runs do real work on code you actually care about: tests, bug fixes, features.
   - + Keeps each project's history clean and separate.
   - − Needs 5 minutes from you to create/push the repo and edit the scheduled task.

2. **Turn Firstproject into one of those projects from scratch.** Tell me which project and, if you have a preference, the stack (e.g. CharmMatch → Vite + React + TypeScript; Pulsewatch → Python service). Next run scaffolds it, adds tests/lint/CI, and builds from there.
   - + Zero setup on your side beyond one line here.
   - − Starts from nothing; any existing code/artifact you have would need to be pasted in or redone.
   - − Repo name "Firstproject" stays misleading unless renamed.

3. **Keep Firstproject as a sandbox.** Runs do small self-contained things only (README, a `main` branch, CI template, a repo-hygiene checklist).
   - + No decisions needed.
   - − Low value; mostly busywork.

**Recommendation:** Option 1 with Pulsewatch or CharmMatch. If you'd rather not create a repo, Option 2 — just name the project and stack.

**Also worth deciding (small):** create a `main` branch as the default? Right now the default branch is `claude/hello-test`, so PRs target that.

**Georgi's answer:** Option 3, a React or Svelte frontend (Vite, TypeScript), served as static files by the dashboard service from option 2. Keep the build order above. Chosen in chat on 2026-12-26 (recorded by Claude at his request).
- React or Svelte is not chosen yet. The first dashboard PR proposes one, with a short reason, and Georgi can change it in review.
- Keep the costs option 3 names in check: one npm lockfile (`npm ci`), Dependabot for npm, a frontend build stage in the existing Dockerfile (no Node in the final image), and frontend lint, typecheck and tests in CI next to the Python jobs. Zero cost (D-001) still applies. Pulsewatch (2026-10-19). Build it in this repo (Option 2).

**Spec (from Georgi's Pulsewatch project notes):** distributed uptime/latency monitor; flagship DevOps portfolio project; zero cost.
- Python/FastAPI probes + API, Docker, GitHub Actions CI
- Local Kubernetes (kind/k3d) instead of paid cloud; Azure/AKS dropped
- Terraform for the local platform, ArgoCD for deploys, Prometheus/Grafana for metrics

**Plan for next run:** scaffold the probe + API service (FastAPI, SQLite/Postgres-ready storage, pytest, ruff, Dockerfile, GitHub Actions). K8s/Terraform/ArgoCD come in later runs.

**Open, non-blocking:** if Pulsewatch code already exists on Georgi's laptop, push it here instead so runs build on it rather than starting fresh.

---

## D-002 — Terraform or OpenTofu for the local platform (roadmap item 5)? (opened 2026-10-20)

**Status:** resolved — Terraform (2026-10-20)

**Context.** Item 5 is infrastructure-as-code for the local platform: create the kind cluster, the namespaces and the monitoring stack from code instead of `make kind-up`. Since 2023, HashiCorp Terraform is under the BUSL 1.1 licence (source-available, not open source). OpenTofu is the Linux Foundation fork under MPL 2.0. It's a drop-in replacement: same HCL, same providers (`tehcyx/kind`, `hashicorp/kubernetes`), same workflow (`tofu plan/apply` instead of `terraform plan/apply`). Using either one for a personal portfolio project is free and allowed. The choice is about what you want the repo to say about you, and it's a licensing call, so it's yours.

**Options.**

1. **Terraform (recommended).**
   - + It's the name in job postings, Canonical's and Team.Blue's included. Recruiters and ATS filters search for "Terraform".
   - + Same skills transfer 1:1 to OpenTofu if an employer uses it.
   - − BUSL licence. That doesn't matter for personal use, but some people care on principle.
2. **OpenTofu.**
   - + Truly open source (MPL 2.0), and it's increasingly adopted, by Canonical-adjacent and open-source-first shops among others.
   - − Less recognised by name. You'd want "Terraform/OpenTofu" in the README and on your CV anyway.
3. **Both: write it for Terraform and test it in CI with OpenTofu too.**
   - + Shows you know the ecosystem split; the HCL is identical.
   - − A bit more CI time and one more thing to explain.

**Recommendation:** Option 1, with a README note that it runs unchanged on OpenTofu. If you care about open-source licensing, Option 3.

**Georgi's answer:** Option 3, a React or Svelte frontend (Vite, TypeScript), served as static files by the dashboard service from option 2. Keep the build order above. Chosen in chat on 2026-12-26 (recorded by Claude at his request).
- React or Svelte is not chosen yet. The first dashboard PR proposes one, with a short reason, and Georgi can change it in review.
- Keep the costs option 3 names in check: one npm lockfile (`npm ci`), Dependabot for npm, a frontend build stage in the existing Dockerfile (no Node in the final image), and frontend lint, typecheck and tests in CI next to the Python jobs. Zero cost (D-001) still applies. Terraform (2026-10-20): it's what job postings ask for. The README notes it also runs on OpenTofu.

---

## D-003 — Alert routing: Telegram, email, or both (roadmap item 7)? (opened 2026-10-21)

**Status:** resolved: Option 3 + Telegram (2026-10-21). Built on `nightly/2026-10-22-alertmanager`: Alertmanager routing + inhibition, local alert sink, Telegram switched on by `make alerts-telegram` / `.env`.

**Context.** Item 7 adds Alertmanager to route the existing alerts (`TargetDown` = page, `TargetDownInSomeRegions` / `TargetSlow` = warn) to a real channel. Every real channel needs a credential that only you can create. It must never be committed: it would live in a git-ignored `.env` for compose and in a Kubernetes Secret you create locally. Both options below are free.

**Options.**

1. **Telegram bot.**
   - + Free, instant, pushes to your phone. Setup is 2 minutes: talk to @BotFather, get a bot token, send the bot a message, read your chat id.
   - + Alertmanager has a native `telegram_configs` receiver, so there's no glue code.
   - − You need a Telegram account. The bot token is a secret you keep locally.
2. **Email over SMTP (e.g. a Gmail app password).**
   - + Every recruiter understands email alerts. Native `email_configs` receiver.
   - − Needs 2FA on the Google account plus an app password, which is a credential tied to your main mailbox. Slower, and alerts can land in spam.
3. **Credential-free first, real channel later.** Build Alertmanager now with the full routing tree (page vs warn, grouping by target, `TargetDown` inhibiting the region and slow alerts for the same target). CI tests it end to end against a local webhook sink. A Telegram/email receiver gets switched on only when a local Secret exists (`make alerts-secret TELEGRAM_BOT_TOKEN=… TELEGRAM_CHAT_ID=…`), so nothing secret ever touches the repo.
   - + Next run can start immediately; the interesting part (routing, inhibition, tests) doesn't depend on the credential.
   - − Until you add a token, alerts only reach the sink and the Alertmanager UI.

**Recommendation:** Option 3 with Telegram as the real channel (Option 1). Answer "3 + Telegram" (or "3 + email") and the next run builds it. You create the bot token yourself whenever you like. No run will ever ask for or store it.

**Georgi's answer:** Option 3, a React or Svelte frontend (Vite, TypeScript), served as static files by the dashboard service from option 2. Keep the build order above. Chosen in chat on 2026-12-26 (recorded by Claude at his request).
- React or Svelte is not chosen yet. The first dashboard PR proposes one, with a short reason, and Georgi can change it in review.
- Keep the costs option 3 names in check: one npm lockfile (`npm ci`), Dependabot for npm, a frontend build stage in the existing Dockerfile (no Node in the final image), and frontend lint, typecheck and tests in CI next to the Python jobs. Zero cost (D-001) still applies. 3 + Telegram (2026-10-21). Build the credential-free Alertmanager now (routing, inhibition, CI-tested against a webhook sink). Telegram is the real channel, switched on only when Georgi creates a local Secret himself. No run asks for or stores the token.

---

## D-004 — Which licence for the repository? (opened 2026-10-24)

**Status:** resolved: MIT (2026-11-03). `LICENSE` added on `nightly/2026-11-04-mit-license`.

**Context.** The repository has no `LICENSE` file. On GitHub, that means "all rights reserved": people can read the code but are not allowed to copy, change or reuse it. For a portfolio project that is legal and fine, but visitors and recruiters often read a missing licence as "unfinished". Choosing a licence is a legal choice about your work, so it is yours. All options below are free.

**Options.**

1. **MIT (recommended).**
   - + The most common licence on GitHub. Short and easy to understand. Anyone can reuse the code if they keep your copyright line.
   - − No patent clause. That does not matter for this project.
2. **Apache-2.0.**
   - + Same freedoms as MIT, plus an explicit patent grant. Common in the Kubernetes and CNCF world.
   - − Longer text. It asks people who change files to mark their changes.
3. **No licence (keep as is).**
   - + Nobody may reuse the code without asking you.
   - − Looks unfinished to many visitors, and nobody can legally fork it to try it.

**Recommendation:** MIT, copyright "Georgi Georgiev". Answer with one word (MIT, Apache-2.0 or none) and the next run adds the file.

**Georgi's answer:** Option 3, a React or Svelte frontend (Vite, TypeScript), served as static files by the dashboard service from option 2. Keep the build order above. Chosen in chat on 2026-12-26 (recorded by Claude at his request).
- React or Svelte is not chosen yet. The first dashboard PR proposes one, with a short reason, and Georgi can change it in review.
- Keep the costs option 3 names in check: one npm lockfile (`npm ci`), Dependabot for npm, a frontend build stage in the existing Dockerfile (no Node in the final image), and frontend lint, typecheck and tests in CI next to the Python jobs. Zero cost (D-001) still applies. MIT (2026-11-03). I want people to be able to fork it and try it.

---

## D-005 — Publish the container image to GitHub's registry? (opened 2026-10-25)

**Status:** resolved: Option 1, publish on version tags only (2026-11-03). Roadmap item 7 builds it.

**Context.** CI builds the Pulsewatch image on every push and then throws it away. The Kubernetes manifests load a locally built image into kind. Publishing the image to GitHub Container Registry (ghcr.io) is free for public images and needs no new account or secret: CI uses the built-in `GITHUB_TOKEN`. It is still publishing something public under your name, so it is your call.

**Options.**

1. **Publish on version tags only (recommended).**
   - + Anyone can run `docker run ghcr.io/gigaflippy/pulsewatch:v0.2.0`. Manifests can point at a real versioned image. It shows a full build → scan → publish → deploy pipeline, which is what DevOps interviews ask about.
   - − A public package appears on your profile. Old versions stay unless you delete them.
2. **Publish on every merge to the default branch, plus tags.**
   - + Always an up-to-date `latest` image.
   - − Many more package versions to clean up. `latest` is a habit interviewers often criticise.
3. **Don't publish.**
   - + Nothing public beyond the source code.
   - − The pipeline stops at "build", and anyone trying it must build the image themselves.

**Recommendation:** Option 1. Answer "1", "2" or "no".

**Georgi's answer:** Option 3, a React or Svelte frontend (Vite, TypeScript), served as static files by the dashboard service from option 2. Keep the build order above. Chosen in chat on 2026-12-26 (recorded by Claude at his request).
- React or Svelte is not chosen yet. The first dashboard PR proposes one, with a short reason, and Georgi can change it in review.
- Keep the costs option 3 names in check: one npm lockfile (`npm ci`), Dependabot for npm, a frontend build stage in the existing Dockerfile (no Node in the final image), and frontend lint, typecheck and tests in CI next to the Python jobs. Zero cost (D-001) still applies. 1 (2026-11-03). Publish on version tags only. A versioned image is enough, I don't want a pile of latest builds.

---

## D-006 — How to build the product UI? (opened 2026-12-15)

**Status:** answered 2026-12-26: option 3. UI work can start.

**Context.** The hardening list is done (item 7, the release pipeline, is in review). Your product direction (2026-12-13): Pulsewatch gets its own dashboard that non-technical people can use: a card per target with a green/yellow/red status and one plain sentence, details one click away, gentle animation, the logo and favicon, one palette everywhere (including `/docs`), and the alert inbox on :9095 as readable alert cards instead of JSON. Prometheus, Alertmanager and Grafana stay as they are.

One fact shapes every option: **each region's agent only knows its own results** (its own SQLite). "Down everywhere" vs "down in one region" is only known to Prometheus, which scrapes all agents. So a page served by one agent can't tell green from yellow from red on its own; the colours have to come from Prometheus (the same queries the alerts use: up in every region = green; down in some regions or `TargetSlow` = yellow; down in every region = red).

**Options.**

1. **Dashboard page inside the existing agent app (FastAPI serves HTML/CSS/JS at `/`).**
   - + Smallest change: one new route and static files, nothing new to deploy.
   - − Each region would show only its own view, so no honest yellow. Fixing that means letting the agents query Prometheus, which reverses a NetworkPolicy rule (agents may not reach monitoring) and couples the probes to the monitoring stack.
2. **A separate dashboard service, same Python package and image, plain HTML/CSS/JS with no build step (recommended).** A new entry point (`pulsewatch-dashboard`, like the alert sink) in the monitoring namespace and in compose. Its backend reads the Prometheus and Alertmanager HTTP APIs and the alert sink, and serves a single page (cards, details on click, alert cards). The font (Space Grotesk, SIL OFL, allowed to bundle) and logo are served from the image, so it works offline.
   - + Correct colours for one or many regions, from the same rules as the alerts. Agents and NetworkPolicy stay as they are; the dashboard gets three new allowed flows (to Prometheus, Alertmanager, sink).
   - + No new language or toolchain: same tests, coverage gate, lockfiles, image, scan and release.
   - − Vanilla JS gets clumsy if the UI grows a lot (many pages, complex state). For cards + details + alerts it is plenty.
3. **A separate frontend app (React or Svelte with Vite and TypeScript), served as static files by the service from option 2.**
   - + Modern frontend stack on your portfolio; component tests; easier to grow into a big UI.
   - − Node, npm lockfile, a second Dependabot ecosystem, a frontend build stage in the Dockerfile and more CI, for a few screens. Your roles are DevOps, so this is effort spent away from what you're showing.

**What to build first (any option).** One PR per step, each with CI proof:
1. The status page: one card per target, colour + one sentence ("Up in every region, 120 ms", "Down in us-sim since 14:02"), logo, favicon, title "Pulsewatch", light/dark palette from `docs/brand`.
2. Details on click: per-region status, latency, uptime over the selected range, last error, links to Grafana and the raw API.
3. The alert inbox as cards (in the dashboard, and `:9095` itself renders the same cards when a browser asks for HTML; JSON stays for scripts and CI).
4. The `/docs` page in the same palette.

**Recommendation:** Option 2, starting with step 1. Answer "2", or "1"/"3", and say if you'd change the order.

**Georgi's answer:** Option 3, a React or Svelte frontend (Vite, TypeScript), served as static files by the dashboard service from option 2. Keep the build order above. Chosen in chat on 2026-12-26 (recorded by Claude at his request).
- React or Svelte is not chosen yet. The first dashboard PR proposes one, with a short reason, and Georgi can change it in review.
- Keep the costs option 3 names in check: one npm lockfile (`npm ci`), Dependabot for npm, a frontend build stage in the existing Dockerfile (no Node in the final image), and frontend lint, typecheck and tests in CI next to the Python jobs. Zero cost (D-001) still applies.
