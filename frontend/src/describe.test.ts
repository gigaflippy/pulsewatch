import { describe as group, expect, it } from "vitest";
import {
  alertKey,
  type Clock,
  describe,
  formatDate,
  formatDuration,
  formatLatency,
  formatSeconds,
  formatTime,
  listNames,
  median,
  numbers,
  stateLabel,
  summarize,
} from "./describe";
import { alert, region, status, target } from "./fixtures";

const clock: Clock = { now: new Date("2026-12-26T15:00:00Z"), locale: "en-GB", timeZone: "UTC" };

group("sentences", () => {
  it("up", () => {
    expect(describe(target("up", [region("eu"), region("us")]), 24, clock)).toBe("Up in every region, 120 ms");
    expect(describe(target("up", [region("local")]), 24, clock)).toBe("Up, 120 ms");
    expect(describe(target("up", [region("eu")], { latency_ms: null }), 24, clock)).toBe("Up");
  });

  it("down, with how long", () => {
    const regions = [region("eu", { up: false }), region("us", { up: false })];
    expect(describe(target("down", regions, { since: "2026-12-26T14:31:00Z" }), 24, clock)).toBe(
      "Down in every region for 29 min",
    );
    expect(describe(target("down", [region("eu", { up: false })]), 24, clock)).toBe("Down for over 24 hours");
  });

  it("down in some regions", () => {
    const one = [region("eu-sim"), region("us-sim", { up: false })];
    expect(describe(target("degraded", one, { since: "2026-12-26T12:55:00Z" }), 24, clock)).toBe(
      "Down in us-sim for 2 h 5 min",
    );
    const two = [region("ap"), region("eu", { up: false }), region("us", { up: false })];
    expect(describe(target("degraded", two, { since: "2026-12-26T14:59:30Z" }), 24, clock)).toBe(
      "Down in eu and us for under 1 min",
    );
  });

  it("slow: the p95 TargetSlow saw, else the mean", () => {
    const slow = [region("eu"), region("us", { slow: true, latency_ms: 900, p95_ms: 2400 })];
    expect(describe(target("degraded", slow), 24, clock)).toBe("Slow in us, 2.4 s");
    const mean = [region("eu", { slow: true, latency_ms: 2100 })];
    expect(describe(target("degraded", mean), 24, clock)).toBe("Slow, 2.1 s");
    const unknown = [region("eu", { slow: true, latency_ms: null })];
    expect(describe(target("degraded", unknown), 24, clock)).toBe("Slow");
  });

  it("pill words", () => {
    expect(stateLabel(target("up", [region("eu")]))).toBe("OK");
    expect(stateLabel(target("down", [region("eu", { up: false })]))).toBe("Down");
    expect(stateLabel(target("degraded", [region("eu"), region("us", { up: false })]))).toBe("Partial");
    expect(stateLabel(target("degraded", [region("eu", { slow: true })]))).toBe("Slow");
  });
});

group("summary banner", () => {
  it("all up", () => {
    const s = status({ targets: [target("up", [region("eu-sim")]), target("up", [region("eu-sim")], { name: "b" })] });
    expect(summarize(s, clock)).toEqual({
      state: "up",
      headline: "All 2 sites are up",
      detail: "Responding in every region (eu-sim and us-sim).",
    });
    const one = status({ regions: ["local"], targets: [target("up", [region("local")])] });
    expect(summarize(one, clock)).toEqual({ state: "up", headline: "The site is up", detail: "Responding in every check." });
  });

  it("names which and where, worst first", () => {
    const s = status({
      targets: [
        target("down", [region("eu-sim", { up: false })], { name: "blackhole", since: "2026-12-26T14:31:00Z" }),
        target("degraded", [region("eu-sim", { slow: true, p95_ms: 2400 })], { name: "github-api" }),
        target("degraded", [region("eu-sim", { slow: true, p95_ms: 2100 })], { name: "docs" }),
        target("up", [region("eu-sim")]),
      ],
    });
    expect(summarize(s, clock)).toEqual({
      state: "down",
      headline: "1 site is down, 2 are slow",
      detail: "blackhole: down for 29 min. github-api: slow, 2.4 s. docs: slow, 2.1 s.",
    });
    const partial = status({ targets: [target("degraded", [region("eu"), region("us", { up: false })])] });
    expect(summarize(partial, clock).headline).toBe("1 site is partly down");
    expect(summarize(partial, clock).state).toBe("degraded");
    const two = status({
      targets: [
        target("down", [region("eu", { up: false })], { name: "a" }),
        target("down", [region("eu", { up: false })], { name: "b" }),
        target("degraded", [region("eu"), region("us", { up: false })], { name: "c" }),
      ],
    });
    expect(summarize(two, clock).headline).toBe("2 sites are down, 1 is partly down");
  });

  it("no agents", () => {
    expect(summarize(status(), clock)).toEqual({ state: "degraded", headline: "No probe agent is reporting", detail: null });
  });
});

