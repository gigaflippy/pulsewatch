import { useEffect, useRef, useState } from "react";
import type { TargetStatus } from "./api";
import { type Clock, describe, formatLatency, stateLabel } from "./describe";
import { LatencyChart, lineStyle } from "./LatencyChart";

interface Props {
  target: TargetStatus;
  lookbackHours: number;
  clock: Clock;
}

/** One target: name, state in a word, one plain sentence, live chart, legend, uptime. */
export function TargetTile({ target, lookbackHours, clock }: Props) {
  // When the state changes, the tile glows once in its new colour, to explain the change
  // (switched off for prefers-reduced-motion).
  const previous = useRef(target.state);
  const [changed, setChanged] = useState(false);
  useEffect(() => {
    if (previous.current === target.state) return;
    previous.current = target.state;
    setChanged(true);
    const t = window.setTimeout(() => setChanged(false), 1600);
    return () => window.clearTimeout(t);
  }, [target.state]);

  const sentence = describe(target, lookbackHours, clock);
  const label = stateLabel(target);
  const single = target.regions.length === 1;
  const empty = target.state === "down" ? `No response · ${single ? "this region" : "every region"}` : null;
  return (
    <article
      className={`tile tile--${target.state}${changed ? " tile--changed" : ""}`}
      aria-label={`${target.name}: ${label}. ${sentence}`}
    >
      <header className="tile__head">
        <h3 className="tile__name">{target.name}</h3>
        <span className="pill">
          <span className="pill__dot" aria-hidden="true" />
          {label}
        </span>
      </header>
      <p className="tile__sentence">{sentence}</p>
      <LatencyChart regions={target.regions} emptyLabel={empty} />
      <ul className="legend" aria-label="Latest latency by region">
        {target.regions.map((r, i) => {
          const latest = [...r.latency_series].reverse().find((v) => v !== null) ?? null;
          return (
            <li key={r.region} className="legend__item">
              <span className={`legend__key legend__key--${lineStyle(i)}`} aria-hidden="true" />
              {r.region}{" "}
              <span className="num">{!r.up ? "no response" : latest === null ? "–" : formatLatency(latest)}</span>
            </li>
          );
        })}
      </ul>
      <p className="tile__uptime">
        Uptime {lookbackHours} h{" "}
        <span className="num">{target.uptime_percent === null ? "–" : `${target.uptime_percent.toFixed(3)}%`}</span>
      </p>
    </article>
  );
}
