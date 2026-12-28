import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ALERTS_URL, type AlertInbox, type DashboardStatus } from "./api";
import { App, POLL_MS, THEME_KEY } from "./App";
import { alert, card, inbox, region, status, target } from "./fixtures";

const SERIES = Array.from({ length: 40 }, (_, i) => 100 + i);

const STATUS: DashboardStatus = status({
  targets: [
    target(
      "down",
      [
        region("eu-sim", { up: false, latency_ms: null, latency_series: Array(40).fill(null) }),
        region("us-sim", { up: false, latency_ms: null, latency_series: Array(40).fill(null) }),
      ],
      { name: "blackhole", since: "2026-12-26T14:31:00Z", latency_ms: null, uptime_percent: 12.5 },
    ),
    target(
      "up",
      [
        region("eu-sim", { latency_ms: 100.1, p95_ms: 180, latency_series: SERIES }),
        region("us-sim", { latency_ms: 140.7, p95_ms: 240, latency_series: [...SERIES.slice(0, 39), null] }),
      ],
      { latency_ms: 120.4, uptime_percent: 99.861 },
    ),
  ],
  alerts: [alert({ since: "2026-12-26T14:33:00Z" })],
});

const fetchMock = vi.fn<typeof fetch>();
// GET /api/alerts has its own mock, so the tests above queue only /api/status answers.
const inboxMock = vi.fn<typeof fetch>();
let INBOX: AlertInbox = inbox();
const routed: typeof fetch = (input, init) =>
  String(input) === ALERTS_URL ? inboxMock(input, init) : fetchMock(input, init);

function respond(code: number, body: unknown) {
  fetchMock.mockResolvedValueOnce(new Response(typeof body === "string" ? body : JSON.stringify(body), { status: code }));
}

async function poll() {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(POLL_MS);
  });
}

const clockOptions = { locale: "en-GB", timeZone: "UTC" };

/** The tiles: buttons named "<target>: <state>. <sentence>". */
function findTiles() {
  return screen.findAllByRole("button", { name: /^[^:]+: (OK|Slow|Partial|Down)\./ });
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  INBOX = inbox();
  inboxMock.mockImplementation(() => Promise.resolve(new Response(JSON.stringify(INBOX))));
  vi.stubGlobal("fetch", routed);
});

afterEach(() => {
  cleanup();
  fetchMock.mockReset();
  inboxMock.mockReset();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  window.localStorage.clear();
  delete document.documentElement.dataset.theme;
});

it("shows the NOC wall: header, summary, numbers, tiles, alerts and events", async () => {
  respond(200, STATUS);
  render(<App clockOptions={clockOptions} />);
  const tiles = await findTiles();
  expect(tiles.every((t) => t.getAttribute("aria-expanded") === "false")).toBe(true);
  expect(tiles.map((c) => c.getAttribute("aria-label"))).toEqual([
    "blackhole: Down. Down in every region for 29 min",
    "example: OK. Up in every region, 120 ms",
  ]);
  expect(tiles[0]?.className).toContain("tile--down");
  expect(within(tiles[0] as HTMLElement).getByText("No response · every region")).toBeTruthy();
  expect(within(tiles[0] as HTMLElement).getByText("12.500%")).toBeTruthy();
  expect(within(tiles[1] as HTMLElement).getByText("99.861%")).toBeTruthy();
  // Legend: each region's latest point; us-sim's last point is a gap, so its last known one.
  expect(within(tiles[1] as HTMLElement).getByText("139 ms")).toBeTruthy();
  expect(within(tiles[1] as HTMLElement).getByText("138 ms")).toBeTruthy();
  expect(within(tiles[0] as HTMLElement).getAllByText("no response")).toHaveLength(2);

  expect(screen.getByRole("heading", { level: 1, name: "Pulsewatch" })).toBeTruthy();
  expect(screen.getByLabelText("Regions: eu-sim, us-sim")).toBeTruthy();
  expect(screen.getByText("Live")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Open Grafana" }).getAttribute("href")).toBe("http://localhost:3000");

  const banner = screen.getByRole("region", { name: "Summary" });
  expect(banner.className).toContain("banner--down");
  expect(within(banner).getByRole("heading").textContent).toBe("1 site is down");
  expect(within(banner).getByText("blackhole: down in every region for 29 min.")).toBeTruthy();

  const kpis = screen.getByRole("region", { name: "Key numbers" });
  expect(kpis.textContent).toContain("Responding1 of 2");
  expect(kpis.textContent).toContain("Median latency, now120 ms");
  expect(kpis.textContent).toContain("Slowest p95240 msexample from us-sim");
  expect(kpis.textContent).toContain("Active alerts11 page · 0 warnings");

  const alerts = screen.getByRole("region", { name: /Active alerts/ });
  expect(alerts.textContent).toContain("PageTargetDown");
  expect(alerts.textContent).toContain("blackhole · since 14:33 (27 min)");

  const log = screen.getByRole("log");
  expect(log.getAttribute("aria-live")).toBe("off");
  expect(within(log).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
    "15:00:00failblackhole: no response from eu-sim",
    "15:00:00failblackhole: no response from us-sim",
    "15:00:00okexample responded in 139 ms from eu-sim",
  ]);
  expect(screen.getByRole("link", { name: "/api/status" }).getAttribute("href")).toBe("/api/status");
  expect(fetchMock).toHaveBeenCalledWith("/api/status", expect.anything());
});

