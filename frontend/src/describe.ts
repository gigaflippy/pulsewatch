// The one plain sentence on each card, built from the structured status.
import type { State, TargetStatus } from "./api";

export const STATE_LABEL: Record<State, string> = {
  up: "Up",
  degraded: "Degraded",
  down: "Down",
};

export interface Clock {
  now: Date;
  locale?: string;
  timeZone?: string;
}

export function formatLatency(ms: number): string {
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`;
}

/** "14:02" today, "Dec 24, 14:02" on another day (in the viewer's time zone). */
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

function since(iso: string | null, lookbackHours: number, clock: Clock): string {
  return iso ? ` since ${formatTime(iso, clock)}` : ` for over ${lookbackHours} hours`;
}

export function describe(t: TargetStatus, lookbackHours: number, clock: Clock): string {
  const single = t.regions.length === 1;
  switch (t.state) {
    case "up": {
      const where = single ? "Up" : "Up in every region";
      return t.latency_ms === null ? where : `${where}, ${formatLatency(t.latency_ms)}`;
    }
    case "down":
      return (single ? "Down" : "Down in every region") + since(t.since, lookbackHours, clock);
    case "degraded": {
      const down = t.regions.filter((r) => !r.up).map((r) => r.region);
      if (down.length > 0) return `Down in ${listNames(down)}` + since(t.since, lookbackHours, clock);
      const slow = t.regions.filter((r) => r.slow);
      const worst = Math.max(...slow.map((r) => r.latency_ms ?? 0));
      const where = single ? "Slow" : `Slow in ${listNames(slow.map((r) => r.region))}`;
      return worst > 0 ? `${where}, ${formatLatency(worst)}` : where;
    }
  }
}
