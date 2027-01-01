import { nodePath } from './lib/node-home.mjs';
import { afterEach, expect, test } from "bun:test";
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync, rmSync, symlinkSync, readdirSync, statSync, realpathSync } from "node:fs";
import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { planCodexHooks, applyCodexHooks, codexStatus, codexCommand, codexHookHash, logCodexPlan } from "../hooks/codex-hooks-install.mjs";
import { checkReleaseHooks } from "../hooks/release-self-check.mjs";

const scratchRoot = path.resolve(import.meta.dir, "../../docs.local/codex-hooks-port");
mkdirSync(scratchRoot, { recursive: true });
const dirs = [];
afterEach(() => dirs.splice(0).forEach(d => rmSync(d, { recursive: true, force: true })));
function fixture() {
  const root = mkdtempSync(path.join(scratchRoot, "installer-")); dirs.push(root);
  const codexHome = path.join(root, "home/.codex"); mkdirSync(codexHome, { recursive: true });
  const live = path.join(root, "repo/.worktrees/hooks-live"); mkdirSync(path.join(live, "scripts/hooks"), { recursive: true });
  writeFileSync(path.join(live, "scripts/hooks/codex-policy-hook.py"), "print('{}')");
  writeFileSync(path.join(live, "scripts/hooks/codex-gate.sh"), readFileSync(path.resolve(import.meta.dir, "../hooks/codex-gate.sh")));
  const entries = ["tmp-block", "git-guardian"].map(gate => ({ gate, source: "scripts/hooks/codex-policy-hook.py", matcher: "^(Bash|apply_patch)$", timeout: 10 }));
  const manifest = { codex_hosts: { mbp: entries, m1: entries } };
  writeFileSync(path.join(codexHome, "config.toml"), '# keep this comment\nmodel = "' + target + '"\n');
  return { root, codexHome, live, manifest, host: "mbp" };
}

const repo = path.resolve(import.meta.dir, "../..");
const target = JSON.parse(readFileSync(path.join(repo, "standards/model-roles.json"))).roles["codex.implement"].model;
const scrub = "shell_environment_policy.ignore_default_excludes = false\r\n";

test("default model preserves approvals and profile bytes", () => {
  const f = fixture(), at = path.join(f.codexHome, "config.toml");
  const before = scrub + 'notes = """é\r\nmodel = "old"\r\n"""\r\n  model \t= \'stale\' # keep\r\n'
    + 'model_reasoning_effort = "low"\r\n[profiles.other]\r\nmodel = "other"\r\n'
    + '[hooks.state."fixture"]\r\nenabled = true # keep\r\ntrusted_hash = "unchanged"';
  writeFileSync(at, before);
  const plan = planCodexHooks(f), lines = [], log = console.log;
  try { console.log = line => lines.push(line); logCodexPlan(plan); codexStatus(plan); }
  finally { console.log = log; }
  expect(lines.join("\n")).toContain("would set");
  expect(lines.join("\n")).toContain("model=drifted");
  expect(readFileSync(at, "utf8")).toBe(before);
  applyCodexHooks(plan);
  expect(readFileSync(at, "utf8")).toBe(before.replace("stale", target));
  const next = planCodexHooks(f), inode = statSync(at).ino;
  expect(next.model).toBe("ok");
  expect(next.configNext).toBe(before.replace("stale", target));
  applyCodexHooks(next);
  expect(statSync(at).ino).toBe(inode);
});

test("default model skips absent and unsafe keys", () => {
  const f = fixture(), at = path.join(f.codexHome, "config.toml");
  const absent = planCodexHooks({ ...f, codexHome: path.join(f.root, "absent") });
  expect(absent.model).toBe("no file");
  expect(absent.configNext).not.toContain("model");
  for (const extra of ["", '[profiles.other]\nmodel = "other"', "model = 42"]) {
    writeFileSync(at, scrub + extra);
    const plan = planCodexHooks(f);
    expect(plan.configNext).toBe(scrub + extra);
    expect(plan.model).toBe(extra === "model = 42" ? "unsafe" : "no top-level key");
  }
  writeFileSync(at, Buffer.from([255]));
  expect(() => planCodexHooks(f)).toThrow("UTF-8");
  expect(readFileSync(at)).toEqual(Buffer.from([255]));
});

test("Firecrawl migrates the M1 firecrawl table with an absolute command", () => {
  const f = { ...fixture(), firecrawl: true };
  const config = path.join(f.codexHome, "config.toml");
  const header = '[mcp_servers.firecrawl] # retain\n';
  const old = 'command = "/synthetic/.cargo/bin/firecrawl-local"\nargs = ["mcp", "--public-only"]\n';
  writeFileSync(config, header + old);
  const plan = planCodexHooks(f);
  const parsed = Bun.TOML.parse(plan.configNext);
  expect({ state: plan.firecrawl, servers: Object.keys(parsed.mcp_servers) })
    .toEqual({ state: "stdio", servers: ["firecrawl"] });
  applyCodexHooks(plan);
  expect(readFileSync(config, "utf8")).toBe(header + 'url = "http://127.0.0.1:3913/mcp"\n'
    + '\n[shell_environment_policy]\nignore_default_excludes = false\n');
});

test("Firecrawl migration replaces stdio with the shared URL and preserves adjacent bytes", () => {
  const f = { ...fixture(), firecrawl: true };
  const config = path.join(f.codexHome, "config.toml");
  const header = '[mcp_servers.firecrawl-local]\r\n';
  const old = 'command = "/synthetic/.cargo/bin/firecrawl-local"\r\nargs = ["mcp", "--public-only"]\r\n';
  const tail = '\r\n# owner comment\r\n[mcp_servers.other]\r\ncommand = "other"\r\n';
  const policy = 'shell_environment_policy.ignore_default_excludes = false\r\n';
  writeFileSync(config, policy + header + old + tail);
  const plan = planCodexHooks(f);
  expect(plan.firecrawl).toBe("stdio");
  applyCodexHooks(plan);
  expect(readFileSync(config, "utf8")).toBe(policy + '[mcp_servers.firecrawl]\r\n' + 'url = "http://127.0.0.1:3913/mcp"\r\n' + tail);
  const next = planCodexHooks(f);
  expect(next.firecrawl).toBe("ok");
  expect(next.configNext).toBe(next.configOld);
});

test("Firecrawl migration refuses an unfamiliar entry before writing", () => {
  const f = { ...fixture(), firecrawl: true };
  const config = path.join(f.codexHome, "config.toml");
  const old = '[mcp_servers.firecrawl-local]\ncommand = "other"\nargs = ["mcp", "--public-only"]\n';
  writeFileSync(config, old);
  const plan = planCodexHooks(f);
  expect(plan.firecrawl).toBe("conflict");
  expect(() => applyCodexHooks(plan)).toThrow("Firecrawl");
  expect(readFileSync(config, "utf8")).toBe(old);
});

