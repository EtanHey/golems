import { describe, it, expect, mock } from "bun:test";
import * as reauth from "./reauth-google";

const { handleCallback, startCallback } = reauth;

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

const hosts = ["127.0.0.1", "::1"] as const;

function bind(hostname: string, port: number) {
  return Bun.serve({ hostname, port, fetch: () => new Response("occupied") });
}

async function expectReleased(port: number) {
  for (const host of hosts) {
    const probe = bind(host, port);
    await probe.stop(true);
  }
}

async function answer(port: number, host: string, query: string) {
  const address = host === "::1" ? "[::1]" : host;
  const res = await fetch(`http://${address}:${port}/?${query}`, { keepalive: false });
  await res.text();
  return res.status;
}

describe("Google reauth listeners", () => {
  for (const host of hosts) {
    it(`accepts the shared state on ${host} and releases both addresses`, async () => {
      const exchange = mock(async (_code: string) => {});
      const listener = startCallback(0, STATE, exchange);
      const { port } = listener;
      try {
        for (const address of hosts) {
          expect(await answer(port, address, "state=wrong&code=no")).toBe(400);
          expect(await answer(port, address, `state=${STATE}`)).toBe(200);
        }
        expect(await answer(port, host, `state=${STATE}&code=yes`)).toBe(200);
        expect(exchange).toHaveBeenCalledTimes(1);
        expect(exchange).toHaveBeenCalledWith("yes");
        expect(await listener.done).toBe(0);
        await expectReleased(port);
      } finally {
        await listener.stop();
      }
    });

    it(`refuses startup when ${host} is occupied`, async () => {
      const busy = bind(host, 0);
      let listener: ReturnType<typeof startCallback> | undefined;
      try {
        expect(() => {
          listener = startCallback(busy.port!, STATE, async () => {});
        }).toThrow(host);
        if (host === "::1") await bind("127.0.0.1", busy.port!).stop(true);
      } finally {
        await listener?.stop();
        await busy.stop(true);
      }
    });
  }

  it("refuses a second answer while the first exchange is pending", async () => {
    const started = Promise.withResolvers<void>();
    const release = Promise.withResolvers<void>();
    const exchange = mock(async (_code: string) => {
      started.resolve();
      await release.promise;
    });
    const listener = startCallback(0, STATE, exchange);
    try {
      const first = answer(listener.port, "::1", `state=${STATE}&code=first`);
      await started.promise;
      expect(await answer(listener.port, "127.0.0.1", `state=${STATE}&code=second`)).toBe(409);
      release.resolve();
      expect(await first).toBe(200);
      expect(exchange).toHaveBeenCalledTimes(1);
      expect(exchange).toHaveBeenCalledWith("first");
      expect(await listener.done).toBe(0);
      await expectReleased(listener.port);
    } finally {
      release.resolve();
      await listener.stop();
    }
  });

  for (const reason of ["denial", "exchange failure", "timeout"]) {
    it(`releases both addresses after ${reason}`, async () => {
      const listener = startCallback(0, STATE, async () => {
        throw new Error("fake failure");
      }, reason === "timeout" ? 50 : undefined);
      try {
        if (reason !== "timeout") {
          const denied = reason === "denial";
          const query = denied ? "error=access_denied" : "code=bad";
          expect(await answer(listener.port, "::1", `state=${STATE}&${query}`)).toBe(denied ? 400 : 500);
        }
        expect(await listener.done).toBe(1);
        await expectReleased(listener.port);
      } finally {
        await listener.stop();
      }
    });
  }
});
