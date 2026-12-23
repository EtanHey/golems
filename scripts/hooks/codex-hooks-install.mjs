// Codex registrations are hooks.json beside config.toml. Manage the shell
// exclusion setting in the base config and leave native trust to /hooks.
import { createHash, randomUUID } from "node:crypto";
import { chmodSync, existsSync, lstatSync, mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { homedir } from "node:os";
import { isDeepStrictEqual } from "node:util";
import { addEnvScrub, ENV_SCRUB_OVERRIDE } from "../../skills/golem-powers/golem-install/scripts/codex-env-scrub.mjs";
import { managesFirecrawl } from "./firecrawl-services.mjs";

const quote = (s) => `'${s.replaceAll("'", "'\\''")}'`;
export const CLIENT_REPAIR = "Blocked: a golems safety check couldn't run. Ask the lead to reinstall the hooks.";
export const CODEX_TRUST_HINT = "Review /hooks from plain codex with no --profile so trust persists in the base config.toml; repoGolem's per-launch profile is deleted on exit.";

export function codexCommand(python, adapter, gate, mode) {
  return ["/bin/sh", path.join(path.dirname(adapter), "codex-gate.sh"), gate, python,
    path.basename(adapter), ...(mode ? ["--mode", mode] : [])].map(quote).join(" ");
}

export function planCheckoutCodex(manifest, host, { live, hookPython, refused }) {
  const firecrawl = managesFirecrawl(manifest, host);
  // Status can report Firecrawl independently when the Codex interpreter is unavailable.
  const codex = hookPython ? planCodexHooks({ manifest, host, live, python: hookPython.python, refused, firecrawl,
    codexHome: path.resolve(process.env.CODEX_HOME || path.join(homedir(), ".codex")) }) : undefined;
  return { firecrawl, codex };
}

function regular(p, directory = false) {
  if (!existsSync(p)) {
    try { if (lstatSync(p).isSymbolicLink()) throw new Error("Refusing dangling Codex symlink"); }
    catch (e) { if (e.code !== "ENOENT") throw e; }
    return;
  }
  const s = lstatSync(p);
  if (s.isSymbolicLink() || (directory ? !s.isDirectory() : !s.isFile())) throw new Error("Refusing non-regular Codex destination");
}

const READ_CODEX_CONFIG = `
import json, sys, tomllib
c = tomllib.loads(sys.stdin.buffer.read().decode("utf-8"))
f = c.get("features", {})
p = c.get("shell_environment_policy", {})
if not isinstance(p, dict):
    state = "invalid"
elif "ignore_default_excludes" not in p:
    state = "missing"
else:
    value = p["ignore_default_excludes"]
    state = "ok" if value is False else "overridden" if value is True else "invalid"
print(json.dumps({
    "enabled": f.get("hooks", f.get("codex_hooks", True)) is not False,
    "states": c.get("hooks", {}).get("state", {}),
    "envScrub": state,
}))
`;

export function assertCodexConfig(plan, { checkFirecrawl = true } = {}) {
  if (plan?.envScrub === "overridden") throw new Error(ENV_SCRUB_OVERRIDE);
  if (checkFirecrawl && plan?.firecrawl === "conflict") throw new Error("Cannot safely migrate the Codex Firecrawl entry; inspect the masked config");
}

export function logCodexPlan(plan) {
  console.log(`codex hooks.json: ${plan.old === plan.next ? "unchanged" : "would change"}; trust requires /hooks review`);
  console.log(`codex config.toml: ${plan.envScrub === "missing" ? "would enable env-scrub" : "env-scrub already enabled"}`);
  if (plan.firecrawl) console.log(`codex firecrawl=${plan.firecrawl}`);
}

function readConfigText(config) {
  if (!existsSync(config)) return null;
  const bytes = readFileSync(config);
  try { return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes); }
  catch { throw new Error("Cannot validate Codex config UTF-8; refusing registration"); }
}

// The adapter's gates. Only human-confirm carries an owner anchor pin; like its
// Claude registration it is refused (never registered) while that pin is empty.
const CODEX_GATES = { "m1-window-gate": undefined, "tmp-block": undefined, "git-guardian": undefined, "heredoc-guard": undefined,
  "secret-read-guard": undefined,
  "secret-result-guard": undefined,
  "thread-settle-gate": undefined,
  "human-confirm": "skills/golem-powers/human-confirm-gate/anchor.pins" };
const STATUS_MESSAGES = {
  "tmp-block": "golems tmp-block: keeps work out of /tmp",
  "git-guardian": "golems git-guardian: stops destructive git commands",
  "human-confirm": "golems human-confirm: Etan approves actions that can't be undone",
  "heredoc-guard": "golems heredoc-guard: stops hidden commands in here-documents",
  "m1-window-gate": "golems m1-window-gate: waits while the M1 is installing",
  "secret-read-guard": "golems secret-read-guard: stops commands that would print a secret",
  "secret-result-guard": "golems secret-read-guard: warns about key-shaped MCP results",
  "thread-settle-gate": "golems thread-settle-gate: checks the settle target",
};

