import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { DashboardStatus, TargetDetails } from "./api";
import { App, POLL_MS } from "./App";
import { formatAgo, formatChecks, formatPercent, regionLabel, regionSentence } from "./describe";
import { inbox, region, status, target } from "./fixtures";

const STATUS: DashboardStatus = status({
  targets: [
    target(
      "degraded",
      [
        region("eu-sim", { latency_ms: 120.4, p95_ms: 410, since: "2026-12-26T12:55:00Z" }),
        region("us-sim", { up: false, latency_ms: null, since: "2026-12-26T14:31:00Z" }),
      ],
      { since: "2026-12-26T14:31:00Z", uptime_percent: 75 },
    ),
    target("up", [region("eu-sim"), region("us-sim")], { name: "github-api" }),
  ],
});

function details(range: TargetDetails["range"], name = "example"): TargetDetails {
  return {
    name,
    range,
    range_seconds: { "1h": 3600, "24h": 86400, "7d": 604800 }[range],
    generated_at: "2026-12-26T15:00:05Z",
    regions: [
      {
        region: "eu-sim",
        uptime_percent: 99.861,
        latency_ms: 118.2,
        p95_ms: 390,
        checks: 1440,
        failed: 2,
        last_error: { message: "unexpected status 503", at: "2026-12-26T09:12:00Z" },
      },
      {
        region: "us-sim",
        uptime_percent: range === "1h" ? 48.333 : 50.5,
        latency_ms: null,
        p95_ms: null,
        checks: 1440,
        failed: 0,
        last_error: { message: "ConnectError: Connection refused", at: "2026-12-26T15:00:00Z" },
      },
    ],
    grafana_url: `http://localhost:3000/d/pulsewatch-overview/?var-target=${name}&from=now-${range}&to=now`,
    api_url: `http://localhost:8000/targets/${name}/results`,
  };
}

const fetchMock = vi.fn<typeof fetch>();
const clockOptions = { locale: "en-GB", timeZone: "UTC" };
function defaultAnswer(url: string): Response {
  const u = new URL(url, "http://dash");
  const name = decodeURIComponent(u.pathname.split("/").pop() ?? "");
  return new Response(JSON.stringify(details(u.searchParams.get("range") as TargetDetails["range"], name)));
}
let detailsAnswer = defaultAnswer;

beforeEach(() => {
  detailsAnswer = defaultAnswer;
  vi.useFakeTimers({ shouldAdvanceTime: true });
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockImplementation((input) => {
    const url = String(input);
    if (url === "/api/status") return Promise.resolve(new Response(JSON.stringify(STATUS)));
    if (url === "/api/alerts") return Promise.resolve(new Response(JSON.stringify(inbox())));
    return Promise.resolve(detailsAnswer(url));
  });
});

