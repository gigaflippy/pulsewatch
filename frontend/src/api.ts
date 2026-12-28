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

// GET /api/targets/{name}?range=: the details panel (D-006 step 2).

export const RANGES = ["1h", "24h", "7d"] as const;
export type Range = (typeof RANGES)[number];

export interface LastError {
  message: string;
  at: string;
}

export interface RegionDetails {
  region: string;
  /** Over the range, like everything below except last_error. */
  uptime_percent: number | null;
  latency_ms: number | null;
  p95_ms: number | null;
  checks: number | null;
  failed: number | null;
  /** The last failed probe this region's agent has seen since it started. */
  last_error: LastError | null;
}

export interface TargetDetails {
  name: string;
  range: Range;
  range_seconds: number;
  generated_at: string;
  regions: RegionDetails[];
  grafana_url: string | null;
  api_url: string | null;
}

// GET /api/alerts: the alert inbox (D-006 step 3), from Alertmanager and the alert sink.

/** One alert of one notification the sink received (pulsewatch/alertcards.py). */
export interface InboxCard {
  key: string;
  status: "firing" | "resolved";
  /** The card's colour: page = down, warn = degraded, resolved = up. */
  tone: "down" | "degraded" | "up" | "neutral";
  /** "Page", "Warning", "Resolved" or "Info". */
  tag: string;
  name: string;
  summary: string;
  target: string | null;
  region: string | null;
  receiver: string;
  received_at: string;
  starts_at: string | null;
  ends_at: string | null;
}

/** The sink's dead man's switch, as one sentence. */
export interface HeartbeatStatus {
  state: "ok" | "waiting" | "missing";
  tone: "up" | "neutral" | "down";
  text: string;
  last_seen: string | null;
}

/** An alert Prometheus fires but Alertmanager doesn't send (inhibited or silenced). */
export interface HeldBack {
  name: string;
  severity: string;
  summary: string;
  target: string | null;
  region: string | null;
  by: string[];
  reason: string;
}

export interface AlertInbox {
  generated_at: string;
  heartbeat: HeartbeatStatus | null;
  /** Newest first, at most 50. */
  notifications: InboxCard[];
  total: number;
  held_back: HeldBack[];
  /** The sink's own page (:9095), for this browser; null hides the link. */
  inbox_url: string | null;
  alertmanager_error: string | null;
  alert_sink_error: string | null;
}

export const STATUS_URL = "/api/status";
export const ALERTS_URL = "/api/alerts";

export function detailsUrl(name: string, range: Range): string {
  return `/api/targets/${encodeURIComponent(name)}?range=${range}`;
}

/** Fetches the status; throws an Error with the server's explanation when it fails. */
export function fetchStatus(signal?: AbortSignal): Promise<DashboardStatus> {
  return getJson<DashboardStatus>(STATUS_URL, signal);
}

export function fetchAlerts(signal?: AbortSignal): Promise<AlertInbox> {
  return getJson<AlertInbox>(ALERTS_URL, signal);
}

export function fetchDetails(name: string, range: Range, signal?: AbortSignal): Promise<TargetDetails> {
  return getJson<TargetDetails>(detailsUrl(name, range), signal);
}

async function getJson<T>(url: string, signal?: AbortSignal): Promise<T> {
  const resp = await fetch(url, { signal, headers: { Accept: "application/json" } });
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
  return (await resp.json()) as T;
}
