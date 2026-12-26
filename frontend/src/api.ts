// The JSON that pulsewatch-dashboard serves at GET /api/status (src/pulsewatch/dashboard.py).

export type State = "up" | "degraded" | "down";

export interface RegionStatus {
  region: string;
  up: boolean;
  /** When this region's up/down state began (ISO 8601), or null if older than the lookback. */
  since: string | null;
  latency_ms: number | null;
  slow: boolean;
  /** p95 over the last 5 minutes (the number TargetSlow compares with 2 s). */
  p95_ms: number | null;
  /** The live chart: ms per point from series_start, every series_step_seconds. */
  latency_series: (number | null)[];
}

export interface ActiveAlert {
  name: string;
  severity: string;
  summary: string;
  target: string | null;
  region: string | null;
  since: string | null;
}

export interface TargetStatus {
  name: string;
  state: State;
  since: string | null;
  latency_ms: number | null;
  /** Share of minutes up over lookback_hours, across the regions. */
  uptime_percent: number | null;
  regions: RegionStatus[];
}

export interface DashboardStatus {
  generated_at: string;
  lookback_hours: number;
  regions: string[];
  series_start: string | null;
  series_step_seconds: number;
  targets: TargetStatus[];
  alerts: ActiveAlert[];
  grafana_url: string | null;
}

export const STATUS_URL = "/api/status";

/** Fetches the status; throws an Error with the server's explanation when it fails. */
export async function fetchStatus(signal?: AbortSignal): Promise<DashboardStatus> {
  const resp = await fetch(STATUS_URL, { signal, headers: { Accept: "application/json" } });
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const body = (await resp.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      // Not JSON (a proxy error page): the status code says enough.
    }
    throw new Error(detail);
  }
  return (await resp.json()) as DashboardStatus;
}
