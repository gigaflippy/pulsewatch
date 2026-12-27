// The plain words on the page, built from the structured status: each tile's sentence,
// the summary banner, the big numbers and the live events.
import type { ActiveAlert, DashboardStatus, Range, RegionStatus, State, TargetStatus } from "./api";

export interface Clock {
  now: Date;
  locale?: string;
  timeZone?: string;
}

/** The word on a tile's pill. Yellow is "Slow" or "Partial" (down in some regions). */
export function stateLabel(t: TargetStatus): string {
  if (t.state === "up") return "OK";
  if (t.state === "down") return "Down";
  return t.regions.some((r) => !r.up) ? "Partial" : "Slow";
}

export function formatLatency(ms: number): string {
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`;
}

/** "under 1 min", "29 min", "2 h 5 min", "3 h". */
export function formatDuration(ms: number): string {
  const minutes = Math.floor(ms / 60_000);
  if (minutes < 1) return "under 1 min";
  if (minutes < 60) return `${minutes} min`;
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return m ? `${h} h ${m} min` : `${h} h`;
}

/** "14:02" today, "25 Dec, 14:02" on another day (in the viewer's time zone). */
export function formatTime(iso: string, clock: Clock): string {
  const when = new Date(iso);
  const opts: Intl.DateTimeFormatOptions = { timeZone: clock.timeZone };
  const day = (d: Date) => d.toLocaleDateString("en-CA", opts);
  const time = when.toLocaleTimeString(clock.locale, {
    ...opts,
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });
  if (day(when) === day(clock.now)) return time;
  const date = when.toLocaleDateString(clock.locale, { ...opts, month: "short", day: "numeric" });
  return `${date}, ${time}`;
}

/** "eu-sim", "eu-sim and us-sim", "ap-sim, eu-sim and us-sim". */
export function listNames(names: string[]): string {
  if (names.length <= 1) return names.join("");
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

function lasting(iso: string | null, lookbackHours: number, clock: Clock): string {
  if (!iso) return ` for over ${lookbackHours} hours`;
  return ` for ${formatDuration(clock.now.getTime() - new Date(iso).getTime())}`;
}

/** The one sentence on a tile: "Up in every region, 120 ms", "Down in us-sim for 29 min". */
export function describe(t: TargetStatus, lookbackHours: number, clock: Clock): string {
  const single = t.regions.length === 1;
  switch (t.state) {
    case "up": {
      const where = single ? "Up" : "Up in every region";
      return t.latency_ms === null ? where : `${where}, ${formatLatency(t.latency_ms)}`;
    }
    case "down":
      return (single ? "Down" : "Down in every region") + lasting(t.since, lookbackHours, clock);
    case "degraded": {
      const down = t.regions.filter((r) => !r.up).map((r) => r.region);
      if (down.length > 0) return `Down in ${listNames(down)}` + lasting(t.since, lookbackHours, clock);
      const slow = t.regions.filter((r) => r.slow);
      const worst = Math.max(...slow.map((r) => r.p95_ms ?? r.latency_ms ?? 0));
      const where = single ? "Slow" : `Slow in ${listNames(slow.map((r) => r.region))}`;
      return worst > 0 ? `${where}, ${formatLatency(worst)}` : where;
    }
  }
}

const plural = (n: number, one: string, many: string) => (n === 1 ? one : many);

export interface Summary {
  state: State;
  headline: string;
  detail: string | null;
}

/** The banner: "1 site is down, 1 is slow" and one sentence naming which and where. */
export function summarize(status: DashboardStatus, clock: Clock): Summary {
  const { targets } = status;
  if (targets.length === 0) {
    return { state: "degraded", headline: "No probe agent is reporting", detail: null };
  }
  const down = targets.filter((t) => t.state === "down");
  const partial = targets.filter((t) => t.state === "degraded" && stateLabel(t) === "Partial");
  const slow = targets.filter((t) => t.state === "degraded" && stateLabel(t) === "Slow");
  if (!down.length && !partial.length && !slow.length) {
    const n = targets.length;
    const where = status.regions.length > 1 ? `every region (${listNames(status.regions)})` : "every check";
    return {
      state: "up",
      headline: n === 1 ? "The site is up" : `All ${n} sites are up`,
      detail: `Responding in ${where}.`,
    };
  }
  const parts: string[] = [];
  for (const [list, word] of [
    [down, "down"],
    [partial, "partly down"],
    [slow, "slow"],
  ] as const) {
    if (!list.length) continue;
    const verb = plural(list.length, "is", "are");
    parts.push(parts.length ? `${list.length} ${verb} ${word}` : `${list.length} ${plural(list.length, "site", "sites")} ${verb} ${word}`);
  }
  const detail = [...down, ...partial, ...slow]
    .map((t) => `${t.name}: ${lower(describe(t, status.lookback_hours, clock))}.`)
    .join(" ");
  return { state: down.length ? "down" : "degraded", headline: parts.join(", "), detail };
}

function lower(s: string): string {
  return s.charAt(0).toLowerCase() + s.slice(1);
}

export function median(values: number[]): number | null {
  if (!values.length) return null;
  const v = [...values].sort((a, b) => a - b);
  const mid = Math.floor(v.length / 2);
  return v.length % 2 ? (v[mid] as number) : ((v[mid - 1] as number) + (v[mid] as number)) / 2;
}

export interface Numbers {
  responding: number;
  total: number;
  medianLatency: number | null;
  slowest: { target: string; region: string; p95: number; state: State } | null;
  pages: number;
  warnings: number;
}

/** The four big numbers under the banner. */
export function numbers(status: DashboardStatus): Numbers {
  const latencies: number[] = [];
  let slowest: Numbers["slowest"] = null;
  for (const t of status.targets) {
    for (const r of t.regions) {
      if (r.latency_ms !== null) latencies.push(r.latency_ms);
      if (r.p95_ms !== null && (slowest === null || r.p95_ms > slowest.p95)) {
        slowest = { target: t.name, region: r.region, p95: r.p95_ms, state: t.state };
      }
    }
  }
  return {
    responding: status.targets.filter((t) => t.state !== "down").length,
    total: status.targets.length,
    medianLatency: median(latencies),
    slowest,
    pages: status.alerts.filter((a) => a.severity === "page").length,
    warnings: status.alerts.filter((a) => a.severity !== "page").length,
  };
}

export const SEVERITY_LABEL: Record<string, string> = { page: "Page", warn: "Warning" };

export function alertKey(a: ActiveAlert): string {
  return [a.name, a.target ?? "", a.region ?? ""].join("|");
}

/** "15:00:05", for the feed and the header clock. */
export function formatSeconds(iso: string, clock: Clock): string {
  return new Date(iso).toLocaleTimeString(clock.locale, {
    timeZone: clock.timeZone,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  });
}

/** "Sat 26 Dec", for the header. */
export function formatDate(iso: string, clock: Clock): string {
  return new Date(iso).toLocaleDateString(clock.locale, {
    timeZone: clock.timeZone,
    weekday: "short",
    day: "numeric",
    month: "short",
  });
}

// --- the details panel (step 2) ---------------------------------------------------------

export const RANGE_LABEL: Record<Range, string> = { "1h": "1 hour", "24h": "24 hours", "7d": "7 days" };
export const RANGE_SHORT: Record<Range, string> = { "1h": "1 h", "24h": "24 h", "7d": "7 d" };

/** One region's colour: the tile rule for a single region. */
export function regionState(r: RegionStatus): State {
  if (!r.up) return "down";
  return r.slow ? "degraded" : "up";
}

export function regionLabel(r: RegionStatus): string {
  return { up: "OK", degraded: "Slow", down: "Down" }[regionState(r)];
}

/** "Up for 2 h 5 min", "Down for 29 min", "Up for over 24 hours". */
export function regionSentence(r: RegionStatus, lookbackHours: number, clock: Clock): string {
  return `${r.up ? "Up" : "Down"}${lasting(r.since, lookbackHours, clock)}`;
}

/** "14:02, 29 min ago"; "25 Dec, 14:02, 1 h ago" on another day. */
export function formatAgo(iso: string, clock: Clock): string {
  const ago = formatDuration(clock.now.getTime() - new Date(iso).getTime());
  return `${formatTime(iso, clock)}, ${ago === "under 1 min" ? "just now" : `${ago} ago`}`;
}

/** "1,440 (2 failed)", "1,440 (none failed)". */
export function formatChecks(checks: number | null, failed: number | null): string {
  if (checks === null) return "–";
  const total = checks.toLocaleString("en-US");
  if (failed === null) return total;
  return `${total} (${failed === 0 ? "none" : failed.toLocaleString("en-US")} failed)`;
}

export function formatPercent(value: number | null): string {
  return value === null ? "–" : `${value.toFixed(3)}%`;
}
