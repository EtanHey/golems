import { expect, it } from "bun:test";
import { renderBarChart, renderDonutChart, renderLineChart, renderStatCards } from "../dataviz/charts";

it("escapes chart text exactly once in every chart type", () => {
  const label = 'A&B<"C">';
  const data = [{ label, value: 2 }];
  for (const svg of [
    renderBarChart({ data }), renderDonutChart({ data }),
    renderLineChart({ data: [{ date: label, value: 2 }] }), renderStatCards({ stats: data }),
  ]) {
    expect(svg).toContain("A&amp;B&lt;&quot;C&quot;&gt;");
    expect(svg).not.toContain(label);
  }
});
