import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { region } from "./fixtures";
import { LatencyChart, linePath, lineStyle } from "./LatencyChart";

afterEach(cleanup);

it("draws a line that lifts the pen over gaps", () => {
  expect(linePath([0, 100, null, 50, 50], 100)).toBe("M0.0 60.0 L75.0 4.0 M225.0 32.0 L300.0 32.0");
  expect(linePath([5], 10)).toBe("");
  expect(linePath([null, null], 0)).toBe("");
});

it("styles regions apart by dash, not only colour", () => {
  expect([0, 1, 2, 3].map(lineStyle)).toEqual(["solid", "dashed", "dotted", "solid"]);
});

it("renders one line per region and the no-response label", () => {
  const { container, getByText } = render(
    <LatencyChart
      regions={[region("eu", { latency_series: [1, 2] }), region("us", { latency_series: [null, null] })]}
      emptyLabel="No response · every region"
    />,
  );
  const paths = container.querySelectorAll("path");
  expect(paths).toHaveLength(2);
  expect(paths[1]?.getAttribute("class")).toContain("chart__line--dashed");
  expect(container.querySelector("svg")?.getAttribute("aria-hidden")).toBe("true");
  expect(getByText("No response · every region")).toBeTruthy();
});
