import { useCallback, useEffect, useRef, useState } from "react";
import markDark from "../../docs/brand/pulsewatch-mark-dark.svg";
import markLight from "../../docs/brand/pulsewatch-mark.svg";
import { ALERTS_URL, type AlertInbox, type DashboardStatus, fetchAlerts, fetchStatus, type Range, STATUS_URL } from "./api";
import { Details } from "./Details";
import { type Clock, formatDate, formatSeconds } from "./describe";
import { diffEvents, type FeedEvent, mergeFeed } from "./events";
import { Inbox } from "./Inbox";
import { Alerts, Banner, Events, Numbers } from "./Panels";
import { TargetTile } from "./TargetTile";

/** A few seconds: the charts and the feed move with Prometheus' 15 s scrapes. */
export const POLL_MS = 5_000;
export const THEME_KEY = "pulsewatch-theme";

type Theme = "dark" | "light";

interface Props {
  /** For tests: a fixed time zone and locale instead of the viewer's. */
  clockOptions?: Omit<Clock, "now">;
}

function prefersReducedMotion(): boolean {
  return typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

// Browser storage can be missing or throw (privacy modes); the theme then lasts one visit.
function storedTheme(): Theme {
  try {
    return window.localStorage.getItem(THEME_KEY) === "light" ? "light" : "dark";
  } catch {
    return "dark";
  }
}

function storeTheme(theme: Theme): void {
  try {
    window.localStorage.setItem(THEME_KEY, theme);
  } catch {
    // Not kept: fine.
  }
}

export function App({ clockOptions }: Props) {
  const [status, setStatus] = useState<DashboardStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [feed, setFeed] = useState<FeedEvent[]>([]);
  const [inbox, setInbox] = useState<AlertInbox | null>(null);
  const [inboxError, setInboxError] = useState<string | null>(null);
  // With prefers-reduced-motion, nothing moves until the viewer asks for it.
  const [live, setLive] = useState(() => !prefersReducedMotion());
  const [theme, setTheme] = useState<Theme>(storedTheme);
  const [now, setNow] = useState(() => new Date());
  // The target whose details are open (one at a time), and the range they cover; the
  // range stays when another target is opened.
  const [selected, setSelected] = useState<string | null>(null);
  const [range, setRange] = useState<Range>("24h");
  const last = useRef<DashboardStatus | null>(null);

  const clock: Clock = { now: status ? new Date(status.generated_at) : now, ...clockOptions };
  const options = useRef(clockOptions);

  const load = useCallback((signal: AbortSignal) => {
    fetchStatus(signal)
      .then((s) => {
        const fresh = diffEvents(last.current, s, { ...options.current, now: new Date(s.generated_at) });
        last.current = s;
        setStatus(s);
        setFeed((f) => mergeFeed(f, fresh));
        setError(null);
      })
      .catch((e: unknown) => {
        if (e instanceof DOMException && e.name === "AbortError") return;
        setError(e instanceof Error ? e.message : String(e));
      });
    // The alert inbox loads on its own: Alertmanager or the sink being down never hides the tiles.
    fetchAlerts(signal)
      .then((a) => {
        setInbox(a);
        setInboxError(null);
      })
      .catch((e: unknown) => {
        if (e instanceof DOMException && e.name === "AbortError") return;
        setInboxError(e instanceof Error ? e.message : String(e));
      });
  }, []);

  // The first load always happens; after that, polling runs only while live.
  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal);
    return () => controller.abort();
  }, [load]);

  useEffect(() => {
    if (!live) return;
    let controller = new AbortController();
    const poll = window.setInterval(() => {
      controller.abort();
      controller = new AbortController();
      load(controller.signal);
    }, POLL_MS);
    const tick = window.setInterval(() => setNow(new Date()), 1000);
    return () => {
      window.clearInterval(poll);
      window.clearInterval(tick);
      controller.abort();
    };
  }, [live, load]);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);

  const toggleTheme = () => {
    const next = theme === "dark" ? "light" : "dark";
    storeTheme(next);
    setTheme(next);
  };

  const toggleDetails = (name: string) => setSelected((current) => (current === name ? null : name));

  // Closing hands focus back to the tile that opened the panel.
  const closeDetails = () => {
    const name = selected;
    setSelected(null);
    const tiles = document.querySelectorAll<HTMLButtonElement>("button.tile");
    Array.from(tiles)
      .find((b) => b.dataset.target === name)
      ?.focus();
  };

  const nowIso = now.toISOString();
  const open = status?.targets.find((t) => t.name === selected);
  return (
    <div className="page">
      <header className="top">
        <div className="brand">
          <img className="brand__mark" src={theme === "dark" ? markDark : markLight} alt="" width="32" height="32" />
          <h1 className="brand__name">Pulsewatch</h1>
          {status && status.regions.length > 0 && (
            <p className="brand__regions" aria-label={`Regions: ${status.regions.join(", ")}`}>
              {status.regions.map((r) => (
                <span key={r} className="chip">
                  {r}
                </span>
              ))}
            </p>
          )}
        </div>
        <div className="controls">
          <p className={`live${live ? " live--on" : ""}`}>
            <span className="live__dot" aria-hidden="true" />
            {live ? "Live" : "Paused"}
          </p>
          <p className="now num">
            <time dateTime={nowIso}>
              {formatDate(nowIso, { ...clock, now })} · {formatSeconds(nowIso, { ...clock, now })}
            </time>
          </p>
          <button type="button" className="button" onClick={() => setLive((v) => !v)}>
            {live ? "Pause updates" : "Resume live"}
          </button>
          <button type="button" className="button" onClick={toggleTheme}>
            {theme === "dark" ? "Light theme" : "Dark theme"}
          </button>
          {status?.grafana_url && (
            <a className="button button--link" href={status.grafana_url} target="_blank" rel="noreferrer">
              Open Grafana
            </a>
          )}
        </div>
      </header>

      {error && (
        <p className="notice notice--error" role="alert">
          Can't load the status: {error}.{status ? " Showing the last data that loaded." : ""}
        </p>
      )}

      {!status && !error && <p className="notice">Loading…</p>}

      {status && (
        <main className={error ? "stale" : undefined}>
          <Banner status={status} clock={clock} />
          <Numbers status={status} />
          <div className="columns">
            <section className="targets" aria-labelledby="targets-title">
              <h2 id="targets-title" className="visually-hidden">
                Targets
              </h2>
              {status.targets.length === 0 ? (
                <p className="notice">
                  No probe agent is reporting yet. Once an agent has probed its targets and Prometheus has scraped
                  it (about 30 seconds), the targets appear here.
                </p>
              ) : (
                <ul className="grid">
                  {status.targets.map((t) => (
                    <li key={t.name}>
                      <TargetTile
                        target={t}
                        lookbackHours={status.lookback_hours}
                        clock={clock}
                        selected={t.name === selected}
                        onSelect={toggleDetails}
                      />
                    </li>
                  ))}
                </ul>
              )}
              {open && (
                <Details
                  key={open.name}
                  target={open}
                  lookbackHours={status.lookback_hours}
                  clock={clock}
                  range={range}
                  onRange={setRange}
                  onClose={closeDetails}
                  refresh={status.generated_at}
                />
              )}
            </section>
            <aside className="side" aria-label="Alerts and events">
              <Alerts alerts={status.alerts} clock={clock} heldBack={inbox?.held_back} />
              <Events events={feed} clock={clock} />
            </aside>
          </div>
          <Inbox inbox={inbox} error={inboxError} clock={clock} />
        </main>
      )}

      <footer className="foot">
        <p>
          Green: up in every region. Yellow: down in some regions, or slow (p95 over 2 s). Red: down in every
          region. The same rules as the alerts. Select a tile for its details.
        </p>
        <p>
          Raw data: <a href={STATUS_URL}>{STATUS_URL}</a> · <a href={ALERTS_URL}>{ALERTS_URL}</a>
        </p>
      </footer>
    </div>
  );
}
