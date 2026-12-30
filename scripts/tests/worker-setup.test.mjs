// Runs the real command on invented files: two invented homes, a fake ssh that runs the
// remote command in the second one, and invented codex/claude binaries.
import { afterAll, beforeEach, expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmdirSync, rmSync, statSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";

import { nodePath, realNode } from "./lib/node-home.mjs";

const root = resolve(import.meta.dir, "../..");
const scratchRoot = join(root, "docs.local/worker-setup");
mkdirSync(scratchRoot, { recursive: true });
const scratches = [];
afterAll(() => scratches.forEach((dir) => rmSync(dir, { recursive: true, force: true })));

const KEY = "INVENTED_KEY_4242";
const OFF = "-c plugins._default.enabled=true -c plugins.'computer-use@openai-bundled'.enabled=false -c mcp_servers.node_repl.enabled=false";
const TOML = `
model = "${KEY}"
[mcp_servers.brainlayer]
command = "x"
[mcp_servers.brainlayer.env]
TOKEN = "${KEY}"
[mcp_servers.node_repl]
args = ["${KEY}"]
[mcp_servers.old]
enabled = false
[plugins."computer-use@openai-bundled"]
enabled = true
`;
const TABLE = "create table orchestration_v2_projection_threads (thread_id text, provider_instance_id text, created_at text, payload_json text)";
const settings = (launchArgs = OFF, extra = {}) => JSON.stringify({
  token: KEY,
  providerInstances: {
    codex: { driver: "codex", config: { apiKey: KEY } },
    "codex-worker": { driver: "codex", config: { launchArgs: `-c x.token=${KEY} ${launchArgs}` }, ...extra },
  },
});

let f;
const put = (home, file, text, mode) => {
  mkdirSync(dirname(join(f[home], file)), { recursive: true });
  writeFileSync(join(f[home], file), text, { mode });
};
const both = (file, text, mode) => { put("m1", file, text, mode); put("m4", file, text, mode); };
const sql = (home, statement) => {
  const result = spawnSync("sqlite3", [join(f[home], ".t3/userdata/statev2.sqlite")], { input: statement, encoding: "utf8" });
  expect(result.status, result.stderr).toBe(0);
};
const thread = (home, payload, { instance = "codex", hoursAgo = 1, times = 1 } = {}) => {
  const at = new Date(Date.now() - hoursAgo * 3_600_000).toISOString();
  sql(home, `insert into orchestration_v2_projection_threads values ('t','${instance}','${at}','${JSON.stringify({ title: KEY, ...payload })}');`.repeat(times));
};
const child = (parentThreadId) => ({ lineage: { parentThreadId, relationshipToParent: "subagent" } });
const fakeSsh = (body) => put("m1", "bin/ssh", `#!/bin/sh\n${body}\n`, 0o755);

beforeEach(() => {
  const dir = mkdtempSync(join(scratchRoot, "test-"));
  scratches.push(dir);
  f = { dir, m1: join(dir, "m1"), m4: join(dir, "m4"), inbox: join(dir, "inbox.md"), state: join(dir, "m1/.golems/worker-setup/state.json"), seen: "" };
  both(".t3/userdata/settings.json", settings());
  both(".codex/config.toml", TOML);
  both(".local/bin/codex", "#!/bin/sh\necho codex-cli 1.2.3\n", 0o755);
  both(".local/bin/claude", "#!/bin/sh\necho 4.5.6\n", 0o755);
  for (const home of ["m1", "m4"]) sql(home, TABLE);
  fakeSsh(`for last; do :; done\nHOME='${f.m4}' exec /bin/sh -c "$last"`);
  put("m1", ".golems/worker-setup/config.json", JSON.stringify({ macs: ["m1", "m4"], inbox: f.inbox }));
});

const lines = () => (existsSync(f.inbox) ? readFileSync(f.inbox, "utf8").split("\n").filter(Boolean) : []);
// daily: the local time the command sees, with --daily.
function run({ status = 0, daily, script = join(root, "scripts/sync/worker-setup.mjs") } = {}) {
  const before = lines().length;
  const clock = join(f.dir, "clock.cjs");
  if (daily) writeFileSync(clock, `const at = new Date("${daily}").getTime(); globalThis.Date = class extends Date { constructor(...a) { super(...(a.length ? a : [at])); } };`);
  const args = daily ? ["--require", clock, script, "--daily"] : [script];
  const result = spawnSync(realNode, args, { env: { PATH: `${f.m1}/bin:${nodePath}`, HOME: f.m1 }, encoding: "utf8", timeout: 50_000 });
  expect(result.status, result.stderr).toBe(status);
  f.seen += result.stdout + result.stderr;
  for (const file of [f.inbox, f.state]) if (statSync(file, { throwIfNoEntry: false })?.isFile()) f.seen += readFileSync(file, "utf8");
  // Every run of every case: the key planted in each file must not come out anywhere.
  expect(f.seen).not.toContain(KEY);
  return lines().slice(before);
}
const only = (added) => { expect(added).toHaveLength(1); return added[0]; };
const LONG = 60_000;

test("a good setup writes no line, on the first day or later", () => {
  expect(run()).toEqual([]);
  expect(run()).toEqual([]);
  expect(existsSync(f.inbox)).toBe(false);
}, LONG);

test("a new tool server or plugin gives one line, then silence, then one line when it is good again", () => {
  run();
  both(".codex/config.toml", `${TOML}\n[mcp_servers.shiny]\ncommand = "${KEY}"\n[plugins."new@shop"]\n`);
  const line = only(run());
  expect(line).toStartWith("### @worker-setup → @orc — ");
  for (const mac of ["m1", "m4"]) for (const name of ["mcp_servers.shiny", "plugins.new@shop"]) {
    expect(line).toContain(`${mac}: workers load ${name}, not on the allow list`);
  }
  expect(line).not.toContain("brainlayer");
  expect(run()).toEqual([]);
  both(".codex/config.toml", TOML);
  expect(only(run())).toContain("good again");
  expect(run()).toEqual([]);
}, LONG);

test("a leave-out entry that disappears names the tool", () => {
  both(".t3/userdata/settings.json", settings(OFF.replace(/ -c mcp_servers\S+/, "")));
  const line = only(run());
  expect(line).toContain("workers load mcp_servers.node_repl");
  expect(line).not.toContain("computer-use");
}, LONG);

test("a server that only launchArgs adds is seen", () => {
  both(".t3/userdata/settings.json", settings(`${OFF} -c mcp_servers.extra.command=y`));
  expect(only(run())).toContain("workers load mcp_servers.extra");
}, LONG);

test("two Macs that differ are named by path, and a further difference is a new line", () => {
  put("m4", ".t3/userdata/settings.json", settings(`${OFF} -c a.b=1`));
  put("m4", ".local/bin/claude", "#!/bin/sh\necho 4.5.7\n", 0o755);
  const line = only(run());
  expect(line).toContain("the Macs differ: providerInstances.codex-worker.config.launchArgs m1: string #");
  expect(line).toContain("the Macs differ: version ~/.local/bin/claude m1: 4.5.6 m4: 4.5.7");
  expect(run()).toEqual([]);
  put("m4", ".t3/userdata/settings.json", settings(`${OFF} -c a.b=2`));
  only(run());
}, LONG);

test("another Mac that does not answer is unknown once, and the next good day works by itself", () => {
  run();
  const good = readFileSync(join(f.m1, "bin/ssh"), "utf8");
  fakeSsh(`echo ${KEY} >&2; exit 255`);
  expect(only(run())).toContain("m4: unknown, it does not answer");
  expect(run()).toEqual([]);
  put("m1", "bin/ssh", good, 0o755);
  expect(only(run())).toContain("good again");
}, LONG);

test("whatever cannot be read or understood is unknown, never good", () => {
  const cases = [
    [".t3/userdata/settings.json", `{"token": "${KEY}"`, "T3 settings cannot be read"],
    [".t3/userdata/settings.json", `{"token": "${KEY}"}`, "T3 settings have an unexpected shape"],
    [".codex/config.toml", `token = "${KEY}`, "codex-worker's setup cannot be read"],
    [".codex/config.toml", `[mcp_servers.a]\nenabled = "${KEY}"`, "an enabled value under mcp_servers"],
    [".t3/userdata/settings.json", settings(`${OFF} --profile ${KEY}`), "launchArgs has a part this check does not know"],
    [".t3/userdata/settings.json", settings(OFF, { environment: [{ name: "CODEX_HOME", value: KEY }] }), "does not use the shared Codex home"],
    [".local/bin/codex", `#!/bin/sh\necho ${KEY}; exit 3\n`, "the version of ~/.local/bin/codex cannot be read"],
    [".t3/userdata/statev2.sqlite", KEY, "the thread list cannot be read"],
  ];
  for (const [file, text, reason] of cases) {
    const good = readFileSync(join(f.m1, file));
    put("m1", file, text);
    const line = only(run());
    expect(line).toContain("m1: unknown, ");
    expect(line).toContain(reason);
    put("m1", file, good);
  }
}, LONG);

test("full-setup workers are counted per lead on both Macs, and alone make a line only above the limit", () => {
  thread("m1", child("lead-a"), { times: 6 });
  thread("m1", child("lead-a"), { hoursAgo: 30 });
  thread("m1", child("lead-a"), { instance: "codex-worker" });
  thread("m1", { lineage: { parentThreadId: "lead-a", relationshipToParent: "fork" } });
  thread("m4", { lineage: {}, delegatedFrom: { environmentId: "e", threadId: "lead-b" } }, { times: 3 });
  thread("m4", { lineage: { relationshipToParent: "subagent" } });
  expect(run()).toEqual([]);
  expect(f.seen).toContain("full-setup workers in 24 hours: 10 (m1 6, lead-a: 6; m4 4, lead-b: 3, lead unknown: 1)");
  thread("m1", child("lead-c"));
  expect(only(run())).toContain("nothing new, 0 open | full-setup workers in 24 hours: 11");
}, LONG);

test("a start in the future is not counted", () => {
  thread("m1", child("lead-a"));
  thread("m1", child("lead-a"), { hoursAgo: -2, times: 11 });
  expect(run()).toEqual([]);
  expect(f.seen).toContain("full-setup workers in 24 hours: 1 (m1 1, lead-a: 1; m4 0)");
}, LONG);

test("a broken start time counts as unknown only on a worker that would be counted", () => {
  const broken = (instance) => sql("m1", `insert into orchestration_v2_projection_threads values ('t','${instance}','${KEY}','${JSON.stringify(child("lead-a"))}');`);
  broken("claudeAgent");
  expect(run()).toEqual([]);
  broken("codex");
  expect(only(run())).toContain("m1: unknown, the thread list has a start time this check cannot read");
}, LONG);

test("with one Mac's count unknown the total is a lower limit", () => {
  thread("m1", child("lead-a"), { times: 2 });
  put("m4", ".t3/userdata/statev2.sqlite", KEY);
  expect(only(run())).toContain("full-setup workers in 24 hours: at least 2 (m1 2, lead-a: 2; m4 unknown)");
}, LONG);

test("a reader that fails is not believed, whatever it printed", () => {
  fakeSsh(`for last; do :; done\nHOME='${f.m4}' /bin/sh -c "$last"; exit 1`);
  expect(only(run())).toContain("m4: unknown, its reader failed");
}, LONG);

test("of a version banner only the number is kept, and no number is unknown", () => {
  put("m1", ".local/bin/claude", `#!/bin/sh\necho 'Claude 64-bit 7example 4.5.6-beta.1+b2 ${KEY}'\n`, 0o755);
  expect(only(run())).toContain("version ~/.local/bin/claude m1: 4.5.6-beta.1+b2 m4: 4.5.6");
  put("m1", ".local/bin/claude", "#!/bin/sh\necho none\n", 0o755);
  expect(only(run())).toContain("m1: unknown, the version of ~/.local/bin/claude cannot be read");
}, LONG);

test("when nothing on either Mac can be read, nothing is saved and the next call tries again", () => {
  const ssh = readFileSync(join(f.m1, "bin/ssh"), "utf8");
  const files = [".t3/userdata/settings.json", ".t3/userdata/statev2.sqlite", ".local/bin/codex", ".local/bin/claude"];
  const good = files.map((file) => readFileSync(join(f.m1, file)));
  files.forEach((file) => put("m1", file, KEY));
  fakeSsh("exit 255");
  expect(run({ daily: "2026-12-29T07:00", status: 2 })).toEqual([]);
  expect(existsSync(f.state)).toBe(false);
  files.forEach((file, i) => put("m1", file, good[i]));
  put("m1", "bin/ssh", ssh);
  both(".codex/config.toml", `${TOML}\n[mcp_servers.shiny]\n`);
  expect(only(run({ daily: "2026-12-29T07:15" }))).toContain("shiny");
}, LONG);

test("a state that cannot be read or replaced stops the run before the line", () => {
  both(".codex/config.toml", `${TOML}\n[mcp_servers.shiny]\n`);
  mkdirSync(f.state);
  expect(run({ daily: "2026-12-29T06:00" })).toEqual([]);
  expect(run({ status: 2 })).toEqual([]);
  rmdirSync(f.state);
  expect(only(run())).toContain("shiny");
}, LONG);

test("after a kill between line and state the next run compares with the result before it", () => {
  both(".codex/config.toml", `${TOML}\n[mcp_servers.shiny]\n`);
  // The rename that would publish the state never happens, which is what a kill there leaves behind.
  const preload = join(f.dir, "kill.cjs");
  writeFileSync(preload, "const fs = require('node:fs'); fs.renameSync = () => process.kill(process.pid, 'SIGKILL'); require('node:module').syncBuiltinESMExports();");
  const killed = spawnSync(realNode, ["--require", preload, join(root, "scripts/sync/worker-setup.mjs")],
    { env: { PATH: `${f.m1}/bin:${nodePath}`, HOME: f.m1 }, encoding: "utf8", timeout: 50_000 });
  expect(killed.signal).toBe("SIGKILL");
  expect(existsSync(f.state)).toBe(false);
  expect(only(lines())).toContain("shiny");
  expect(only(run())).toContain("shiny");
  expect(run()).toEqual([]);
}, LONG);

test("a line that could not be written comes the next day; half a line and a broken state do no harm", () => {
  both(".codex/config.toml", `${TOML}\n[mcp_servers.shiny]\n`);
  mkdirSync(f.inbox);
  const result = spawnSync(realNode, [join(root, "scripts/sync/worker-setup.mjs")],
    { env: { PATH: `${f.m1}/bin:${nodePath}`, HOME: f.m1 }, encoding: "utf8", timeout: 50_000 });
  expect(result.status).toBe(2);
  expect(existsSync(f.state)).toBe(false);
  rmdirSync(f.inbox);
  writeFileSync(f.inbox, "### half a li");
  expect(run()).toHaveLength(1);
  expect(lines()[0]).toBe("### half a li");
  both(".codex/config.toml", TOML);
  writeFileSync(f.state, "[");
  expect(only(run())).toContain("good again");
  expect(run()).toEqual([]);
}, LONG);

test("a missing or wrong config stops the run without a line and without its contents", () => {
  for (const bad of [`{"inbox": "${KEY}`, JSON.stringify({ macs: ["m1", "-oProxyCommand=x"], inbox: f.inbox }), JSON.stringify({ macs: ["m1", "m4"] })]) {
    put("m1", ".golems/worker-setup/config.json", bad);
    expect(run({ status: 2 })).toEqual([]);
  }
}, LONG);

test("without the allow-list part a new tool server would pass unseen", () => {
  const copy = join(f.dir, "copy");
  for (const file of ["scripts/sync/worker-setup.mjs", "scripts/sync/worker-setup-read.py", "scripts/sync/t3-provider-parity-lib.mjs", "standards/worker-setup.json"]) {
    mkdirSync(dirname(join(copy, file)), { recursive: true });
    copyFileSync(join(root, file), join(copy, file));
  }
  const script = join(copy, "scripts/sync/worker-setup.mjs");
  const text = readFileSync(script, "utf8");
  const without = text.replace(/, \.\.\.macs\.flatMap\(\(mac, i\) => notAllowed\(.*\)\)\);/, ");");
  expect(without).not.toBe(text);
  both(".codex/config.toml", `${TOML}\n[mcp_servers.shiny]\n`);
  writeFileSync(script, without);
  expect(run({ script })).toEqual([]);
  writeFileSync(script, text);
  expect(only(run({ script }))).toContain("shiny");
}, LONG);

