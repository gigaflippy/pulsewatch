import { useEffect, useRef, useState } from "react";
import type { TargetStatus } from "./api";
import { type Clock, describe, STATE_LABEL } from "./describe";

interface Props {
  target: TargetStatus;
  lookbackHours: number;
  clock: Clock;
}

/** One target: its colour, its state in a word, and one plain sentence. */
export function StatusCard({ target, lookbackHours, clock }: Props) {
  // When the state changes, the card glows once in its new colour: the only animation,
  // there to explain the change (and switched off for prefers-reduced-motion).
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
  return (
    <article
      className={`card card--${target.state}${changed ? " card--changed" : ""}`}
      aria-label={`${target.name}: ${STATE_LABEL[target.state]}. ${sentence}`}
    >
      <header className="card__head">
        <h2 className="card__name">{target.name}</h2>
        <span className="badge">
          <span className="badge__dot" aria-hidden="true" />
          {STATE_LABEL[target.state]}
        </span>
      </header>
      <p className="card__sentence">{sentence}</p>
    </article>
  );
}
