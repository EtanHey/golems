import { afterEach, describe, expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

import { runRows } from "../ratchet/run-rows.mjs";

const script = resolve(import.meta.dir, "../ratchet/run-rows.mjs");
const HEAD = "c".repeat(40);
const scratch = [];

afterEach(() => {
  for (const path of scratch.splice(0)) rmSync(path, { recursive: true, force: true });
});

function dir() {
  const path = mkdtempSync(join(tmpdir(), "ratchet-run-rows-"));
  scratch.push(path);
  return path;
}

const row = (id, command, extra = {}) => ({ id, metric: id, kind: "unit", runner: "ci", direction: "pass", ceiling: true, command, ...extra });

describe("runRows", () => {
  test("a pass row is true on exit 0 and false on any other exit", () => {
    const out = runRows({ rows: { schema: 1, rows: [row("ok", "true"), row("bad", "exit 3")] }, head: HEAD, cwd: dir() });
    expect(out.head_sha).toBe(HEAD);
    expect(out.results.ok).toEqual({ value: true, detail: "exit 0" });
    expect(out.results.bad).toEqual({ value: false, detail: "exit 3" });
  });

  test("a numeric row takes the number on its last stdout line", () => {
    const rows = { schema: 1, rows: [row("drift", "echo noise; echo 2", { direction: "max", ceiling: 0 })] };
    expect(runRows({ rows, head: HEAD, cwd: dir() }).results.drift).toEqual({ value: 2, detail: undefined });
  });

  test("a numeric row that exits non-zero or prints no number is left out, so the table says MISSING", () => {
    const rows = { schema: 1, rows: [row("crash", "echo 0; exit 1", { direction: "max", ceiling: 0 }), row("words", "echo none", { direction: "min", ceiling: 1 })] };
    expect(runRows({ rows, head: HEAD, cwd: dir() }).results).toEqual({});
  });

  test("only the selected runner's rows run", () => {
    const cwd = dir();
    const rows = { schema: 1, rows: [row("ci", "true"), row("mac", "touch ran-mac", { runner: "mac" })] };
    const out = runRows({ rows, head: HEAD, cwd, runner: "ci" });
    expect(Object.keys(out.results)).toEqual(["ci"]);
    expect(spawnSync("test", ["-e", join(cwd, "ran-mac")]).status).toBe(1);
  });

  test("a row over its timeout fails instead of hanging", () => {
    const out = runRows({ rows: { schema: 1, rows: [row("slow", "sleep 5", { timeout_s: 1 })] }, head: HEAD, cwd: dir() });
    expect(out.results.slow.value).toBe(false);
  });
});

describe("CLI", () => {
  test("writes the results file and exits 0 even when a row fails (the table decides)", () => {
    const cwd = dir();
    writeFileSync(join(cwd, "rows.json"), JSON.stringify({ schema: 1, rows: [row("bad", "false")] }));
    const run = spawnSync(process.execPath, [script, "--rows", join(cwd, "rows.json"), "--head", HEAD, "--out", join(cwd, "out.json")], { cwd, encoding: "utf8" });
    expect(run.status).toBe(0);
    expect(JSON.parse(readFileSync(join(cwd, "out.json"), "utf8")).results.bad.value).toBe(false);
  });
});

describe("row overlap", () => {
  function measure(rows, args = [], cores = 8) {
    const cwd = dir();
    writeFileSync(join(cwd, "rows.json"), JSON.stringify({ schema: 1, rows }));
    // Control the machine size without a production switch. Count workers
    // from dispatch to result, including those still starting up.
    writeFileSync(join(cwd, "machine.cjs"), `
      const threads = require("node:worker_threads");
      if (!threads.isMainThread && threads.workerData.ratchetPartner.rows.rows[0].id === "dead") process.exit(7);
      require("node:os").availableParallelism = () => ${cores};
      let active = 0;
      threads.Worker = class extends threads.Worker {
        constructor(...args) {
          super(...args);
          if (++active > ${Math.min(4, cores)}) throw Error("too many workers");
          let finished = false;
          const finish = () => { if (!finished) active--; finished = true; };
          this.once("message", finish);
          this.once("exit", finish);
        }
      };
      require("node:module").syncBuiltinESMExports();
    `);
    const run = spawnSync("node", ["--require", "./machine.cjs", script, "--rows", "rows.json", "--head", HEAD, "--runner", "ci", "--out", "out.json", ...args], {
      cwd, encoding: "utf8", env: { PATH: process.env.PATH, HOME: cwd, PYTHON_BIN: "absent-ratchet-python" },
    });
    expect(run.status).toBe(0);
    const summary = run.stderr.match(/ratchet: rows=(\d+) lanes=(\d+) sum=[\d.]+s elapsed=[\d.]+s\n$/);
    const expected = args[0] === "--only" ? args[1].split(",").length : rows.length - (args[0] === "--exclude" ? 1 : 0);
    expect(summary?.[1]).toBe(String(expected));
    return {
      lanes: Number(summary[2]),
      file: readFileSync(join(cwd, "out.json"), "utf8"),
      log: run.stderr.slice(0, summary.index).replace(/ in [\d.]+s\n/g, "\n"),
    };
  }

  test("four checks rendezvous, the fifth waits and the solo check runs alone", () => {
    const rows = ["a", "b", "c", "e", "f", "mac-display-power"].map(id => row(id,
      `touch ${id}; until test -f a && test -f b && test -f c && test -f mac-display-power; do sleep 0.1; done; touch ${id}.done`,
      { overlap: true, timeout_s: 15 }));
    rows.splice(1, 0, row("solo", 'set -- *.done; test "$#" = 6'));
    const out = measure(rows);
    expect(out.lanes).toBe(4);
    expect(Object.values(JSON.parse(out.file).results).map(r => r.value)).toEqual(rows.map(() => true));
  }, 60000);

  test("pooled commands keep interpreter caches out of the checkout", () => {
    const rows = [row("bytecode", 'test "$PYTHONDONTWRITEBYTECODE" = 1', { overlap: true }),
      row("cache", 'test "$PYTEST_ADDOPTS" = "-p no:cacheprovider"', { overlap: true })];
    const out = measure(rows);
    expect(Object.values(JSON.parse(out.file).results).map(r => r.value)).toEqual([true, true]);
  }, 30000);

  test("one lane executes in table order even with a long row last", () => {
    const rows = [row("a", "touch first", { overlap: true }), row("solo", "test -f first && touch second"),
      row("mac-display-power", "test -f second", { overlap: true })];
    const out = measure(rows, [], 1);
    expect(out.lanes).toBe(1);
    expect(Object.values(JSON.parse(out.file).results).map(r => r.value)).toEqual([true, true, true]);
  }, 30000);

  test("two checks rendezvous across a solo row and print whole in file order", () => {
    const ready = (id, other) => row(id,
      `echo ${id}; touch ${id}; until test -f ${other}; do sleep 0.1; done; echo done-${id} >&2; touch ${id}.done`,
      { overlap: true, timeout_s: 15 });
    const rows = [
      ready("a", "b"),
      row("solo", "echo solo; test -f a.done && test -f b.done"),
      ready("b", "a"),
      row("third", "test -f a.done && test -f b.done", { overlap: true }),
      row("skip", "exit 9"),
    ];
    const out = measure(rows, ["--exclude", "skip"], 2);
    expect(out.lanes).toBe(2);
    const values = JSON.parse(out.file).results;
    expect(Object.keys(values)).toEqual(["a", "solo", "b", "third"]);
    expect(Object.values(values).every(r => r.value)).toBe(true);
    expect(out.log).toBe("a\ndone-a\nratchet row a: exit 0\nsolo\nratchet row solo: exit 0\nb\ndone-b\nratchet row b: exit 0\nratchet row third: exit 0\n");
  }, 60000);

  test("failure, timeout, malformed number and missing interpreter match serial output", () => {
    const rows = [
      row("good", "echo 42", { direction: "max", ceiling: 42 }), row("fail", "echo failed >&2; exit 7"),
      row("ok", "true"), row("slow", "exec sleep 30", { timeout_s: 10 }),
      row("fine", "true"), row("bad", "echo broken", { direction: "min", ceiling: 1 }),
      row("dead", "true"), row("last", "true"), row("missing", "python3 -V"),
    ].map(r => ({ ...r, overlap: true }));
    const args = ["--only", rows.map(r => r.id).join(",")];
    // A single lane has no worker to kill. Use a missing measurement
    // in its place and compare the diagnostic position and all other lines.
    const serial = measure([...rows.map(r => r.id === "dead" ? { ...r, direction: "max", ceiling: 1 } : r),
      row("skip", "exit 1")], args, 1);
    const pooled = measure([...rows, row("skip", "exit 1")], args);
    expect(pooled.file).toBe(serial.file);
    expect(pooled.log).toBe(serial.log.replace("dead: exit 0", "dead: MISSING: row worker exited without a result (7)"));
    const values = JSON.parse(pooled.file).results;
    expect(values.dead).toBeUndefined();
    expect(values.slow.value).toBe(false);
    expect(values.fail.detail).toBe("exit 7");
    expect(values.good.value).toBe(42);
    expect(values.missing.cannot_run).toBeTruthy();
    expect(values.bad).toBeUndefined();
    expect(values.skip).toBeUndefined();
  }, 90000);
});

describe("disk measurement production", () => {
  const disk=(command)=>row("disk-free-floor",command,{kind:"real",runner:"mac",bug_sha:"a".repeat(40),fix_sha:"b".repeat(40),report_only:"gc-success-on-both-macs"});
  test("completed unhealthy/healthy data retain measurements, not exit-only PASS", () => {
    for (const free of [13,60]) {
      const measurement={free_gb:free,floor:60,merged_worktrees:25,ceiling:25,health:free>=60};
      const command="printf '%s\\n' '"+JSON.stringify(measurement)+"'; exit "+(measurement.health?0:1);
      const out=runRows({rows:{schema:1,rows:[disk(command)]},head:HEAD,cwd:dir()});
      expect(out.results["disk-free-floor"].value).toBe(measurement.health);
      expect(out.results["disk-free-floor"].measurement).toEqual(measurement);
    }
  });
  test("errors, bad JSON and contradictory exit status never become a warning", () => {
    for(const command of ["exit 1","echo broken; exit 0", `echo '{"free_gb":13,"floor":60,"merged_worktrees":148,"ceiling":25,"health":false}'; exit 0`]) {
      expect(runRows({rows:{schema:1,rows:[disk(command)]},head:HEAD,cwd:dir()}).results).toEqual({});
    }
  });
});
