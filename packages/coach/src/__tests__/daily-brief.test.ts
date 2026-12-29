import { describe, expect, test } from "bun:test";
import { migrateProtocol } from "../protocol";
import {
  generateScheduleSection,
  generateCoachingSection,
  generateMorningCheckIn,
  generatePriorities,
  generateReflections,
  generateEveningDebrief,
  generateDailyNote,
  extractUserSections,
  mergeUserSections,
  type DailyData,
} from "../daily-brief";
import { makeProtocol } from "./protocol-fixture";

// --- Test Fixtures ---

function makeDailyData(overrides: Partial<DailyData> = {}): DailyData {
  const protocol = makeProtocol();
  protocol.career.interviewPrepRotation = {
    Sunday: "System Design",
    Tuesday: "Code Review",
  };
  return {
    events: [],
    coaching: null,
    timeCtx: {
      now: new Date("2026-03-03T12:00:00+02:00"),
      timeStr: "12:00",
      dateStr: "2026-03-03",
      dayOfWeek: "Tuesday",
      phase: "peak-focus",
      phaseLabel: "Peak Focus Window",
      hoursSinceWake: 1.5,
      hoursUntilBed: 14.5,
      caffeineOk: false,
      workoutWindow: true,
      peakFocus: false,
      shouldWindDown: false,
      anomaly: null,
    },
    protocol,
    pendingItems: [],
    ...overrides,
  };
}

// --- Schedule Section Tests ---

describe("generateScheduleSection", () => {
  test("keeps the last schedule when the calendar cannot be read", () => {
    const data = makeDailyData({ events: null });
    const render = (old = "") => generateDailyNote(data, data.timeCtx.now, old);
    const note = render("> [!example] Schedule\n> Team lunch\n\nOther text");
    expect(note).toContain("Team lunch");
    expect(note).toContain("Calendar could not be read");
    expect(render(note)).toBe(note);
    expect(render(generateScheduleSection([]))).not.toContain("open day");
    expect(render()).not.toContain("open day");
  });

  test("shows empty day message", () => {
    const result = generateScheduleSection([]);
    expect(result).toContain("No events today");
  });

  test("shows events with times", () => {
    const events = [
      {
        id: "1",
        summary: "Team Meeting",
        start: new Date("2026-03-03T08:00:00Z"), // 10:00 IST
        end: new Date("2026-03-03T09:00:00Z"), // 11:00 IST
        allDay: false,
        status: "confirmed" as const,
      },
      {
        id: "2",
        summary: "Lunch",
        start: new Date("2026-03-03T10:30:00Z"), // 12:30 IST
        end: new Date("2026-03-03T11:15:00Z"), // 13:15 IST
        allDay: false,
        status: "confirmed" as const,
      },
    ];
    const result = generateScheduleSection(events);
    expect(result).toContain("Team Meeting");
    expect(result).toContain("Lunch");
    expect(result).toContain("`10:00-11:00`");
  });

  test("filters out all-day events", () => {
    const events = [
      {
        id: "1",
        summary: "All Day Event",
        start: new Date("2026-03-03T00:00:00Z"),
        end: new Date("2026-03-04T00:00:00Z"),
        allDay: true,
        status: "confirmed" as const,
      },
    ];
    const result = generateScheduleSection(events);
    expect(result).toContain("No events today");
  });
});

// --- Coaching Section Tests ---

describe("generateCoachingSection", () => {
  test("omits supplements for the starter protocol", () => {
    const data = makeDailyData({ protocol: migrateProtocol({}) });
    const result = generateCoachingSection(data);
    expect(result).not.toContain("Supplements:");
    expect(result).not.toContain("undefined");
  });

  test("shows each supplement at its own lead time", () => {
    const protocol = migrateProtocol({});
    protocol.huberman.supplements.preSleep = [
      { name: "First", dose: "one", minutesBeforeBed: 60 },
      { name: "Second", dose: "two", minutesBeforeBed: 15 },
    ];
    const result = generateCoachingSection(makeDailyData({ protocol }));
    expect(result).toContain("First one — 60min before bed");
    expect(result).toContain("Second two — 15min before bed");
  });

  test("shows fallback when no coaching", () => {
    const data = makeDailyData();
    const result = generateCoachingSection(data);
    expect(result).toContain("Coach Says");
    expect(result).toContain("protocol reminders");
    expect(result).toContain("Caffeine delay: 120 min");
    expect(result).toContain("NSDR: 10min at 14:00");
    expect(result).toContain("Hard coding stop: 00:30");
  });

  test("shows LLM coaching when available", () => {
    const data = makeDailyData({
      coaching: {
        advice: "Green day! Push hard.",
        workout: { type: "run", duration: "40 min", notes: "Easy jog" },
        hubermanReminders: ["Coffee OK after 12:30", "NSDR at 14:00"],
      },
    });
    const result = generateCoachingSection(data);
    expect(result).toContain("Green day! Push hard.");
    expect(result).toContain("**Workout:** run (40 min)");
    expect(result).toContain("Coffee OK after 12:30");
  });
});