test("Firecrawl migration refuses both names together, even if the canonical URL is ready", () => {
  const f = { ...fixture(), firecrawl: true };
  const config = path.join(f.codexHome, "config.toml");
  const old = '[mcp_servers.firecrawl]\nurl = "http://127.0.0.1:3913/mcp"\n'
    + '[mcp_servers.firecrawl-local]\ncommand = "firecrawl-local"\nargs = ["mcp", "--public-only"]\n';
  writeFileSync(config, old);
  const plan = planCodexHooks(f);
  expect(plan.firecrawl).toBe("conflict");
  expect(() => applyCodexHooks(plan)).toThrow("Firecrawl");
  expect(readFileSync(config, "utf8")).toBe(old);
});

test("Firecrawl adds the shared URL and env-scrub when there was no stdio entry", () => {
  const f = { ...fixture(), firecrawl: true };
  const config = path.join(f.codexHome, "config.toml");
  const old = '[mcp_servers.other]\ncommand = "synthetic"\n';
  writeFileSync(config, old);
  const plan = planCodexHooks(f);
  expect(plan.firecrawl).toBe("missing");
  applyCodexHooks(plan);
  expect(readFileSync(config, "utf8")).toBe(old
    + '\n[shell_environment_policy]\nignore_default_excludes = false\n'
    + '\n[mcp_servers.firecrawl]\nurl = "http://127.0.0.1:3913/mcp"\n');
});

test("env-scrub adds the base policy key, preserves existing settings and is idempotent", () => {
  const f = fixture();
  const config = path.join(f.codexHome, "config.toml");
  const original = '# keep this comment\r\n[ "shell_environment_policy" ] # owner\r\ninherit = "core"\r\nexclude = ["SYNTHETIC_PAT"]\r\n[features]\r\nhooks = true\r\n';
  writeFileSync(config, original);
  applyCodexHooks(planCodexHooks(f));
  const installed = readFileSync(config, "utf8");
  expect(installed).toBe(original.replace('inherit = "core"', 'ignore_default_excludes = false\r\ninherit = "core"'));
  applyCodexHooks(planCodexHooks(f));
  expect(readFileSync(config, "utf8")).toBe(installed);
});

test("env-scrub reports missing, overridden and ok; an explicit true refuses writes", () => {
  const f = fixture();
  const config = path.join(f.codexHome, "config.toml");
  const messages = [];
  const log = console.log;
  try {
    console.log = message => messages.push(message);
    for (const [input, state] of [
      ["", "missing"],
      ["shell_environment_policy.ignore_default_excludes = true\n", "overridden"],
      ["shell_environment_policy = { ignore_default_excludes = false }\n", "ok"],
    ]) {
      writeFileSync(config, input);
      const plan = planCodexHooks(f);
      codexStatus(plan);
      expect(messages).toContain(`codex env-scrub=${state}`);
      if (state === "overridden") {
        expect(() => applyCodexHooks(plan)).toThrow("shell_environment_policy.ignore_default_excludes = true");
        expect(readdirSync(f.codexHome)).toEqual(["config.toml"]);
        expect(readFileSync(config, "utf8")).toBe(input);
      }
    }
  } finally { console.log = log; }
});

const realManifest = JSON.parse(readFileSync(path.join(repo, "scripts/hooks/manifest.json"), "utf8"));
const EVENTS = { pre_tool_use: "PreToolUse", post_tool_use: "PostToolUse", permission_request: "PermissionRequest" };
// The approval /hooks stores for the entry now at that position.
function approval(at, event, index) {
  const group = JSON.parse(readFileSync(at, "utf8")).hooks[EVENTS[event]][index];
  return `[hooks.state.${JSON.stringify(`${at}:${event}:${index}:0`)}]\ntrusted_hash = ${JSON.stringify(codexHookHash(EVENTS[event], group.matcher, group.hooks[0]))}\n`;
}
for (const host of Object.keys(realManifest.codex_hosts)) {
  test(`real hook manifest plans every Codex gate for ${host} without writes`, () => {
    const f = fixture();
    const config = readFileSync(path.join(f.codexHome, "config.toml"));
    const plan = planCodexHooks({ ...f, host, manifest: realManifest, live: repo });
    expect(plan.source).toBe(true);
    const hooks = JSON.parse(plan.next).hooks;
    const groups = realManifest.codex_hosts[host].map(e => hooks[e.event ?? "PreToolUse"].find(g =>
      g.hooks[0].command.includes(`'${e.gate}'`)));
    expect(groups.length).toBe(realManifest.codex_hosts[host].length);
    const names = {
      "tmp-block": "golems tmp-block: keeps work out of /tmp",
      "git-guardian": "golems git-guardian: stops destructive git commands",
      "human-confirm": "golems human-confirm: Etan approves actions that can't be undone",
      "heredoc-guard": "golems heredoc-guard: stops hidden commands in here-documents",
      "m1-window-gate": "golems m1-window-gate: waits while the M1 is installing",
      "secret-read-guard": "golems secret-read-guard: stops commands that would print a secret",
      "secret-result-guard": "golems secret-read-guard: warns about key-shaped MCP results",
      "merge-gate": "golems merge-gate: a merge into the default branch needs a fresh preflight",
    };
    expect(groups.map(g => g.hooks[0].statusMessage)).toEqual(realManifest.codex_hosts[host].map(e => names[e.gate]));
    expect(groups.map(g => g.matcher)).toEqual(realManifest.codex_hosts[host].map(e => e.matcher));
    expect(gatesIn(plan)).toContain("heredoc-guard");
    expect(gatesIn(plan)).toContain("secret-read-guard");
    expect(hooks.PostToolUse).toHaveLength(1);
    expect(hooks.PostToolUse[0].matcher).toBe("mcp__.*");
    expect(hooks.PreToolUse.every(g => !g.hooks[0].command.includes("'secret-result-guard'"))).toBe(true);
    expect(readFileSync(path.join(f.codexHome, "config.toml"))).toEqual(config);
    expect(readdirSync(f.codexHome)).toEqual(["config.toml"]);
  });
}

test("Codex matcher validation requires the standard matcher for every gate", () => {
  const f = fixture();
  for (const gate of ["heredoc-guard", "tmp-block"]) {
    const manifest = structuredClone(realManifest);
    manifest.codex_hosts.mbp.find(e => e.gate === gate).matcher = "^Bash$";
    expect(() => planCodexHooks({ ...f, manifest })).toThrow("Invalid Codex policy entry");
  }
});

