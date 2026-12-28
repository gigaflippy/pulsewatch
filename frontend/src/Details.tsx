import { useEffect, useRef, useState } from "react";
import {
  detailsUrl,
  fetchDetails,
  RANGES,
  type Range,
  type RegionDetails,
  type RegionStatus,
  type TargetDetails,
  type TargetStatus,
} from "./api";
import {
  type Clock,
  describe,
  formatAgo,
  formatChecks,
  formatLatency,
  formatPercent,
  RANGE_LABEL,
  RANGE_SHORT,
  regionLabel,
  regionSentence,
  regionState,
  stateLabel,
} from "./describe";
import { DETAILS_ID } from "./TargetTile";

interface Props {
  /** The target as the last status poll saw it (live state, latency now). */
  target: TargetStatus;
  lookbackHours: number;
  clock: Clock;
  range: Range;
  onRange: (range: Range) => void;
  onClose: () => void;
  /** Changes on every status poll, so the range numbers refresh with the page (and stop
   * when it is paused). */
  refresh: string;
}

function ms(value: number | null): string {
  return value === null ? "–" : formatLatency(value);
}

/** Step 2 of D-006: one target's details, opened from its tile. What is true now comes
 * from the status poll; uptime, latency and checks over the range, and the last error,
 * come from GET /api/targets/{name}. The raw JSON is one click away. */
export function Details({ target, lookbackHours, clock, range, onRange, onClose, refresh }: Props) {
  const [details, setDetails] = useState<TargetDetails | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [raw, setRaw] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);

  // Opening moves focus here, so keyboard and screen reader users land on what they opened
  // (the panel is keyed by target, so this runs once per target).
  useEffect(() => {
    heading.current?.focus();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    fetchDetails(target.name, range, controller.signal)
      .then((d) => {
        setDetails(d);
        setError(null);
      })
      .catch((e: unknown) => {
        if (e instanceof DOMException && e.name === "AbortError") return;
        setError(e instanceof Error ? e.message : String(e));
      });
    return () => controller.abort();
  }, [target.name, range, refresh]);

  // Numbers for another range than the one picked would mislead: show them only once the
  // answer for this range is in.
  const current = details?.range === range ? details : null;
  const byRegion = new Map((current?.regions ?? []).map((r) => [r.region, r]));
  const label = RANGE_LABEL[range];

  return (
    <section
      id={DETAILS_ID}
      className={`details details--${target.state}`}
      aria-labelledby="details-title"
      onKeyDown={(e) => {
        if (e.key === "Escape") onClose();
      }}
    >
      <header className="details__head">
        <h2 id="details-title" className="details__title" tabIndex={-1} ref={heading}>
          {target.name}
          <span className="pill">
            <span className="pill__dot" aria-hidden="true" />
            {stateLabel(target)}
          </span>
        </h2>
        <div className="details__controls">
          <div className="segmented" role="group" aria-label="Range">
            {RANGES.map((r) => (
              <button
                key={r}
                type="button"
                className="segmented__option"
                aria-pressed={r === range}
                aria-label={`Last ${RANGE_LABEL[r]}`}
                onClick={() => onRange(r)}
              >
                {RANGE_SHORT[r]}
              </button>
            ))}
          </div>
          <button type="button" className="button" onClick={onClose}>
            Close details
          </button>
        </div>
      </header>
      <p className="details__sentence">{describe(target, lookbackHours, clock)}</p>

      {error && (
        <p className="notice notice--error" role="alert">
          Can't load the details: {error}.
        </p>
      )}
      {!current && !error && <p className="details__loading">Loading the last {label}…</p>}

      <div className={`regions${error ? " stale" : ""}`}>
        {target.regions.map((r) => (
          <RegionCard
            key={r.region}
            now={r}
            over={byRegion.get(r.region) ?? null}
            loaded={current !== null}
            label={label}
            lookbackHours={lookbackHours}
            clock={clock}
          />
        ))}
      </div>

      <div className="details__links">
        {current?.grafana_url && (
          <a className="button button--link" href={current.grafana_url} target="_blank" rel="noreferrer">
            Open in Grafana
          </a>
        )}
        {current?.api_url && (
          <a className="button button--link" href={current.api_url} target="_blank" rel="noreferrer">
            Probe results (API)
          </a>
        )}
        <a className="button button--link" href={detailsUrl(target.name, range)}>
          Raw data
        </a>
        <button
          type="button"
          className="button"
          aria-expanded={raw}
          aria-controls="details-raw"
          onClick={() => setRaw((v) => !v)}
        >
          {raw ? "Hide raw response" : "Show raw response"}
        </button>
      </div>
      {raw && (
        <pre id="details-raw" className="raw" tabIndex={0} aria-label={`Raw response of ${detailsUrl(target.name, range)}`}>
          {current ? JSON.stringify(current, null, 2) : "Not loaded yet."}
        </pre>
      )}
    </section>
  );
}

interface CardProps {
  now: RegionStatus;
  over: RegionDetails | null;
  loaded: boolean;
  label: string;
  lookbackHours: number;
  clock: Clock;
}

/** One region: what it sees now, over the range, and the last error it saw. */
function RegionCard({ now, over, loaded, label, lookbackHours, clock }: CardProps) {
  const pending = loaded ? "–" : "…";
  const lastError = over?.last_error;
  return (
    <article className={`region region--${regionState(now)}`} aria-labelledby={`region-${now.region}`}>
      <header className="region__head">
        <h3 id={`region-${now.region}`} className="region__name">
          {now.region}
        </h3>
        <span className="pill">
          <span className="pill__dot" aria-hidden="true" />
          {regionLabel(now)}
        </span>
      </header>
      <p className="region__sentence">{regionSentence(now, lookbackHours, clock)}</p>
      <dl className="facts">
        <dt>Latency now</dt>
        <dd className="num">{now.up ? ms(now.latency_ms) : "no response"}</dd>
        <dt>p95 now</dt>
        <dd className="num">{ms(now.p95_ms)}</dd>
        <dt>Uptime, last {label}</dt>
        <dd className="num">{over ? formatPercent(over.uptime_percent) : pending}</dd>
        <dt>Mean latency, last {label}</dt>
        <dd className="num">{over ? ms(over.latency_ms) : pending}</dd>
        <dt>p95, last {label}</dt>
        <dd className="num">{over ? ms(over.p95_ms) : pending}</dd>
        <dt>Checks, last {label}</dt>
        <dd className="num">{over ? formatChecks(over.checks, over.failed) : pending}</dd>
      </dl>
      <p className="region__error">
        <span className="region__error-label">Last error</span>{" "}
        {!over ? (
          pending
        ) : lastError ? (
          <>
            <code>{lastError.message}</code> <span className="num">({formatAgo(lastError.at, clock)})</span>
          </>
        ) : (
          "none since this region's agent started"
        )}
      </p>
    </article>
  );
}
