import type { ActiveAlert, DashboardStatus, HeldBack } from "./api";
import {
  type Clock,
  formatDuration,
  formatLatency,
  formatSeconds,
  formatTime,
  numbers,
  SEVERITY_LABEL,
  summarize,
} from "./describe";
import type { FeedEvent } from "./events";

/** One full-width sentence, tinted by the worst state. */
export function Banner({ status, clock }: { status: DashboardStatus; clock: Clock }) {
  const s = summarize(status, clock);
  return (
    <section className={`banner banner--${s.state}`} aria-label="Summary">
      <h2 className="banner__headline">{s.headline}</h2>
      {s.detail && <p className="banner__detail">{s.detail}</p>}
    </section>
  );
}

const RING_R = 22;
const RING_C = 2 * Math.PI * RING_R;

function Ring({ value, total }: { value: number; total: number }) {
  const share = total ? value / total : 0;
  const state = !total || value === total ? "up" : value === 0 ? "down" : "degraded";
  return (
    <svg className={`ring ring--${state}`} viewBox="0 0 56 56" aria-hidden="true" focusable="false">
      <circle className="ring__track" cx="28" cy="28" r={RING_R} />
      <circle
        className="ring__value"
        cx="28"
        cy="28"
        r={RING_R}
        strokeDasharray={`${(share * RING_C).toFixed(2)} ${RING_C.toFixed(2)}`}
        transform="rotate(-90 28 28)"
      />
    </svg>
  );
}

/** The four big numbers. */
export function Numbers({ status }: { status: DashboardStatus }) {
  const n = numbers(status);
  return (
    <section className="kpis" aria-label="Key numbers">
      <div className="kpi kpi--ring">
        <Ring value={n.responding} total={n.total} />
        <div>
          <p className="kpi__label">Responding</p>
          <p className="kpi__value num">
            {n.responding} <span className="kpi__of">of {n.total}</span>
          </p>
        </div>
      </div>
      <div className="kpi">
        <p className="kpi__label">Median latency, now</p>
        <p className="kpi__value num">{n.medianLatency === null ? "–" : formatLatency(n.medianLatency)}</p>
      </div>
      <div className={`kpi${n.slowest ? ` kpi--${n.slowest.state}` : ""}`}>
        <p className="kpi__label">Slowest p95</p>
        <p className="kpi__value num">{n.slowest ? formatLatency(n.slowest.p95) : "–"}</p>
        {n.slowest && (
          <p className="kpi__note">
            {n.slowest.target} from {n.slowest.region}
          </p>
        )}
      </div>
      <div className={`kpi${n.pages ? " kpi--down" : n.warnings ? " kpi--degraded" : ""}`}>
        <p className="kpi__label">Active alerts</p>
        <p className="kpi__value num">{n.pages + n.warnings}</p>
        <p className="kpi__note">
          {n.pages} page · {n.warnings} {n.warnings === 1 ? "warning" : "warnings"}
        </p>
      </div>
    </section>
  );
}

/** Alertmanager's note for a firing alert it doesn't send (same name, target and region). */
export function heldBackFor(alert: ActiveAlert, heldBack: HeldBack[]): HeldBack | undefined {
  return heldBack.find(
    (h) => h.name === alert.name && (h.target ?? null) === alert.target && (h.region ?? null) === alert.region,
  );
}

function AlertCard({ alert, clock, held }: { alert: ActiveAlert; clock: Clock; held?: HeldBack }) {
  const severity = alert.severity === "page" ? "down" : "degraded";
  const where = [alert.target, alert.region].filter(Boolean).join(" · ");
  return (
    <li className={`alert alert--${severity}`}>
      <p className="alert__head">
        <span className="tag">{SEVERITY_LABEL[alert.severity] ?? alert.severity}</span>
        <span className="alert__name">{alert.name}</span>
      </p>
      <p className="alert__summary">{alert.summary}</p>
      <p className="alert__meta">
        {where && <>{where} · </>}
        {alert.since
          ? `since ${formatTime(alert.since, clock)} (${formatDuration(clock.now.getTime() - new Date(alert.since).getTime())})`
          : "start unknown"}
      </p>
      {held && <p className="alert__held">{held.reason}</p>}
    </li>
  );
}

export function Alerts({
  alerts,
  clock,
  heldBack = [],
}: {
  alerts: ActiveAlert[];
  clock: Clock;
  /** From the alert inbox: alerts Alertmanager holds back, so the card can say so. */
  heldBack?: HeldBack[];
}) {
  return (
    <section className="panel" aria-labelledby="alerts-title">
      <h2 id="alerts-title" className="panel__title">
        Active alerts <span className="num panel__count">{alerts.length}</span>
      </h2>
      {alerts.length === 0 ? (
        <p className="panel__empty">No alerts firing.</p>
      ) : (
        <ul className="alerts">
          {alerts.map((a) => (
            <AlertCard
              key={`${a.name}|${a.target ?? ""}|${a.region ?? ""}`}
              alert={a}
              clock={clock}
              held={heldBackFor(a, heldBack)}
            />
          ))}
        </ul>
      )}
    </section>
  );
}

const TAG_STATE = { ok: "up", slow: "degraded", fail: "down", alert: "down" } as const;

export function Events({ events, clock }: { events: FeedEvent[]; clock: Clock }) {
  return (
    <section className="panel" aria-labelledby="events-title">
      <h2 id="events-title" className="panel__title">
        Live events
      </h2>
      {/* role="log" with aria-live off: readers can review it, but new rows aren't announced. */}
      <ol className="feed" role="log" aria-live="off" aria-labelledby="events-title">
        {events.map((e) => (
          <li key={e.id} className="feed__row">
            <time className="feed__time num" dateTime={e.at}>
              {formatSeconds(e.at, clock)}
            </time>
            <span className={`tag tag--${TAG_STATE[e.tag]}`}>{e.tag}</span>
            <span className="feed__text">{e.text}</span>
          </li>
        ))}
      </ol>
      {events.length === 0 && <p className="panel__empty">Waiting for the first results…</p>}
    </section>
  );
}