// Native trust is keyed by position and hashed over each definition. These are the entries the
// owner approved before merge-gate: any edit or reorder of them throws those approvals away.
const APPROVED = { client: "ff7e825bcd2c27de4abf098b2e0689fd0916b8e36567777aee849cf7b3ef8a8b",
  mbp: "227ecdcf0767df25410860b695ad8d659d99829909b1dbf0808eefaa2d06df19" };
for (const host of Object.keys(APPROVED)) {
  test(`merge-gate comes last on ${host}; every approved entry keeps its position and exact text`, () => {
    const listed = realManifest.codex_hosts[host];
    expect(listed.at(-1).gate).toBe("merge-gate");
    expect(createHash("sha256").update(JSON.stringify(listed.slice(0, -1))).digest("hex")).toBe(APPROVED[host]);
    const f = fixture();
    const plan = name => JSON.parse(planCodexHooks({ ...f, host, manifest: name, live: repo }).next).hooks;
    const before = plan({ codex_hosts: { ...realManifest.codex_hosts, [host]: listed.slice(0, -1) } });
    const after = plan(realManifest);
    expect(after.PreToolUse.slice(0, -1)).toEqual(before.PreToolUse);
    expect(after.PreToolUse.at(-1).hooks[0].command).toContain("'merge-gate'");
    expect(after.PreToolUse.at(-1).matcher).toBe("^mcp__(t3_code|t3-code|t3_code_direct|t3-code-direct|t3code)__pull_request_merge$");
    expect({ post: after.PostToolUse, permission: after.PermissionRequest }).toEqual({ post: before.PostToolUse, permission: before.PermissionRequest });
  });
}

test("merge-gate accepts only T3's merge-tool matcher", () => {
  const f = fixture();
  for (const matcher of ["^(Bash|mcp__(t3_code|t3-code|t3_code_direct|t3-code-direct|t3code)__pull_request_merge)$",
    "^(Bash|apply_patch)$", "mcp__.*", "^mcp__t3_code__pull_request_merge$"]) {
    const manifest = structuredClone(realManifest);
    manifest.codex_hosts.mbp.find(e => e.gate === "merge-gate").matcher = matcher;
    expect(() => planCodexHooks({ ...f, manifest, live: repo })).toThrow("Invalid Codex policy entry");
  }
});

test("status names merge-gate's own approval state: missing, disabled, present-unverified", () => {
  const f = fixture();
  const manifest = structuredClone(realManifest);
  manifest.codex_hosts.mbp = manifest.codex_hosts.mbp.filter(e => !e.requiresPin);  // no anchor pin in a fixture
  const opts = { ...f, manifest, live: repo };
  applyCodexHooks(planCodexHooks(opts));
  const at = path.join(f.codexHome, "hooks.json");
  const hooks = JSON.parse(readFileSync(at)).hooks;
  const mergeIndex = hooks.PreToolUse.findIndex(g => g.hooks[0].command.includes("'merge-gate'"));
  expect(mergeIndex).toBe(hooks.PreToolUse.length - 1);
  const mergeKey = approval(at, "pre_tool_use", mergeIndex);
  const key = (event, i) => event === "pre_tool_use" && i === mergeIndex ? mergeKey : approval(at, event, i);
  const others = [...hooks.PreToolUse.keys()].filter(i => i !== mergeIndex).map(i => key("pre_tool_use", i)).join("\n")
    + key("post_tool_use", 0) + key("permission_request", 0);
  const config = path.join(f.codexHome, "config.toml");
  const installed = readFileSync(config, "utf8");
  const status = () => {
    const lines = [], log = console.log;
    try { console.log = value => lines.push(value); return { failed: codexStatus(planCodexHooks(opts)), lines }; }
    finally { console.log = log; }
  };
  writeFileSync(config, installed + others);  // the owner approved the earlier entries, not this one yet
  let s = status();
  expect(s.lines.filter(l => /^codex \S+ trust=/.test(l))).toEqual(["codex merge-gate trust=missing"]);
  expect(s.lines.some(l => l.includes("trust=missing (verify"))).toBe(true);
  expect(s.failed).toBe(true);
  writeFileSync(config, installed + others + key("pre_tool_use", mergeIndex));
  s = status();
  expect(s.lines).toContain("codex merge-gate trust=present-unverified");
  expect(s.failed).toBe(false);
  writeFileSync(config, installed + others + key("pre_tool_use", mergeIndex) + "enabled = false\n");
  s = status();
  expect(s.lines).toContain("codex merge-gate trust=disabled");
  expect(s.failed).toBe(true);
  writeFileSync(config, installed + others.replace("trusted_hash", "enabled = false\ntrusted_hash") + key("pre_tool_use", mergeIndex));
  expect(status().lines).toContain("codex merge-gate trust=present-unverified");  // another entry's state is not its own
  // Installed before this entry existed: its own approval is missing, whatever the others say.
  const old = { ...opts, manifest: { codex_hosts: { ...manifest.codex_hosts, mbp: manifest.codex_hosts.mbp.slice(0, -1) } } };
  applyCodexHooks(planCodexHooks(old));
  writeFileSync(config, installed + others + key("pre_tool_use", mergeIndex));
  expect(status().lines).toContain("codex merge-gate trust=missing");
});

test("MCP result hook installs once on PostToolUse and validates its event", () => {
  const f = fixture();
  const entry = { gate: "secret-result-guard", event: "PostToolUse", source: "scripts/hooks/codex-policy-hook.py",
    matcher: "mcp__.*", timeout: 10 };
  f.manifest.codex_hosts.mbp.push(entry);
  applyCodexHooks(planCodexHooks(f));
  const plan = planCodexHooks(f);
  expect(plan.next).toBe(plan.old);
  expect(plan.registered).toBe(true);
  expect(JSON.parse(plan.next).hooks.PostToolUse).toHaveLength(1);
  entry.event = "PreToolUse";
  expect(() => planCodexHooks(f)).toThrow("Invalid Codex policy entry");
});

function releaseCheckFixture() {
  const f = fixture();
  const quote = s => `'${s.replaceAll("'", "'\\''")}'`;
  const options = { source: repo, python: "python3", home: path.dirname(f.codexHome),
    entries: structuredClone(realManifest.hosts.client),
    expand: command => command.replaceAll("{python}", "python3").replaceAll("{live}", quote(repo)) };
  return { f, options };
}

test("release self-check exercises allow and deny for all five gates on both harnesses", () => {
  const { options } = releaseCheckFixture();
  const logs = [];
  const log = console.log;
  try {
    console.log = value => logs.push(value);
    checkReleaseHooks(options);
  } finally { console.log = log; }
  expect(logs).toEqual(["public hook self-tests: PASS (20 specimens)"]);
}, 20_000);

