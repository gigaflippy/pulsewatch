import { useState } from "react";
import { ALERTS_URL, type AlertInbox, type InboxCard } from "./api";
import { type Clock, formatAgo } from "./describe";

/** Cards shown before "Show all": enough for a wall, without pushing everything else away. */
export const INBOX_FIRST = 8;

/** "blackhole · us-sim · to page at 14:51, 9 min ago · started 14:50, 10 min ago". */
export function cardMeta(c: InboxCard, clock: Clock): string {
  const parts = [c.target, c.region].filter((x): x is string => Boolean(x));
  parts.push(c.received_at ? `to ${c.receiver} at ${formatAgo(c.received_at, clock)}` : `to ${c.receiver}`);
  if (c.status === "firing" && c.starts_at) parts.push(`started ${formatAgo(c.starts_at, clock)}`);
  if (c.status === "resolved" && c.ends_at) parts.push(`ended ${formatAgo(c.ends_at, clock)}`);
  return parts.join(" · ");
}

function Card({ card, clock }: { card: InboxCard; clock: Clock }) {
  return (
    <li className={`alert alert--${card.tone}`}>
      <p className="alert__head">
        <span className="tag">{card.tag}</span>
        <span className="alert__name">{card.name}</span>
      </p>
      <p className="alert__summary">{card.summary}</p>
      <p className="alert__meta num">{cardMeta(card, clock)}</p>
    </li>
  );
}

interface Props {
  inbox: AlertInbox | null;
  /** Why GET /api/alerts itself failed (the dashboard is unreachable), if it did. */
  error: string | null;
  clock: Clock;
}

/** The alert inbox (D-006 step 3): what Alertmanager delivered, as cards, newest first. */
export function Inbox({ inbox, error, clock }: Props) {
  const [all, setAll] = useState(false);
  const cards = inbox?.notifications ?? [];
  const shown = all ? cards : cards.slice(0, INBOX_FIRST);
  return (
    <section className="panel inbox" aria-labelledby="inbox-title">
      <div className="inbox__head">
        <h2 id="inbox-title" className="panel__title">
          Alert inbox{" "}
          {inbox && (
            <span className="num panel__count" aria-label={`${inbox.total} notifications`}>
              {inbox.total}
            </span>
          )}
        </h2>
        <p className="inbox__links">
          {inbox?.inbox_url && (
            <a href={inbox.inbox_url} target="_blank" rel="noreferrer">
              Open the inbox page (:9095)
            </a>
          )}
          <a href={ALERTS_URL}>Raw data</a>
        </p>
      </div>

      {error && (
        <p className="notice notice--error">
          Can't load the alert inbox: {error}.{inbox ? " Showing the last data that loaded." : ""}
        </p>
      )}
      {!inbox && !error && <p className="panel__empty">Loading the alert inbox…</p>}

      {inbox && (
        <>
          {inbox.heartbeat && (
            <p className={`heartbeat heartbeat--${inbox.heartbeat.tone}`}>
              <span className="heartbeat__dot" aria-hidden="true" />
              {inbox.heartbeat.text}
            </p>
          )}
          {inbox.alert_sink_error && (
            <p className="notice notice--error">
              Can't read the alert sink, so delivered alerts aren't shown: {inbox.alert_sink_error}.
            </p>
          )}
          {inbox.alertmanager_error && (
            <p className="panel__empty">
              Can't read Alertmanager, so alerts it holds back aren't marked: {inbox.alertmanager_error}.
            </p>
          )}
          {!inbox.alert_sink_error && cards.length === 0 && (
            <p className="panel__empty">
              No notifications yet. When an alert fires, Alertmanager delivers it to the alert sink and it
              appears here as a card.
            </p>
          )}
          {cards.length > 0 && (
            <ol className="alerts inbox__cards">
              {shown.map((c) => (
                <Card key={c.key} card={c} clock={clock} />
              ))}
            </ol>
          )}
          {cards.length > INBOX_FIRST && (
            <button type="button" className="button" aria-expanded={all} onClick={() => setAll((v) => !v)}>
              {all ? "Show fewer" : `Show all ${cards.length}`}
            </button>
          )}
          {inbox.total > cards.length && (
            <p className="panel__empty">
              The newest {cards.length} of {inbox.total}; the inbox page has them all.
            </p>
          )}
        </>
      )}
    </section>
  );
}
