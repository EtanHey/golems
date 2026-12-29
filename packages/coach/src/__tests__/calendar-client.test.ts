import { expect, setSystemTime, test } from "bun:test";
import { _resetCalendarClient, createCalendarClient, getTodayEvents } from "../calendar-client";

test("queries consecutive Jerusalem midnights through both clock changes", async () => {
  const keys = ["GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET", "GMAIL_REFRESH_TOKEN"];
  const saved = keys.map((key) => process.env[key]);
  _resetCalendarClient();
  try {
    for (const key of keys) process.env[key] = "fixture";
    const ranges: string[][] = [];
    Object.assign(createCalendarClient().events, {
      async list({ timeMin, timeMax }: { timeMin: string; timeMax: string }) {
        ranges.push([timeMin, timeMax]);
        return { data: { items: [] } };
      },
    });

    for (const [instant, start, end] of [
      ["2026-01-31T22:30Z", "2026-01-31T22:00Z", "2026-02-01T22:00Z"],
      ["2026-07-01T21:30Z", "2026-07-01T21:00Z", "2026-07-02T21:00Z"],
      ["2026-03-27T10:00Z", "2026-03-26T22:00Z", "2026-03-27T21:00Z"],
      ["2026-10-25T10:00Z", "2026-10-24T21:00Z", "2026-10-25T22:00Z"],
    ]) {
      setSystemTime(new Date(instant));
      await getTodayEvents();
      expect(ranges.shift()).toEqual([new Date(start).toISOString(), new Date(end).toISOString()]);
    }
  } finally {
    setSystemTime();
    _resetCalendarClient();
    keys.forEach((key, i) => {
      if (saved[i] === undefined) delete process.env[key];
      else process.env[key] = saved[i];
    });
  }
});