test("release self-check refuses a missing heredoc registration", () => {
  const { options } = releaseCheckFixture();
  options.entries = options.entries.filter(e => e.id !== "heredoc-guard");
  expect(() => checkReleaseHooks(options)).toThrow("public hook self-tests: missing heredoc-guard");
});

test("release self-check refuses a heredoc hook that allows its denied JSON specimen", () => {
  const { f, options } = releaseCheckFixture();
  const hook = path.join(f.root, "broken-heredoc.py");
  writeFileSync(hook, "print('{}')\n");
  options.entries.find(e => e.id === "heredoc-guard").command = `python3 -I -B '${hook}'`;
  expect(() => checkReleaseHooks(options)).toThrow("public hook self-tests: REFUSED heredoc-guard/claude/deny");
});

test("both hosts preserve unrelated config and external hooks, backup once, install idempotently", () => {
  for (const host of ["mbp", "m1"]) {
    const f = { ...fixture(), host };
    const config = readFileSync(path.join(f.codexHome, "config.toml"), "utf8");
    const external = { matcher: "Bash", hooks: [{ type: "command", command: "external-hook" }] };
    const mcpApproval = { matcher: "^mcp__", hooks: [{ type: "command", command: "external-mcp-approval" }] };
    const original = JSON.stringify({ description: "preserve", hooks: { PreToolUse: [external], PermissionRequest: [mcpApproval] } });
    writeFileSync(path.join(f.codexHome, "hooks.json"), original, { mode: 0o640 });
    const p = planCodexHooks(f); expect(p.registered).toBe(false);
    applyCodexHooks(p);
    const next = planCodexHooks(f); expect(next.registered).toBe(true);
    const json = JSON.parse(next.old); expect(json.description).toBe("preserve");
    expect(json.hooks.PreToolUse[0]).toEqual(external);
    expect(json.hooks.PermissionRequest[0]).toEqual(mcpApproval);
    expect(json.hooks.PermissionRequest[1].matcher).toBe("^Bash$");
    expect(readFileSync(path.join(f.codexHome, "config.toml"), "utf8"))
      .toBe(config + "\n[shell_environment_policy]\nignore_default_excludes = false\n");
    expect(statSync(next.at).mode & 0o777).toBe(0o640);
    applyCodexHooks(next);
    expect(readdirSync(f.codexHome).filter(n => n.includes("backup")).length).toBe(1);
    expect(readFileSync(path.join(f.codexHome, readdirSync(f.codexHome).find(n => n.includes("backup"))), "utf8")).toBe(original);
  }
});

test("disabled hooks including legacy alias, malformed files and symlinks refuse without writes", () => {
  for (const config of ['[features]\nhooks = false\n', '[features]\ncodex_hooks = false\n']) {
    const f = fixture(); writeFileSync(path.join(f.codexHome, "config.toml"), config);
    expect(() => applyCodexHooks(planCodexHooks(f))).toThrow("disabled");
    expect(readdirSync(f.codexHome)).toEqual(["config.toml"]);
  }
  const f = fixture(); writeFileSync(path.join(f.codexHome, "hooks.json"), "[]");
  expect(() => planCodexHooks(f)).toThrow("Invalid");
  rmSync(path.join(f.codexHome, "hooks.json"));
  symlinkSync(path.join(f.root, "missing"), path.join(f.codexHome, "hooks.json"));
  expect(() => planCodexHooks(f)).toThrow("symlink");
});

test("live hooks.json and Codex home symlinks refuse without touching their targets", () => {
  for (const homeLink of [false, true]) {
    const f = fixture(); const target = path.join(f.root, homeLink ? "target-dir" : "target.json");
    const at = homeLink ? f.codexHome : path.join(f.codexHome, "hooks.json");
    if (homeLink) { mkdirSync(target); rmSync(at, { recursive: true }); }
    else writeFileSync(target, '{"private":"synthetic"}');
    symlinkSync(target, at);
    expect(() => planCodexHooks(f)).toThrow("non-regular");
    if (homeLink) expect(readdirSync(target)).toEqual([]);
    else expect(readFileSync(target, "utf8")).toBe('{"private":"synthetic"}');
  }
});

test("status checks positional persistent trust against its hash", () => {
  const f = fixture();
  writeFileSync(path.join(f.codexHome, "hooks.json"), JSON.stringify({ hooks: { PreToolUse: [
    { matcher: "Bash", hooks: [{ type: "command", command: "external-hook" }] },
  ] } }));
  applyCodexHooks(planCodexHooks(f));
  expect(codexStatus(planCodexHooks(f))).toBe(true);
  const config = path.join(f.codexHome, "config.toml");
  const installed = readFileSync(config, "utf8");
  const permissionState = approval(path.join(f.codexHome, "hooks.json"), "permission_request", 0);
  const states = [1, 2].map(i => approval(path.join(f.codexHome, "hooks.json"), "pre_tool_use", i));
  states[1] += permissionState;
  writeFileSync(config, installed + states.join("\n"));
  expect(planCodexHooks(f).trust).toBe("present-unverified");
  expect(codexStatus(planCodexHooks(f))).toBe(false);
  writeFileSync(config, installed + states[0] + "enabled = false\n" + states[1]);
  expect(planCodexHooks(f).trust).toBe("disabled");
  expect(codexStatus(planCodexHooks(f))).toBe(true);
  writeFileSync(config, installed + states[0]);
  expect(planCodexHooks(f).trust).toBe("missing");
  expect(codexStatus(planCodexHooks(f))).toBe(true);
});

