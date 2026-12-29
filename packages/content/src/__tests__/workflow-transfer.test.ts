import { afterEach, beforeEach, expect, test } from "bun:test";
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmdirSync, unlinkSync, utimesSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

let root: string;
let workflows: string;
let server: ReturnType<typeof Bun.serve>;
let answer: (url: URL) => Response;
const posted: unknown[] = [];

beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), "workflow-transfer-"));
  workflows = join(root, "workflows");
  mkdirSync(workflows);
  mkdirSync(join(root, "scripts"));
  for (const script of ["backup-workflows.sh", "restore-workflows.sh"]) {
    copyFileSync(join(import.meta.dir, "../../scripts", script), join(root, "scripts", script));
  }
  // The original standalone scripts are also exercised by the regression replay.
  const helper = join(import.meta.dir, "../../scripts/workflow_snapshot.py");
  if (existsSync(helper)) copyFileSync(helper, join(root, "scripts/workflow_snapshot.py"));
  posted.length = 0;
  server = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    async fetch(request) {
      if (request.method === "POST") posted.push(await request.json());
      return answer(new URL(request.url));
    },
  });
});

afterEach(() => {
  server.stop(true);
  for (const dir of [workflows, join(root, "scripts")]) {
    for (const file of readdirSync(dir)) unlinkSync(join(dir, file));
    rmdirSync(dir);
  }
  rmdirSync(root);
});

async function run(action: "backup" | "restore", body: unknown, status = 200) {
  answer = typeof body === "function" ? (url) => body(url) : () => Response.json(body, { status });
  const proc = Bun.spawn(["bash", `scripts/${action}-workflows.sh`, server.url.origin], {
    cwd: root,
    env: {
      PATH: process.env.PATH, HOME: root, CURL_HOME: root, TMPDIR: root,
      PYTHONDONTWRITEBYTECODE: "1", PYTHONNOUSERSITE: "1",
    },
    stdout: "pipe",
    stderr: "pipe",
  });
  const [code, stdout, stderr] = await Promise.all([
    proc.exited, proc.stdout.text(), proc.stderr.text(),
  ]);
  return { code, stdout, stderr };
}

test("backup follows encoded cursors and refuses incomplete pages", async () => {
  const cursor = "one+/=&?# two";
  for (const mode of ["ok", "error", "missing", "repeat"]) {
    let calls = 0;
    const result = await run("backup", (url: URL) => {
      if (++calls === 1) return Response.json({ data: [{ id: "1", name: "A", revision: mode }], nextCursor: cursor });
      if (calls > 2 || url.searchParams.get("cursor") !== cursor) return new Response(null, { status: 400 });
      if (mode === "error") return Response.json({ data: [] }, { status: 503 });
      if (mode === "missing") return Response.json({});
      return Response.json({ data: [{ id: "2", name: "B" }], nextCursor: mode === "repeat" ? cursor : null });
    });
    expect(calls).toBe(2);
    if (mode === "ok") {
      expect(result.code).toBe(0);
      expect(readdirSync(workflows).sort()).toEqual([".workflow-list", "1_a.json", "2_b.json"]);
      expect(result.stdout).toContain("Backed up 2 workflows");
    } else {
      expect(result.code).not.toBe(0);
      expect(result.stdout).not.toContain("Backup complete");
    }
    const first = { id: "1", name: "A", revision: "ok" };
    expect(readFileSync(join(workflows, "1_a.json"), "utf8")).toBe(JSON.stringify(first, null, 2));
    posted.length = 0;
    expect((await run("restore", {})).code).toBe(0);
    expect(posted).toEqual([first, { id: "2", name: "B" }]);
  }
}, 20000);

test("restore compares export timestamps per ID before file times", async () => {
  expect((await run("restore", {})).code).toBe(0);
  for (const [updatedAt, expected] of [
    ["2026-01-01T01:00:00+02:00", "a"],
    ["invalid", "b"],
    ["2026-01-01T02:00:00+02:00", "tie"],
  ]) {
    posted.length = 0;
    for (const name of ["a", "b"]) {
      const path = join(workflows, name + ".json");
      writeFileSync(path, JSON.stringify({
        id: "8", name, updatedAt: name === "a" ? "2026-01-01T00:00:00.000Z" : updatedAt,
      }));
      utimesSync(path, 1, name === "a" ? 1 : 2);
    }
    const result = await run("restore", {});
    if (expected === "tie") {
      expect(result.code).not.toBe(0);
      expect(posted).toHaveLength(0);
    } else {
      expect(result.code).toBe(0);
      expect(posted).toEqual([expect.objectContaining({ name: expected })]);
    }
  }
}, 20000);

test("restore reports accepted count when the connection drops", async () => {
  for (const name of ["a", "b"]) writeFileSync(join(workflows, name + ".json"), "{}");
  const result = await run("restore", () => {
    if (posted.length === 2) server.stop(true);
    return Response.json({});
  });
  expect(result.code).not.toBe(0);
  expect(result.stderr).toContain("after 1 workflows");
}, 20000);