export function planCodexHooks({ manifest, host, live, source: releaseSource, codexHome, python = "python3", refused = [], firecrawl = false }) {
  live = releaseSource ? path.resolve(releaseSource) : live;
  const listed = manifest.codex_hosts?.[host];
  if (!listed) return null; // Old pins do not claim Codex support.
  for (const list of Object.values(manifest.codex_hosts)) {
    const gates = Array.isArray(list) ? list.map(e => e.gate) : [];
    if (!Array.isArray(list) || new Set(gates).size !== list.length || !gates.includes("tmp-block") ||
        !gates.includes("git-guardian") || list.length > Object.keys(CODEX_GATES).length) throw new Error("Invalid Codex policy manifest");
    for (const e of list) {
      if (e.gate === "thread-settle-gate") {
        if (e.source !== "scripts/hooks/fail-open.py" || e.timeout !== 10 || e.mode !== undefined ||
            e.requiresPin !== undefined || (e.event ?? "PreToolUse") !== "PreToolUse" ||
            e.matcher !== "^mcp__(t3_code|t3-code|t3_code_direct|t3-code-direct|t3code)__t3_thread_organize$")
          throw new Error("Invalid Codex policy entry");
        continue;
      }
      if (!Object.hasOwn(CODEX_GATES, e.gate) || e.requiresPin !== CODEX_GATES[e.gate] ||
          (e.mode !== undefined && (e.gate !== "m1-window-gate" || e.mode !== "seat")) ||
          e.source !== "scripts/hooks/codex-policy-hook.py" ||
          (e.event ?? "PreToolUse") !== (e.gate === "secret-result-guard" ? "PostToolUse" : "PreToolUse") ||
          e.matcher !== (e.gate === "secret-result-guard" ? "mcp__.*" : ["m1-window-gate", "secret-read-guard"].includes(e.gate) ? "^Bash$" : "^(Bash|apply_patch)$") || e.timeout !== 10) throw new Error("Invalid Codex policy entry");
    }
  }
  const entries = listed.filter(e => !(host === "client" && e.ownerOnly) && !refused.includes(e.gate));
  regular(codexHome, true);
  const config = path.join(codexHome, "config.toml");
  const at = path.join(codexHome, "hooks.json");
  regular(config); regular(at);
  const configOld = readConfigText(config);
  const readConfig = text => {
    const result = spawnSync(python, ["-I", "-B", "-c", READ_CODEX_CONFIG], { encoding: "utf8", input: text });
    return result.status === 0 ? JSON.parse(result.stdout) : null;
  };
  const metadata = configOld === null ? { enabled: true, states: {}, envScrub: "missing" } : readConfig(configOld);
  if (!metadata) throw new Error("Cannot validate Codex config; refusing registration");
  const { enabled, states, envScrub } = metadata;
  if (envScrub === "invalid") throw new Error("Invalid Codex shell_environment_policy.ignore_default_excludes; refusing registration");
  const configWithoutFirecrawl = envScrub === "missing" ? addEnvScrub(configOld ?? "", text => readConfig(text)?.envScrub) : configOld;
  let configNext = configWithoutFirecrawl;
  let firecrawlState;
  if (firecrawl) {
    const configBytes = Buffer.from(configNext ?? "");
    const guard = fileURLToPath(new URL("../ratchet/sync-m1.py", import.meta.url));
    const result = spawnSync(python, ["-I", "-B", guard, "--plan-firecrawl-config"], { input: configBytes, encoding: "utf8" });
    const { state, edit } = result.status === 0 ? JSON.parse(result.stdout) : { state: "conflict" };
    firecrawlState = state;
    if (edit) {
      const [start, end, replacement] = edit;
      configNext = Buffer.concat([configBytes.subarray(0, start), Buffer.from(replacement), configBytes.subarray(end)]).toString("utf8");
    }
  }
  const old = existsSync(at) ? readFileSync(at, "utf8") : "";
  const current = old ? JSON.parse(old) : {};
  if (!current || typeof current !== "object" || Array.isArray(current) ||
      (current.hooks && (typeof current.hooks !== "object" || Array.isArray(current.hooks)))) throw new Error("Invalid Codex hook configuration");
  const desired = entries.map(e => ({ event: e.event ?? "PreToolUse", group: { matcher: e.matcher, hooks: [{ type: "command",
    command: codexCommand(python, path.join(live, e.source), e.gate, e.mode),
    statusMessage: STATUS_MESSAGES[e.gate], timeout: e.timeout }] } }));
  const permission = { matcher: "^Bash$", hooks: [{ type: "command",
    command: codexCommand(python, path.join(live, "scripts/hooks/codex-policy-hook.py"), "permission-request"),
    statusMessage: "golems unattended: refuses commands needing a person's approval", timeout: 10 }] };
  const hooks = structuredClone(current.hooks ?? {});
  let matches = [];
  for (const [event, groups] of Object.entries(hooks)) {
    if (!Array.isArray(groups)) throw new Error("Invalid Codex hook groups");
    hooks[event] = groups.map((group, groupIndex) => {
      if (!Array.isArray(group.hooks)) throw new Error("Invalid Codex hook handlers");
      return { ...group, hooks: group.hooks.filter((h, handlerIndex) => {
        if (!/\/scripts\/hooks\/(codex-policy-hook\.py|codex-gate\.sh)/.test(String(h.command ?? ""))) return true;
        matches.push({ event, groupIndex, handlerIndex, group: { matcher: group.matcher, hooks: [h] } });
        return false;
      }) };
    }).filter(group => group.hooks.length);
  }
  for (const { event, group } of desired) hooks[event] = [...(hooks[event] ?? []), group];
  hooks.PermissionRequest = [...(hooks.PermissionRequest ?? []), permission];
  const next = `${JSON.stringify({ ...current, hooks }, null, 2)}\n`;
  const required = [...desired,
    { event: "PermissionRequest", group: permission }];
  const registered = matches.length === required.length && required.every(want =>
    matches.filter(m => m.event === want.event && isDeepStrictEqual(m.group, want.group)).length === 1);
  const source = entries.every(e => existsSync(path.join(live, e.source))) && existsSync(path.join(live, "scripts/hooks/codex-gate.sh"));
  // Native state keys are positional. Presence is evidence of persisted trust,
  // not proof that its hash still matches this definition (use native /hooks).
  const managedStates = matches.map(m => states[`${at}:${m.event.replace(/[A-Z]/g, (c, i) => (i ? "_" : "") + c.toLowerCase())}:${m.groupIndex}:${m.handlerIndex}`]);
  const trust = !enabled || managedStates.some(s => s?.enabled === false) ? "disabled"
    : !registered || managedStates.some(s => typeof s?.trusted_hash !== "string" || !s.trusted_hash.trim()) ? "missing"
    : "present-unverified";
  const backup = old && old !== next ? `${at}.golems-backup-${createHash("sha256").update(old).digest("hex")}` : null;
  if (backup) {
    regular(backup);
    if (existsSync(backup) && readFileSync(backup, "utf8") !== old) throw new Error("Codex hook backup collision");
  }
  return { at, old, next, enabled, registered, source, trust, refused: listed.filter(e => refused.includes(e.gate)).map(e => e.gate),
    backup, config, configOld, configNext, configWithoutFirecrawl, envScrub, firecrawl: firecrawlState,
    mode: old ? lstatSync(at).mode & 0o777 : 0o600 };
}