test("an approval of another definition reads outdated, names the skipped hooks and fails", () => {
  const f = fixture(); applyCodexHooks(planCodexHooks(f));
  const at = path.join(f.codexHome, "hooks.json"), config = path.join(f.codexHome, "config.toml");
  const installed = readFileSync(config, "utf8"), hooks = JSON.parse(readFileSync(at, "utf8")).hooks;
  const record = (event, index, change = {}) => {
    const group = { ...hooks[EVENTS[event]][index], ...change.group };
    const handler = { ...group.hooks[0], ...change.handler };
    return `[hooks.state.${JSON.stringify(`${at}:${event}:${index}:0`)}]\ntrusted_hash = ${JSON.stringify(codexHookHash(EVENTS[event], group.matcher, handler))}\n`;
  };
  const status = () => {
    const lines = [], log = console.log;
    try { console.log = value => lines.push(value); return { failed: codexStatus(planCodexHooks(f)), lines, plan: planCodexHooks(f) }; }
    finally { console.log = log; }
  };
  const write = (...records) => writeFileSync(config, installed + records.join("\n"));
  write(record("pre_tool_use", 0), record("pre_tool_use", 1), record("permission_request", 0));
  let s = status();
  expect([s.plan.trust, s.failed, s.plan.outdated]).toEqual(["present-unverified", false, []]);
  const older = { handler: { command: hooks.PreToolUse[1].hooks[0].command.replaceAll(f.live, path.join(f.root, "releases/older")) } };
  for (const change of [older, { handler: { timeout: 20 } }, { group: { matcher: "^Bash$" } }]) {
    write(record("pre_tool_use", 0), record("pre_tool_use", 1, change), record("permission_request", 0));
    s = status();
    expect([s.plan.trust, s.failed, s.plan.outdated]).toEqual(["outdated", true, ["git-guardian"]]);
    expect(s.lines).toContain("codex trust outdated: Codex skips git-guardian until they are approved again in /hooks");
  }
  write(record("pre_tool_use", 0, older), record("pre_tool_use", 1, older), record("permission_request", 0, older));
  expect(status().plan.outdated).toEqual(["tmp-block", "git-guardian", "permission-request"]);
  write(record("pre_tool_use", 0, older), record("pre_tool_use", 1));  // missing still wins over outdated
  expect(status().plan.trust).toBe("missing");
  write(record("pre_tool_use", 0, older), record("pre_tool_use", 1) + "enabled = false\n", record("permission_request", 0));
  expect(status().plan.trust).toBe("disabled");
});

