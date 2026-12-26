// Accessibility and meaning of the palette in styles.css: WCAG 2.1 contrast for every
// text and indicator pair, and status colours that can't be mistaken for the brand's.
import { describe, expect, it } from "vitest";
import css from "./styles.css?raw";

type Palette = Record<string, string>;

function tokens(block: string): Palette {
  const out: Palette = {};
  for (const m of block.matchAll(/--([a-z-]+):\s*(#[0-9a-f]{6});/gi)) {
    out[m[1] as string] = (m[2] as string).toLowerCase();
  }
  return out;
}

const darkStart = css.indexOf("@media (prefers-color-scheme: dark)");
const light = tokens(css.slice(0, darkStart));
const dark = { ...light, ...tokens(css.slice(darkStart, css.indexOf("}\n}", darkStart))) };

function rgb(hex: string): [number, number, number] {
  const n = parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function luminance(hex: string): number {
  const [r, g, b] = rgb(hex).map((c) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  }) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}

function hue(hex: string): number {
  const [r, g, b] = rgb(hex).map((c) => c / 255) as [number, number, number];
  const max = Math.max(r, g, b);
  const d = max - Math.min(r, g, b);
  if (d === 0) return 0;
  const h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
  return (h * 60 + 360) % 360;
}

function hueDistance(a: string, b: string): number {
  const d = Math.abs(hue(a) - hue(b));
  return Math.min(d, 360 - d);
}

const STATES = ["up", "degraded", "down"] as const;

describe.each([
  ["light", light],
  ["dark", dark],
])("%s palette", (_name, p) => {
  const c = (a: string, b: string) => contrast(p[a] as string, p[b] as string);

  it("defines every token", () => {
    for (const t of ["bg", "text", "signal", "outage", "muted", "card", "border", "error"]) {
      expect(p[t], t).toMatch(/^#[0-9a-f]{6}$/);
    }
    for (const s of STATES) {
      expect(p[s], s).toBeDefined();
      expect(p[`${s}-tint`], `${s}-tint`).toBeDefined();
    }
  });

  it("text meets WCAG AA (4.5:1)", () => {
    for (const surface of ["bg", "card", ...STATES.map((s) => `${s}-tint`)]) {
      expect(c("text", surface), `text on ${surface}`).toBeGreaterThanOrEqual(4.5);
    }
    expect(c("muted", "bg")).toBeGreaterThanOrEqual(4.5);
    expect(c("muted", "card")).toBeGreaterThanOrEqual(4.5);
    expect(c("signal", "bg"), "links").toBeGreaterThanOrEqual(4.5);
    expect(c("error", "card"), "error notice").toBeGreaterThanOrEqual(4.5);
  });

  it("status words meet 4.5:1 on their badge and card, indicators 3:1", () => {
    for (const s of STATES) {
      expect(c(s, `${s}-tint`), `${s} on its tint`).toBeGreaterThanOrEqual(4.5);
      expect(c(s, "card"), `${s} on card`).toBeGreaterThanOrEqual(4.5);
      expect(c(s, "bg"), `${s} edge on page`).toBeGreaterThanOrEqual(3);
    }
  });

  it("status colours are distinct from the brand blue and amber, and from each other", () => {
    for (const s of STATES) {
      expect(hueDistance(p[s] as string, p.signal as string), `${s} vs signal`).toBeGreaterThan(40);
    }
    // Yellow is the closest call: amber means "outage" in the logo, yellow means "degraded".
    expect(hueDistance(p.degraded as string, p.outage as string)).toBeGreaterThanOrEqual(12);
    expect(hueDistance(p.down as string, p.outage as string)).toBeGreaterThanOrEqual(25);
    expect(hueDistance(p.up as string, p.degraded as string)).toBeGreaterThanOrEqual(60);
    expect(hueDistance(p.degraded as string, p.down as string)).toBeGreaterThanOrEqual(40);
  });
});

it("contrast() matches known WCAG values", () => {
  expect(contrast("#000000", "#ffffff")).toBeCloseTo(21, 5);
  expect(contrast("#ffffff", "#ffffff")).toBe(1);
  expect(contrast("#767676", "#ffffff")).toBeCloseTo(4.54, 2);
});
