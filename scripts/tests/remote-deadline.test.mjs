import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { realNode, nodePath } from "./lib/node-home.mjs";

test("remote deadline leaves a failed check and continues the receipt", () => {
  const home = mkdtempSync(join(tmpdir(), "deadline-"));
  const profile = join(home, "profile.json");
  writeFileSync(profile, JSON.stringify({ version: 1, defaults: { target: "local", sourceRef: "HEAD" },
    targets: { local: { sshHost: "fixture", skills: [], hostEnvCheckers: [{ id: "slow", checkCommand: "doctor" }],
      runtimeChecks: [{ id: "next", checkCommand: "ready" }] } } }));
  writeFileSync(join(home, "ssh"), '#!/bin/sh\nif [ "$2" = doctor ]; then exec sleep 1; fi\n', { mode: 0o755 });
  const preload = join(home, "clock.cjs");
  writeFileSync(preload, `
    const child = require("node:child_process");
    const spawn = child.spawnSync;
    child.spawnSync = (program, args, options) => {
      if (program === "ssh" && options.timeout) {
        require("node:assert")(Number.isFinite(options.timeout) && options.timeout >= 120000);
        if (args[1] === "doctor") options.timeout = 10;
      }
      return spawn(program, args, options);
    };
    require("node:module").syncBuiltinESMExports();
  `);
  const result = spawnSync(realNode, ["--require", preload, "scripts/sync/reconcile-to-mac.mjs", "--apply", "--profile", profile],
    { env: { HOME: home, PATH: home + ":" + nodePath }, encoding: "utf8" });
  const report = JSON.parse(result.stdout);
  assert.equal(result.status, 1);
  assert.equal(report.hostEnv[0].status, "drift");
  assert.match(report.hostEnv[0].detail, /timed out/i);
  assert.equal(report.runtime[0].status, "ok");
});

test("archive deadlines stop both transfers and retain failures through the next check", () => {
  const home = mkdtempSync(join(tmpdir(), "archive-deadline-"));
  const profile = join(home, "profile.json");
  writeFileSync(profile, JSON.stringify({ version: 1, defaults: { target: "local", sourceRef: "HEAD" },
    targets: { local: { sshHost: "fixture", repoPath: "$HOME/repo", keepList: ["$HOME/repo"],
      installRoot: "$HOME/legacy", skills: [{ path: "skills/golem-powers/demo", keyFiles: ["SKILL.md"] }],
      standaloneSkills: { id: "install", sourceRoot: "skills/golem-powers", include: ["demo"],
        installRoot: "$HOME/install", linkRoot: "$HOME/links", legacyCheckoutRoot: "$HOME/old", verifyCommands: [] },
      hostEnvCheckers: [], runtimeChecks: [{ id: "next", checkCommand: "ready" }] } } }));
  symlinkSync(realNode, join(home, "node"));
  writeFileSync(join(home, "git"), `#!/bin/sh
case "$1" in
  rev-parse) echo ${"a".repeat(40)} ;;
  ls-tree) echo skills/golem-powers/demo/SKILL.md ;;
  show|archive) echo fixture ;;
  *) exit 1 ;;
esac
`, { mode: 0o755 });
  writeFileSync(join(home, "ssh"), `#!/bin/sh
case "$2" in
  ready) echo independent ;;
  *--strip-components*) node "$HOME/stall.cjs" standalone & exit 0 ;;
  *"tar -xf"*) exec node "$HOME/stall.cjs" regular ;;
  *) exit 1 ;;
esac
`, { mode: 0o755 });
  // The watchdog bounds the old and broken copies. Only the stream and exit events trigger the deadline.
  writeFileSync(join(home, "stall.cjs"), `
    const fs = require("node:fs");
    const kind = process.argv[2];
    fs.writeFileSync(__dirname + "/" + kind, String(process.pid));
    setTimeout(() => {
      fs.writeFileSync(__dirname + "/survived", kind);
      process.exit(1);
    }, 2000);
    process.stderr.write("ready");
  `);
  const preload = join(home, "clock.cjs");
  writeFileSync(preload, `
    const cp = require("node:child_process");
    const spawn = cp.spawn;
    const timer = global.setTimeout;
    let trigger;
    cp.spawn = (program, args, options) => {
      const child = spawn(program, args, options);
      const ready = new Promise(resolve => child.stderr.once("data", resolve));
      const exited = new Promise(resolve => child.once("exit", resolve));
      trigger = args[1].includes("--strip-components") ? Promise.all([ready, exited]) : ready;
      return child;
    };
    global.setTimeout = (fn, ms, ...args) => {
      if (ms !== 900000) return timer(fn, ms, ...args);
      trigger.then(() => fn(...args));
    };
    require("node:module").syncBuiltinESMExports();
  `);
  const result = spawnSync(realNode, ["--require", preload, "scripts/sync/reconcile-to-mac.mjs",
    "--apply", "--fix", "--profile", profile], {
    env: { HOME: home, PATH: home + ":/usr/bin:/bin" }, encoding: "utf8", timeout: 10000,
  });
  assert.equal(result.status, 1, result.error?.message || result.stderr);
  const report = JSON.parse(result.stdout);
  assert.equal(report.runtime[0].status, "ok");
  assert.equal(report.runtime[0].detail, "independent");
  const pids = ["regular", "standalone"].map(kind => Number(readFileSync(join(home, kind), "utf8")));
  const transfers = [report.skills[0], report.skillsInstall.skills[0]];
  assert.deepEqual(transfers.map(item => item.status === "failed" && /timed out/i.test(item.error)),
    [true, true], "both transfer deadlines must survive in the receipt");
  assert.equal(existsSync(join(home, "survived")), false, "a transfer descendant outlived its deadline");
  assert.equal(report.skillsInstall.cleanup.status, "failed");
  for (const pid of pids) {
    assert.throws(() => process.kill(pid, 0), { code: "ESRCH" });
  }
});
