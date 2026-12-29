import { expect, test } from "bun:test";
import type { ReactNode } from "react";
import { remotionTestState } from "./helpers/remotion-mock";
import { defaultDark } from "../remotion/lib/design-tokens";

const { renderToStaticMarkup } = require("react-dom/server") as {
  renderToStaticMarkup: (node: ReactNode) => string;
};
const { MonthlyFinance } = await import("../../remotion/src/compositions/MonthlyFinance/MonthlyFinance");

test("zero spending stays zero in the final monthly chart frame", () => {
  const previous = remotionTestState.__contentRemotionFrame;
  try {
    remotionTestState.__contentRemotionFrame = 149;
    const markup = renderToStaticMarkup(
      <MonthlyFinance brand={defaultDark} costs={[{ label: "Local", value: 0 }]} />,
    );
    expect(markup).toContain("$0.00");
    expect(markup).toContain("0.0%");
    expect(markup).not.toMatch(/NaN|Infinity|<path/);
  } finally {
    remotionTestState.__contentRemotionFrame = previous;
  }
});