afterEach(() => {
  cleanup();
  fetchMock.mockReset();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function detailCalls(): string[] {
  return fetchMock.mock.calls.map(([u]) => String(u)).filter((u) => u.startsWith("/api/targets/"));
}

async function openExample() {
  render(<App clockOptions={clockOptions} />);
  const tile = await screen.findByRole("button", { name: /^example: Partial/ });
  fireEvent.click(tile);
  const panel = await screen.findByRole("region", { name: /^example/ });
  await within(panel).findByText("99.861%");
  return { tile, panel };
}

it("opens the details under the grid from a tile, with focus on its heading", async () => {
  const { tile, panel } = await openExample();
  expect(tile.getAttribute("aria-expanded")).toBe("true");
  expect(tile.getAttribute("aria-controls")).toBe("details");
  expect(tile.className).toContain("tile--selected");
  expect(panel.id).toBe("details");
  expect(document.activeElement).toBe(within(panel).getByRole("heading", { level: 2 }));
  expect(detailCalls()).toEqual(["/api/targets/example?range=24h"]);

  expect(within(panel).getByText("Down in us-sim for 29 min")).toBeTruthy();
  const [eu, us] = within(panel).getAllByRole("article");
  expect(eu?.className).toContain("region--up");
  expect(eu?.textContent).toContain("Up for 2 h 5 min");
  expect(eu?.textContent).toContain("Latency now120 ms");
  expect(eu?.textContent).toContain("p95 now410 ms");
  expect(eu?.textContent).toContain("Uptime, last 24 hours99.861%");
  expect(eu?.textContent).toContain("Mean latency, last 24 hours118 ms");
  expect(eu?.textContent).toContain("Checks, last 24 hours1,440 (2 failed)");
  expect(eu?.textContent).toContain("Last error unexpected status 503 (09:12, 5 h 48 min ago)");
  expect(us?.className).toContain("region--down");
  expect(us?.textContent).toContain("Latency nowno response");
  expect(us?.textContent).toContain("Checks, last 24 hours1,440 (none failed)");
  expect(us?.textContent).toContain("ConnectError: Connection refused (15:00, just now)");

  expect(within(panel).getByRole("link", { name: "Open in Grafana" }).getAttribute("href")).toBe(
    "http://localhost:3000/d/pulsewatch-overview/?var-target=example&from=now-24h&to=now",
  );
  expect(within(panel).getByRole("link", { name: "Probe results (API)" }).getAttribute("href")).toBe(
    "http://localhost:8000/targets/example/results",
  );
  expect(within(panel).getByRole("link", { name: "Raw data" }).getAttribute("href")).toBe(
    "/api/targets/example?range=24h",
  );
});

it("switches range, keeps it for the next target, and never shows another range's numbers", async () => {
  const { panel } = await openExample();
  const group = within(panel).getByRole("group", { name: "Range" });
  expect(within(group).getByRole("button", { name: "Last 24 hours" }).getAttribute("aria-pressed")).toBe("true");
  let release: () => void = () => undefined;
  fetchMock.mockImplementationOnce(
    (input) => new Promise<Response>((r) => (release = () => r(detailsAnswer(String(input))))),
  );
  fireEvent.click(within(group).getByRole("button", { name: "Last 1 hour" }));
  expect(within(group).getByRole("button", { name: "Last 1 hour" }).getAttribute("aria-pressed")).toBe("true");
  // Until the 1 h answer is in, no 24 h number is shown as if it were 1 h.
  expect(within(panel).getByText("Loading the last 1 hour…")).toBeTruthy();
  expect(within(panel).queryByText("99.861%")).toBeNull();
  await act(async () => release());
  expect(await within(panel).findByText("48.333%")).toBeTruthy();
  expect(within(panel).getAllByText("Uptime, last 1 hour")).toHaveLength(2);
  expect(within(panel).getByRole("link", { name: "Raw data" }).getAttribute("href")).toBe("/api/targets/example?range=1h");

  fireEvent.click(screen.getByRole("button", { name: /^github-api: OK/ }));
  const other = await screen.findByRole("region", { name: /^github-api/ });
  expect(within(within(other).getByRole("group", { name: "Range" })).getByRole("button", { name: "Last 1 hour" }).getAttribute("aria-pressed")).toBe("true");
  expect(screen.getByRole("button", { name: /^example: Partial/ }).getAttribute("aria-expanded")).toBe("false");
  expect(detailCalls()).toContain("/api/targets/github-api?range=1h");
});

it("shows the raw response one click away", async () => {
  const { panel } = await openExample();
  const toggle = within(panel).getByRole("button", { name: "Show raw response" });
  expect(toggle.getAttribute("aria-expanded")).toBe("false");
  fireEvent.click(toggle);
  expect(toggle.getAttribute("aria-expanded")).toBe("true");
  const raw = within(panel).getByLabelText("Raw response of /api/targets/example?range=24h");
  expect(JSON.parse(raw.textContent ?? "")).toEqual(details("24h"));
  fireEvent.click(within(panel).getByRole("button", { name: "Hide raw response" }));
  expect(within(panel).queryByLabelText(/Raw response/)).toBeNull();
});

it("closes with the button, the tile or Escape, handing focus back to the tile", async () => {
  const { tile, panel } = await openExample();
  fireEvent.click(within(panel).getByRole("button", { name: "Close details" }));
  expect(screen.queryByRole("region", { name: /^example/ })).toBeNull();
  expect(document.activeElement).toBe(tile);
  expect(tile.getAttribute("aria-expanded")).toBe("false");
  expect(tile.hasAttribute("aria-controls")).toBe(false);

  fireEvent.click(tile);
  const again = await screen.findByRole("region", { name: /^example/ });
  fireEvent.keyDown(within(again).getByRole("heading", { level: 2 }), { key: "Escape" });
  expect(screen.queryByRole("region", { name: /^example/ })).toBeNull();
  expect(document.activeElement).toBe(tile);

  fireEvent.click(tile);
  const third = await screen.findByRole("region", { name: /^example/ });
  fireEvent.keyDown(third, { key: "Enter" });
  expect(screen.getByRole("region", { name: /^example/ })).toBeTruthy();
  fireEvent.click(tile);
  expect(screen.queryByRole("region", { name: /^example/ })).toBeNull();
});

it("refreshes with the page while live, and not while paused", async () => {
  await openExample();
  expect(detailCalls()).toHaveLength(1);
  const later = { ...STATUS, generated_at: "2026-12-26T15:00:10Z" };
  fetchMock.mockImplementationOnce(() => Promise.resolve(new Response(JSON.stringify(later))));
  await act(async () => {
    await vi.advanceTimersByTimeAsync(POLL_MS);
  });
  expect(detailCalls()).toHaveLength(2);
  fireEvent.click(screen.getByRole("button", { name: "Pause updates" }));
  await act(async () => {
    await vi.advanceTimersByTimeAsync(POLL_MS * 3);
  });
  expect(detailCalls()).toHaveLength(2);
});

it("explains a failed load, and says when nothing has loaded for the raw view", async () => {
  detailsAnswer = () => new Response(JSON.stringify({ detail: "no region reports target 'example'" }), { status: 404 });
  render(<App clockOptions={clockOptions} />);
  fireEvent.click(await screen.findByRole("button", { name: /^example: Partial/ }));
  const panel = await screen.findByRole("region", { name: /^example/ });
  expect((await within(panel).findByRole("alert")).textContent).toBe(
    "Can't load the details: no region reports target 'example'.",
  );
  expect(within(panel).queryByRole("link", { name: "Open in Grafana" })).toBeNull();
  expect(panel.querySelector(".regions")?.className).toContain("stale");
  expect(within(panel).getAllByText("…").length).toBeGreaterThan(0);
  fireEvent.click(within(panel).getByRole("button", { name: "Show raw response" }));
  expect(within(panel).getByText("Not loaded yet.")).toBeTruthy();
});

it("shows a dash for unknown numbers, no links when unset, and a clean region", async () => {
  detailsAnswer = () => {
    const d = details("24h");
    return new Response(
      JSON.stringify({
        ...d,
        grafana_url: null,
        api_url: null,
        regions: [
          { ...d.regions[0], uptime_percent: null, latency_ms: null, p95_ms: null, checks: null, failed: null, last_error: null },
        ],
      }),
    );
  };
  render(<App clockOptions={clockOptions} />);
  fireEvent.click(await screen.findByRole("button", { name: /^example: Partial/ }));
  const panel = await screen.findByRole("region", { name: /^example/ });
  const [eu, us] = within(panel).getAllByRole("article");
  expect(await within(eu as HTMLElement).findByText("none since this region's agent started")).toBeTruthy();
  expect(eu?.textContent).toContain("Uptime, last 24 hours–");
  expect(eu?.textContent).toContain("Checks, last 24 hours–");
  // A region the range query doesn't know (yet): a dash, not a spinner.
  expect(us?.textContent).toContain("Uptime, last 24 hours–");
  expect(within(panel).queryByRole("link", { name: "Open in Grafana" })).toBeNull();
  expect(within(panel).queryByRole("link", { name: "Probe results (API)" })).toBeNull();
});

it("closes on its own when the target disappears", async () => {
  await openExample();
  fetchMock.mockImplementationOnce(() =>
    Promise.resolve(new Response(JSON.stringify({ ...STATUS, generated_at: "2026-12-26T15:00:10Z", targets: STATUS.targets.slice(1) }))),
  );
  await act(async () => {
    await vi.advanceTimersByTimeAsync(POLL_MS);
  });
  expect(screen.queryByRole("region", { name: /^example/ })).toBeNull();
});

it("describes regions, checks, percentages and times in plain words", () => {
  const clock = { now: new Date("2026-12-26T15:00:00Z"), locale: "en-GB", timeZone: "UTC" };
  expect(regionLabel(region("eu", { slow: true }))).toBe("Slow");
  expect(regionLabel(region("eu", { up: false, slow: true }))).toBe("Down");
  expect(regionSentence(region("eu"), 24, clock)).toBe("Up for over 24 hours");
  expect(formatChecks(12345, null)).toBe("12,345");
  expect(formatChecks(null, 3)).toBe("–");
  expect(formatChecks(10, 3)).toBe("10 (3 failed)");
  expect(formatPercent(null)).toBe("–");
  expect(formatAgo("2026-12-25T13:00:00Z", clock)).toBe("25 Dec, 13:00, 26 h ago");
});
