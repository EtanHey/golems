import { afterEach, beforeEach, describe, expect, spyOn, test } from "bun:test";
import * as vercelLLM from "@golems/shared/lib/vercel-llm";
import { generateCoaching } from "../coaching-engine";
import { makeProtocol } from "./protocol-fixture";

let lastPrompt = "";

let llmSpy: ReturnType<typeof spyOn<typeof vercelLLM, "runCloudFree">>;

afterEach(() => {
  llmSpy.mockRestore();
});

function makeInput(dayOfWeek = "Monday") {
  return {
    protocol: makeProtocol(),
    calendar: [],
    pending: [],
    dayOfWeek,
  };
}

beforeEach(() => {
  lastPrompt = "";
  llmSpy = spyOn(vercelLLM, "runCloudFree").mockImplementation(async (prompt) => {
    lastPrompt = prompt;
    return null;
  });
});

describe("generateCoaching without biometric data", () => {
  test("warns the coach about an unreadable calendar", async () => {
    await generateCoaching({ ...makeInput(), calendar: null });
    expect(lastPrompt).toContain("Calendar could not be read");
    expect(lastPrompt).toContain("Do not assume a free day");
    expect(lastPrompt).not.toContain("Meetings: none");
  });

  for (const target of ["plan", "briefing"]) {
    test("calendar outage in " + target, () => {
      const run = Bun.spawnSync({
        cwd: new URL("../../../../", import.meta.url).pathname,
        env: { TARGET: target },
        cmd: [process.execPath, "-e", `
          import { mock } from "bun:test";
          import { makeProtocol } from "./packages/coach/src/__tests__/protocol-fixture";
          mock.module("@golems/shared/lib/load-env", () => ({}));
          mock.module("@golems/shared/lib/vercel-llm", () => ({ runCloudFree: async () => null }));
          mock.module("./packages/coach/src/protocol", () => ({ loadProtocol: makeProtocol, saveProtocol() {} }));
          mock.module("./packages/coach/src/calendar-client", () => ({
            getTodayEvents: async () => { throw Error("offline"); }
          }));
          const coach = await import("./packages/coach/src/index");
          if (process.env.TARGET === "plan") {
            console.log((await coach.planTodayWithCoaching()).plan.summary);
          } else {
            mock.module("@golems/coach/index", () => coach);
            await (await import("./packages/services/src/briefing")).sendBriefing();
          }
        `],
      });
      expect(run.exitCode).toBe(0);
      expect(run.stdout.toString()).toContain("Calendar could not be read");
      expect(run.stdout.toString()).not.toContain("Clear day");
    });
  }

  test("matches movement words in exclusion phrases", async () => {
    for (const [entry, expected] of [
      ["squatting", "walk + lunges, glute bridges, dead bugs"],
      ["deep squats", "walk + lunges, glute bridges, dead bugs"],
      ["squats and lunges", "walk + glute bridges, dead bugs"],
      ["lunging, bridge and dead bug", "walk + squats"],
      ["high-impact jumping", "walk + squats, lunges, glute bridges, dead bugs"],
    ]) {
      const input = makeInput("Tuesday");
      input.protocol.body.injuries[0].avoidMovements = [entry];
      expect((await generateCoaching(input)).workout.notes.split(".")[0]).toBe("10min " + expected);
    }
    for (const entry of ["running downhill", "slow jog", "short runs", "brunch"]) {
      const input = makeInput("Monday");
      input.protocol.body.injuries[0].avoidMovements = [entry];
      expect((await generateCoaching(input)).workout.type).toBe(entry === "brunch" ? "walk + easy run" : "walk");
    }
  });

  test("omits excluded exercises from the workout list", async () => {
    const input = makeInput("Tuesday");
    input.protocol.body.injuries[0].avoidMovements = ["squats", " Lunge "];
    const { workout } = await generateCoaching(input);
    expect(workout.notes.split(".")[0]).toBe("10min walk + glute bridges, dead bugs");
    expect(workout.notes).toContain("avoid squats");
    input.protocol.body.injuries[0].avoidMovements = ["running", "walk"];
    input.dayOfWeek = "Monday";
    expect((await generateCoaching(input)).workout.type).toBe("rest");
  });

  test("uses protocol context without inventing a health state", async () => {
    const input = makeInput();
    input.protocol.career.phase = "career-transition";

    const result = await generateCoaching(input);

    expect(lastPrompt).toContain("right knee strain");
    expect(lastPrompt).toContain("avoid high-impact jumping");
    expect(lastPrompt).toContain("career-transition");
    expect(lastPrompt).not.toContain("left shoulder");
    expect(lastPrompt).not.toContain("active job search");
    expect(lastPrompt).not.toContain("HEALTH:");
    expect(lastPrompt).not.toContain("Recovery:");
    expect(result).not.toHaveProperty("healthSnapshot");
  });

  test("selects an easy run on a run day", async () => {
    const result = await generateCoaching(makeInput("Monday"));

    expect(result.workout.type).toBe("walk + easy run");
    expect(result.workout.duration).toBe("40-45 min");
    expect(result.workout.notes).not.toContain("Green day");
  });

  test("selects bodyweight strength on a strength day", async () => {
    const result = await generateCoaching(makeInput("Tuesday"));

    expect(result.workout.type).toBe("walk + bodyweight strength");
    expect(result.workout.duration).toBe("35-40 min");
  });

  test("keeps injury constraints in the workout", async () => {
    const result = await generateCoaching(makeInput());

    expect(result.workout.notes).toContain("right knee");
    expect(result.workout.notes).toContain("high-impact jumping");
  });

  test("fallback advice remains useful without an external health source", async () => {
    const result = await generateCoaching(makeInput("Monday"));

    expect(result.advice).toContain("Leetcode");
    expect(result.advice).toContain("00:30");
    expect(result.advice).not.toMatch(/recovery|hrv|sleep score/i);
  });

  test("includes calendar and pending work in the LLM prompt", async () => {
    const input = makeInput();
    input.calendar = [
      {
        id: "event-1",
        summary: "Client call",
        start: new Date("2026-03-03T12:00:00+02:00"),
        end: new Date("2026-03-03T13:00:00+02:00"),
        allDay: false,
        status: "confirmed" as const,
      },
    ];
    input.pending = [
      { source: "jobs", item: "Review two matches", priority: "high" as const },
    ];

    await generateCoaching(input);

    expect(lastPrompt).toContain("Client call");
    expect(lastPrompt).toContain("Review two matches");
  });
});