it("polls every few seconds; a state change glows once and lands in the feed", async () => {
  respond(200, STATUS);
  render(<App clockOptions={clockOptions} />);
  await findTiles();
  const recovered: DashboardStatus = {
    ...STATUS,
    generated_at: "2026-12-26T15:00:20Z",
    series_start: "2026-12-26T14:50:30Z",
    targets: STATUS.targets.map((t) => ({
      ...t,
      state: "up" as const,
      latency_ms: 50,
      regions: t.regions.map((r) => ({ ...r, up: true, latency_series: SERIES })),
    })),
    alerts: [],
  };
  respond(200, recovered);
  await poll();
  expect(fetchMock).toHaveBeenCalledTimes(2);
  const blackhole = screen.getByRole("button", { name: /^blackhole: OK/ });
  expect(blackhole.className).toContain("tile--changed");
  expect(screen.getByRole("button", { name: /^example: OK/ }).className).not.toContain("tile--changed");
  expect(screen.getByRole("region", { name: "Summary" }).textContent).toContain("All 2 sites are up");
  const rows = within(screen.getByRole("log")).getAllByRole("listitem").map((li) => li.textContent);
  expect(rows).toContain("15:00:20okblackhole: Up in every region, 50 ms");
  expect(rows).toContain("15:00:20okTargetDown resolved for blackhole");
  await act(async () => {
    await vi.advanceTimersByTimeAsync(2000);
  });
  expect(blackhole.className).not.toContain("tile--changed");
});

it("pauses and resumes everything that updates on its own", async () => {
  respond(200, STATUS);
  render(<App clockOptions={clockOptions} />);
  await findTiles();
  fireEvent.click(screen.getByRole("button", { name: "Pause updates" }));
  expect(screen.getByText("Paused")).toBeTruthy();
  const clockText = document.querySelector(".now")?.textContent;
  await poll();
  await poll();
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(document.querySelector(".now")?.textContent).toBe(clockText);
  respond(200, STATUS);
  fireEvent.click(screen.getByRole("button", { name: "Resume live" }));
  await poll();
  expect(fetchMock).toHaveBeenCalledTimes(2);
  expect(screen.getByText("Live")).toBeTruthy();
});

