import { describe, it, expect, mock } from "bun:test";
import { handleCallback } from "./reauth-google";

const STATE = "a".repeat(64);

function callback(params: Record<string, string>) {
  const url = new URL("http://localhost:9876");
  url.search = new URLSearchParams(params).toString();
  return url;
}

describe("Google reauth callback", () => {
  for (const [name, state] of [
    ["missing", undefined],
    ["empty", ""],
    ["wrong", "b".repeat(64)],
    ["short", "a"],
    ["long", "a".repeat(65)],
    ["multibyte", "é".repeat(64)],
  ] as const) {
    it(`rejects ${name} state without exchanging or exiting`, async () => {
      const exchange = mock(async (_code: string) => {});
      const params: Record<string, string> = { code: "fake-code" };
      if (state !== undefined) params.state = state;

      const result = await handleCallback(callback(params), STATE, exchange);

      expect(result.response.status).toBe(400);
      expect(await result.response.text()).toBe("Invalid OAuth state.");
      expect(result.exit).toBeUndefined();
      expect(exchange).not.toHaveBeenCalled();
    });
  }

  it("keeps waiting after rejection and exchanges the valid code once", async () => {
    const exchange = mock(async (_code: string) => {});
    await handleCallback(callback({ code: "injected-code" }), STATE, exchange);
    const result = await handleCallback(
      callback({ code: "fake-code", state: STATE }), STATE, exchange,
    );

    expect(exchange).toHaveBeenCalledTimes(1);
    expect(exchange).toHaveBeenCalledWith("fake-code");
    expect(result.response.status).toBe(200);
    expect(result.response.headers.get("Content-Type")).toBe("text/html");
    expect(await result.response.text()).toContain("Success!");
    expect(result.exit).toEqual({ code: 0, delay: 500 });
  });

  it("preserves a valid-state OAuth error callback", async () => {
    const exchange = mock(async (_code: string) => {});
    const result = await handleCallback(
      callback({ error: "access_denied", code: "unused", state: STATE }),
      STATE, exchange,
    );

    expect(result.response.status).toBe(400);
    expect(await result.response.text()).toBe("Auth error: access_denied");
    expect(result.exit).toEqual({ code: 1, delay: 100 });
    expect(exchange).not.toHaveBeenCalled();
  });

  it("rejects an OAuth error without state and keeps waiting", async () => {
    const exchange = mock(async (_code: string) => {});
    const result = await handleCallback(
      callback({ error: "access_denied" }), STATE, exchange,
    );

    expect(result.response.status).toBe(400);
    expect(await result.response.text()).toBe("Invalid OAuth state.");
    expect(result.exit).toBeUndefined();
    expect(exchange).not.toHaveBeenCalled();
  });

  it("keeps waiting when a valid-state callback has no code", async () => {
    const exchange = mock(async (_code: string) => {});
    const result = await handleCallback(callback({ state: STATE }), STATE, exchange);

    expect(result.response.status).toBe(200);
    expect(await result.response.text()).toBe("Waiting for OAuth callback...");
    expect(result.exit).toBeUndefined();
    expect(exchange).not.toHaveBeenCalled();
  });

  it("preserves token-exchange failure handling", async () => {
    const exchange = mock(async (_code: string) => { throw new Error("fake failure"); });
    const result = await handleCallback(
      callback({ code: "fake-code", state: STATE }), STATE, exchange,
    );

    expect(exchange).toHaveBeenCalledTimes(1);
    expect(result.response.status).toBe(500);
    expect(await result.response.text()).toBe("Token exchange failed: Error: fake failure");
    expect(result.exit).toEqual({ code: 1, delay: 100 });
  });
});
