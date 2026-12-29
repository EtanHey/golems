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
    const saved = previous.match(/^> \[!example\] Schedule((?:\r?\n>(?! \[!)[^\r\n]*)*)/m)?.[1] ?? "";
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

export interface UserSections {
  original?: string;
  priorities?: string | null;
  morningCheckIn: string | null;
  reflections: string | null;
  eveningDebrief: string | null;
}

// Stop before the next callout or separator, including the blank lines
// between blocks. Without multiline mode, $ means the end of the note.
function callout(heading: RegExp): RegExp {
  return new RegExp(
    heading.source + String.raw`\r?\n([\s\S]*?)(?=(?:\r?\n)+(?:> \[!|---)|$)`,
  );
}

const morningBlock = callout(/> \[!question\][-+ ]* Morning Check-in/);
const reflectionBlock = callout(/> \[!note\][-+ ]* Reflections/);
const debriefBlock = callout(/> \[!warning\][-+ ]* Evening Debrief/);

/**
 * Extract user-filled content from existing daily note.
 * Returns non-null for sections where the user has written something.
 */
export function extractUserSections(content: string): UserSections {
  // The numbered choices belong to the author. Refresh the generated list below them.
  const priorities = content.match(
    /> \[!success\] Priorities\r?\n[\s\S]*?(?=\r?\n>\r?\n> \*\*From golems:\*\*|(?:\r?\n)+(?:> \[!|---)|$)/,
  )?.[0];

  const sections: UserSections = {
    original: content,
    priorities: priorities && priorities !== generatePriorities([]) ? priorities : null,
    morningCheckIn: null,
    reflections: null,
    eveningDebrief: null,
  };

  const morningMatch = content.match(morningBlock);
  if (morningMatch) {
    const morning = morningMatch[0].replace(/\r?\n+$/, "");
    if (morning !== generateMorningCheckIn()) sections.morningCheckIn = morning;
  }

  const reflections = content.match(reflectionBlock)?.[0];
  if (reflections && reflections !== generateReflections()) {
    sections.reflections = reflections;
  }

  const debrief = content.match(debriefBlock)?.[0];
  // A note can end partway through the unanswered checklist.
  if (debrief && !generateEveningDebrief().startsWith(debrief)) {
    sections.eveningDebrief = debrief;
  }

  return sections;
}

/**
 * Merge user-filled sections back into freshly generated note.
 * Auto-generated schedule and coaching sections get updated.
 * User sections are preserved if they have content.
 */
export function mergeUserSections(fresh: string, user: UserSections): string {
  if (user.original !== undefined) {
    // Keep the author's document as the template, including its line endings.
    let note = user.original;
    for (const block of [
      /^> \[!example\] Schedule(?:\r?\n>(?! \[!)[^\r\n]*)*/m,
      /^> \[!tip\] Coach Says(?:\r?\n>(?! \[!)[^\r\n]*)*/m,
    ]) {
      const replacement = fresh.match(block)?.[0];
      if (!replacement) continue;
      if (block.test(note)) note = note.replace(block, () => replacement);
      else note += "\n\n" + replacement;
    }
    const pending = /\r?\n>\r?\n> \*\*From golems:\*\*(?:\r?\n> - [^\r\n]*)*/;
    const next = fresh.match(pending)?.[0] ?? "";
    return note.replace(
      /^> \[!success\] Priorities(?:\r?\n>(?! \[!)[^\r\n]*)*/m,
      (choices) => pending.test(choices)
        ? choices.replace(pending, () => next)
        : choices + next,
    );
  }
  let result = fresh;
  const { priorities } = user;
  if (priorities) {
    result = result.replace(generatePriorities([]), () => priorities);
  }

  const { morningCheckIn, reflections, eveningDebrief } = user;
  if (morningCheckIn) {
    result = result.replace(morningBlock, () => morningCheckIn);
  }
  if (reflections) {
    result = result.replace(reflectionBlock, () => reflections);
  }
  if (eveningDebrief) {
    result = result.replace(debriefBlock, () => eveningDebrief);
  }

  return result;
}
