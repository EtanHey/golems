import { expect, test } from "bun:test";
import { extractSubscriptionInfo } from "../../email/scorer";

test("receipt amounts keep grouped thousands and ordinary cents", () => {
  for (const [text, amount] of [
    ["$1,299.00", 1299],
    ["$12,345,678.90", 12345678.9],
    ["$1299.99, paid", 1299.99],
    ["$12,34", null],
  ] as const) {
    expect(extractSubscriptionInfo("Payment", text, "billing@example.test")?.amount).toBe(amount);
  }
});