group("big numbers", () => {
  it("counts, median, slowest p95 and alerts", () => {
    const s = status({
      targets: [
        target("down", [region("eu", { up: false, latency_ms: null })], { name: "blackhole" }),
        target("degraded", [region("eu", { latency_ms: 300, p95_ms: 2400, slow: true }), region("us", { latency_ms: 100, p95_ms: 150 })], {
          name: "github-api",
        }),
        target("up", [region("eu", { latency_ms: 200, p95_ms: 250 })]),
      ],
      alerts: [alert(), alert({ severity: "warn", name: "TargetSlow" }), alert({ severity: "none", name: "Other" })],
    });
    expect(numbers(s)).toEqual({
      responding: 2,
      total: 3,
      medianLatency: 200,
      slowest: { target: "github-api", region: "eu", p95: 2400, state: "degraded" },
      pages: 1,
      warnings: 2,
    });
    expect(numbers(status())).toEqual({ responding: 0, total: 0, medianLatency: null, slowest: null, pages: 0, warnings: 0 });
  });

  it("median", () => {
    expect(median([])).toBeNull();
    expect(median([3, 1, 2])).toBe(2);
    expect(median([4, 1, 2, 3])).toBe(2.5);
  });
});

group("formatting", () => {
  it("latency", () => {
    expect(formatLatency(0.4)).toBe("0 ms");
    expect(formatLatency(120.4)).toBe("120 ms");
    expect(formatLatency(999.4)).toBe("999 ms");
    expect(formatLatency(1000)).toBe("1.0 s");
  });

  it("durations", () => {
    expect(formatDuration(59_000)).toBe("under 1 min");
    expect(formatDuration(29 * 60_000 + 59_000)).toBe("29 min");
    expect(formatDuration(3 * 3_600_000)).toBe("3 h");
    expect(formatDuration(125 * 60_000)).toBe("2 h 5 min");
  });

  it("time is short today and dated otherwise, in the viewer's zone", () => {
    expect(formatTime("2026-12-26T00:01:00Z", clock)).toBe("00:01");
    expect(formatTime("2026-12-25T23:59:00Z", clock)).toBe("25 Dec, 23:59");
    // 23:30 UTC on the 26th is already the 27th in Sofia, the day after "now" there.
    expect(formatTime("2026-12-26T23:30:00Z", { ...clock, timeZone: "Europe/Sofia" })).toBe("27 Dec, 01:30");
  });

  it("clock and date", () => {
    expect(formatSeconds("2026-12-26T15:00:05Z", clock)).toBe("15:00:05");
    expect(formatDate("2026-12-26T15:00:05Z", clock)).toBe("Sat 26 Dec");
  });

  it("names", () => {
    expect(listNames([])).toBe("");
    expect(listNames(["eu"])).toBe("eu");
    expect(listNames(["eu", "us"])).toBe("eu and us");
    expect(listNames(["ap", "eu", "us"])).toBe("ap, eu and us");
  });

  it("alert keys", () => {
    expect(alertKey(alert())).toBe("TargetDown|blackhole|");
    expect(alertKey(alert({ target: null, region: "us" }))).toBe("TargetDown||us");
  });
});