export function applyCodexHooks(plan) {
  if (!plan) return;
  assertCodexConfig(plan);
  if (!plan.enabled) throw new Error("Codex hooks are disabled by existing config; review that setting before installation");
  if (!plan.source) throw new Error("Codex policy adapter missing from selected hooks-live pin");
  regular(path.dirname(plan.config), true);
  regular(plan.config);
  const current = readConfigText(plan.config);
  if (current !== plan.configOld && current !== plan.configNext) {
    throw new Error("Codex config changed after planning; rerun the installer");
  }
  if (current !== plan.configNext) {
    const mode = current === null ? 0o600 : lstatSync(plan.config).mode & 0o777;
    mkdirSync(path.dirname(plan.config), { recursive: true });
    const stage = `${plan.config}.new-${randomUUID()}`;
    try {
      writeFileSync(stage, plan.configNext, { flag: "wx", mode });
      chmodSync(stage, mode);
      renameSync(stage, plan.config);
    } finally { rmSync(stage, { force: true }); }
  }
  if (plan.old === plan.next) return;
  if (plan.old) {
    const backup = plan.backup;
    regular(backup);
    if (existsSync(backup)) {
      if (readFileSync(backup, "utf8") !== plan.old) throw new Error("Codex hook backup collision");
    } else { writeFileSync(backup, plan.old, { flag: "wx", mode: plan.mode }); chmodSync(backup, plan.mode); }
  }
  mkdirSync(path.dirname(plan.at), { recursive: true });
  const stage = `${plan.at}.new-${randomUUID()}`;
  try {
    writeFileSync(stage, plan.next, { flag: "wx", mode: plan.mode });
    chmodSync(stage, plan.mode);
    renameSync(stage, plan.at);
  } finally { rmSync(stage, { force: true }); }
}

export function codexStatus(plan) {
  if (!plan) { console.log("codex wiring=absent (selected pin has no Codex manifest)"); return false; }
  const ok = plan.enabled && plan.registered && plan.source;
  console.log(`codex env-scrub=${plan.envScrub}`);
  if (plan.firecrawl) console.log(`codex firecrawl=${plan.firecrawl}`);
  console.log(`codex wiring=${ok ? "ok" : "drifted"} enabled=${plan.enabled} registered=${plan.registered} source=${plan.source} trust=${plan.trust} (verify definitions from plain codex with no --profile via /hooks)`);
  return !ok || plan.trust !== "present-unverified" || plan.envScrub !== "ok" || Boolean(plan.firecrawl && plan.firecrawl !== "ok");
}
