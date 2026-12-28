import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { buildStandaloneSkillInstallCommands } from "../sync/reconcile-to-mac-lib.mjs";

test("standalone repair restores the old skill if the stage move or link publication fails", () => {
  const commands = buildStandaloneSkillInstallCommands({ sourceRef: "HEAD", target: "fixture",
    installRoot: "$HOME/install", linkRoot: "$HOME/links", skillPath: "skills/golem-powers/weave" });
  for (const fail of [null, "ln", "mv"]) {
    const home = mkdtempSync(join(tmpdir(), "publish-"));
    const dest = join(home, "install/weave");
    const link = join(home, "links/weave");
    mkdirSync(dest, { recursive: true });
    mkdirSync(join(home, "links"));
    writeFileSync(join(dest, "SKILL.md"), "original");
    symlinkSync(dest, link);
    if (fail === "ln") writeFileSync(join(home, "ln"), "#!/bin/sh\nexit 1\n", { mode: 0o755 });
    if (fail === "mv") writeFileSync(join(home, "mv"), `#!/bin/sh
case "$1" in *.stage-*) exit 1 ;; esac
exec /bin/mv "$@"
`, { mode: 0o755 });
    const result = spawnSync("bash", ["-c", commands.archive + " | ( " + commands.remote + " )"],
      { env: { HOME: home, PATH: home + ":" + process.env.PATH } });
    assert.equal(result.status, fail ? 1 : 0);
    assert.equal(readFileSync(join(link, "SKILL.md"), "utf8") === "original", Boolean(fail));
  }
});
