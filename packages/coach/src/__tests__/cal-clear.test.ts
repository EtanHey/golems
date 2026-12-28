import { expect, test } from "bun:test";

for (const [day, offset] of [
  ["2026-01-15", "+02:00"],
  ["2026-07-15", "+03:00"],
  ["2026-03-27", "+03:00"],
  ["2026-10-25", "+02:00"],
]) {
  test(`clear-after limits deletion to Jerusalem starts on ${day}`, () => {
    // Keep module mocks and the CLI's clock and arguments in a separate process.
    const run = Bun.spawnSync({
      cmd: [process.execPath, "-e", `
        import { mock, setSystemTime } from "bun:test";
        const day = process.env.DAY;
        const at = time => new Date(day + "T" + time + process.env.OFFSET);
        setSystemTime(at("12:00"));
        const tomorrow = new Date(+at("23:30") + 3600000);
        const events = [
          { id: "early", start: at("15:59") },
          { id: "cutoff", start: at("16:00") },
          { id: "later", start: at("16:30") },
          { id: "next", start: tomorrow },
          { id: "untimed", start: at("17:00"), allDay: true },
        ];
        mock.module("@golems/shared/lib/load-env", () => ({}));
        mock.module("./packages/coach/src/calendar-client", () => ({
          getEvents: async () => events,
          getDayEvents: async date => {
            if (+date !== +at("12:00")) throw Error("wrong day");
            console.log("queried local day");
            return events;
          },
          createEvent: () => {},
          deleteEvent: async id => console.log("ID", id),
        }));
        process.argv = ["bun", "cal.ts", "clear-after", "16:00"];
        await import("./packages/coach/scripts/cal.ts");
      `],
      cwd: new URL("../../../../", import.meta.url).pathname,
      env: { DAY: day, OFFSET: offset, TZ: "UTC" },
    });
    expect(run.stderr.toString()).toBe("");
    expect(run.exitCode).toBe(0);
    expect(run.stdout.toString()).toContain("queried local day");
    expect(run.stdout.toString().match(/^ID .+$/gm)).toEqual(["ID cutoff", "ID later"]);
  });
}

test("clear-after rejects malformed times before reading the calendar", () => {
  const run = Bun.spawnSync({
    cmd: [process.execPath, "-e", `
      import { mock } from "bun:test";
      mock.module("@golems/shared/lib/load-env", () => ({}));
      mock.module("./packages/coach/src/calendar-client", () => ({
        getEvents() {}, getDayEvents() {}, createEvent() {}, deleteEvent() {},
      }));
      process.argv = ["bun", "cal.ts", "clear-after", "00:0"];
      await import("./packages/coach/scripts/cal.ts");
    `],
    cwd: new URL("../../../../", import.meta.url).pathname,
    env: { TZ: "UTC" },
  });
  expect(run.exitCode).toBe(1);
  expect(run.stderr.toString()).toContain("Usage:");
});
