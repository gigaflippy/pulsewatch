import { expect, it } from "vitest";
import type { Clock } from "./describe";
import { diffEvents, FEED_ROWS, type FeedEvent, mergeFeed } from "./events";
import { alert, region, status, target } from "./fixtures";

const clock: Clock = { now: new Date("2026-12-26T15:00:05Z"), locale: "en-GB", timeZone: "UTC" };

// Three points: 14:59:30, 14:59:45, 15:00:00.
const S0 = "2026-12-26T14:59:30Z";

it("the first poll seeds the feed with each region's newest point", () => {
  const s = status({
    series_start: S0,
    targets: [
      target("degraded", [
        region("eu-sim", { latency_series: [100, 110, 120] }),
        region("us-sim", { up: false, latency_series: [90, null, null] }),
      ]),
      target("up", [region("eu-sim", { latency_series: [1, 2, null] })], { name: "quiet" }),
    ],
  });
  expect(diffEvents(null, s, clock).map((e) => [e.at, e.tag, e.text])).toEqual([
    ["2026-12-26T15:00:00.000Z", "ok", "example responded in 120 ms from eu-sim"],
    ["2026-12-26T15:00:00.000Z", "fail", "example: no response from us-sim"],
  ]);
});

it("later polls add only newer points, state changes and alerts", () => {
  const before = status({
    series_start: S0,
    targets: [target("up", [region("eu-sim", { latency_series: [100, 110, 120] })])],
    alerts: [alert({ name: "TargetDownInSomeRegions", severity: "warn", target: "x", region: "us" }), alert({ name: "Lone", target: null })],
  });
  const after = status({
    generated_at: "2026-12-26T15:00:20Z",
    series_start: "2026-12-26T14:59:45Z",
    targets: [
      target("degraded", [region("eu-sim", { slow: true, p95_ms: 2500, latency_series: [110, 120, 2500] })]),
    ],
    alerts: [alert({ name: "TargetSlow", severity: "warn", summary: "example p95 latency above 2s from eu-sim" })],
  });
  expect(diffEvents(before, after, clock).map((e) => [e.tag, e.text])).toEqual([
    ["slow", "example: Slow, 2.5 s"],
    ["alert", "TargetSlow fired: example p95 latency above 2s from eu-sim"],
    ["ok", "TargetDownInSomeRegions resolved for x in us"],
    ["ok", "Lone resolved"],
    ["slow", "example responded in 2.5 s from eu-sim"],
  ]);
  // A point at or under the threshold without TargetSlow is still "slow" from 2 s.
  const plain = status({
    generated_at: "2026-12-26T15:00:20Z",
    series_start: "2026-12-26T14:59:45Z",
    targets: [target("up", [region("eu-sim", { latency_series: [110, 120, 2000] })])],
    alerts: before.alerts,
  });
  expect(diffEvents(before, plain, clock).map((e) => e.tag)).toEqual(["slow"]);
  // Nothing new: nothing added. A gap while up (no probe in the window) is no event.
  expect(diffEvents(before, before, clock)).toEqual([]);
  const gap = status({ ...plain, targets: [target("up", [region("eu-sim", { latency_series: [110, 120, null] })])] });
  expect(diffEvents(before, gap, clock)).toEqual([]);
});

it("falls back to generated_at without a series start, and copes with no targets", () => {
  const s = status({ series_start: null, generated_at: "2026-12-26T15:00:00Z", targets: [target("up", [region("eu", { latency_series: [5] })])] });
  expect(diffEvents(null, s, clock)[0]?.at).toBe("2026-12-26T15:00:00.000Z");
  expect(diffEvents(status(), status(), clock)).toEqual([]);
});

it("keeps the newest rows, without duplicates", () => {
  const e = (n: number): FeedEvent => ({ id: `e${n}`, at: `2026-12-26T15:00:${String(n).padStart(2, "0")}Z`, tag: "ok", text: `${n}` });
  const feed = Array.from({ length: FEED_ROWS }, (_, i) => e(i));
  const merged = mergeFeed(feed, [e(42), e(3)]);
  expect(merged).toHaveLength(FEED_ROWS);
  expect(merged[0]?.id).toBe("e42");
  expect(merged.filter((x) => x.id === "e3")).toHaveLength(1);
});
