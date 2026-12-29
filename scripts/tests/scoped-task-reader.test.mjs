import assert from "node:assert/strict";
import fs from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { loadStopHookContext } from "../../skills/golem-powers/_shared/stop-hook-runtime/stop-hook-reader.mjs";

test("exact task folder skips the parent listing", () => {
  const root = fs.mkdtempSync(path.join(tmpdir(), "task-root-"));
  const scoped = path.join(root, "scope");
  fs.mkdirSync(scoped);
  const read = fs.readdirSync;
  const listed = [];
  const tasks = (id) => loadStopHookContext({ tasks_dir: root, session_id: id, transcript: {} }).state.tasks;
  try {
    for (const dir of [root, scoped]) {
      fs.writeFileSync(path.join(dir, "task.json"), JSON.stringify({ id: path.basename(dir) }));
    }
    fs.readdirSync = (dir, options) => {
      listed.push(dir);
      return read(dir, options);
    };
    syncBuiltinESMExports();
    assert.deepEqual(tasks("scope"), [{ id: "scope" }]);
    assert.deepEqual(tasks(".."), []);
    assert.deepEqual(listed, [scoped]);
    assert.deepEqual(tasks("missing"), [{ id: path.basename(root) }]);
  } finally {
    fs.readdirSync = read;
    syncBuiltinESMExports();
    for (const dir of [scoped, root]) {
      fs.unlinkSync(path.join(dir, "task.json"));
      fs.rmdirSync(dir);
    }
  }
});
