import { nodePath } from './lib/node-home.mjs';
import { afterEach, describe, expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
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
  test("overlapping write rows run each case once and require a nonempty subset", () => {
    const cwd = dir();
    const rows = JSON.parse(readFileSync(resolve(import.meta.dir, "../ratchet/rows.json")));
    const pair = rows.rows.filter(r => ["secret-read-literal-data", "secret-read-temp-home"].includes(r.id));
    const tests = join(cwd, "skills/golem-powers/secret-read-guard/tests");
    mkdirSync(tests, { recursive: true });
    const file = join(tests, "test_data_writes.py");
    const cases = ["test_literal", "test_temporary_home_path", "test_executed_reads_stay_refused"];
    const record = name => `def ${name}():\n    with open("calls", "a") as log: print("${name}", file=log)\n`;
    const logged = [];
    const measure = selected => runRows({ rows: { schema: 1, rows: selected }, head: HEAD, cwd,
      python: { python: "python3", shim: cwd }, log: (line, _, id) => logged.push([line, id]) }).results;
    writeFileSync(file, cases.map(record).join(""));
    const results = measure(pair);
    expect(logged.map(([, id]) => id)).toEqual(pair.map(r => r.id));
    expect(logged[1][0]).toContain("cases passed in secret-read-literal-data");
    expect(Object.values(results).map(r => r.value)).toEqual([true, true]);
    expect(readFileSync(join(cwd, "calls"), "utf8").trim().split("\n").sort()).toEqual([...cases].sort());
    writeFileSync(join(cwd, "calls"), "");
    const sizes = rows.rows.filter(r => r.id.startsWith("size-")).slice(0, 2)
      .map(r => ({ ...r, command: "python3 scripts/ratchet/measure-code.py --lines rows.json" }));
    mkdirSync(join(cwd, "scripts/ratchet"), { recursive: true });
    writeFileSync(join(cwd, "scripts/ratchet/measure-code.py"),
      readFileSync(resolve(import.meta.dir, "../ratchet/measure-code.py")));
    writeFileSync(join(cwd, "rows.json"), JSON.stringify({ schema: 1, rows: [
      row("first", "true", { overlap: true }), ...sizes, pair[0], row("middle", "true"),
      pair[1], row("last", "true", { overlap: true }),
    ] }));
    // Keep user-installed Python dependencies visible under the fixture home.
    const userBase = spawnSync("python3", ["-m", "site", "--user-base"], {
      encoding: "utf8", env: { PATH: process.env.PATH, HOME: process.env.HOME },
    }).stdout.trim();
    const cli = spawnSync("node", [script, "--rows", "rows.json", "--head", HEAD, "--out", "out.json"], {
      cwd, encoding: "utf8", env: { PATH: nodePath, HOME: cwd, PYTHON_BIN: "python3", PYTHONUSERBASE: userBase },
    });
    expect(cli.status).toBe(0);
    expect(cli.stderr, cli.stderr).toContain("size batch");
    const measured = JSON.parse(readFileSync(join(cwd, "out.json"), "utf8")).results;
    expect(sizes.map(r => measured[r.id].value)).toEqual([0, 0]);
    expect(measured[pair[1].id].value).toBe(true);
    expect(readFileSync(join(cwd, "calls"), "utf8").trim().split("\n").sort()).toEqual([...cases].sort());
    writeFileSync(file, record(cases[0]));
    expect(measure(pair)[pair[1].id].value).toBe(false);
    writeFileSync(file, record(cases[0]) + record(cases[1]) + "    assert False\n");
    expect(Object.values(measure(pair)).map(r => r.value)).toEqual([false, false]);
    expect(measure(pair.slice(1))[pair[1].id].value).toBe(false);
  }, 60_000);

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
  function measure(rows, args = []) {
    const cwd = dir();
    writeFileSync(join(cwd, "rows.json"), JSON.stringify({ schema: 1, rows }));
    const run = spawnSync("node", [script, "--rows", "rows.json", "--head", HEAD, "--runner", "ci", "--out", "out.json", ...args], {
      cwd, encoding: "utf8", env: { PATH: nodePath, HOME: cwd, PYTHON_BIN: "absent-ratchet-python" },
    });
    expect(run.status).toBe(0);
    return {
      file: readFileSync(join(cwd, "out.json"), "utf8"),
      log: run.stderr.replace(/ in [\d.]+s\n/g, "\n"),
    };
  }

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
    const out = measure(rows, ["--exclude", "skip"]);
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
      row("last", "true"), row("missing", "python3 -V"),
    ];
    const args = ["--only", rows.map(r => r.id).join(",")];
    const run = list => measure([...list, row("skip", "exit 1")], args);
    const serial = run(rows);
    const paired = run(rows.map(r => ({ ...r, overlap: true })));
    expect(paired).toEqual(serial);
    const values = JSON.parse(paired.file).results;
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