it("starts paused with prefers-reduced-motion", async () => {
  vi.stubGlobal("matchMedia", (q: string) => ({ matches: q === "(prefers-reduced-motion: reduce)" }));
  respond(200, STATUS);
  render(<App clockOptions={clockOptions} />);
  await findTiles();
  expect(screen.getByRole("button", { name: "Resume live" })).toBeTruthy();
  await poll();
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it("is dark by default; the light theme is remembered", async () => {
  respond(200, STATUS);
  const { unmount } = render(<App clockOptions={clockOptions} />);
  await findTiles();
  expect(document.documentElement.dataset.theme).toBe("dark");
  const mark = () => document.querySelector(".brand__mark")?.getAttribute("src");
  const darkMark = mark();
  fireEvent.click(screen.getByRole("button", { name: "Light theme" }));
  expect(mark()).not.toBe(darkMark);
  expect(document.documentElement.dataset.theme).toBe("light");
  expect(window.localStorage.getItem(THEME_KEY)).toBe("light");
  unmount();
  respond(200, STATUS);
  render(<App clockOptions={clockOptions} />);
  await findTiles();
  expect(document.documentElement.dataset.theme).toBe("light");
  expect(screen.getByRole("button", { name: "Dark theme" })).toBeTruthy();
});

it("still switches theme when browser storage throws", async () => {
  const broken = {
    getItem: () => {
      throw new Error("denied");
    },
    setItem: () => {
      throw new Error("denied");
    },
  };
  vi.stubGlobal("localStorage", broken);
  respond(200, STATUS);
  render(<App clockOptions={clockOptions} />);
  await findTiles();
  fireEvent.click(screen.getByRole("button", { name: "Light theme" }));
  expect(document.documentElement.dataset.theme).toBe("light");
});

it("explains an error and keeps the last data, dimmed", async () => {
  respond(200, STATUS);
  render(<App clockOptions={clockOptions} />);
  await findTiles();
  respond(503, { detail: "Prometheus is unreachable: ConnectError" });
  await poll();
  expect(screen.getByRole("alert").textContent).toBe(
    "Can't load the status: Prometheus is unreachable: ConnectError. Showing the last data that loaded.",
  );
  expect(screen.getByRole("main").className).toBe("stale");
});

it("says what is wrong when nothing has loaded", async () => {
  respond(502, "<html>Bad Gateway</html>");
  render(<App clockOptions={clockOptions} />);
  expect((await screen.findByRole("alert")).textContent).toBe("Can't load the status: HTTP 502.");
  fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
  await poll();
  expect(screen.getByRole("alert").textContent).toBe("Can't load the status: Failed to fetch.");
  fetchMock.mockRejectedValueOnce("odd");
  await poll();
  expect(screen.getByRole("alert").textContent).toBe("Can't load the status: odd.");
});

it("has an empty state when no agent reports, and no Grafana link when unset", async () => {
  respond(200, { ...STATUS, targets: [], alerts: [], regions: [], grafana_url: null });
  render(<App clockOptions={clockOptions} />);
  expect(await screen.findByText(/No probe agent is reporting yet/)).toBeTruthy();
  expect(screen.getByText("No alerts firing.")).toBeTruthy();
  expect(screen.getByText("Waiting for the first results…")).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Open Grafana" })).toBeNull();
});

it("shows a loading line first; a lone region says 'this region'", async () => {
  let release: (r: Response) => void = () => undefined;
  fetchMock.mockReturnValueOnce(new Promise<Response>((r) => (release = r)));
  render(<App clockOptions={clockOptions} />);
  expect(screen.getByText("Loading…")).toBeTruthy();
  const lone = status({
    regions: ["local"],
    targets: [target("down", [region("local", { up: false, latency_ms: null, latency_series: [] })], { uptime_percent: null })],
    alerts: [alert({ severity: "warn", name: "Other", target: null, summary: "something" })],
  });
  await act(async () => {
    release(new Response(JSON.stringify(lone)));
  });
  expect(await screen.findByText("No response · this region")).toBeTruthy();
  expect(screen.getByRole("region", { name: /Active alerts/ }).textContent).toContain("WarningOthersomethingstart unknown");
  expect(screen.getByRole("region", { name: "Key numbers" }).textContent).toContain("Median latency, now–");
});

it("shows the alert inbox under the columns, and marks alerts Alertmanager holds back", async () => {
  INBOX = inbox({
    notifications: [card()],
    total: 1,
    held_back: [
      {
        name: "TargetDown",
        severity: "page",
        summary: "x",
        target: "blackhole",
        region: null,
        by: [],
        reason: "Not sent: silenced in Alertmanager.",
      },
    ],
  });
  respond(200, STATUS);
  render(<App clockOptions={clockOptions} />);
  const box = await screen.findByRole("region", { name: /Alert inbox/ });
  expect(within(box).getByText("Alerting path OK: last heartbeat 12s ago.")).toBeTruthy();
  expect(within(box).getByText("blackhole is down from every region")).toBeTruthy();
  const active = screen.getByRole("region", { name: /Active alerts/ });
  expect(within(active).getByText("Not sent: silenced in Alertmanager.")).toBeTruthy();
  expect(inboxMock).toHaveBeenCalledWith(ALERTS_URL, expect.anything());

  // The inbox polls with the page, and its own failure leaves the tiles alone.
  inboxMock.mockImplementationOnce(() => Promise.reject(new TypeError("Failed to fetch")));
  respond(200, STATUS);
  await poll();
  expect(await within(box).findByText(/Can't load the alert inbox: Failed to fetch\./)).toBeTruthy();
  expect(screen.queryByText(/Can't load the status/)).toBeNull();
  expect((await findTiles()).length).toBe(2);
});

it("ignores an aborted inbox request", async () => {
  inboxMock.mockImplementationOnce(() => Promise.reject(new DOMException("gone", "AbortError")));
  respond(200, STATUS);
  render(<App clockOptions={clockOptions} />);
  const box = await screen.findByRole("region", { name: /Alert inbox/ });
  expect(within(box).getByText("Loading the alert inbox…")).toBeTruthy();
});
