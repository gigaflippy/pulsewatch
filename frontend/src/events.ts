// The "Live events" feed: what changed between two polls of /api/status, in plain words.
// Nothing here is invented: each row is a new chart point, a state change or an alert
// that started or ended, as Prometheus reported it.
import type { DashboardStatus, State } from "./api";
import { alertKey, describe, formatLatency, type Clock } from "./describe";

export type Tag = "ok" | "slow" | "fail" | "alert";

export interface FeedEvent {
  id: string;
  /** ISO time the event belongs to. */
  at: string;
  tag: Tag;
  text: string;
}

export const FEED_ROWS = 10;
/** Slower than this is "slow" in the feed: the TargetSlow threshold. */
export const SLOW_MS = 2000;

const TAG_FOR_STATE: Record<State, Tag> = { up: "ok", degraded: "slow", down: "fail" };

function pointTime(status: DashboardStatus, index: number): number {
  return new Date(status.series_start ?? status.generated_at).getTime() + index * status.series_step_seconds * 1000;
}

/** New events in `next` that `prev` did not have, newest first. */
export function diffEvents(prev: DashboardStatus | null, next: DashboardStatus, clock: Clock): FeedEvent[] {
  const out: FeedEvent[] = [];
  const now = new Date(next.generated_at).toISOString();
  const nextLen = Math.max(0, ...next.targets.flatMap((t) => t.regions.map((r) => r.latency_series.length)));
  const lastPrev = prev ? pointTime(prev, Math.max(0, ...prev.targets.flatMap((t) => t.regions.map((r) => r.latency_series.length))) - 1) : null;

  for (const t of next.targets) {
    for (const r of t.regions) {
      r.latency_series.forEach((ms, i) => {
        const at = pointTime(next, i);
        // First load: only the newest point; afterwards, every point newer than before.
        if (lastPrev === null ? i !== nextLen - 1 : at <= lastPrev) return;
        const iso = new Date(at).toISOString();
        const id = `p|${t.name}|${r.region}|${at}`;
        if (ms === null) {
          if (!r.up) out.push({ id, at: iso, tag: "fail", text: `${t.name}: no response from ${r.region}` });
          return;
        }
        const tag: Tag = r.slow || ms >= SLOW_MS ? "slow" : "ok";
        out.push({ id, at: iso, tag, text: `${t.name} responded in ${formatLatency(ms)} from ${r.region}` });
      });
    }
    const before = prev?.targets.find((p) => p.name === t.name);
    if (before && before.state !== t.state) {
      out.push({
        id: `s|${t.name}|${now}`,
        at: now,
        tag: TAG_FOR_STATE[t.state],
        text: `${t.name}: ${describe(t, next.lookback_hours, clock)}`,
      });
    }
  }

  if (prev) {
    const had = new Set(prev.alerts.map(alertKey));
    const has = new Set(next.alerts.map(alertKey));
    for (const a of next.alerts) {
      if (had.has(alertKey(a))) continue;
      out.push({ id: `a|${alertKey(a)}|${now}`, at: now, tag: "alert", text: `${a.name} fired: ${a.summary}` });
    }
    for (const a of prev.alerts) {
      if (has.has(alertKey(a))) continue;
      const what = [a.target, a.region].filter(Boolean).join(" in ");
      out.push({
        id: `r|${alertKey(a)}|${now}`,
        at: now,
        tag: "ok",
        text: `${a.name} resolved${what ? ` for ${what}` : ""}`,
      });
    }
  }
  return out.sort((a, b) => b.at.localeCompare(a.at));
}

/** The feed after a poll: new rows on top, at most FEED_ROWS. */
export function mergeFeed(feed: FeedEvent[], fresh: FeedEvent[]): FeedEvent[] {
  const seen = new Set(feed.map((e) => e.id));
  return [...fresh.filter((e) => !seen.has(e.id)), ...feed].slice(0, FEED_ROWS);
}
