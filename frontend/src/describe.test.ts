import { describe as group, expect, it } from "vitest";
import type { RegionStatus, TargetStatus } from "./api";
import { type Clock, describe, formatLatency, formatTime, listNames } from "./describe";

const clock: Clock = { now: new Date("2026-12-26T15:00:00Z"), locale: "en-GB", timeZone: "UTC" };

function region(region: string, extra: Partial<RegionStatus> = {}): RegionStatus {
  return { region, up: true, since: null, latency_ms: 100, slow: false, ...extra };
}

function target(state: TargetStatus["state"], regions: RegionStatus[], extra: Partial<TargetStatus> = {}): TargetStatus {
  return { name: "example", state, since: null, latency_ms: 120, regions, ...extra };
}

group("sentences", () => {
  it("up", () => {
    expect(describe(target("up", [region("eu"), region("us")]), 24, clock)).toBe("Up in every region, 120 ms");
    expect(describe(target("up", [region("local")]), 24, clock)).toBe("Up, 120 ms");
    expect(describe(target("up", [region("eu")], { latency_ms: null }), 24, clock)).toBe("Up");
  });

  it("down", () => {
    const regions = [region("eu", { up: false }), region("us", { up: false })];
    expect(describe(target("down", regions, { since: "2026-12-26T14:02:00Z" }), 24, clock)).toBe(
      "Down in every region since 14:02",
    );
    expect(describe(target("down", [region("eu", { up: false })]), 24, clock)).toBe("Down for over 24 hours");
  });

  it("down in some regions", () => {
    const one = [region("eu-sim"), region("us-sim", { up: false })];
    expect(describe(target("degraded", one, { since: "2026-12-26T14:02:00Z" }), 24, clock)).toBe(
      "Down in us-sim since 14:02",
    );
    const two = [region("ap"), region("eu", { up: false }), region("us", { up: false })];
    expect(describe(target("degraded", two, { since: "2026-12-25T09:05:00Z" }), 24, clock)).toBe(
      "Down in eu and us since 25 Dec, 09:05",
    );
  });

  it("slow", () => {
    const slow = [region("eu"), region("us", { slow: true, latency_ms: 2400 })];
    expect(describe(target("degraded", slow), 24, clock)).toBe("Slow in us, 2.4 s");
    const unknown = [region("eu", { slow: true, latency_ms: null })];
    expect(describe(target("degraded", unknown), 24, clock)).toBe("Slow");
  });
});

group("formatting", () => {
  it("latency", () => {
    expect(formatLatency(0.4)).toBe("0 ms");
    expect(formatLatency(120.4)).toBe("120 ms");
    expect(formatLatency(999.4)).toBe("999 ms");
    expect(formatLatency(1000)).toBe("1.0 s");
  });

  it("time is short today and dated otherwise, in the viewer's zone", () => {
    expect(formatTime("2026-12-26T00:01:00Z", clock)).toBe("00:01");
    expect(formatTime("2026-12-25T23:59:00Z", clock)).toBe("25 Dec, 23:59");
    // 23:30 UTC on the 26th is already the 27th in Sofia, the day after "now" there.
    expect(formatTime("2026-12-26T23:30:00Z", { ...clock, timeZone: "Europe/Sofia" })).toBe("27 Dec, 01:30");
  });

  it("names", () => {
    expect(listNames([])).toBe("");
    expect(listNames(["eu"])).toBe("eu");
    expect(listNames(["eu", "us"])).toBe("eu and us");
    expect(listNames(["ap", "eu", "us"])).toBe("ap, eu and us");
  });
});