test("--daily checks once a day from 06:40, and a run without it is not held back", () => {
  const shiny = `${TOML}\n[mcp_servers.shiny]\n`;
  both(".codex/config.toml", shiny);
  expect(run({ daily: "2026-12-29T06:39" })).toEqual([]);
  expect(existsSync(f.state)).toBe(false);
  expect(only(run({ daily: "2026-12-29T06:40" }))).toContain("shiny");
  both(".codex/config.toml", TOML);
  expect(run({ daily: "2026-12-29T23:59" })).toEqual([]);
  expect(run({ daily: "2026-12-30T00:10" })).toEqual([]);
  expect(only(run({ daily: "2026-12-30T09:00" }))).toContain("good again");
  // A day without news counts too: what appears after it waits for the next day.
  expect(run({ daily: "2026-12-31T07:00" })).toEqual([]);
  both(".codex/config.toml", shiny);
  expect(run({ daily: "2026-12-31T07:15" })).toEqual([]);
  expect(only(run())).toContain("shiny");
}, LONG);

test("--daily tries again after a run that could not check, and is quiet without a config", () => {
  const file = join(f.m1, ".golems/worker-setup/config.json");
  const good = readFileSync(file);
  both(".codex/config.toml", `${TOML}\n[mcp_servers.shiny]\n`);
  writeFileSync(file, "{");
  expect(run({ daily: "2026-12-29T07:00", status: 2 })).toEqual([]);
  rmSync(file);
  f.seen = "";
  expect(run({ daily: "2026-12-29T07:15" })).toEqual([]);
  expect(f.seen).toBe("");
  expect(run({ status: 2 })).toEqual([]);
  writeFileSync(file, good);
  expect(only(run({ daily: "2026-12-29T07:30" }))).toContain("shiny");
}, LONG);
