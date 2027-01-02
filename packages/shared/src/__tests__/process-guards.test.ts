import { describe, it, expect, spyOn, beforeEach, afterEach } from "bun:test";
import { testBun } from "../test-bun";

import {
  installProcessGuards,
  _getLastCapturedError,
  _resetGuards,
} from "@golems/shared/lib/process-guards";

describe("process-guards", () => {
  let originalListeners: {
    unhandledRejection: Function[];
    uncaughtException: Function[];
  };

  beforeEach(() => {
    _resetGuards();
    // Save original listeners
    originalListeners = {
      unhandledRejection: process.listeners("unhandledRejection") as Function[],
      uncaughtException: process.listeners("uncaughtException") as Function[],
    };
  });

  afterEach(() => {
    // Restore original listeners
    process.removeAllListeners("unhandledRejection");
    process.removeAllListeners("uncaughtException");
    for (const fn of originalListeners.unhandledRejection) {
      process.on("unhandledRejection", fn as any);
    }
    for (const fn of originalListeners.uncaughtException) {
      process.on("uncaughtException", fn as any);
    }
  });

  it("installs unhandledRejection handler", () => {
    const before = process.listenerCount("unhandledRejection");
    installProcessGuards("test-service");
    const after = process.listenerCount("unhandledRejection");
    expect(after).toBe(before + 1);
  });

  it("installs uncaughtException handler", () => {
    const before = process.listenerCount("uncaughtException");
    installProcessGuards("test-service");
    const after = process.listenerCount("uncaughtException");
    expect(after).toBe(before + 1);
  });

  it("prints an uncaught exception and exits with status 1", () => {
    const guards = new URL("../lib/process-guards.ts", import.meta.url).pathname;
    const child = Bun.spawnSync([...testBun, "-e", `
      import { installProcessGuards } from ${JSON.stringify(guards)};
      installProcessGuards("test-service");
      setImmediate(() => { throw new Error("fatal"); });
    `], { timeout: 3000 });
    expect(child.exitCode).toBe(1);
    expect(child.stderr.toString()).toContain("[test-service] Uncaught exception: fatal");
  });

  it("prints the service, rejection and stack", () => {
    const stderr = spyOn(console, "error").mockImplementation(() => {});
    installProcessGuards("test-service");
    const error = new Error("test rejection");

    try {
      process.emit("unhandledRejection", error, Promise.resolve());
      expect(stderr.mock.calls).toEqual([
        ["[test-service] Unhandled rejection:", "test rejection"],
        [error.stack],
      ]);
    } finally {
      stderr.mockRestore();
    }
  });

  it("captures non-Error rejection reasons", () => {
    installProcessGuards("test-service");

    process.emit("unhandledRejection", "string reason", Promise.resolve());

    expect(_getLastCapturedError()).toMatchObject({
      message: "string reason",
      type: "unhandled_rejection",
      stack: undefined,
    });
  });

  it("exposes last captured error for testing", () => {
    installProcessGuards("test-service");
    const error = new Error("captured error");

    process.emit("unhandledRejection", error, Promise.resolve());

    const captured = _getLastCapturedError();
    expect(captured).toBeTruthy();
    expect(captured?.message).toBe("captured error");
    expect(captured?.type).toBe("unhandled_rejection");
  });
});