test("a client reinstall replaces its entries where they stand; the owner re-appends", () => {
  const external = { matcher: "Bash", hooks: [{ type: "command", command: "external-hook" }] };
  for (const host of ["m1", "client"]) {
    const f = fixture();
    f.manifest.codex_hosts.client = f.manifest.codex_hosts.mbp;
    f.host = host;
    const at = path.join(f.codexHome, "hooks.json");
    const old = { ...f, live: path.join(f.root, "releases/older") };
    mkdirSync(path.join(old.live, "scripts/hooks"), { recursive: true });
    const plan = planCodexHooks(old);
    const value = JSON.parse(plan.next);
    value.hooks.PreToolUse.splice(1, 0, external);  // an owner hook between ours
    value.hooks.PreToolUse.push(structuredClone(value.hooks.PreToolUse[2]));  // and a double
    writeFileSync(at, JSON.stringify(value, null, 2) + "\n");
    applyCodexHooks(planCodexHooks(f));
    const pre = JSON.parse(readFileSync(at, "utf8")).hooks.PreToolUse;
    const names = pre.map(g => /' '([\w-]+)' /.exec(g.hooks[0].command)?.[1] ?? g.hooks[0].command);
    expect(names).toEqual(host === "client" ? ["tmp-block", "external-hook", "git-guardian"] : ["external-hook", "tmp-block", "git-guardian"]);
    expect(pre.filter(g => g.hooks[0].command.includes(f.live))).toHaveLength(2);
    expect(readFileSync(at, "utf8")).not.toContain("releases/older");
    expect(planCodexHooks(f).registered).toBe(true);
    expect(planCodexHooks(f).next).toBe(readFileSync(at, "utf8"));  // a second install changes nothing
  }
});

test("a client keeps each handler at its own index, also in a shared group, and names a hook it had to move", () => {
  const f = fixture();
  f.manifest.codex_hosts.client = f.manifest.codex_hosts.mbp;
  f.host = "client";
  const at = path.join(f.codexHome, "hooks.json");
  const old = { ...f, live: path.join(f.root, "releases/older") };
  mkdirSync(path.join(old.live, "scripts/hooks"), { recursive: true });
  const seed = JSON.parse(planCodexHooks(old).next).hooks;
  const [tmp, git] = seed.PreToolUse.map(g => g.hooks[0]);
  const matcher = seed.PreToolUse[0].matcher;
  const external = { type: "command", command: "external-hook" }, later = { type: "command", command: "later-hook" };
  writeFileSync(at, JSON.stringify({ hooks: { ...seed, PreToolUse: [
    { matcher, hooks: [tmp, external] },  // shares a group with another tool's hook
    { matcher, hooks: [git] },
    { matcher, hooks: [git] },            // a double
    { matcher: "Bash", hooks: [later] },
  ] } }, null, 2) + "\n");
  const plan = planCodexHooks(f);
  const pre = JSON.parse(plan.next).hooks.PreToolUse;
  expect(pre.map(g => g.hooks.map(h => /' '([\w-]+)' /.exec(h.command)?.[1] ?? h.command)))
    .toEqual([["tmp-block", "external-hook"], ["git-guardian"], ["later-hook"]]);
  expect(plan.next).not.toContain("releases/older");
  expect(plan.moved).toEqual(["codex hooks.json: another tool's hook moved from pre_tool_use:3:0 to pre_tool_use:2:0; check it in /hooks"]);
  const lines = [], log = console.log;
  try { console.log = value => lines.push(value); applyCodexHooks(plan); } finally { console.log = log; }
  expect(lines).toEqual(plan.moved);
  expect(planCodexHooks(f).moved).toEqual([]);
  expect(planCodexHooks(f).next).toBe(readFileSync(at, "utf8"));
  // One of ours under another matcher is removed, not rewritten in place.
  const value = JSON.parse(readFileSync(at, "utf8"));
  value.hooks.PreToolUse[1].matcher = "^Bash$";
  writeFileSync(at, JSON.stringify(value, null, 2) + "\n");
  const names = JSON.parse(planCodexHooks(f).next).hooks.PreToolUse.map(g => g.hooks.map(h => /' '([\w-]+)' /.exec(h.command)?.[1] ?? h.command));
  expect(names).toEqual([["tmp-block", "external-hook"], ["later-hook"], ["git-guardian"]]);
});

test("an edited handler with an approval of its old definition reads outdated on both lines", () => {
  const f = fixture();
  const manifest = structuredClone(realManifest);
  manifest.codex_hosts.mbp = manifest.codex_hosts.mbp.filter(e => !e.requiresPin);
  const opts = { ...f, manifest, live: repo };
  applyCodexHooks(planCodexHooks(opts));
  const at = path.join(f.codexHome, "hooks.json"), config = path.join(f.codexHome, "config.toml");
  const installed = readFileSync(config, "utf8"), value = JSON.parse(readFileSync(at, "utf8"));
  const records = Object.entries(EVENTS).flatMap(([event, name]) => (value.hooks[name] ?? []).map((_, i) => approval(at, event, i)));
  writeFileSync(config, installed + records.join("\n"));
  expect(planCodexHooks(opts).trust).toBe("present-unverified");
  const edit = gate => {
    const copy = structuredClone(value);
    copy.hooks.PreToolUse.find(g => g.hooks[0].command.includes(`'${gate}'`)).hooks[0].timeout = 20;
    writeFileSync(at, JSON.stringify(copy, null, 2) + "\n");
  };
  edit("git-guardian");
  let plan = planCodexHooks(opts);
  expect([plan.registered, plan.trust, plan.outdated, plan.gateTrust["merge-gate"]]).toEqual([false, "outdated", ["git-guardian"], "present-unverified"]);
  expect(codexStatus(plan)).toBe(true);
  edit("merge-gate");
  plan = planCodexHooks(opts);
  expect([plan.trust, plan.outdated, plan.gateTrust["merge-gate"]]).toEqual(["outdated", ["merge-gate"], "outdated"]);
  // An absent approval still wins over outdated, and disabled over both.
  writeFileSync(config, installed + records.slice(1).join("\n"));
  expect(planCodexHooks(opts).trust).toBe("missing");
  writeFileSync(config, installed + records[0] + "enabled = false\n" + records.slice(1).join("\n"));
  expect(planCodexHooks(opts).trust).toBe("disabled");
});

test("the approval hash fills in Codex 0.180.0 defaults and drops unknown fields", () => {
  const command = "x";
  const hash = (event, matcher, handler) => codexHookHash(event, matcher, { type: "command", command, ...handler });
  expect(hash("PreToolUse", undefined, {})).toBe(hash("PreToolUse", undefined, { timeout: 600, async: false }));
  expect(hash("PreToolUse", "Bash", { timeout: 0 })).toBe(hash("PreToolUse", "Bash", { timeout: 1 }));
  expect(hash("SessionEnd", undefined, {})).toBe(hash("SessionEnd", undefined, { timeout: 1 }));
  expect(hash("SessionEnd", undefined, { timeout: 9 })).toBe(hash("SessionEnd", undefined, { timeout: 3 }));
  expect(hash("Interrupt", undefined, { timeout: 0 })).toBe(hash("Interrupt", undefined, { timeout: 1 }));
  expect(hash("Stop", "Bash", {})).toBe(hash("Stop", undefined, {}));  // this event ignores its matcher
  expect(hash("PreToolUse", "", {})).not.toBe(hash("PreToolUse", undefined, {}));
  expect(hash("PreToolUse", "Bash", { unknownField: 1, commandWindows: "y" })).toBe(hash("PreToolUse", "Bash", {}));
  expect(hash("PreToolUse", "Bash", { includeWorkspaceRoots: false, additionalContextLimit: 2500 })).toBe(hash("PreToolUse", "Bash", {}));
  expect(hash("Stop", undefined, { additionalContextLimit: 10 })).toBe(hash("Stop", undefined, {}));
  for (const extra of [{ includeWorkspaceRoots: true }, { additionalContextLimit: 10 }, { onFailure: "block" }, { statusMessage: "" }, { async: true }]) {
    expect(hash("PreToolUse", "Bash", extra)).not.toBe(hash("PreToolUse", "Bash", {}));
  }
  expect(codexHookHash("PreToolUse", "Bash", { type: "mcp_tool", command, server: "s", tool: "t" })).toBe(null);
});

test("commandRoot names the link in commands while the release folder is still what is checked", () => {
  const f = fixture();
  const link = path.join(f.root, "current");
  symlinkSync(f.live, link);
  const plan = planCodexHooks({ ...f, commandRoot: link });
  expect(plan.source).toBe(true);
  const commands = Object.entries(JSON.parse(plan.next).hooks).flatMap(([event, groups]) =>
    groups.flatMap(group => group.hooks.map(hook => [event, hook.command])));
  const linked = gate => `'/bin/sh' '${link}/scripts/hooks/codex-gate.sh' '${gate}' 'python3' 'codex-policy-hook.py'`;
  expect(commands).toEqual([
    ["PreToolUse", linked("tmp-block")],
    ["PreToolUse", linked("git-guardian")],
    ["PermissionRequest", linked("permission-request")],
  ]);
  for (const [, command] of commands) expect(command).not.toContain(f.live);
  rmSync(path.join(f.live, "scripts/hooks/codex-gate.sh"));
  expect(planCodexHooks({ ...f, commandRoot: link }).source).toBe(false);
});

test("PermissionRequest registration is mandatory and status uses its own trust key", () => {
  const f = fixture(); applyCodexHooks(planCodexHooks(f));
  const at = path.join(f.codexHome, "hooks.json");
  const value = JSON.parse(readFileSync(at));
  expect(value.hooks.PermissionRequest).toHaveLength(1);
  expect(value.hooks.PermissionRequest[0].matcher).toBe("^Bash$");
  const states = [["pre_tool_use", 0], ["pre_tool_use", 1], ["permission_request", 0]]
    .map(([event, index]) => approval(at, event, index));
  const config = path.join(f.codexHome, "config.toml");
  writeFileSync(config, readFileSync(config, "utf8") + states.join("\n"));
  expect(codexStatus(planCodexHooks(f))).toBe(false);
  delete value.hooks.PermissionRequest;
  writeFileSync(at, JSON.stringify(value));
  expect(codexStatus(planCodexHooks(f))).toBe(true);
  applyCodexHooks(planCodexHooks(f));
  expect(codexStatus(planCodexHooks(f))).toBe(false);
});

test("managed-only is a requirements setting rather than a config.toml feature", () => {
  const f = fixture(); writeFileSync(path.join(f.codexHome, "config.toml"), "allow_managed_hooks_only = true\n");
  expect(planCodexHooks(f).enabled).toBe(true);
});

test("status catches matcher, timeout and duplicate drift; apply repairs only owned hooks", () => {
  const f = fixture(); applyCodexHooks(planCodexHooks(f));
  const at = path.join(f.codexHome, "hooks.json");
  const value = JSON.parse(readFileSync(at));
  value.hooks.PreToolUse[0].hooks[0].statusMessage = "wrong";
  writeFileSync(at, JSON.stringify(value));
  expect(planCodexHooks(f).registered).toBe(false);
  value.hooks.PreToolUse[0].matcher = "wrong";
  value.hooks.PreToolUse[1].hooks[0].timeout = 600;
  value.hooks.PostToolUse = [structuredClone(value.hooks.PreToolUse[0])];
  writeFileSync(at, JSON.stringify(value));
  expect(codexStatus(planCodexHooks(f))).toBe(true);
  applyCodexHooks(planCodexHooks(f)); expect(planCodexHooks(f).registered).toBe(true);
});

test("shell fallback blocks missing interpreter and adapter with value-free stderr", () => {
  for (const python of ["/missing/PRIVATE-VALUE", "python3"]) {
    const f = fixture();
    const adapter = path.join(f.live, "scripts/hooks/PRIVATE-VALUE.py");
    const cmd = codexCommand(python, adapter, "tmp-block");
    const r = spawnSync("/bin/sh", ["-c", cmd], { encoding: "utf8", env: { HOME: f.root, PATH: process.env.PATH } });
    expect(r.status).toBe(2);
    expect(r.stderr).toContain("Blocked: a golems safety check could not start. Ask the lead to reinstall the hooks.");
    expect(r.stderr + r.stdout).not.toContain("PRIVATE-VALUE");
  }
});

test("PermissionRequest shell fallback denies when interpreter or adapter fails", () => {
  for (const python of ["/missing/interpreter", "python3"]) {
    const f = fixture();
    const command = codexCommand(python, path.join(f.live, "scripts/hooks/missing.py"), "permission-request");
    const r = spawnSync("/bin/sh", ["-c", command], { encoding: "utf8", input: "{malformed",
      env: { HOME: f.root, PATH: process.env.PATH } });
    expect(r.status).toBe(0);
    expect(r.stderr).toBe("");
    const output = JSON.parse(r.stdout).hookSpecificOutput;
    expect(output.hookEventName).toBe("PermissionRequest");
    expect(output.decision.behavior).toBe("deny");
    expect(output.decision.message).toContain("one named file");
  }
});

// spawns the installer CLI once per host; ~5 s under fleet load
test("hooks-live CLI uses the selected manifest for both hosts despite invoking-checkout drift", () => {
  for (const host of ["mbp", "m1"]) {
    const f = fixture();
    const defaultHome = f.codexHome;
    f.codexHome = path.join(f.root, "alternate-codex"); mkdirSync(f.codexHome);
    writeFileSync(path.join(f.codexHome, "config.toml"), readFileSync(path.join(defaultHome, "config.toml")));
    const repo = path.join(f.root, "repo");
    const origin = path.join(f.root, "origin.git");
    const git = (...args) => {
      const r = spawnSync("git", ["-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", ...args], { cwd: repo, encoding: "utf8" });
      if (r.status) throw new Error(r.stderr); return r.stdout.trim();
    };
    rmSync(f.live, { recursive: true, force: true });
    git("init", "-q", "-b", "master"); git("init", "-q", "--bare", origin);
    git("remote", "add", "origin", origin);
    mkdirSync(path.join(repo, "scripts/hooks"), { recursive: true });
    writeFileSync(path.join(repo, "scripts/hooks/codex-policy-hook.py"), "print('{}')\n");
    writeFileSync(path.join(repo, "scripts/hooks/codex-gate.sh"), readFileSync(path.resolve(import.meta.dir, "../hooks/codex-gate.sh")));
    writeFileSync(path.join(repo, "scripts/hooks/fail-open.py"), readFileSync(path.resolve(import.meta.dir, "../hooks/fail-open.py")));
    mkdirSync(path.join(repo, "skills/golem-powers/fixture-skill"), { recursive: true });
    writeFileSync(path.join(repo, "skills/golem-powers/fixture-skill/SKILL.md"), "fixture catalog skill");
    writeFileSync(path.join(repo, "skills/catalog.json"), JSON.stringify({ schema: 1, roots: { claude: ["fixture-skill"], agents: ["fixture-skill"] } }));
    const manifest = { ...f.manifest, hosts: { mbp: [], m1: [] } };
    writeFileSync(path.join(repo, "scripts/hooks/manifest.json"), JSON.stringify(manifest));
    git("add", "."); git("commit", "-qm", "selected pin"); git("push", "-q", "origin", "HEAD:master");
    const selected = git("rev-parse", "HEAD");
    const privateRoot = path.join(repo, "docs.local/private-guard-suites"); mkdirSync(privateRoot, { recursive: true });
    const file = path.join(privateRoot, "test_fixture.py");
    writeFileSync(file, "import pytest\nparametrize=pytest.mark.parametrize\n@parametrize('i',range(96))\ndef test_fixture(i):\n    assert i >= 0\n");
    writeFileSync(path.join(privateRoot, "manifest.json"), JSON.stringify({ version:2, expectedCases:96,
      fixtures:[{path:file,sha256:createHash("sha256").update(readFileSync(file)).digest("hex")}],dependencies:[] }));
    // Hook definitions ignore invoking-manifest drift; skills still use the checkout catalog.
    writeFileSync(path.join(repo, "scripts/hooks/manifest.json"), "uncommitted invoking drift");
    const env = { HOME: path.join(f.root, "home"), CODEX_HOME: f.codexHome,
      RATCHET_SKILL_CONFIG: path.join(f.root, "fixture-parity-not-configured.json"),
      GOLEMS_HEAVY_LOCK: path.join(f.root, "fixture-heavy.lock"), GOLEMS_HEAVY_MIN_FREE_GB: "0", GOLEMS_WORKTREE_MIN_FREE_GB: "0" };
    const bin = path.join(f.root, "machine-bin"); mkdirSync(bin);
    const probes = path.join(f.root, "owner-status-probes"), preload = path.join(bin, "count-probes.cjs");
    writeFileSync(preload, `const cp=require('node:child_process'),fs=require('node:fs'),spawn=cp.spawnSync;
cp.spawnSync=function(file,args,options){if(file===process.execPath&&args.includes('--status'))fs.appendFileSync(${JSON.stringify(probes)},'probe\\n');return spawn.call(this,file,args,options);};
require('node:module').syncBuiltinESMExports();\n`);
    env.NODE_OPTIONS = [process.env.NODE_OPTIONS, `--require=${preload}`].filter(Boolean).join(" ");
    writeFileSync(path.join(bin, "scutil"), `#!/bin/sh\nprintf '%s\\n' '${host === "mbp" ? "MacBook-Pro" : "Locals-MacBook-Pro"}'\n`, { mode: 0o755 });
    env.PATH = `${bin}:${nodePath}`;
    delete env.GOLEMS_HEAVY_SUITE_HELD;
    const invoke = (...args) => spawnSync("node", [path.resolve(import.meta.dir, "../hooks/install-hooks.mjs"),
      "--host", host, "--repo", repo, ...args], { env, encoding: "utf8" });
    const before = readFileSync(path.join(f.codexHome, "config.toml"), "utf8");
    const dry = invoke("--update", selected); expect(dry.status, dry.stdout + dry.stderr).toBe(0);
    expect(readdirSync(f.codexHome)).toEqual(["config.toml"]);
    const applied = invoke("--update", selected, "--apply"); expect(applied.status, applied.stdout + applied.stderr).toBe(0);
    expect(readFileSync(probes, "utf8")).toBe("probe\n");
    expect(applied.stdout).toContain("plain codex with no --profile");
    const installed = JSON.parse(readFileSync(path.join(f.codexHome, "hooks.json")));
    expect(installed.hooks.PreToolUse.length).toBe(2);
    for (const group of installed.hooks.PreToolUse) expect(group.hooks[0].command).toContain(f.live);
    expect(readFileSync(path.join(f.codexHome, "config.toml"), "utf8"))
      .toBe(before + "\n[shell_environment_policy]\nignore_default_excludes = false\n");
    expect(readdirSync(defaultHome).sort()).toEqual(host === "mbp" ? ["config.toml", "skills"] : ["config.toml"]);
    if (host === "mbp") {
      expect(readdirSync(path.join(defaultHome, "skills"))).toEqual(["fixture-skill"]);
      expect(realpathSync(path.join(defaultHome, "skills/fixture-skill"))).toBe(path.join(repo, "skills/golem-powers/fixture-skill"));
    }
    const status = invoke("--status"); expect(status.status).toBe(1);
    expect(status.stdout).toContain("codex wiring=ok");
    expect(status.stdout).toContain("codex env-scrub=ok");
    expect(status.stdout).toContain("trust=missing");
    const hooks = readFileSync(path.join(f.codexHome, "hooks.json"));
    expect(invoke("--apply").status).toBe(0);
    expect(readFileSync(probes, "utf8")).toBe("probe\nprobe\n");
    expect(readFileSync(path.join(f.codexHome, "hooks.json"))).toEqual(hooks);
    git("worktree", "unlock", f.live);
  }
}, 20_000);

test("codexCommand is short and its launcher retains isolated Python flags", () => {
  expect(codexCommand("/chosen/python", "/live/scripts/hooks/codex-policy-hook.py", "git-guardian"))
    .toBe("'/bin/sh' '/live/scripts/hooks/codex-gate.sh' 'git-guardian' '/chosen/python' 'codex-policy-hook.py'");
  expect(readFileSync(path.join(repo, "scripts/hooks/codex-gate.sh"), "utf8")).toContain('"$python" -I -B');
});

for (const body of ["raise RuntimeError('PRIVATE-VALUE')", "raise SystemExit(3)"]) {
  test(`shell fallback denies a broken adapter: ${body}`, () => {
    const f = fixture();
    const adapter = path.join(f.live, "scripts/hooks/codex-policy-hook.py");
    writeFileSync(adapter, body);
    const r = spawnSync("/bin/sh", ["-c", codexCommand("python3", adapter, "tmp-block")],
      { encoding: "utf8", env: { HOME: f.root, PATH: process.env.PATH } });
    expect([r.status, r.stdout, r.stderr.trim()]).toEqual([2, "", "Blocked: a golems safety check crashed. Report this to the lead."]);
  });
}

// human-confirm on Codex: a third adapter gate, registered only while pinned.
const PIN = "skills/golem-powers/human-confirm-gate/anchor.pins";
function confirmFixture() {
  const f = fixture();
  const entries = [...f.manifest.codex_hosts.mbp, { gate: "human-confirm", source: "scripts/hooks/codex-policy-hook.py",
    matcher: "^(Bash|apply_patch)$", timeout: 10, requiresPin: PIN }];
  return { ...f, manifest: { codex_hosts: { mbp: entries, m1: entries } } };
}
const gatesIn = (p) => JSON.parse(p.next).hooks.PreToolUse.flatMap((g) => g.hooks).map((h) => h.command.match(/codex-gate\.sh' '([a-z0-9-]+)/)?.[1]).sort();

test("human-confirm registers as a third Codex gate; refused while unpinned, and an existing registration is stripped", () => {
  const f = confirmFixture();
  let p = planCodexHooks(f);
  expect(gatesIn(p)).toEqual(["git-guardian", "human-confirm", "tmp-block"]);
  applyCodexHooks(p);
  expect(planCodexHooks(f).registered).toBe(true);
  p = planCodexHooks({ ...f, refused: ["human-confirm"] });
  expect(p.registered).toBe(false);
  expect(gatesIn(p)).toEqual(["git-guardian", "tmp-block"]);
  applyCodexHooks(p);
  expect(planCodexHooks({ ...f, refused: ["human-confirm"] }).registered).toBe(true);
});

test("the Codex manifest pins the gate set: human-confirm needs its anchor pin, nothing else may claim one", () => {
  const f = confirmFixture();
  const bad = (mutate) => {
    const entries = structuredClone(f.manifest.codex_hosts.mbp); mutate(entries);
    return () => planCodexHooks({ ...f, manifest: { codex_hosts: { mbp: entries, m1: entries } } });
  };
  expect(bad((e) => { delete e[2].requiresPin; })).toThrow("Invalid Codex policy entry");
  expect(bad((e) => { e[0].requiresPin = PIN; })).toThrow("Invalid Codex policy entry");
  expect(bad((e) => { e[2].gate = "other-gate"; })).toThrow("Invalid Codex policy entry");
  expect(bad((e) => { e.splice(0, 1); })).toThrow("Invalid Codex policy manifest");
});

test("M1 window is an owner-only Bash registration alongside the pinned gate set", () => {
  const f = confirmFixture();
  const entry = { gate: "m1-window-gate", source: "scripts/hooks/codex-policy-hook.py", matcher: "^Bash$", timeout: 10 };
  f.manifest.codex_hosts.mbp = [...f.manifest.codex_hosts.mbp, entry];
  expect(gatesIn(planCodexHooks(f))).toEqual(["git-guardian", "human-confirm", "m1-window-gate", "tmp-block"]);
  applyCodexHooks(planCodexHooks(f));
  expect(planCodexHooks(f).registered).toBe(true);
  entry.matcher = "^(Bash|apply_patch)$";
  expect(() => planCodexHooks(f)).toThrow("Invalid Codex policy entry");
});

test("M1 client seat mode is explicit in the generated Codex command and validated", () => {
  const f = confirmFixture();
  const entry = { gate: "m1-window-gate", source: "scripts/hooks/codex-policy-hook.py", matcher: "^Bash$", timeout: 10, mode: "seat" };
  f.manifest.codex_hosts.client = [...f.manifest.codex_hosts.mbp, entry];
  f.host = "client";
  expect(planCodexHooks(f).next).toContain("--mode");
  applyCodexHooks(planCodexHooks(f));
  expect(planCodexHooks(f).registered).toBe(true);
  entry.mode = "invalid";
  expect(() => planCodexHooks(f)).toThrow("Invalid Codex policy entry");
});
