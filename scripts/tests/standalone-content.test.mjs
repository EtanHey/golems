import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, writeFileSync, unlinkSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { realNode, nodePath } from "./lib/node-home.mjs";
import { buildStandaloneSkillInstallCommands, matchesStandaloneTree } from "../sync/reconcile-to-mac-lib.mjs";

test("tracked cache names still require the committed bytes", () => {
  for (const path of ["sub/.DS_Store", "script.pyc", "lib/__pycache__/data"]) {
    const tracked = path + "\tabc\0";
    assert.ok(matchesStandaloneTree(tracked, tracked));
    assert.ok(!matchesStandaloneTree(tracked, ""));
    assert.ok(!matchesStandaloneTree(tracked, path + "\tdef\0"));
  }
});

test("standalone audit catches changed text and a missing helper with the original marker", { timeout: 60_000 }, () => {
  const home = mkdtempSync(join(tmpdir(), "standalone-"));
  const env = { HOME: home, PATH: home + ":" + nodePath };
  writeFileSync(join(home, "ssh"), '#!/bin/sh\nexec bash -c "$2"\n', { mode: 0o755 });
  const standaloneSkills = { id: "install", sourceRoot: "skills/golem-powers",
    installRoot: "$HOME/install", linkRoot: "$HOME/links", legacyCheckoutRoot: "$HOME/old",
    include: ["weave"], verifyCommands: [] };
  const profile = join(home, "profile.json");
  writeFileSync(profile, JSON.stringify({ version: 1, defaults: { target: "local", sourceRef: "HEAD" },
    targets: { local: { sshHost: "fixture", skills: [], hostEnvCheckers: [], runtimeChecks: [], standaloneSkills } } }));
  const commands = buildStandaloneSkillInstallCommands({ ...standaloneSkills, target: "fixture",
    sourceRef: "HEAD", skillPath: "skills/golem-powers/weave" });
  execFileSync("bash", ["-c", commands.pipeline], { env });
  function audit() {
    const result = spawnSync(realNode, ["scripts/sync/reconcile-to-mac.mjs", "--apply", "--profile", profile],
      { env, encoding: "utf8" });
    return JSON.parse(result.stdout).skillsInstall.skills[0].status;
  }
  assert.equal(audit(), "ok");
  const scripts = join(home, "install/weave/scripts");
  mkdirSync(join(scripts, "__pycache__"));
  for (const file of ["__pycache__/data", "helper.pyc", ".DS_Store"]) writeFileSync(join(scripts, file), "cache");
  assert.equal(audit(), "ok");
  const extra = join(scripts, "extra.py");
  writeFileSync(extra, "extra");
  assert.equal(audit(), "drift");
  unlinkSync(extra);
  const skill = join(home, "install/weave/SKILL.md");
  writeFileSync(skill, "edited");
  assert.equal(audit(), "drift");
  writeFileSync(skill, execFileSync("git", ["show", "HEAD:skills/golem-powers/weave/SKILL.md"], { env }));
  unlinkSync(join(home, "install/weave/scripts/weave-run.py"));
  assert.equal(audit(), "drift");
});