describe("protocol reminders", () => {
  test("calculates caffeine timing from the configured wake time", async () => {
    const result = await generateCoaching(makeInput());
    expect(result.hubermanReminders).toContain("Coffee OK after 12:30");
  });

  test("includes NSDR and afternoon sunlight", async () => {
    const result = await generateCoaching(makeInput());
    expect(result.hubermanReminders).toContain("NSDR: 10min at 14:00");
    expect(result.hubermanReminders).toContain("Sunlight: 10min at 15:00");
  });

  test("calculates the last caffeine cutoff", async () => {
    const result = await generateCoaching(makeInput());
    expect(result.hubermanReminders).toContain("Last caffeine by 16:30");
  });

  test("includes supplement timing", async () => {
    const result = await generateCoaching(makeInput());
    expect(result.hubermanReminders).toContain(
      "Magnesium L-Threonate (145mg) at 01:30",
    );
    expect(result.hubermanReminders).toContain("Apigenin (50mg) at 01:30");
  });

  test("includes the configured coding stop", async () => {
    const result = await generateCoaching(makeInput());
    expect(result.hubermanReminders).toContain("Hard coding stop: 00:30");
  });

  test("reflects custom wake and caffeine-delay values", async () => {
    const input = makeInput();
    input.protocol.huberman.caffeineDelay.minutesAfterWake = 90;
    input.protocol.sleep.targetWake = "08:00";

    const result = await generateCoaching(input);

    expect(result.hubermanReminders).toContain("Coffee OK after 09:30");
  });
});
