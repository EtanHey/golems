import { afterEach, expect, test } from "bun:test";
import { closeSync, mkdirSync, mkdtempSync, openSync, readFileSync, rmSync, symlinkSync, writeFileSync, writeSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";

const dirs = [];
afterEach(() => dirs.splice(0).forEach((p) => rmSync(p, { recursive: true, force: true })));
function fixture({ changed = false, existing = false, fail = false, symlink = false } = {}) {
  const state = mkdtempSync(path.join(tmpdir(), "design-runner-")); dirs.push(state);
  const calls = [], logFile = path.join(state, "run.log");
  const run = (bin, args, cwd) => {
    calls.push([bin, ...args]);
    if (fail) throw Error("simulated command failure");
    if (args[0] === "clone") {
      const dir = args.at(-1), url = args.at(-2);
      const layout = {
        "https://github.com/EtanHey/golems.git": "skills/vendor",
        "https://github.com/anthropics/claude-plugins-official.git": "plugins/frontend-design/skills",
        "https://github.com/anthropics/skills.git": "skills",
        "https://github.com/emilkowalski/skills.git": "skills",
      }[url];
      if (!layout) throw Error(`unexpected clone source: ${url}`);
      const root = path.join(dir, layout);
      if (symlink && url === "https://github.com/anthropics/claude-plugins-official.git") {
        mkdirSync(path.dirname(root), { recursive: true });
        mkdirSync(path.join(state, "outside")); symlinkSync(path.join(state, "outside"), root);
      } else mkdirSync(root, { recursive: true });
    }
    if (args[0] === "show") return `design-skills@users.noreply.github.com\ndesign-skills@users.noreply.github.com\n${"a".repeat(40)}`;
    if (args[0] === "rev-parse") return "a".repeat(40);
    if (args[0] === "pr" && args[1] === "list") return existing && args.includes("open") ? '[{"url":"https://github.com/EtanHey/golems/pull/123","isCrossRepository":false,"headRepositoryOwner":{"login":"EtanHey"}}]' : '[]';
    if (args[0] === "pr" && args[1] === "create") return "https://github.com/EtanHey/golems/pull/123";
    if (args[0] === "diff") return "5\t2\tskills/vendor/example.md\n";
    return "";
  };
  return { state, logFile, calls, run, tools: { gh: "/opt/homebrew/bin/gh", git: "/usr/bin/git" }, host: () => ({ platform: "darwin", machine: "MacBook Pro", chip: "Apple M4 Max" }), refresh: async () => ({ changed }) };
}

test("frontend-design clones the official marketplace layout and Emil keeps its own source", async () => {
  const { update } = await import("../design-skill-updates.mjs"), f = fixture();
  await update(f);
  expect(f.calls.filter((c) => c[1] === "clone").map((c) => [c.at(-2), path.basename(c.at(-1))])).toEqual([
    ["https://github.com/EtanHey/golems.git", "golems"],
    ["https://github.com/anthropics/claude-plugins-official.git", "anthropic"],
    ["https://github.com/emilkowalski/skills.git", "emil"],
  ]);
});

test("unchanged design heads skip clones only after a verified no-op", async () => {
  const { update } = await import("../design-skill-updates.mjs"), f = fixture();
  const original = f.run;
  const urls = [];
  let moved;
  f.run = (bin, args, cwd) => {
    if (args[0] === "clone" && urls.length < 3) urls.push(args.at(-2));
    if (args[0] === "ls-remote") {
      const i = urls.indexOf(args[1]);
      expect(i).toBeGreaterThanOrEqual(0);
      expect(args[2]).toBe(i === 0 ? "refs/heads/master" : "HEAD");
      return `${(i === moved ? "b" : "a").repeat(40)}\t${args[2]}`;
    }
    return original(bin, args, cwd);
  };
  await update(f);
  expect(urls).toHaveLength(3);
  for (moved of [undefined, 0, 1, 2]) {
    f.calls.length = 0;
    expect((await update(f)).status).toBe("NOOP");
    expect(f.calls.filter(c => c[1] === "clone")).toHaveLength(moved === undefined ? 0 : 3);
  }
});

test("unchanged payload is a logged no-op with no GitHub writes", async () => {
  const { update } = await import("../design-skill-updates.mjs"), f = fixture();
  const result = await update(f);
  expect(result.status).toBe("NOOP");
  expect(readFileSync(f.logFile, "utf8")).toContain("NOOP");
  expect(f.calls.some((c) => c.includes("create") || c.includes("push"))).toBe(false);
});

test("changed payload creates one normal PR with gh credentials and a scoped bot-branch lease", async () => {
  const { update } = await import("../design-skill-updates.mjs"), f = fixture({ changed: true });
  expect((await update(f)).status).toBe("PR_OPENED");
  expect(f.calls.filter((c) => c[0] === f.tools.gh && c[2] === "create")).toHaveLength(1);
  expect(f.calls.flat()).toContain("credential.helper=!'/opt/homebrew/bin/gh' auth git-credential");
  expect(f.calls.find((c) => c[0] === "/bin/bash" && c[2] === "compute")?.[3]).toBe("123");
  expect(f.calls.flat()).not.toContain("--force");
  expect(f.calls.flat()).toContain("--force-with-lease=refs/heads/auto/design-skills:");
  expect(f.calls.flat()).not.toContain("merge");
  expect(f.calls.flat()).not.toContain("approve");
  expect(f.calls.flat()).not.toContain("token");
});

test("an existing proposal is updated instead of duplicated", async () => {
  const { update } = await import("../design-skill-updates.mjs"), f = fixture({ changed: true, existing: true });
  expect((await update(f)).status).toBe("PR_UPDATED");
  expect(f.calls.some((c) => c.includes("create"))).toBe(false);
  expect(f.calls.some((c) => c.includes("edit"))).toBe(true);
});

test("changed payload proposal installs no dependencies or hooks", async () => {
  const { update } = await import("../design-skill-updates.mjs"), f = fixture({ changed: true });
  await update(f);
  expect(f.calls.some((c) => c.includes("install") || c.some((arg) => arg.includes("core.hooksPath")))).toBe(false);
});

test("all commands and the credential helper use pinned absolute tools", async () => {
  const { update } = await import("../design-skill-updates.mjs"), f = fixture({ changed: true });
  const tools = { gh: "/trusted tools/gh", git: "/trusted tools/git" };
  await update({ ...f, tools });
  expect(f.calls.every((c) => [tools.gh, tools.git, "/bin/bash"].includes(c[0]))).toBe(true);
  expect(f.calls.flat()).toContain("credential.helper=!'/trusted tools/gh' auth git-credential");
});

test("1 MiB logs rotate to one backup while launchd's open descriptor stays current", async () => {
  const { update } = await import("../design-skill-updates.mjs"), f = fixture();
  const large = Buffer.alloc(1024 * 1024, "x"), stdout = path.join(f.state, "launchd.stdout.log");
  writeFileSync(f.logFile, large); writeFileSync(f.logFile + ".1", "old archive");
  writeFileSync(stdout, large); writeFileSync(stdout + ".1", "old archive");
  const stderr = path.join(f.state, "launchd.stderr.log"); writeFileSync(stderr, "small");
  const fd = openSync(stdout, "a");
  try { await update(f); writeSync(fd, "new launchd output"); } finally { closeSync(fd); }
  expect(readFileSync(f.logFile + ".1").equals(large)).toBe(true);
  expect(readFileSync(f.logFile, "utf8")).toContain("NOOP");
  expect(readFileSync(f.logFile).length).toBeLessThan(1024 * 1024);
  expect(readFileSync(stdout + ".1").equals(large)).toBe(true);
  expect(readFileSync(stdout, "utf8")).toBe("new launchd output");
  expect(readFileSync(stderr, "utf8")).toBe("small");
});

test("installer pins gh/git and emits a system-first noninteractive environment", async () => {
  const { install } = await import("../../launchd/install-design-skill-updates.mjs"), f = fixture();
  const ghBin = path.join(f.state, "gh"), gitBin = path.join(f.state, "git");
  for (const tool of [ghBin, gitBin]) writeFileSync(tool, "#!/bin/sh\n", { mode: 0o755 });
  const result = install({ home: f.state, nodeBin: process.execPath, ghBin, gitBin, host: f.host, run: () => "" });
  const plist = readFileSync(result.plist, "utf8");
  expect(plist).toContain(`<key>GOLEMS_GH</key><string>${ghBin}</string>`);
  expect(plist).toContain(`<key>GOLEMS_GIT</key><string>${gitBin}</string>`);
  expect(plist).toContain("<key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin</string>");
  for (const flag of ["GH_PROMPT_DISABLED", "GIT_TERMINAL_PROMPT", "GH_NO_UPDATE_NOTIFIER"]) {
    expect(plist).toContain(`<key>${flag}</key><string>${flag === "GIT_TERMINAL_PROMPT" ? "0" : "1"}</string>`);
  }
});

// Portable (Linux CI too): the raw rendered candidate goes to job-app-program.mjs before it is linted, so the
// signed app's fixed target is NODE_BIN itself, never a wrapper.
test("installer hands the raw rendered candidate to job-app-program.mjs before the lint", async () => {
  const { install } = await import("../../launchd/install-design-skill-updates.mjs"), f = fixture(), order = [];
  const seen = [];
  const program = (file, opts) => { seen.push({ file, home: opts.env.HOME, text: readFileSync(file, "utf8") }); order.push("program"); return "wrapper"; };
  install({ home: f.state, nodeBin: process.execPath, ghBin: process.execPath, gitBin: process.execPath, host: f.host, program, run: (bin, args) => { order.push(path.basename(bin) + " " + args[0]); return ""; } });
  expect(seen).toHaveLength(1);
  expect(seen[0].file.endsWith("com.golems.design-skill-updates.plist.candidate")).toBe(true);
  expect(seen[0].home).toBe(f.state);
  expect(seen[0].text).toMatch(new RegExp(`<key>ProgramArguments</key><array><string>${process.execPath.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}</string>`));
  expect(order.slice(0, 2)).toEqual(["program", "plutil -lint"]);
});

test("a synthetic HOME keeps the named wrapper through the default job-app route", async () => {
  const { install } = await import("../../launchd/install-design-skill-updates.mjs"), f = fixture();
  const result = install({ home: f.state, nodeBin: process.execPath, ghBin: process.execPath, gitBin: process.execPath, host: f.host, run: () => "" });
  expect(readFileSync(result.plist, "utf8")).toContain(`<string>${path.join(f.state, ".local/lib/golems/Golems Design Skill Updates")}</string>`);
});

test("failures log ERROR and propagate to the CLI's nonzero exit", async () => {
  const { update } = await import("../design-skill-updates.mjs"), f = fixture({ fail: true });
  await expect(update(f)).rejects.toThrow("simulated command failure");
  expect(readFileSync(f.logFile, "utf8")).toContain("ERROR simulated command failure");
});

test("M1 and non-MacBook hosts are refused before commands", async () => {
  const { update } = await import("../design-skill-updates.mjs");
  for (const machine of [{ platform: "darwin", machine: "MacBook Pro", chip: "Apple M1 Pro" }, { platform: "linux", machine: "server", chip: "x86" }]) {
    const f = fixture(); f.host = () => machine;
    await expect(update(f)).rejects.toThrow("MBP");
    expect(f.calls).toHaveLength(0);
  }
});

test("upstream skills-root symlinks are refused before the copier", async () => {
  const { update } = await import("../design-skill-updates.mjs"), f = fixture({ symlink: true });
  let copied = false; f.refresh = async () => { copied = true; return { changed: false }; };
  await expect(update(f)).rejects.toThrow("skills root"); expect(copied).toBe(false);
});

test("CLI exits nonzero and prints ERROR even if its state directory is unusable", () => {
  const f = fixture();
  writeFileSync(f.logFile, "not a directory");
  const r = Bun.spawnSync([process.execPath, path.resolve(import.meta.dir, "../design-skill-updates.mjs")], { env: { ...process.env, HOME: f.logFile }, stdout: "pipe", stderr: "pipe" });
  expect(r.exitCode).not.toBe(0);
  expect(r.stderr.toString()).toContain("ERROR");
});

test("installer renders daily durable MBP job and loads only its own label", async () => {
  const { install } = await import("../../launchd/install-design-skill-updates.mjs");
  const f = fixture(), calls = [];
  const result = install({ home: f.state, nodeBin: process.execPath, ghBin: process.execPath, gitBin: process.execPath, host: f.host, run: (bin, args) => { calls.push([bin, ...args]); return ""; } });
  const plist = readFileSync(result.plist, "utf8");
  expect(plist).toContain("<integer>10</integer>");
  expect(plist).toContain("<integer>43</integer>");
  expect(plist).not.toContain(".worktrees");
  expect(plist).not.toMatch(/@[A-Z_]+@/);
  expect(readFileSync(result.runner, "utf8")).toContain("export async function update");
  expect(calls.some((c) => c.includes("bootstrap"))).toBe(true);
  expect(calls.some((c) => c.includes("bootout"))).toBe(false);
});

// Stateful git/gh boundary: the real updater runs twice; no command reaches the network.
test("successive upstream revisions reuse one open PR with the newest branch pins", async () => {
  const { update } = await import("../design-skill-updates.mjs"), f = fixture({ changed: true });
  let pins = ["a".repeat(40), "b".repeat(40)], staged, remote;
  const prs = [], baseRun = f.run;
  f.run = (bin, args, cwd) => {
    if (args[0] === "rev-parse" && path.basename(cwd) !== "golems") return pins[path.basename(cwd) === "anthropic" ? 0 : 1];
    if (args[0] === "ls-remote") return remote ? `${"d".repeat(40)}\trefs/heads/${args.at(-1).replace("refs/heads/", "")}` : "";
    if (args[0] === "diff" && args.includes("--cached")) return JSON.stringify(staged) === JSON.stringify(remote) ? "" : "skills/vendor/manifest.json";
    if (args.includes("push")) { remote = [...staged]; return ""; }
    if (args[0] === "pr" && args[1] === "list") {
      const branch = args[args.indexOf("--head") + 1];
      return JSON.stringify(prs.filter((pr) => pr.branch === branch && args.includes("open")));
    }
    if (args[0] === "pr" && ["create", "edit"].includes(args[1])) {
      const title = args[args.indexOf("--title") + 1], body = readFileSync(args[args.indexOf("--body-file") + 1], "utf8");
      if (args[1] === "create") prs.push({ isCrossRepository: false, headRepositoryOwner: { login: "EtanHey" }, url: "https://github.com/EtanHey/golems/pull/123", branch: args[args.indexOf("--head") + 1], title, body });
      else Object.assign(prs[0], { title, body });
      return prs[0].url;
    }
    return baseRun(bin, args, cwd);
  };
  f.refresh = async () => { staged = [...pins]; return { changed: true }; };
  await update(f);
  pins = ["c".repeat(40), "e".repeat(40)];
  await update(f);
  expect(prs).toHaveLength(1);
  expect(prs[0].branch).toBe("auto/design-skills");
  expect(remote).toEqual(pins);
  for (const pin of pins) { expect(prs[0].body).toContain(pin); expect(prs[0].title).toContain(pin.slice(0, 12)); }
  expect((await update(f)).status).toBe("NOOP");
});


test("workflow shell reuses one PR across upstream revisions without a real git or gh call", () => {
  const f = fixture(), bin = path.join(f.state, "bin"), stateFile = path.join(f.state, "remote.json");
  mkdirSync(bin);
  const fake = `#!${process.execPath}
import { readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
const file = process.env.FAKE_REMOTE, state = JSON.parse(readFileSync(file)), args = process.argv.slice(2), tool = path.basename(process.argv[1]);
const pins = JSON.parse(process.env.FAKE_PINS);
let output = "";
if (tool === "git") {
  if (args[0] === "show") output = args.includes("--format=%P") ? "a".repeat(40) : (state.tipEmail ?? "design-skills@users.noreply.github.com") + "\\n" + (state.tipEmail ?? "design-skills@users.noreply.github.com");
  if (args.includes("rev-parse")) output = pins[args[1].endsWith("anthropic") ? 0 : 1];
  if (args[0] === "merge-base" && state.parentOnMaster === false) process.exit(1);
  if (args[0] === "diff") {
    if (!args.includes("--cached") || JSON.stringify(state.remote) !== JSON.stringify(pins)) process.exit(1);
  }
  if (args[0] === "ls-remote" && state.remote) output = "f".repeat(40) + "\\tx/refs/heads/auto/design-skills\\n" + "d".repeat(40) + "\\trefs/heads/auto/design-skills";
  if (args[0] === "push") {
    if (!args.includes("--force-with-lease=refs/heads/auto/design-skills:" + (state.remote ? "d".repeat(40) : ""))) throw Error("missing exact lease");
    state.remote = pins; state.pushes++;
  }
} else if (tool === "gh") {
  if (args[0] === "pr" && args[1] === "list") {

    const branch = args[args.indexOf("--head") + 1];
    let proposals = state.prs.filter(pr => pr.branch === branch && (!!pr.closed === args.includes("closed")));
    const query = args[args.indexOf("--jq") + 1];
    if (query.includes('.isCrossRepository == false') && query.includes('.headRepositoryOwner.login == "EtanHey"')) proposals = proposals.filter(pr => !pr.isCrossRepository && pr.headRepositoryOwner.login === "EtanHey");
    output = args.includes("open") ? (proposals[0]?.number ?? "") : proposals.filter(pr => pr.mergedAt === null).map(pr => pr.body).join("\\n");
  }
  if (args[0] === "pr" && ["create", "edit"].includes(args[1])) {
    const title = args[args.indexOf("--title") + 1], body = readFileSync(args[args.indexOf("--body-file") + 1], "utf8");
    if (args[1] === "create") state.prs.push({ branch: args[args.indexOf("--head") + 1], number: state.prs.length + 123, isCrossRepository: false, headRepositoryOwner: { login: "EtanHey" }, mergedAt: null });
    const proposal = args[1] === "create" ? state.prs.at(-1) : state.prs.find(pr => String(pr.number) === args[2]);
    Object.assign(proposal, { title, body });
  }
} else if (tool !== "node") throw Error("unexpected tool");
writeFileSync(file, JSON.stringify(state));
console.log(output);
`;
  for (const tool of ["git", "gh", "node"]) writeFileSync(path.join(bin, tool), fake, { mode: 0o755 });
  writeFileSync(stateFile, JSON.stringify({ prs: [{ branch: "auto/design-skills", number: 999, isCrossRepository: true, headRepositoryOwner: { login: "attacker" } }], pushes: 0 }));
  const workflow = readFileSync(path.resolve(import.meta.dir, "../../.github/workflows/design-skill-updates.yml"), "utf8");
  const shell = workflow.split("        run: |\n").at(-1).split("\n").map(line => line.replace(/^          /, "")).join("\n");
  let pins = ["a".repeat(40), "b".repeat(40)];
  const run = (exit = 0) => {
    const r = Bun.spawnSync(["/bin/bash", "-c", shell], { cwd: f.state, env: { ...process.env, PATH: `${bin}:/usr/bin:/bin`, FAKE_REMOTE: stateFile, FAKE_PINS: JSON.stringify(pins) }, stdout: "pipe", stderr: "pipe" });
    expect(r.stderr.toString()).toBe(""); expect(r.exitCode).toBe(exit);
    return r.stdout.toString();
  };
  run(); pins = ["c".repeat(40), "e".repeat(40)]; run(); run();
  const result = JSON.parse(readFileSync(stateFile));
  expect(result.prs).toHaveLength(2); expect(result.prs[1].branch).toBe("auto/design-skills");
  expect(result.prs[0].body).toBeUndefined();
  expect(result.remote).toEqual(pins); expect(result.pushes).toBe(2);
  for (const pin of pins) { expect(result.prs[1].body).toContain(pin); expect(result.prs[1].title).toContain(pin.slice(0, 12)); }
  expect(result.prs[1].body).toContain("Never merge automatically");
  expect(workflow).toContain("--label size:L");
  result.prs[1].closed = true;
  writeFileSync(stateFile, JSON.stringify(result));
  expect(run()).toContain("NOOP rejected pair, not reopening");
  expect(JSON.parse(readFileSync(stateFile)).prs).toHaveLength(2);
  pins = ["f".repeat(40), "1".repeat(40)];
  expect(run()).toContain("PR_OPENED");
  const newer = JSON.parse(readFileSync(stateFile)); expect(newer.prs).toHaveLength(3);
  newer.tipEmail = "human@example.test";
  writeFileSync(stateFile, JSON.stringify(newer));
  pins = ["2".repeat(40), "3".repeat(40)];
  expect(run(1)).toContain("REFUSED replacing bot branch");
  expect(JSON.parse(readFileSync(stateFile)).pushes).toBe(newer.pushes);
  newer.tipEmail = "design-skills@users.noreply.github.com"; newer.parentOnMaster = false;
  writeFileSync(stateFile, JSON.stringify(newer));
  expect(run(1)).toContain("parent is not on master");
  expect(JSON.parse(readFileSync(stateFile)).pushes).toBe(newer.pushes);
});

function reviewedFixture() {
  const f = fixture({ changed: true }), fallback = f.run;
  f.prs = []; f.pins = ["a".repeat(40), "b".repeat(40)]; f.remote = false;
  f.tipEmail = "design-skills@users.noreply.github.com"; f.parentOnMaster = true;
  f.writes = [];
  f.run = (bin, args, cwd) => {
    if (args[0] === "rev-parse" && path.basename(cwd) !== "golems") return f.pins[path.basename(cwd) === "anthropic" ? 0 : 1];
    if (args[0] === "ls-remote") return f.remote ? `${"f".repeat(40)}\tx/refs/heads/auto/design-skills\n${"d".repeat(40)}\trefs/heads/auto/design-skills` : "";
    if (args[0] === "show") return `${f.tipEmail}\n${f.tipEmail}\n${"a".repeat(40)}`;
    if (args[0] === "merge-base" && !f.parentOnMaster) throw Error("parent not on master");
    if (args[0] === "pr" && args[1] === "list") return JSON.stringify(f.prs.filter(pr => pr.state === args[args.indexOf("--state") + 1]));
    if (args.includes("push")) { f.writes.push("push"); f.remote = true; return ""; }
    if (args[0] === "pr" && args[1] === "edit") { f.writes.push("edit"); return ""; }
    if (args[0] === "pr" && args[1] === "create") {
      f.writes.push("create");
      f.prs.push({ isCrossRepository: false, headRepositoryOwner: { login: "EtanHey" }, url: "https://github.com/EtanHey/golems/pull/123", state: "open", isCrossRepository: false, headRepositoryOwner: { login: "EtanHey" }, mergedAt: null, body: readFileSync(args[args.indexOf("--body-file") + 1], "utf8") });
      return f.prs.at(-1).url;
    }
    return fallback(bin, args, cwd);
  };
  return f;
}

test("review R1: fork proposal neither gets edited nor suppresses a real proposal", async () => {
  const { update } = await import("../design-skill-updates.mjs");
  for (const same of [false, true]) {
    const f = reviewedFixture();
    f.prs.push({ state: "open", url: "https://github.com/EtanHey/golems/pull/999", isCrossRepository: true, headRepositoryOwner: { login: "attacker" } });
    if (same) {
      f.remote = true; const run = f.run;
      f.run = (bin, args, cwd) => args[0] === "diff" && args.includes("--cached") ? "" : run(bin, args, cwd);
    }
    expect((await update(f)).status).toBe("PR_OPENED");
    expect(f.writes).toContain("create"); expect(f.writes).not.toContain("edit");
  }
});

test("review R2: closing an unmerged pair suppresses it but permits a newer pair", async () => {
  const { update } = await import("../design-skill-updates.mjs"), f = reviewedFixture();
  await update(f); f.prs[0].state = "closed"; f.writes.length = 0;
  expect((await update(f)).status).toBe("NOOP");
  expect(f.writes).toEqual([]);
  expect(readFileSync(f.logFile, "utf8")).toContain("rejected pair, not reopening");
  f.pins = ["c".repeat(40), "e".repeat(40)];
  expect((await update(f)).status).toBe("PR_OPENED");
  expect(f.writes.filter(w => w === "create")).toHaveLength(1);
});

test("review R3: refuse human tips or a bot tip whose parent is not on master", async () => {
  const { update } = await import("../design-skill-updates.mjs");
  for (const human of [true, false]) {
    const f = reviewedFixture(); f.remote = true;
    if (human) f.tipEmail = "maintainer@example.test"; else f.parentOnMaster = false;
    await expect(update(f)).rejects.toThrow();
    expect(f.writes).toEqual([]);
    expect(readFileSync(f.logFile, "utf8")).toContain("REFUSED");
  }
});
