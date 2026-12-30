import { testBun } from "@golems/shared/test-bun";
/**
 * Morning Briefing Runner — Tests
 *
 * Tests the data-gathering orchestration and output routing.
 * Uses dependency injection to avoid real API calls.
 */

import { describe, test, expect, mock } from "bun:test";
import {
  runMorningBriefing,
  type BriefingDeps,
} from "../morning-briefing-runner";
import { mkdtempSync, rmSync } from "node:fs";
import { join } from "node:path";
import type { CalendarEvent } from "../calendar-client";
import type { EcosystemStatus } from "../status-aggregator";

// --- Test Fixtures ---

function makeEvents(): CalendarEvent[] {
  const start = new Date();
  start.setHours(10, 0, 0, 0);
  const end = new Date();
  end.setHours(11, 0, 0, 0);
  return [
    {
      id: "ev1",
      summary: "Team Standup",
      start,
      end,
      allDay: false,
      status: "confirmed",
    },
  ];
}

function makeEcosystem(): EcosystemStatus {
  return {
    timestamp: new Date().toISOString(),
    golems: [],
    healthy: 0,
    unhealthy: 0,
    summary: "No golems",
  };
}

function makeDeps(overrides?: Partial<BriefingDeps>): BriefingDeps {
  return {
    getCalendarEvents: mock(() => Promise.resolve(makeEvents())),
    getEcosystem: mock(() => Promise.resolve(makeEcosystem())),
    ...overrides,
  };
}

// --- Tests ---

describe("runMorningBriefing", () => {
  test("gathers the remaining data sources and returns the briefing", async () => {
    const deps = makeDeps();
    const result = await runMorningBriefing({ mode: "voice", deps });

    expect(result.success).toBe(true);
    expect(result.channel).toBe("voice");
    expect(result.briefing).toBeDefined();
    expect(result.briefing).not.toHaveProperty("healthSummary");
    expect(result.briefing!.calendarOverview.eventCount).toBe(1);
    expect(result.briefing!.emailTriage).toBeNull();

  });

  test("continues when calendar fails", async () => {
    const deps = makeDeps({
      getCalendarEvents: mock(() =>
        Promise.reject(new Error("Calendar OAuth expired")),
      ),
    });

    const result = await runMorningBriefing({ mode: "voice", deps });

    expect(result.success).toBe(true);
    expect(result.briefing!.calendarOverview.eventCount).toBe(0);
    expect(result.voiceText).toContain("Calendar could not be read");
    expect(result.voiceText).not.toContain("clear today");
  });

  test("returns voice output when mode is voice", async () => {
    const deps = makeDeps();
    const result = await runMorningBriefing({ mode: "voice", deps });

    expect(result.success).toBe(true);
    expect(result.channel).toBe("voice");
    expect(result.voiceText).toBeDefined();
    expect(result.voiceText!.length).toBeGreaterThan(0);
  });

  test("rejects an unsupported mode before fetching any data", async () => {
    const deps = makeDeps();
    await expect(runMorningBriefing({ mode: "background" as "voice", deps }))
      .rejects.toThrow("explicit voice mode");
    expect(deps.getCalendarEvents).not.toHaveBeenCalled();
    expect(deps.getEcosystem).not.toHaveBeenCalled();
  });

  test("CLI requires an explicit voice request", async () => {
    const scratchHome = mkdtempSync(join(import.meta.dir, "cli-home-"));
    try {
      const proc = Bun.spawn([...testBun, join(import.meta.dir, "../morning-briefing-cli.ts")], {
        stdout: "pipe", stderr: "pipe",
        env: { TMPDIR: process.env.TMPDIR, PATH: process.env.PATH, HOME: scratchHome, STATE_BACKEND: "file" },
      });
      const stderr = await new Response(proc.stderr).text();
      expect(await proc.exited).toBe(1);
      expect(stderr).toContain("--voice");
      expect(await new Response(proc.stdout).text()).not.toContain("Running morning briefing");
    } finally { rmSync(scratchHome, { recursive: true, force: true }); }
  });

  test("all data fetches run concurrently", async () => {
    const callOrder: string[] = [];
    let release!: () => void;
    const pending = new Promise<void>((resolve) => { release = resolve; });
    const deps = makeDeps({
      getCalendarEvents: mock(async () => {
        callOrder.push("calendar-start");
        await pending;
        const result = makeEvents();
        callOrder.push("calendar-end");
        return result;
      }),
      getEcosystem: mock(async () => {
        callOrder.push("ecosystem-start");
        await pending;
        const result = makeEcosystem();
        callOrder.push("ecosystem-end");
        return result;
      }),
    });

    const briefing = runMorningBriefing({ mode: "voice", deps });
    const beforeRelease = [...callOrder];
    release();
    await briefing;

    expect(beforeRelease.sort()).toEqual(["calendar-start", "ecosystem-start"]);
    expect(callOrder.slice(2).sort()).toEqual(["calendar-end", "ecosystem-end"]);
  });
});
