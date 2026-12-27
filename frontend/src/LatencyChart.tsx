import type { RegionStatus } from "./api";

export const CHART_W = 300;
export const CHART_H = 64;
const PAD = 4;

/** Region n's line: solid, dashed, dotted, so regions differ by more than colour. */
export const LINE_STYLES = ["solid", "dashed", "dotted"] as const;

export function lineStyle(index: number): (typeof LINE_STYLES)[number] {
  return LINE_STYLES[index % LINE_STYLES.length] as (typeof LINE_STYLES)[number];
}

/** An SVG path for one series; a gap (null) lifts the pen. */
export function linePath(values: (number | null)[], max: number): string {
  if (values.length < 2 || max <= 0) return "";
  const x = (i: number) => ((i / (values.length - 1)) * CHART_W).toFixed(1);
  const y = (v: number) => (CHART_H - PAD - (v / max) * (CHART_H - 2 * PAD)).toFixed(1);
  let d = "";
  let pen = false;
  values.forEach((v, i) => {
    if (v === null) {
      pen = false;
      return;
    }
    d += `${pen ? "L" : "M"}${x(i)} ${y(v)} `;
    pen = true;
  });
  return d.trim();
}

interface Props {
  regions: RegionStatus[];
  /** Shown over the chart when no region responds. */
  emptyLabel: string | null;
}

/** The small live chart on a tile: last ~10 minutes, one line per region. Decorative for
 * screen readers: the legend and the sentence carry the same facts in words. Only phrasing
 * elements (span, svg), because it sits inside the tile's button. */
export function LatencyChart({ regions, emptyLabel }: Props) {
  const all = regions.flatMap((r) => r.latency_series.filter((v): v is number => v !== null));
  const max = all.length ? Math.max(...all) * 1.15 : 0;
  return (
    <span className="chart">
      <svg viewBox={`0 0 ${CHART_W} ${CHART_H}`} preserveAspectRatio="none" aria-hidden="true" focusable="false">
        <line className="chart__base" x1="0" x2={CHART_W} y1={CHART_H - PAD} y2={CHART_H - PAD} />
        {regions.map((r, i) => (
          <path
            key={r.region}
            className={`chart__line chart__line--${lineStyle(i)}`}
            d={linePath(r.latency_series, max)}
            vectorEffect="non-scaling-stroke"
          />
        ))}
      </svg>
      {emptyLabel && <span className="chart__empty">{emptyLabel}</span>}
    </span>
  );
}
