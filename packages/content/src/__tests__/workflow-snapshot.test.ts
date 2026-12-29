import { afterEach, beforeEach, expect, test } from "bun:test";
import { copyFileSync, mkdirSync, mkdtempSync, readdirSync, rmdirSync, unlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const a = { id: "1", name: "A", revision: "old" };
const b = { id: "2", name: "B", revision: "old" };
const changedA = { ...a, revision: "new" };
const changedB = { ...b, revision: "new" };
const c = { id: "3", name: "C", revision: "new" };

// The scripts pretty-print these ASCII objects, then curl -d @file strips line breaks.
const wire = (row: unknown) => JSON.stringify(row, null, 2).replaceAll("\n", "");
const oldBodies = [wire(a), wire(b)];

let root: string;
let server: ReturnType<typeof Bun.serve>;
let data: unknown[];
let onFirstPost: (() => Promise<void>) | undefined;
const posted: string[] = [];

beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), "workflow-snapshot-"));
  mkdirSync(join(root, "workflows"));
  mkdirSync(join(root, "scripts"));
  for (const script of ["backup-workflows.sh", "restore-workflows.sh"]) {
    copyFileSync(join(import.meta.dir, "../../scripts", script), join(root, "scripts", script));
  }
  posted.length = 0;
  onFirstPost = undefined;
  server = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    async fetch(request) {
      if (request.method === "GET") return Response.json({ data });
      if (request.method !== "POST") return new Response(null, { status: 405 });
      // One character per byte. Parsing JSON here would hide serialization changes.
      posted.push(Buffer.from(await request.arrayBuffer()).toString("latin1"));
      if (posted.length === 1) await onFirstPost?.();
      return Response.json({});
    },
  });
});

afterEach(() => {
  server.stop(true);
  for (const dir of [join(root, "workflows"), join(root, "scripts"), root]) {
    for (const file of readdirSync(dir)) unlinkSync(join(dir, file));
    rmdirSync(dir);
  }
});

async function run(action: "backup" | "restore", extra: Record<string, string> = {}) {
  const proc = Bun.spawn(["bash", `scripts/${action}-workflows.sh`, server.url.origin], {
    cwd: root,
    env: {
      PATH: process.env.PATH, HOME: root, CURL_HOME: root, TMPDIR: root,
      PYTHONDONTWRITEBYTECODE: "1", PYTHONNOUSERSITE: "1", ...extra,
    },
    stdout: "pipe",
    stderr: "pipe",
  });
  const [code, stdout, stderr] = await Promise.all([proc.exited, proc.stdout.text(), proc.stderr.text()]);
  return { code, stdout, stderr };
}

async function backup(rows: unknown[]) {
  data = rows;
  const result = await run("backup");
  expect(result.code, result.stderr).toBe(0);
}

async function restore() {
  const result = await run("restore");
  expect(result.code, result.stderr).toBe(0);
  return posted.splice(0);
}

async function failPublication(readDuring = false) {
  data = [changedA, c];
  // Only this backup loads the hook. Stop at the real list rename, after export writes.
  writeFileSync(join(root, "sitecustomize.py"), `
import os, subprocess, sys
def fail_publish(event, args):
    if event != "os.rename" or os.path.basename(args[1]) != ".workflow-list":
        return
    if os.environ.get("READ_DURING"):
        child = os.environ.copy()
        del child["PYTHONPATH"]
        subprocess.run(["bash", "scripts/restore-workflows.sh", child["READ_DURING"]],
                       env=child, check=True, timeout=10)
    print("fault at workflow list rename", file=sys.stderr)
    raise OSError("synthetic publication failure")
sys.addaudithook(fail_publish)
`);
  const result = await run("backup", {
    PYTHONPATH: root,
    READ_DURING: readDuring ? server.url.origin : "",
  });
  expect(result.stderr).toContain("fault at workflow list rename");
  expect(result.code).not.toBe(0);
  expect(result.stdout).not.toContain("Backup complete");
}

test("successful publication switches all restored bytes and membership together", async () => {
  await backup([a, b]);
  expect(await restore()).toEqual(oldBodies);
  await backup([changedA, c]);
  expect(await restore()).toEqual([wire(changedA), wire(c)]);
}, 20000);

test("restores during and after a failed replacement both send the old snapshot", async () => {
  await backup([a, b]);
  await failPublication(true);
  const during = posted.splice(0);
  const after = await restore();
  expect({ during, after }).toEqual({ during: oldBodies, after: oldBodies });
}, 20000);

for (const source of ["listed", "legacy"]) {
  test(`${source} restore pins POST two while a backup publishes during POST one`, async () => {
    if (source === "listed") {
      await backup([a, b]);
    } else {
      writeFileSync(join(root, "workflows", "1_a.json"), JSON.stringify(a, null, 2));
      writeFileSync(join(root, "workflows", "2_b.json"), JSON.stringify(b, null, 2));
    }
    const next = source === "listed" ? [changedB, c] : [changedA, changedB];
    let published = false;
    onFirstPost = async () => {
      await backup(next);
      published = true;
    };
    const inFlight = await restore();
    onFirstPost = undefined;
    expect(published).toBe(true);
    expect(await restore()).toEqual(next.map(wire));
    expect(inFlight).toEqual(oldBodies);
  }, 20000);
}

test("failed first publication cannot seed legacy discovery", async () => {
  await failPublication();
  expect(await restore()).toEqual([]);
}, 20000);

test("failed first publication preserves existing legacy bytes and standalone templates", async () => {
  const template = { name: "Standalone" };
  writeFileSync(join(root, "workflows", "1_a.json"), JSON.stringify(a));
  writeFileSync(join(root, "workflows", "template.json"), JSON.stringify(template));
  const legacy = [JSON.stringify(a), JSON.stringify(template)];
  expect(await restore()).toEqual(legacy);
  await failPublication();
  expect(await restore()).toEqual(legacy);
}, 20000);

test("a malformed second row cannot expose a partial first backup as legacy data", async () => {
  data = [changedA, null];
  expect((await run("backup")).code).not.toBe(0);
  expect(await restore()).toEqual([]);
}, 20000);
