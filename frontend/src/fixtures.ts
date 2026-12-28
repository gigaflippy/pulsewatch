// Test data shared by the tests: the shape GET /api/status returns.
import type { ActiveAlert, AlertInbox, DashboardStatus, InboxCard, RegionStatus, TargetStatus } from "./api";

export function region(name: string, extra: Partial<RegionStatus> = {}): RegionStatus {
  return { region: name, up: true, since: null, latency_ms: 100, slow: false, p95_ms: null, latency_series: [], ...extra };
}

export function target(
  state: TargetStatus["state"],
  regions: RegionStatus[],
  extra: Partial<TargetStatus> = {},
): TargetStatus {
  return { name: "example", state, since: null, latency_ms: 120, uptime_percent: null, regions, ...extra };
}

export function alert(extra: Partial<ActiveAlert> = {}): ActiveAlert {
  return { name: "TargetDown", severity: "page", summary: "blackhole is down from every region", target: "blackhole", region: null, since: null, ...extra };
}

export function status(extra: Partial<DashboardStatus> = {}): DashboardStatus {
  return {
    generated_at: "2026-12-26T15:00:05Z",
    lookback_hours: 24,
    regions: ["eu-sim", "us-sim"],
    series_start: "2026-12-26T14:50:15Z",
    series_step_seconds: 15,
    targets: [],
    alerts: [],
    grafana_url: "http://localhost:3000",
    ...extra,
  };
}

export function card(extra: Partial<InboxCard> = {}): InboxCard {
  return {
    key: "1.0",
    status: "firing",
    tone: "down",
    tag: "Page",
    name: "TargetDown",
    summary: "blackhole is down from every region",
    target: "blackhole",
    region: null,
    receiver: "page",
    received_at: "2026-12-26T14:51:00+00:00",
    starts_at: "2026-12-26T14:50:00Z",
    ends_at: null,
    ...extra,
  };
}

export function inbox(extra: Partial<AlertInbox> = {}): AlertInbox {
  return {
    generated_at: "2026-12-26T15:00:05Z",
    heartbeat: { state: "ok", tone: "up", text: "Alerting path OK: last heartbeat 12s ago.", last_seen: null },
    notifications: [],
    total: 0,
    held_back: [],
    inbox_url: "http://localhost:9095",
    alertmanager_error: null,
    alert_sink_error: null,
    ...extra,
  };
}
