import { useEffect, useRef, useState } from "react";
import type { TargetStatus } from "./api";
import { type Clock, describe, formatLatency, stateLabel } from "./describe";
import { LatencyChart, lineStyle } from "./LatencyChart";

export const DETAILS_ID = "details";

interface Props {
  target: TargetStatus;
  lookbackHours: number;
  clock: Clock;
  /** Its details panel is open. */
  selected: boolean;
  onSelect: (name: string) => void;
}

/** One target: name, state in a word, one plain sentence, live chart, legend, uptime.
 * The whole tile is a button that opens (or closes) its details under the grid. A button
 * holds phrasing content only, so everything inside is a span. */
export function TargetTile({ target, lookbackHours, clock, selected, onSelect }: Props) {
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
  const classes = ["tile", `tile--${target.state}`, changed && "tile--changed", selected && "tile--selected"];
  return (
    <button
      type="button"
      className={classes.filter(Boolean).join(" ")}
      data-target={target.name}
      aria-label={`${target.name}: ${label}. ${sentence}`}
      aria-expanded={selected}
      aria-controls={selected ? DETAILS_ID : undefined}
      onClick={() => onSelect(target.name)}
    >
      <span className="tile__head">
        <span className="tile__name">{target.name}</span>
        <span className="pill">
          <span className="pill__dot" aria-hidden="true" />
          {label}
        </span>
      </span>
      <span className="tile__sentence">{sentence}</span>
      <LatencyChart regions={target.regions} emptyLabel={empty} />
      <span className="legend">
        {target.regions.map((r, i) => {
          const latest = [...r.latency_series].reverse().find((v) => v !== null) ?? null;
          return (
            <span key={r.region} className="legend__item">
              <span className={`legend__key legend__key--${lineStyle(i)}`} aria-hidden="true" />
              {r.region}{" "}
              <span className="num">{!r.up ? "no response" : latest === null ? "–" : formatLatency(latest)}</span>
            </span>
          );
        })}
      </span>
      <span className="tile__uptime">
        Uptime {lookbackHours} h{" "}
        <span className="num">{target.uptime_percent === null ? "–" : `${target.uptime_percent.toFixed(3)}%`}</span>
        <span className="tile__more" aria-hidden="true">
          {selected ? "Hide details" : "Details"}
        </span>
      </span>
    </button>
  );
}
