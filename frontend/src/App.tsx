import { useEffect, useState } from "react";
import logoDark from "../../docs/brand/pulsewatch-logo-dark.svg";
import logoLight from "../../docs/brand/pulsewatch-logo.svg";
import { type DashboardStatus, fetchStatus, type State, STATUS_URL } from "./api";
import { type Clock, formatTime } from "./describe";
import { StatusCard } from "./StatusCard";

/** Prometheus scrapes every 15 s, so polling faster would show nothing new. */
export const POLL_MS = 15_000;

interface Props {
  /** For tests: a fixed time zone and locale instead of the viewer's. */
  clockOptions?: Omit<Clock, "now">;
}

function summary(status: DashboardStatus): string {
  const n = (s: State) => status.targets.filter((t) => t.state === s).length;
  const total = status.targets.length;
  const parts = [`${total} ${total === 1 ? "target" : "targets"}`];
  if (n("down")) parts.push(`${n("down")} down`);
  if (n("degraded")) parts.push(`${n("degraded")} degraded`);
  if (!n("down") && !n("degraded")) parts.push("all up");
  return parts.join(" · ");
}

export function App({ clockOptions }: Props) {
  const [status, setStatus] = useState<DashboardStatus | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let controller = new AbortController();
    const load = () => {
      controller.abort();
      controller = new AbortController();
      fetchStatus(controller.signal)
        .then((s) => {
          setStatus(s);
          setError(null);
        })
        .catch((e: unknown) => {
          if (e instanceof DOMException && e.name === "AbortError") return;
          setError(e instanceof Error ? e.message : String(e));
        });
    };
    load();
    const timer = window.setInterval(load, POLL_MS);
    return () => {
      window.clearInterval(timer);
      controller.abort();
    };
  }, []);

  const clock: Clock = { now: status ? new Date(status.generated_at) : new Date(), ...clockOptions };

  return (
    <div className="page">
      <header className="top">
        <picture>
          <source srcSet={logoDark} media="(prefers-color-scheme: dark)" />
          <img className="top__logo" src={logoLight} alt="Pulsewatch" width="151" height="32" />
        </picture>
        {status && (
          <p className="top__meta" aria-live="polite">
            {summary(status)} · updated {formatTime(status.generated_at, clock)}
          </p>
        )}
      </header>

      {error && (
        <p className="notice notice--error" role="alert">
          Can't load the status: {error}.{status ? " Showing the last data that loaded." : ""}
        </p>
      )}

      <main>
        {!status && !error && <p className="notice">Loading…</p>}
        {status && status.targets.length === 0 && (
          <p className="notice">
            No probe agent is reporting yet. Once an agent has probed its targets and
            Prometheus has scraped it (about 30 seconds), the targets appear here.
          </p>
        )}
        {status && status.targets.length > 0 && (
          <section className={`grid${error ? " grid--stale" : ""}`} aria-label="Targets">
            {status.targets.map((t) => (
              <StatusCard
                key={t.name}
                target={t}
                lookbackHours={status.lookback_hours}
                clock={clock}
              />
            ))}
          </section>
        )}
      </main>

      <footer className="foot">
        <p>
          Green: up in every region. Yellow: down in some regions, or slow. Red: down in every
          region. The same rules as the alerts.
        </p>
        <p>
          Raw data: <a href={STATUS_URL}>{STATUS_URL}</a>
        </p>
      </footer>
    </div>
  );
}
