import { afterEach, beforeEach, expect, test } from "bun:test";
import { chmodSync, copyFileSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmdirSync, statSync, unlinkSync, writeFileSync } from "node:fs";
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
let barrier: ((path: string) => Promise<void>) | undefined;
const posted: string[] = [];

beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), "workflow-snapshot-"));
  mkdirSync(join(root, "workflows"));
  mkdirSync(join(root, "scripts"));
  for (const script of ["backup-workflows.sh", "restore-workflows.sh"]) {
    copyFileSync(join(import.meta.dir, "../../scripts", script), join(root, "scripts", script));
  }
  // The original standalone scripts are also exercised by the regression replay.
  const helper = join(import.meta.dir, "../../scripts/workflow_snapshot.py");
  if (existsSync(helper)) copyFileSync(helper, join(root, "scripts/workflow_snapshot.py"));
  posted.length = 0;
  onFirstPost = undefined;
  barrier = undefined;
  server = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    async fetch(request) {
      const path = new URL(request.url).pathname;
      if (path.startsWith("/barrier/") && barrier) {
        await barrier(path);
        return new Response("ok");
      }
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
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const path = join(dir, entry.name);
      if (entry.isDirectory() && entry.name.startsWith(".workflow-stage-")) {
        for (const name of readdirSync(path)) unlinkSync(join(path, name));
        rmdirSync(path);
      } else {
        unlinkSync(path);
      }
    }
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
  const hook = stopAt("first rename", readDuring
    ? 'notify("/paused")\n            raise OSError("synthetic publication failure")'
    : 'raise OSError("synthetic publication failure")');
  const race = readDuring ? await overlap("backup", hook, "restore") : undefined;
  const result = race?.first ?? await run("backup", withHook(hook));
  if (race) expect(race.second.code, race.second.stderr).toBe(0);
  expect(result.stderr).toContain("at first rename");
  expect(result.code).not.toBe(0);
  expect(result.stdout).not.toContain("Backup complete");
  return race?.contended;
}

test("successful publication switches all restored bytes and membership together", async () => {
  await backup([a, b]);
  expect(await restore()).toEqual(oldBodies);
  await backup([changedA, c]);
  expect(await restore()).toEqual([wire(changedA), wire(c)]);
}, 20000);

