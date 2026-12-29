import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, writeFileSync } from "node:fs";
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
