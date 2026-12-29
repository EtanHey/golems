import { expect, it } from "bun:test";
import { renderStatCards } from "../dataviz/charts/stat-card";

it("B24 rejects an empty stat card before computing its height", () => {
  expect(() => renderStatCards({ stats: [] })).toThrow("At least one stat");
  expect(() => renderStatCards({ stats: [], columns: 1 })).toThrow("At least one stat");
});

it("B24 requires a positive integer column count", () => {
  const stats = [{ label: "Count", value: 3 }];
  for (const columns of [0, -1, 1.5, NaN, Infinity]) {
    expect(() => renderStatCards({ stats, columns })).toThrow("positive integer");
  }
  expect(renderStatCards({ stats })).toContain('viewBox="0 0 800 132"');
});