test("restores during and after a failed replacement both send the old snapshot", async () => {
  await backup([a, b]);
  const contended = await failPublication(true);
  const during = posted.splice(0);
  const after = await restore();
  expect({ during, after }).toEqual({ during: oldBodies, after: oldBodies });
  expect(contended).toBe(true);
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

// Faults run only inside the designated child. No fault options in production.
function withHook(hook: string) {
  writeFileSync(join(root, "sitecustomize.py"), `
import fcntl, json, os, signal, subprocess, sys
endpoint = "${server.url.origin}"
def notify(path):
    subprocess.run(["curl", "-fsS", endpoint + "/barrier" + path], check=True, timeout=10)
${hook}
`);
  return { PYTHONPATH: root };
}

const read = (file: string) => readFileSync(join(root, "workflows", file), "utf8");
const pretty = (row: unknown) => JSON.stringify(row, null, 2);
const nextBodies = [wire(changedA), wire(c)];

async function seed() {
  await backup([a, b]);
  data = [changedA, c];
}

for (const fault of ["destination directory", "colliding filenames", "tied newest ID"]) {
  test(`backup rejects ${fault} and preserves the listed bytes and selection`, async () => {
    await seed();
    const before = [read(".workflow-list"), read("1_a.json"), read("2_b.json")];
    const destination = join(root, "workflows", "3_c.json");
    if (fault === "destination directory") mkdirSync(destination);
    if (fault === "colliding filenames") data = [changedA, { ...changedA, name: "a", revision: 2 }];
    if (fault === "tied newest ID") {
      const row = { ...changedA, updatedAt: "2026-02-01T00:00:00Z" };
      data = [row, { ...row, name: "Elsewhere" }];
    }
    try {
      const result = await run("backup");
      expect(result.code).not.toBe(0);
      expect(result.stdout).not.toContain("Backup complete");
      expect(await restore()).toEqual(oldBodies);
      expect([read(".workflow-list"), read("1_a.json"), read("2_b.json")]).toEqual(before);
    } finally {
      if (fault === "destination directory") rmdirSync(destination);
    }
    expect(readdirSync(join(root, "workflows")).sort()).toEqual([".workflow-list", "1_a.json", "2_b.json"]);
  }, 20000);
}

// Stop the Python writer itself, without giving its finally blocks a chance to run.
function stopAt(point: string, action = "os.kill(os.getpid(), signal.SIGKILL)") {
  return `
replace = os.replace
def intercept(src, dst, *args, **kwargs):
    name = os.path.basename(dst)
    def stop(where):
        if where == "${point}":
            print("at " + where, file=sys.stderr, flush=True)
            ${action}
    if name == ".workflow-list":
        stop("first rename")
        with open(src) as staged:
            if isinstance(json.load(staged), list):
                stop("before list")
    result = replace(src, dst, *args, **kwargs)
    if name == ".workflow-list":
        stop("after commit")
    elif name.endswith(".json"):
        stop("after " + name)
    return result
os.replace = intercept
`;
}

async function interrupt(point: string) {
  const result = await run("backup", withHook(stopAt(point)));
  expect(result.stderr).toContain("at " + point);
  expect(result.code).not.toBe(0);
  expect(result.stdout).not.toContain("Backup complete");
}

test("an interrupted first manifest rename preserves the previous generation", async () => {
  await seed();
  // Both the old and new scripts must reach the first rename.
  await interrupt("first rename");
  expect(await restore()).toEqual(oldBodies);
  const prior = readdirSync(join(root, "workflows")).sort();
  expect(prior.filter(name => !name.startsWith(".workflow-stage-"))).toEqual([".workflow-list", "1_a.json", "2_b.json"]);
  data = [];
  expect((await run("backup")).code).toBe(0);
  expect(readdirSync(join(root, "workflows")).sort()).toEqual(prior);
  expect(await restore()).toEqual([]);
}, 20000);

for (const point of ["after commit", "after 1_a.json", "before list"]) {
  test(`interruption ${point} keeps the committed bodies through another failed backup`, async () => {
    await seed();
    await interrupt(point);
    expect(await restore()).toEqual(nextBodies);
    if (point === "after commit") expect(read("1_a.json")).toBe(pretty(a));
    if (point === "after 1_a.json") {
      expect(read("1_a.json")).toBe(pretty(changedA));
      expect(readdirSync(join(root, "workflows"))).not.toContain("3_c.json");
    }
    const committed = read(".workflow-list");
    mkdirSync(join(root, "workflows", "4_bad.json"));
    try {
      data = [{ id: "4", name: "Bad" }];
      expect((await run("backup")).code).not.toBe(0);
      expect(read(".workflow-list")).toBe(committed);
      expect(await restore()).toEqual(nextBodies);
    } finally {
      rmdirSync(join(root, "workflows", "4_bad.json"));
    }
    await backup([changedB]);
    expect(await restore()).toEqual([wire(changedB)]);
  }, 20000);
}

test("a mode change after interrupted publication cannot block a fresh backup", async () => {
  await seed();
  await interrupt("after commit");
  const path = join(root, "workflows", "1_a.json");
  expect(read("1_a.json")).toBe(pretty(a));
  expect(statSync(path).mode & 0o777).toBe(0o600);
  chmodSync(path, 0o644);
  expect(statSync(path).mode & 0o777).toBe(0o644);
  expect(await restore()).toEqual(nextBodies);
  await backup([changedA, changedB]);
  expect(statSync(path).mode & 0o777).toBe(0o600);
  expect(await restore()).toEqual([wire(changedA), wire(changedB)]);
}, 20000);

test("a failed final list rename reports a committed snapshot and keeps it restorable", async () => {
  await seed();
  const result = await run("backup", withHook(stopAt("before list", 'raise OSError("list failure")')));
  expect(result.stderr).toContain("at before list");
  expect(result.code).not.toBe(0);
  expect(result.stderr).toContain("committed");
  expect(result.stderr.trim().split("\n").at(-1)).toMatch(/keep \.workflow-list.*retry.*\.$/);
  expect(result.stdout).not.toContain("Backup complete");
  expect(await restore()).toEqual(nextBodies);
  data = [];
  expect((await run("backup")).code).toBe(0);
  expect(JSON.parse(read(".workflow-list"))).toEqual([]);
  expect(await restore()).toEqual([]);
}, 20000);

// Pause the first command at an actual file operation. Probe contention using
// the second command's own lock, then release the first so both can finish.
async function overlap(holder: "backup" | "restore", hook: string, waiter: "backup" | "restore") {
  const paused = Promise.withResolvers<void>();
  const release = Promise.withResolvers<void>();
  const busy = Promise.withResolvers<void>();
  barrier = async (path) => {
    if (path === "/barrier/paused") {
      paused.resolve();
      await release.promise;
    } else if (path === "/barrier/contended") {
      busy.resolve();
    }
  };
  const first = run(holder, withHook(hook));
  await Promise.race([paused.promise, first.then(() => { throw new Error("missed pause"); })]);
  if (holder === "backup" && waiter === "backup") data = [changedA, c];
  const second = run(waiter, withHook(`
lock = fcntl.flock
def observe(fd, flags):
    if flags in (fcntl.LOCK_SH, fcntl.LOCK_EX):
        if ${holder === "restore" ? "True" : "False"}:
            # A second reader must be able to join the first one.
            lock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            lock(fd, fcntl.LOCK_UN)
        try:
            lock(fd, flags | fcntl.LOCK_NB)
        except BlockingIOError:
            notify("/contended")
    return lock(fd, flags)
fcntl.flock = observe
`));
  const contended = await Promise.race([busy.promise.then(() => true), second.then(() => false)]);
  release.resolve();
  return { first: await first, second: await second, contended };
}

for (const source of ["listed", "legacy"]) {
  test(`${source} restore holds a shared lock between file reads with unchanged names`, async () => {
    await seed();
    const list = read(".workflow-list");
    if (source === "legacy") unlinkSync(join(root, "workflows", ".workflow-list"));
    data = [changedA, changedB];
    const { first, second, contended } = await overlap("restore", `
def pause(event, args):
    if event == "open" and str(args[0]).endswith("/2_b.json"):
        notify("/paused")
sys.addaudithook(pause)
`, "backup");
    expect(first.code, first.stderr).toBe(0);
    expect(second.code, second.stderr).toBe(0);
    expect(contended).toBe(true);
    expect(posted.splice(0)).toEqual(oldBodies);
    expect(read(".workflow-list")).toBe(list);
    expect(await restore()).toEqual([wire(changedA), wire(changedB)]);
  }, 20000);
}

test("two competing writers serialize on the directory across the manifest rename", async () => {
  data = [a, b];
  const hook = stopAt("first rename", 'notify("/paused")');
  const { first, second, contended } = await overlap("backup", hook, "backup");
  for (const result of [first, second]) expect(result.code, result.stderr).toBe(0);
  expect(contended).toBe(true);
  expect(await restore()).toEqual(nextBodies);
  expect(read("2_b.json")).toBe(pretty(b));
}, 20000);

test("an interrupted snapshot and the plain list select the same newest ID and file order", async () => {
  const earlier = { ...a, updatedAt: "2026-01-01T01:00:00+02:00" };
  const latest = { ...changedA, name: "Different", updatedAt: "2026-01-01T00:00:00Z" };
  const template = { name: "Standalone" };
  data = [template, c, latest, b, earlier];
  await interrupt("after commit");
  const expected = [latest, b, c, template].map(wire);
  expect(await restore()).toEqual(expected);
  expect((await run("backup")).code).toBe(0);
  expect(await restore()).toEqual(expected);
}, 20000);

test("a bad or incomplete manifest never falls back to legacy or sends a prefix", async () => {
  await seed();
  for (const value of [null, { format: "future" }, ["1_a.json", "gone.json"]]) {
    writeFileSync(join(root, "workflows", ".workflow-list"), JSON.stringify(value));
    expect((await run("restore")).code).not.toBe(0);
    expect(posted).toEqual([]);
  }
}, 20000);

test("an abandoned stage stays invisible and a later writer leaves it untouched", async () => {
  const lookalike = ".workflow-stage-" + "a".repeat(32);
  writeFileSync(join(root, "workflows", lookalike), "unrelated");
  data = [a, b];
  await interrupt("first rename");
  const stages = readdirSync(join(root, "workflows")).filter(name => name !== lookalike);
  expect(stages).toHaveLength(1);
  expect(stages[0]).toStartWith(".workflow-stage-");
  const abandoned = join(root, "workflows", stages[0]);
  expect(statSync(abandoned).mode & 0o777).toBe(0o700);
  expect(read(join(stages[0], "1_a.json"))).toBe(pretty(a));
  expect(await restore()).toEqual([]);
  await backup([c]);
  expect(await restore()).toEqual([wire(c)]);
  expect(readdirSync(join(root, "workflows")).sort()).toEqual([".workflow-list", lookalike, stages[0], "3_c.json"].sort());
  expect(read(join(stages[0], "1_a.json"))).toBe(pretty(a));
  expect(read(lookalike)).toBe("unrelated");
}, 20000);

test("distinct filenames must survive the destination filesystem's name comparison", async () => {
  const files = join(root, "workflows");
  writeFileSync(join(files, "Probe"), "");
  const insensitive = existsSync(join(files, "probe"));
  await seed();
  const upper = { id: "ID", name: "A" };
  const lower = { id: "id", name: "A" };
  data = [upper, lower];
  const result = await run("backup");
  if (insensitive) {
    expect(result.code).not.toBe(0);
    expect(await restore()).toEqual(oldBodies);
  } else {
    expect(result.code).toBe(0);
    expect(read("ID_a.json")).toBe(pretty(upper));
    expect(read("id_a.json")).toBe(pretty(lower));
  }
}, 20000);

test("invalid committed file time fails closed before the first POST", async () => {
  const files = { "1_a.json": { body: pretty(a), mtime_ns: "invalid" } };
  writeFileSync(join(root, "workflows", ".workflow-list"), JSON.stringify({ format: "workflow-snapshot-v1", files }));
  const result = await run("restore");
  expect(posted).toEqual([]);
  expect(result.code).not.toBe(0);
}, 20000);

for (const fault of ["an overlong filename", "a staging write error"]) {
  test(`${fault} neither changes the snapshot nor blocks the next writer`, async () => {
    await seed();
    const overlong = fault === "an overlong filename";
    if (overlong) data = [changedA, { ...c, name: "c".repeat(300) }];
    const result = await run("backup", overlong ? {} : withHook(`
def fail_write(event, args):
    if event == "open" and str(args[0]).endswith("/3_c.json") and args[2] & os.O_WRONLY:
        raise OSError("stage write failed")
sys.addaudithook(fail_write)
`));
    if (!overlong) expect(result.stderr).toContain("stage write failed");
    expect(result.code).not.toBe(0);
    expect(await restore()).toEqual(oldBodies);
    await backup([c]);
    expect(await restore()).toEqual([wire(c)]);
    expect(readdirSync(join(root, "workflows")).sort()).toEqual([".workflow-list", "1_a.json", "2_b.json", "3_c.json"]);
  }, 20000);
}

test("a directory sync error stops before flat writes and leaves the commit readable", async () => {
  await seed();
  const result = await run("backup", withHook(`
import stat
sync = os.fsync
def fail_sync(fd):
    if stat.S_ISDIR(os.fstat(fd).st_mode):
        raise OSError("directory sync failed")
    sync(fd)
os.fsync = fail_sync
`));
  expect(result.code).not.toBe(0);
  expect(result.stderr).toContain("directory sync failed");
  expect(result.stderr).toContain("committed");
  expect(read("1_a.json")).toBe(pretty(a));
  expect(await restore()).toEqual(nextBodies);
  await backup([]);
  expect(read("1_a.json")).toBe(pretty(a));
  expect(await restore()).toEqual([]);
}, 20000);
