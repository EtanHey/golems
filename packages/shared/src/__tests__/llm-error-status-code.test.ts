import { afterEach, describe, expect, it, mock, spyOn } from "bun:test";
import { runMLX } from "@golems/shared/lib/mlx-llm";

const originalFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = originalFetch;
  mock.restore();
});

describe("LLM errors print the HTTP status code", () => {
  it("MLX prints resp.status and returns null", async () => {
    const logError = spyOn(console, "error").mockImplementation(() => {});
    globalThis.fetch = mock(async () =>
      Response.json({ error: { message: "bad request" } }, { status: 503 }),
    ) as unknown as typeof globalThis.fetch;

    expect(await runMLX("hello", "test")).toBeNull();
    expect(logError).toHaveBeenCalledWith(
      "[MLX] API error 503 (source: test):",
      JSON.stringify({ error: { message: "bad request" } }),
    );
  });
});
