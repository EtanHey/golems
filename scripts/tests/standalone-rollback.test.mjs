import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { buildStandaloneSkillInstallCommands } from "../sync/reconcile-to-mac-lib.mjs";

test("standalone repair restores the old skill if link publication fails", () => {
  const commands = buildStandaloneSkillInstallCommands({ sourceRef: "HEAD", target: "fixture",
    installRoot: "$HOME/install", linkRoot: "$HOME/links", skillPath: "skills/golem-powers/weave" });
  for (const fail of [false, true]) {
    const home = mkdtempSync(join(tmpdir(), "publish-"));
    const dest = join(home, "install/weave");
    const link = join(home, "links/weave");
    mkdirSync(dest, { recursive: true });
    mkdirSync(join(home, "links"));
    writeFileSync(join(dest, "SKILL.md"), "original");
    symlinkSync(dest, link);
    if (fail) writeFileSync(join(home, "ln"), "#!/bin/sh\nexit 1\n", { mode: 0o755 });
    const result = spawnSync("bash", ["-c", commands.archive + " | ( " + commands.remote + " )"],
      { env: { HOME: home, PATH: home + ":" + process.env.PATH } });
    assert.equal(result.status, fail ? 1 : 0);
    assert.equal(readFileSync(join(link, "SKILL.md"), "utf8") === "original", fail);
  }
});
