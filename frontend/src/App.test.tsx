import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { DashboardStatus } from "./api";
import { App, POLL_MS } from "./App";

const STATUS: DashboardStatus = {
  generated_at: "2026-12-26T15:00:05Z",
  lookback_hours: 24,
  targets: [
    {
      name: "blackhole",
      state: "down",
      since: "2026-12-26T14:02:00Z",
      latency_ms: null,
      regions: [
        { region: "eu-sim", up: false, since: "2026-12-26T14:01:00Z", latency_ms: null, slow: false },
        { region: "us-sim", up: false, since: "2026-12-26T14:02:00Z", latency_ms: null, slow: false },
      ],
    },
    {
      name: "example",
      state: "up",
      since: null,
      latency_ms: 120.4,
      regions: [
        { region: "eu-sim", up: true, since: null, latency_ms: 100.1, slow: false },
        { region: "us-sim", up: true, since: null, latency_ms: 140.7, slow: false },
      ],
    },
  ],
};

const fetchMock = vi.fn<typeof fetch>();

function respond(status: number, body: unknown) {
  fetchMock.mockResolvedValueOnce(
    new Response(typeof body === "string" ? body : JSON.stringify(body), { status }),
  );
}

const clockOptions = { locale: "en-GB", timeZone: "UTC" };

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  cleanup();
  fetchMock.mockReset();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it("shows one card per target, worst first, with its colour and sentence", async () => {
  respond(200, STATUS);
  render(<App clockOptions={clockOptions} />);
  const cards = await screen.findAllByRole("article");
  expect(cards.map((c) => c.getAttribute("aria-label"))).toEqual([
    "blackhole: Down. Down in every region since 14:02",
    "example: Up. Up in every region, 120 ms",
  ]);
  expect(cards[0]?.className).toContain("card--down");
  expect(cards[1]?.className).toContain("card--up");
  expect(screen.getByText("2 targets · 1 down · updated 15:00")).toBeTruthy();
  expect(screen.getByRole("img", { name: "Pulsewatch" })).toBeTruthy();
  expect(screen.getByRole("link", { name: "/api/status" }).getAttribute("href")).toBe("/api/status");
  expect(fetchMock).toHaveBeenCalledWith("/api/status", expect.anything());
});

it("polls, and a state change glows once", async () => {
  respond(200, STATUS);
  render(<App clockOptions={clockOptions} />);
  await screen.findAllByRole("article");
  const recovered: DashboardStatus = {
    ...STATUS,
    generated_at: "2026-12-26T15:00:20Z",
    targets: STATUS.targets.map((t) => ({ ...t, state: "up" as const, latency_ms: 50 })),
  };
  respond(200, recovered);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(POLL_MS);
  });
  expect(fetchMock).toHaveBeenCalledTimes(2);
  const blackhole = screen.getByRole("article", { name: /^blackhole: Up/ });
  expect(blackhole.className).toContain("card--changed");
  expect(screen.getByRole("article", { name: /^example: Up/ }).className).not.toContain("card--changed");
  expect(screen.getByText("2 targets · all up · updated 15:00")).toBeTruthy();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(2000);
  });
  expect(blackhole.className).not.toContain("card--changed");
});

it("explains an error and keeps the last data, dimmed", async () => {
  respond(200, STATUS);
  render(<App clockOptions={clockOptions} />);
  await screen.findAllByRole("article");
  respond(503, { detail: "Prometheus is unreachable: ConnectError" });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(POLL_MS);
  });
  expect(screen.getByRole("alert").textContent).toBe(
    "Can't load the status: Prometheus is unreachable: ConnectError. Showing the last data that loaded.",
  );
  expect(screen.getByRole("region", { name: "Targets" }).className).toContain("grid--stale");
});

it("says what is wrong when nothing has loaded", async () => {
  respond(502, "<html>Bad Gateway</html>");
  render(<App clockOptions={clockOptions} />);
  expect((await screen.findByRole("alert")).textContent).toBe("Can't load the status: HTTP 502.");
  fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
  await act(async () => {
    await vi.advanceTimersByTimeAsync(POLL_MS);
  });
  expect(screen.getByRole("alert").textContent).toBe("Can't load the status: Failed to fetch.");
});

it("has an empty state when no agent reports", async () => {
  respond(200, { ...STATUS, targets: [] });
  render(<App clockOptions={clockOptions} />);
  expect(await screen.findByText(/No probe agent is reporting yet/)).toBeTruthy();
  expect(screen.getByText("0 targets · all up · updated 15:00")).toBeTruthy();
});

it("shows a loading line first, and singular for one target", async () => {
  let release: (r: Response) => void = () => undefined;
  fetchMock.mockReturnValueOnce(new Promise<Response>((r) => (release = r)));
  render(<App clockOptions={clockOptions} />);
  expect(screen.getByText("Loading…")).toBeTruthy();
  await act(async () => {
    release(new Response(JSON.stringify({ ...STATUS, targets: [STATUS.targets[1]] })));
  });
  expect(await screen.findByText("1 target · all up · updated 15:00")).toBeTruthy();
});
