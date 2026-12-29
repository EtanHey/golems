/**
 * Daily Brief Generator — Pure markdown generation functions.
 *
 * Generates Obsidian-flavored markdown with callout drawers for phone-friendly
 * daily notes. Auto-generated schedule and coaching sections are open.
 * User input sections (check-in, reflections, debrief) are collapsed.
 */

import type { CalendarEvent } from "./calendar-client";
import type { CoachingOutput } from "./coaching-engine";
import type { CoachProtocol } from "./protocol";
import type { TimeContext } from "./schedule-engine";
import { getIsraelTimeStr } from "./schedule-engine";

// --- Types ---

export interface DailyData {
  events: CalendarEvent[] | null;
  coaching: CoachingOutput | null;
  timeCtx: TimeContext;
  protocol: CoachProtocol;
  pendingItems: string[];
}

// --- Helpers ---

function formatDate(date: Date): string {
  return new Intl.DateTimeFormat("en-US", {
    weekday: "long",
    month: "long",
    day: "numeric",
    year: "numeric",
    timeZone: "Asia/Jerusalem",
  }).format(date);
}

// --- Section Generators ---

export function generateScheduleSection(events: CalendarEvent[]): string {
  const nonAllDay = events.filter((e) => !e.allDay);

  if (nonAllDay.length === 0) {
    return `> [!example] Schedule
> _No events today — open day_`;
  }

  const lines: string[] = [];
  lines.push("> [!example] Schedule");

  for (const event of nonAllDay) {
    const start = getIsraelTimeStr(event.start);
    const end = getIsraelTimeStr(event.end);
    lines.push(`> \`${start}-${end}\` ${event.summary}`);
  }

  return lines.join("\n");
}

export function generateCoachingSection(data: DailyData): string {
  const { coaching, protocol } = data;

  const lines: string[] = [];
  lines.push("> [!tip] Coach Says");

  if (coaching) {
    lines.push(`> ${coaching.advice}`);
    lines.push(">");
    lines.push(
      `> **Workout:** ${coaching.workout.type} (${coaching.workout.duration})`,
    );
    if (coaching.workout.notes) {
      lines.push(`> _${coaching.workout.notes}_`);
    }
    lines.push(">");
    lines.push("> **Reminders:**");
    for (const r of coaching.hubermanReminders) {
      lines.push(`> - ${r}`);
    }
  } else {
    lines.push("> _LLM coaching unavailable — showing protocol reminders_");
    lines.push(">");
    lines.push(
      `> - Caffeine delay: ${protocol.huberman.caffeineDelay.minutesAfterWake} min after wake`,
    );
    lines.push(
      `> - NSDR: ${protocol.huberman.nsdr.durationMinutes}min at ${protocol.huberman.nsdr.idealTime}`,
    );
    lines.push(
      `> - Afternoon sun: ${protocol.huberman.afternoonLight.minMinutes}min at ${protocol.huberman.afternoonLight.idealTime}`,
    );
    lines.push(`> - Hard coding stop: ${protocol.sleep.hardCodingStop}`);
    const { preSleep } = protocol.huberman.supplements;
    if (preSleep.length > 0) {
      const reminders = preSleep.map(
        (s) => `${s.name} ${s.dose} — ${s.minutesBeforeBed}min before bed`,
      );
      lines.push(`> - Supplements: ${reminders.join(", ")}`);
    }
  }

  return lines.join("\n");
}

export function generateMorningCheckIn(): string {
  return `> [!question]- Morning Check-in
> _Fill in when you wake up_
>
> How did I sleep?
>
> Energy (1-5):
>
> Mood (1-5):
>
> Today's intention:`;
}

export function generatePriorities(pendingItems: string[]): string {
  const lines: string[] = [];
  lines.push("> [!success] Priorities");
  lines.push("> _Top 3 for today — pick before starting anything_");
  lines.push(">");
  lines.push("> 1.");
  lines.push("> 2.");
  lines.push("> 3.");

  if (pendingItems.length > 0) {
    lines.push(">");
    lines.push("> **From golems:**");
    for (const item of pendingItems.slice(0, 5)) {
      lines.push(`> - ${item}`);
    }
  }

  return lines.join("\n");
}