// --- Static Section Tests ---

describe("static sections", () => {
  test("morning check-in has collapsed callout", () => {
    const result = generateMorningCheckIn();
    expect(result).toContain("[!question]-");
    expect(result).toContain("Energy (1-5):");
    expect(result).toContain("Mood (1-5):");
    expect(result).toContain("intention");
  });

  test("priorities shows numbered list", () => {
    const result = generatePriorities([]);
    expect(result).toContain("[!success]");
    expect(result).toContain("> 1.");
    expect(result).toContain("> 2.");
    expect(result).toContain("> 3.");
  });

  test("priorities includes golem items", () => {
    const result = generatePriorities(["[HIGH] Fix job scraper"]);
    expect(result).toContain("From golems:");
    expect(result).toContain("[HIGH] Fix job scraper");
  });

  test("reflections is collapsed", () => {
    const result = generateReflections();
    expect(result).toContain("[!note]-");
    expect(result).toContain("What went well:");
    expect(result).toContain("What was hard:");
    expect(result).toContain("What surprised me:");
  });

  test("evening debrief is collapsed", () => {
    const result = generateEveningDebrief();
    expect(result).toContain("[!warning]-");
    expect(result).toContain("Followed the plan?");
    expect(result).toContain("Biggest win:");
    expect(result).toContain("Tomorrow's #1 priority:");
  });
});

// --- Full Note Generation ---

describe("generateDailyNote", () => {
  test("generates complete note with all sections", () => {
    const data = makeDailyData();
    const date = new Date("2026-03-03T12:00:00+02:00");
    const result = generateDailyNote(data, date);

    // Header
    expect(result).toContain("# Tuesday, March 3, 2026");

    // The note remains complete without an unavailable health placeholder.
    expect(result).not.toContain("Health Snapshot");
    expect(result).not.toContain("data unavailable");
    expect(result).toContain("[!example] Schedule");
    expect(result).toContain("[!tip] Coach Says");
    expect(result).toContain("[!question]- Morning Check-in");
    expect(result).toContain("[!success] Priorities");
    expect(result).toContain("[!note]- Reflections");
    expect(result).toContain("[!warning]- Evening Debrief");

    // Footer
    expect(result).toContain("Generated by CoachGolem");
    expect(result).toContain("12:00 (Israel time)");
  });
});

// --- Section Extraction & Merge ---

describe("extractUserSections", () => {
  test("returns null for unfilled template", () => {
    const template = `> [!question]- Morning Check-in
> _Fill in when you wake up_
>
> How did I sleep?
>
> Energy (1-5):
>
> Mood (1-5):
>
> Today's intention:

> [!note]- Reflections
> _Fill in during the day or evening_
>
> **What went well:**
>
>
> **What was hard:**
>
>
> **What surprised me:**
>

> [!warning]- Evening Debrief
> _Fill in before bed_
>
> - [ ] Followed the plan? (1-5):`;

    const sections = extractUserSections(template);
    expect(sections.morningCheckIn).toBeNull();
    expect(sections.reflections).toBeNull();
    expect(sections.eveningDebrief).toBeNull();
  });

  test("detects filled morning check-in", () => {
    const filled = `> [!question]- Morning Check-in
> _Fill in when you wake up_
>
> How did I sleep? Pretty well actually
>
> Energy (1-5): 4
>
> Mood (1-5): 3
>
> Today's intention: Ship the daily brief feature

> [!note]- Reflections`;

    const sections = extractUserSections(filled);
    expect(sections.morningCheckIn).not.toBeNull();
    expect(sections.morningCheckIn).toContain("Energy (1-5): 4");
  });

  test("detects filled evening debrief", () => {
    const filled = `> [!warning]- Evening Debrief
> _Fill in before bed_
>
> - [x] Followed the plan? (1-5): 4
> - [x] Ate 2 meals?
> - [ ] Worked out?
>
> **Biggest win:** Shipped daily brief
>
> **Biggest struggle:** Calendar tokens
---`;

    const sections = extractUserSections(filled);
    expect(sections.eveningDebrief).not.toBeNull();
    expect(sections.eveningDebrief).toContain("Shipped daily brief");
  });
});

