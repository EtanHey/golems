import { expect, it } from "bun:test";
import { renderLineChart } from "../dataviz/charts/line";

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
