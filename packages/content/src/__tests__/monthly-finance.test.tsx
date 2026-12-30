import { expect, test } from "bun:test";
import type { ReactNode } from "react";
import { remotionTestState } from "./helpers/remotion-mock";
import { defaultDark } from "../remotion/lib/design-tokens";

const { renderToStaticMarkup } = require("react-dom/server") as {
  renderToStaticMarkup: (node: ReactNode) => string;
};
const { MonthlyFinance } = await import("../../remotion/src/compositions/MonthlyFinance/MonthlyFinance");

function finalFrame(costs: { label: string; value?: number }[]) {
  const previous = remotionTestState.__contentRemotionFrame;
  try {
    remotionTestState.__contentRemotionFrame = 149;
    return renderToStaticMarkup(<MonthlyFinance brand={defaultDark} costs={costs} />);
  } finally {
    remotionTestState.__contentRemotionFrame = previous;
  }
}

test("zero spending stays zero in the final monthly chart frame", () => {
  const markup = finalFrame([{ label: "Local", value: 0 }]);
  expect(markup).toContain("$0.00");
  expect(markup).toContain("0.0%");
  expect(markup).not.toMatch(/NaN|Infinity|<path/);
});

test("offsetting costs have no slices or undefined percentages", () => {
  const markup = finalFrame([{ label: "Spend", value: 5 }, { label: "Refund", value: -5 }]);
  expect(markup).toContain("$0.00");
  expect(markup).not.toMatch(/NaN|Infinity|<path/);
});

test("a missing cost contributes zero to the total and legend", () => {
  const markup = finalFrame([{ label: "Local" }, { label: "Paid", value: 5 }]);
  expect(markup).toContain("$5.00");
  expect(markup).toContain(">0.0%<");
  expect(markup).not.toMatch(/NaN|Infinity/);
});
