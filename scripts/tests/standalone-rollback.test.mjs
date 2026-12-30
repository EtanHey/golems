import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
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

test("a failed link backup rolls back the activated tree and allows an immediate retry", () => {
  const home = mkdtempSync(join(tmpdir(), "link-backup-"));
  const dest = join(home, "install/demo");
  const link = join(home, "links/demo");
  const skillPath = "skills/golem-powers/demo";
  const { remote } = buildStandaloneSkillInstallCommands({ sourceRef: "HEAD", target: "fixture",
    installRoot: "$HOME/install", linkRoot: "$HOME/links", skillPath });
  mkdirSync(dest, { recursive: true });
  mkdirSync(join(home, "links"));
  writeFileSync(join(dest, "SKILL.md"), "original");
  symlinkSync(dest, link);
  mkdirSync(join(home, skillPath), { recursive: true });
  writeFileSync(join(home, skillPath, "SKILL.md"), "replacement");
  writeFileSync(join(home, skillPath, ".golems-source-commit"), "a".repeat(40));
  const input = execFileSync("tar", ["-cf", "-", skillPath], { cwd: home });
  writeFileSync(join(home, "date"), "#!/bin/sh\necho 20261230-010101\n", { mode: 0o755 });
  writeFileSync(join(home, "mv"), `#!/bin/sh
if [ "$1" = "$HOME/links/demo" ] && [ ! -f "$HOME/attempt" ]; then
  cat "$1/SKILL.md" > "$HOME/attempt"
  exit 1
fi
exec /bin/mv "$@"
`, { mode: 0o755 });
  const publish = () => spawnSync("bash", ["-c", remote], {
    input, env: { HOME: home, PATH: home + ":/usr/bin:/bin" },
  });
  assert.equal(publish().status, 1);
  assert.equal(readFileSync(join(home, "attempt"), "utf8"), "replacement");
  const contents = () => [dest, link].map(path => readFileSync(join(path, "SKILL.md"), "utf8"));
  assert.deepEqual(contents(), ["original", "original"], "link backup must restore both paths");
  assert.equal(publish().status, 0);
  assert.deepEqual(contents(), ["replacement", "replacement"]);
});
