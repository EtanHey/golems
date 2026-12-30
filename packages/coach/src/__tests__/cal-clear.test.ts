import { expect, test } from "bun:test";

for (const [day, start, end] of [
  ["2026-07-15", "2026-07-14T21:00", "2026-07-15T21:00"],
  ["2026-01-15", "2026-01-14T22:00", "2026-01-15T22:00"],
  ["2026-03-27", "2026-03-26T22:00", "2026-03-27T21:00"],
  ["2026-10-25", "2026-10-24T21:00", "2026-10-25T22:00"],
]) {
  test(`show queries Jerusalem midnight to next midnight on ${day}`, () => {
    const run = Bun.spawnSync({
      cmd: [process.execPath, "-e", `
        import { mock } from "bun:test";
        mock.module("@golems/shared/lib/load-env", () => ({}));
        mock.module("./packages/coach/src/calendar-client", () => ({
          getEvents: async (start, end) => {
            console.log(start.toISOString(), end.toISOString());
            return [];
          },
          getDayEvents() {}, createEvent() {}, deleteEvent() {},
        }));
        process.argv = ["bun", "cal.ts", "show", process.env.DAY];
        await import("./packages/coach/scripts/cal.ts");
      `],
      cwd: new URL("../../../../", import.meta.url).pathname,
      env: { DAY: day, TZ: "UTC" },
      timeout: 15000,
    });
    expect(run.exitCode).toBe(0);
    expect(run.stdout.toString()).toContain(`${start}:00.000Z ${end}:00.000Z`);
  }, 20000);
}

for (const [day, offset] of [
  ["2026-01-15", "+02:00"],
  ["2026-07-15", "+03:00"],
  ["2026-03-27", "+03:00"],
  ["2026-10-25", "+02:00"],
]) {
  for (const cutoff of ["00:00", "16:00"]) {
    test(`clear-after limits deletion to Jerusalem starts on ${day} at ${cutoff}`, () => {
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
            { id: "untimed", start: new Date(day), allDay: true },
          ];
          if (+events.find(e => e.allDay).start !== Date.parse(day)) throw Error("expected UTC midnight");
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
          process.argv = ["bun", "cal.ts", "clear-after", process.env.CUTOFF];
          await import("./packages/coach/scripts/cal.ts");
        `],
        cwd: new URL("../../../../", import.meta.url).pathname,
        env: { DAY: day, OFFSET: offset, CUTOFF: cutoff, TZ: "UTC" },
      });
      expect(run.stderr.toString()).toBe("");
      expect(run.exitCode).toBe(0);
      expect(run.stdout.toString()).toContain("queried local day");
      expect(run.stdout.toString().match(/^ID .+$/gm)).toEqual(
        cutoff === "00:00" ? ["ID early", "ID cutoff", "ID later"] : ["ID cutoff", "ID later"],
      );
    });
  }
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
