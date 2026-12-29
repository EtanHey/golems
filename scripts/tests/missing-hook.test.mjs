import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, unlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { realNode, nodePath } from "./lib/node-home.mjs";

test("a missing tracked hook leaves the rest of the JSON report readable", () => {
  const home = mkdtempSync(join(tmpdir(), "hook-report-"));
  mkdirSync(join(home, "hooks"));
  writeFileSync(join(home, "launchctl"), "#!/bin/sh\nexit 113\n", { mode: 0o755 });
  writeFileSync(join(home, "git"), `#!/bin/sh
case "$*" in
  *'hooks/*.py') printf 'hooks/a.py\\0hooks/b.py\\0' ;;
  *'rev-parse HEAD') echo abc ;;
esac
`, { mode: 0o755 });
  for (const file of ["a.py", "b.py"]) writeFileSync(join(home, "hooks", file), "pass");
  function inspect() {
    const result = spawnSync(realNode, ["scripts/sync/deploy-drift-check.mjs", "--json", "--home", home, "--source-root", home],
      { env: { HOME: home, PATH: home + ":" + nodePath }, encoding: "utf8" });
    const entries = JSON.parse(result.stdout).entries;
    assert.ok(entries.some(entry => entry.kind === "launchd"));
    assert.ok(entries.find(entry => entry.id === "hook:b.py").trackedSource.sha256);
    return { status: result.status, hook: entries.find(entry => entry.id === "hook:a.py") };
  }
  assert.ok(inspect().hook.trackedSource.sha256);
  unlinkSync(join(home, "hooks/a.py"));
  const { status, hook } = inspect();
  assert.equal(status, 2);
  assert.equal(hook.inspectionErrors[0].operation, "tracked-hook");
});