export function generateReflections(): string {
  return `> [!note]- Reflections
> _Fill in during the day or evening_
>
> **What went well:**
>
>
> **What was hard:**
>
>
> **What surprised me:**
>`;
}

export function generateEveningDebrief(): string {
  return `> [!warning]- Evening Debrief
> _Fill in before bed_
>
> - [ ] Followed the plan? (1-5):
> - [ ] Ate 2 meals?
> - [ ] Worked out?
> - [ ] Job search done?
> - [ ] Chase walks done?
>
> **Biggest win:**
>
> **Biggest struggle:**
>
> **What would I do differently:**
>
> **Tomorrow's #1 priority:**
>`;
}

/**
 * Generate a complete daily note from fetched data.
 */
export function generateDailyNote(data: DailyData, targetDate: Date, previous = ""): string {
  const title = formatDate(targetDate);

  const sections: string[] = [];

  sections.push(`# ${title}`);
  sections.push("");

  // Auto-generated sections (open)
  if (data.events === null) {
    const warning = "> _Calendar could not be read_";
    const saved = previous.match(scheduleBlock)?.[2] ?? "";
    const entries = saved.split(/\r?\n/).filter((line) =>
      line && line !== warning && line !== "> _No events today — open day_"
    );
    sections.push(["> [!example] Schedule", warning, ...entries].join("\n"));
  } else {
    sections.push(generateScheduleSection(data.events));
  }
  sections.push("");
  sections.push(generateCoachingSection(data));
  sections.push("");

  // User input: morning check-in (collapsed — tap to expand)
  sections.push(generateMorningCheckIn());
  sections.push("");

  sections.push(generatePriorities(data.pendingItems));
  sections.push("");

  sections.push("---");
  sections.push("");

  // User input: reflections (collapsed)
  sections.push(generateReflections());
  sections.push("");

  // User input: evening debrief (collapsed)
  sections.push(generateEveningDebrief());
  sections.push("");

  sections.push("---");
  sections.push(
    `_Generated by CoachGolem at ${data.timeCtx.timeStr} (Israel time)_`,
  );

  return sections.join("\n");
}

// --- Section Merge Logic ---

const scheduleBlock = /^(> \[!example\][-+]? Schedule)((?:\r?\n>(?! \[!)[^\r\n]*)*)(?=\r?$)/m;
const coachBlock = /^(> \[!tip\][-+]? Coach Says)((?:\r?\n>(?! \[!)[^\r\n]*)*)(?=\r?$)/m;
const prioritiesBlock = /^> \[!success\][-+]? Priorities(?:\r?\n>(?! \[!)[^\r\n]*)*(?=\r?$)/m;
const pendingBlock = /\r?\n>\r?\n> \*\*From golems:\*\*(?:\r?\n> - \[(?:HIGH|MEDIUM|LOW)\] [^\r\n]*)*/;

export function mergeUserSections(fresh: string, existing: string): string {
  const newline = existing.match(/\r?\n/)?.[0] ?? "\n";
  const format = (text: string) => text.replace(/\r?\n/g, newline);
  let note = existing;
  for (const block of [scheduleBlock, coachBlock]) {
    const replacement = fresh.match(block);
    if (!replacement) continue;
    if (block.test(note)) {
      note = note.replace(block, (_, heading) => heading + format(replacement[2]));
    } else {
      note += newline.repeat(2) + format(replacement[0]);
    }
  }

  const priorities = fresh.match(prioritiesBlock)?.[0] ?? "";
  const next = format(priorities.match(pendingBlock)?.[0] ?? "");
  if (!prioritiesBlock.test(note) && next) {
    return note + newline.repeat(2) + format(priorities);
  }
  return note.replace(prioritiesBlock, (choices) =>
    pendingBlock.test(choices)
      ? choices.replace(pendingBlock, () => next)
      : choices + next,
  );
}
