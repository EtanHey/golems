import { afterEach, beforeEach, expect, test } from "bun:test";
import { copyFileSync, mkdirSync, mkdtempSync, readdirSync, rmdirSync, unlinkSync, utimesSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

let root: string;
let workflows: string;
let server: ReturnType<typeof Bun.serve>;
let answer: () => Response;
const posted: unknown[] = [];

beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), "workflow-transfer-"));
  workflows = join(root, "workflows");
  mkdirSync(workflows);
  mkdirSync(join(root, "scripts"));
  for (const script of ["backup-workflows.sh", "restore-workflows.sh"]) {
    copyFileSync(join(import.meta.dir, "../../scripts", script), join(root, "scripts", script));
  }
  posted.length = 0;
  server = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    async fetch(request) {
      if (request.method === "POST") posted.push(await request.json());
      return answer();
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
  answer = () => Response.json(body, { status });
  const proc = Bun.spawn(["bash", `scripts/${action}-workflows.sh`, server.url.origin], {
    cwd: root,
    env: { PATH: process.env.PATH },
    stdout: "pipe",
    stderr: "pipe",
  });
  const [code, stdout, stderr] = await Promise.all([
    proc.exited, proc.stdout.text(), proc.stderr.text(),
  ]);
  return { code, stdout, stderr };
}

test("restore sends the latest export once and keeps old files", async () => {
  for (const name of ["Zulu", "Alpha"]) {
    expect((await run("backup", { data: [{ id: "7", name }] })).code).toBe(0);
    utimesSync(join(workflows, `7_${name.toLowerCase()}.json`), 1, name === "Zulu" ? 1 : 2);
  }
  writeFileSync(join(workflows, "a.json"), '{"name":"first"}');
  writeFileSync(join(workflows, "b.json"), '{"name":"second"}');
  expect((await run("restore", {})).code).toBe(0);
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

test("restore counts only accepted workflows", async () => {
  writeFileSync(join(workflows, "one.json"), '{"id":"1","name":"one"}');
  const rejected = await run("restore", { message: "invalid" }, 400);
  expect(rejected.code).not.toBe(0);
  expect(rejected.stdout).not.toContain("Restored 1");
  const accepted = await run("restore", {}, 201);
  expect(accepted.code).toBe(0);
  expect(accepted.stdout).toContain("Restored 1");
}, 20000);
