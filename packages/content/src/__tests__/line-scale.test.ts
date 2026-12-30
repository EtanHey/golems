import { expect, it } from "bun:test";
import { renderLineChart } from "../dataviz/charts/line";
import { renderBarChart } from "../dataviz/charts/bar";

function gridLabels(svg: string) {
  return [...svg.matchAll(/<line [^>]*\/><text [^>]*>([^<]+)<\/text>/g)].map(m => m[1]);
}

it("uses the fewest decimals within 2% of a line grid step, including K and M", () => {
  const labels = (min: number, max: number) => gridLabels(renderLineChart({
    data: [{ date: "a", value: min }, { date: "b", value: max }],
  }));
  expect(labels(0, 2)).toEqual(["2", "1.5", "1", "0.5", "0"]);
  expect(labels(0, 5)).toEqual(["5", "3.75", "2.5", "1.25", "0"]);
  expect(labels(1000, 2000)).toEqual(["2.0K", "1.75K", "1.5K", "1.25K", "1.0K"]);
  expect(labels(1e6, 2e6)).toEqual(["2.0M", "1.75M", "1.5M", "1.25M", "1.0M"]);
  expect(labels(0, 0.2)).toEqual(["0.2", "0.15", "0.1", "0.05", "0"]);
  expect(labels(0, 8)).toEqual(["8", "6", "4", "2", "0"]);
  expect(labels(-1e-7, 1e-7)).toEqual(["0.0000001", "0.00000005", "0", "-0.00000005", "-0.0000001"]);
  expect(labels(0, 100 / 3)).toEqual(["33.3", "25", "16.7", "8.3", "0"]);
  expect(labels(0, 0.1 + 0.2)).toEqual(["0.3", "0.225", "0.15", "0.075", "0"]);
  expect(labels(0, 1234)).toEqual(["1.23K", "926", "617", "309", "0"]);
  expect(labels(-0.01, 3.99)).toEqual(["4", "3", "2", "1", "0"]);
});

it("rounds both bar orientations within 2% of a step and keeps thousands in full", () => {
  for (const horizontal of [true, false]) {
    const labels = (max: number, min = 0) => gridLabels(renderBarChart({
      horizontal, data: [{ label: "a", value: min }, { label: "b", value: max }],
    }));
    expect(labels(2)).toEqual(["0", "0.5", "1", "1.5", "2"]);
    expect(labels(5)).toEqual(["0", "1.25", "2.5", "3.75", "5"]);
    expect(labels(2000, 1000)).toEqual(["0", "500", "1000", "1500", "2000"]);
    expect(labels(0.2)).toEqual(["0", "0.05", "0.1", "0.15", "0.2"]);
    expect(labels(8)).toEqual(["0", "2", "4", "6", "8"]);
    expect(labels(100 / 3)).toEqual(["0", "8.3", "16.7", "25", "33.3"]);
  }
});

it("B23 aligns every point with its grid label on flat and single-point series", () => {
  for (const values of [[5, 5], [0, 0], [7], [-3, -3], [1, 5]]) {
    const svg = renderLineChart({ data: values.map((value, i) => ({ date: `h${i}`, value })) });
    const ticks = new Map([...svg.matchAll(/<line [^>]*y1="([^"]+)"[^>]*\/><text [^>]*>([^<]+)<\/text>/g)]
      .map(([, y, label]) => [Number(y), Number(label)]));
    const dots = [...svg.matchAll(/<circle [^>]*cy="([^"]+)"/g)];
    expect(dots.map(([, y]) => ticks.get(Number(y)))).toEqual(values);
    expect(new Set(ticks.values()).size).toBe(5);
    expect(svg).not.toMatch(/NaN|Infinity/);
  }
});