describe("daily note round trips", () => {
  test("expanded callouts retain all three answers on refresh", () => {
    const data = makeDailyData();
    const fresh = generateDailyNote(data, data.timeCtx.now);
    for (const marker of ["+", "-"]) {
      const edited = fresh
        .replaceAll("]- ", "]" + marker + " ")
        .replace("Mood (1-5):", "Mood (1-5): 4")
        .replace("**What was hard:**", "**What was hard:**\n> The climb")
        .replace("**Biggest struggle:**", "**Biggest struggle:** Wind");
      expect(mergeUserSections(fresh, extractUserSections(edited))).toBe(edited);
    }
  });

  test("leaves a blank debrief unfilled", () => {
    const data = makeDailyData();
    const fresh = generateDailyNote(data, data.timeCtx.now);
    expect(extractUserSections(fresh).eveningDebrief).toBeNull();
    expect(mergeUserSections(fresh, extractUserSections(fresh))).toBe(fresh);
  });

  test("replaces each complete callout once and keeps literal dollar signs", () => {
    const data = makeDailyData();
    const fresh = generateDailyNote(data, data.timeCtx.now);
    const filled = fresh
      .replace("Mood (1-5):", () => "Mood (1-5): 4 $&")
      .replace("**What was hard:**", () => "**What was hard:**\n> $1 and $")
      .replace("**Biggest struggle:**", () => "**Biggest struggle:** $$");
    let note = filled;
    for (let i = 0; i < 2; i++) {
      note = mergeUserSections(fresh, extractUserSections(note));
      expect(note).toBe(filled);
    }
  });
});

describe("mergeUserSections", () => {
  test("preserves user reflections when re-generating", () => {
    const fresh = `> [!example] Schedule
> New calendar data here

> [!note]- Reflections
> _Fill in during the day or evening_
>
> **What went well:**
>
>
> **What was hard:**

> [!warning]- Evening Debrief
> _Fill in before bed_

---`;

    const user = {
      morningCheckIn: null,
      reflections: `> [!note]- Reflections
> _Fill in during the day or evening_
>
> **What went well:**
> Got the PR merged and tests passing
>
> **What was hard:**
> Debugging calendar token refresh`,
      eveningDebrief: null,
    };

    const result = mergeUserSections(fresh, user);
    expect(result).toContain("New calendar data here");
    expect(result).toContain("Got the PR merged"); // User reflections preserved
    expect(result).toContain("Debugging calendar"); // User reflections preserved
  });
});

describe("daily note answers", () => {
  test("keeps handwritten prose in place during refresh", () => {
    const data = makeDailyData();
    const fresh = generateDailyNote(data, data.timeCtx.now);
    const prose = "# Journal\r\n\r\n  $& my text  \r\n";
    const old = prose + "> [!example] Schedule\n> old\nbetween\n\n> [!tip] Coach Says\n> old\nend";
    const refresh = (text: string) => mergeUserSections(fresh, extractUserSections(text));
    expect(refresh(old)).toBe(prose + generateScheduleSection([]) + "\nbetween\n\n" + generateCoachingSection(data) + "\nend");
    expect(refresh(prose).startsWith(prose)).toBe(true);
    expect(refresh(refresh(prose))).toBe(refresh(prose));
  });
  test("keeps a sleep answer or intention without scores", () => {
    const data = makeDailyData();
    const fresh = generateDailyNote(data, data.timeCtx.now);
    for (const prompt of ["How did I sleep?", "Today's intention:"]) {
      const edited = fresh.replace(prompt, prompt + " Take it easy");
      expect(mergeUserSections(fresh, extractUserSections(edited))).toContain(
        prompt + " Take it easy",
      );
    }
  });

  test("keeps numbered choices while refreshing pending work", () => {
    const data = makeDailyData();
    const note = (pendingItems: string[]) =>
      generateDailyNote({ ...data, pendingItems }, data.timeCtx.now);
    const choose = (text: string) =>
      text.replace("> 1.", "> 1. Fix the shelf").replace("> 3.", "> 3. Shop");
    for (const previous of [[], ["Old item"]]) {
      const saved = extractUserSections(choose(note(previous)));
      for (const next of [[], ["New item"]]) {
        const fresh = note(next);
        const result = mergeUserSections(fresh, saved);
        expect(result).toContain(choose(generatePriorities(next)));
        expect(result).not.toContain("Old item");
      }
    }
  });
});