test("failed workflow list publication leaves no temporary file", async () => {
  const target = join(workflows, ".workflow-list");
  mkdirSync(target);
  try {
    expect((await run("backup", { data: [] })).code).not.toBe(0);
    expect(readdirSync(workflows)).toEqual([".workflow-list"]);
  } finally {
    rmdirSync(target);
  }
}, 20000);

test("restore leaves deleted workflows on disk and out of the latest backup", async () => {
  const keep = { id: "1", name: "Keep" };
  const removed = { id: "2", name: "Removed" };
  for (const data of [[keep, removed], [keep], []]) {
    expect((await run("backup", { data })).code).toBe(0);
    posted.length = 0;
    const result = await run("restore", {});
    expect(result.code).toBe(0);
    expect(result.stderr).not.toContain("Warning");
    expect(posted).toEqual(data);
    expect(readdirSync(workflows)).toContain("2_removed.json");
  }
}, 20000);

test("restore sends the latest export once and keeps old files", async () => {
  for (const name of ["Zulu", "Alpha"]) {
    expect((await run("backup", { data: [{ id: "7", name }] })).code).toBe(0);
    utimesSync(join(workflows, `7_${name.toLowerCase()}.json`), 1, name === "Zulu" ? 1 : 2);
  }
  // Recreate a legacy directory with standalone templates and no list.
  unlinkSync(join(workflows, ".workflow-list"));
  writeFileSync(join(workflows, "a.json"), '{"name":"first"}');
  writeFileSync(join(workflows, "b.json"), '{"name":"second"}');
  const legacy = await run("restore", {});
  expect(legacy.code).toBe(0);
  expect(legacy.stderr.trim().split("\n")).toEqual(["Warning: no workflow list found, restoring legacy exports"]);
  expect(posted).toEqual([{ id: "7", name: "Alpha" }, { name: "first" }, { name: "second" }]);
  expect(readdirSync(workflows)).toHaveLength(4);
  posted.length = 0;
  utimesSync(join(workflows, "7_zulu.json"), 3, 3);
  expect((await run("restore", {})).code).toBe(0);
  expect(posted[0]).toEqual({ id: "7", name: "Zulu" });
  expect(posted).toHaveLength(3);
}, 20000);

test("restore refuses tied newest exports before importing", async () => {
  for (const name of ["a", "b"]) {
    const path = join(workflows, name + ".json");
    writeFileSync(path, JSON.stringify({ id: "7", name }));
    utimesSync(path, 1, 1);
  }
  expect((await run("restore", {})).code).not.toBe(0);
  expect(posted).toHaveLength(0);
}, 20000);

test("backup distinguishes an empty list from a rejected request", async () => {
  expect((await run("backup", { data: [] })).code).toBe(0);
  const denied = await run("backup", { data: [], message: "denied" }, 403);
  expect(denied.code).not.toBe(0);
  expect(denied.stdout).not.toContain("Backup complete");
  expect((await run("backup", { message: "missing list" })).code).not.toBe(0);
}, 20000);

test("workflow refusals give one next step without printing server replies", async () => {
  const denied = await run("backup", { message: "private reply" }, 403);
  expect(denied.code).not.toBe(0);
  expect(denied.stderr.trim()).toMatch(/^.*HTTP 403.*check the n8n URL and access.*\.$/);
  expect(denied.stderr).not.toContain("private reply");

  writeFileSync(join(workflows, ".workflow-list"), '["missing.json"]');
  const missing = await run("restore", {});
  expect(missing.code).not.toBe(0);
  expect(missing.stderr.trim()).toMatch(/^.*missing\.json.*recover.*\.$/);
  expect(posted).toEqual([]);

  writeFileSync(join(workflows, "missing.json"), "{}");
  const rejected = await run("restore", { message: "private reply" }, 422);
  expect(rejected.code).not.toBe(0);
  expect(rejected.stderr.trim()).toMatch(/^Restore failed \(HTTP 422\) after 0 workflows.*check.*before retrying\.$/);
  expect(rejected.stderr).not.toContain("private reply");
}, 20000);

test("restore counts only accepted workflows", async () => {
  writeFileSync(join(workflows, "one.json"), '{"id":"1","name":"one"}');
  const rejected = await run("restore", { message: "invalid" }, 400);
  expect(rejected.code).not.toBe(0);
  expect(rejected.stdout).not.toContain("Restored 1");
  const accepted = await run("restore", {}, 201);
  expect(accepted.code).toBe(0);
  expect(accepted.stdout).toContain("Restored 1");
}, 20000);

test("restore stops on an HTTP rejection after one accepted workflow", async () => {
  for (const name of ["a", "b", "c"]) writeFileSync(join(workflows, name + ".json"), JSON.stringify({ name }));
  const result = await run("restore", () => new Response(null, { status: posted.length === 1 ? 201 : 422 }));
  expect(result.code).not.toBe(0);
  expect(result.stderr).toContain("Restore failed (HTTP 422) after 1 workflows");
  expect(result.stdout).not.toContain("Restored");
  expect(posted).toEqual([{ name: "a" }, { name: "b" }]);
}, 20000);
