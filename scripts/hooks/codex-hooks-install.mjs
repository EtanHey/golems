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

const snake = (event) => event.replace(/[A-Z]/g, (c, i) => (i ? "_" : "") + c.toLowerCase());
const gateOf = (handler) => /codex-gate\.sh' '([^']+)'/.exec(String(handler?.command ?? ""))?.[1] ?? null;
const canonical = (v) => Array.isArray(v) ? `[${v.map(canonical).join(",")}]`
  : v && typeof v === "object" ? `{${Object.keys(v).sort().map(k => `${JSON.stringify(k)}:${canonical(v[k])}`).join(",")}}`
  : JSON.stringify(v);
// The hash Codex 0.180.0 keeps for an approved command hook (hooks/src/engine/discovery.rs
// normalize_command_hook, hook_hash): sha256 over canonical JSON of the event, its
// matcher and the handler with Codex's defaults filled in; unknown fields are dropped.
const NO_MATCHER = ["PreModelRequest", "PostModelRequest", "UserPromptSubmit", "Stop", "Interrupt"];
const CONTEXT_EVENTS = ["PreToolUse", "PostToolUse", "SessionStart", "UserPromptSubmit", "SubagentStart"];
export function codexHookHash(event, matcher, handler) {
  if (handler?.type !== "command" || typeof handler.command !== "string") return null;
  const given = Number.isInteger(handler.timeout) ? handler.timeout : undefined;
  const timeout = ["SessionEnd", "Interrupt"].includes(event) ? Math.min(Math.max(given ?? 1, 1), 3) : Math.max(given ?? 600, 1);
  const normal = { type: "command", command: handler.command, timeout, async: handler.async === true };
  if (typeof handler.statusMessage === "string") normal.statusMessage = handler.statusMessage;
  if (["continue", "block"].includes(handler.onFailure)) normal.onFailure = handler.onFailure;
  if (handler.includeWorkspaceRoots === true) normal.includeWorkspaceRoots = true;
  const limit = handler.additionalContextLimit;
  if (Number.isInteger(limit) && limit >= 0 && limit !== 2500 && CONTEXT_EVENTS.includes(event)) normal.additionalContextLimit = limit;
  const identity = { event_name: snake(event), hooks: [normal] };
  if (typeof matcher === "string" && !NO_MATCHER.includes(event)) identity.matcher = matcher;
  return `sha256:${createHash("sha256").update(canonical(identity)).digest("hex")}`;
}
export const outdatedHint = (plan) => `codex trust outdated: Codex skips ${plan.outdated.join(", ")} until they are approved again in /hooks`;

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
  console.log(plan.model === "drifted" ? "codex config.toml: would set model to " + plan.modelTarget : "codex model=" + plan.model);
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
  "human-confirm": "skills/golem-powers/human-confirm-gate/anchor.pins",
  "merge-gate": undefined };
// Each gate's one allowed matcher. merge-gate sees only T3's merge tool: Bash
// merges already reach it through the human-confirm entry.
const CODEX_MATCHERS = { "secret-result-guard": "mcp__.*", "m1-window-gate": "^Bash$", "secret-read-guard": "^Bash$",
  "merge-gate": "^mcp__(t3_code|t3-code|t3_code_direct|t3-code-direct|t3code)__pull_request_merge$" };
// Added after the owner had approved the others, so status names its own trust
// state. Native trust keys are positional: it stays LAST among PreToolUse entries.
const OWN_TRUST = ["merge-gate"];
const STATUS_MESSAGES = {
  "tmp-block": "golems tmp-block: keeps work out of /tmp",
  "git-guardian": "golems git-guardian: stops destructive git commands",
  "human-confirm": "golems human-confirm: Etan approves actions that can't be undone",
  "heredoc-guard": "golems heredoc-guard: stops hidden commands in here-documents",
  "m1-window-gate": "golems m1-window-gate: waits while the M1 is installing",
  "secret-read-guard": "golems secret-read-guard: stops commands that would print a secret",
  "secret-result-guard": "golems secret-read-guard: warns about key-shaped MCP results",
  "merge-gate": "golems merge-gate: a merge into the default branch needs a fresh preflight",
};

export function planCodexHooks({ manifest, host, live, source: releaseSource, commandRoot, codexHome, python = "python3", refused = [], firecrawl = false }) {
  live = releaseSource ? path.resolve(releaseSource) : live;
  const listed = manifest.codex_hosts?.[host];
  if (!listed) return null; // Old pins do not claim Codex support.
  for (const list of Object.values(manifest.codex_hosts)) {
    const gates = Array.isArray(list) ? list.map(e => e.gate) : [];
    if (!Array.isArray(list) || new Set(gates).size !== list.length || !gates.includes("tmp-block") ||
        !gates.includes("git-guardian") || list.length > 8) throw new Error("Invalid Codex policy manifest");
    for (const e of list) {
      if (!Object.hasOwn(CODEX_GATES, e.gate) || e.requiresPin !== CODEX_GATES[e.gate] ||
          (e.mode !== undefined && (e.gate !== "m1-window-gate" || e.mode !== "seat")) ||
          e.source !== "scripts/hooks/codex-policy-hook.py" ||
          (e.event ?? "PreToolUse") !== (e.gate === "secret-result-guard" ? "PostToolUse" : "PreToolUse") ||
          e.matcher !== (CODEX_MATCHERS[e.gate] ?? "^(Bash|apply_patch)$") || e.timeout !== 10) throw new Error("Invalid Codex policy entry");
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
  const guard = fileURLToPath(new URL("../ratchet/sync-m1.py", import.meta.url));
  let model = "no file", modelTarget, updated = configOld ?? "";
  if (configOld !== null) {
    const bytes = Buffer.from(configOld);
    const result = spawnSync(python, ["-I", "-B", guard, "--plan-model-config"], {
      input: bytes, encoding: "utf8", env: { PATH: process.env.PATH },
    });
    const { state, edit } = result.status === 0 ? JSON.parse(result.stdout) : { state: "unsafe" };
    model = state;
    if (edit) {
      const [start, end, target] = edit;
      modelTarget = target;
      updated = Buffer.concat([bytes.subarray(0, start), Buffer.from(target), bytes.subarray(end)]).toString("utf8");
    }
  }
  const configWithoutFirecrawl = envScrub === "missing" ? addEnvScrub(updated, text => readConfig(text)?.envScrub) : updated;
  let configNext = configWithoutFirecrawl;
  let firecrawlState;
  if (firecrawl) {
    const configBytes = Buffer.from(configNext ?? "");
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
    command: codexCommand(python, path.join(commandRoot ?? live, e.source), e.gate, e.mode),
    statusMessage: STATUS_MESSAGES[e.gate], timeout: e.timeout }] } }));
  const permission = { matcher: "^Bash$", hooks: [{ type: "command",
    command: codexCommand(python, path.join(commandRoot ?? live, "scripts/hooks/codex-policy-hook.py"), "permission-request"),
    statusMessage: "golems unattended: refuses commands needing a person's approval", timeout: 10 }] };
  const required = [...desired,
    { event: "PermissionRequest", group: permission }];
  // On a client a reinstall replaces each of our handlers at its own event, group and
  // handler index, so positional trust keys stay put. Only a handler under another
  // matcher, a double or a retired one is removed. The owner keeps re-appending.
  const pending = new Map(host === "client" ? required.map(want => [`${want.event} ${gateOf(want.group.hooks[0])}`, want]) : []);
  const hooks = structuredClone(current.hooks ?? {});
  const place = new Map();  // another tool's handler -> its key before this install
  let matches = [];
  for (const [event, groups] of Object.entries(hooks)) {
    if (!Array.isArray(groups)) throw new Error("Invalid Codex hook groups");
    hooks[event] = groups.map((group, groupIndex) => {
      if (!Array.isArray(group.hooks)) throw new Error("Invalid Codex hook handlers");
      return { ...group, hooks: group.hooks.flatMap((h, handlerIndex) => {
        if (!/\/scripts\/hooks\/(codex-policy-hook\.py|codex-gate\.sh)/.test(String(h?.command ?? ""))) {
          place.set(h, `${snake(event)}:${groupIndex}:${handlerIndex}`);
          return [h];
        }
        matches.push({ event, groupIndex, handlerIndex, group: { matcher: group.matcher, hooks: [h] } });
        const key = `${event} ${gateOf(h)}`, want = pending.get(key);
        if (!want || group.matcher !== want.group.matcher) return [];
        pending.delete(key);
        return [want.group.hooks[0]];
      }) };
    }).filter(group => group.hooks.length);
  }
  for (const { event, group } of required) {
    if (host !== "client" || pending.has(`${event} ${gateOf(group.hooks[0])}`)) hooks[event] = [...(hooks[event] ?? []), group];
  }
  // Removing one of ours can still shift another tool's hook; say so, never silently.
  const moved = host !== "client" ? [] : Object.entries(hooks).flatMap(([event, groups]) => groups.flatMap((group, g) => group.hooks.flatMap((h, i) => {
    const was = place.get(h), now = `${snake(event)}:${g}:${i}`;
    return was && was !== now ? [`codex hooks.json: another tool's hook moved from ${was} to ${now}; check it in /hooks`] : [];
  })));
  const next = `${JSON.stringify({ ...current, hooks }, null, 2)}\n`;
  const registered = matches.length === required.length && required.every(want =>
    matches.filter(m => m.event === want.event && isDeepStrictEqual(m.group, want.group)).length === 1);
  const source = entries.every(e => existsSync(path.join(live, e.source))) && existsSync(path.join(live, "scripts/hooks/codex-gate.sh"));
  // Native state keys are positional. A stored hash that no longer matches the
  // definition at that position is an approval Codex ignores: it skips that hook.
  const stateOf = m => states[`${at}:${snake(m.event)}:${m.groupIndex}:${m.handlerIndex}`];
  const stale = m => {
    const stored = stateOf(m)?.trusted_hash;
    return typeof stored === "string" && stored.trim() !== "" && stored !== codexHookHash(m.event, m.group.matcher, m.group.hooks[0]);
  };
  // The approval is compared with the definition really at that position, apart from
  // whether that definition is the one we register: an edited handler reads outdated.
  // Disabled, then an absent approval, still win over outdated.
  const trustOf = (ok, list) => !enabled || list.some(m => stateOf(m)?.enabled === false) ? "disabled"
    : list.some(m => typeof stateOf(m)?.trusted_hash !== "string" || !stateOf(m).trusted_hash.trim()) ? "missing"
    : list.some(stale) ? "outdated"
    : !ok ? "missing"
    : "present-unverified";
  const trust = trustOf(registered, matches);
  const outdated = matches.filter(stale).map(m => gateOf(m.group.hooks[0]) ?? `${snake(m.event)}:${m.groupIndex}:${m.handlerIndex}`);
  const gateTrust = Object.fromEntries(desired.flatMap(({ event, group }, i) => {
    if (!OWN_TRUST.includes(entries[i].gate)) return [];
    const found = matches.filter(m => m.event === event && gateOf(m.group.hooks[0]) === entries[i].gate);
    return [[entries[i].gate, trustOf(found.length === 1 && isDeepStrictEqual(found[0].group, group), found)]];
  }));
  const backup = old && old !== next ? `${at}.golems-backup-${createHash("sha256").update(old).digest("hex")}` : null;
  if (backup) {
    regular(backup);
    if (existsSync(backup) && readFileSync(backup, "utf8") !== old) throw new Error("Codex hook backup collision");
  }
  return { at, old, next, enabled, registered, source, trust, outdated, moved, gateTrust, refused: listed.filter(e => refused.includes(e.gate)).map(e => e.gate),
    backup, config, configOld, configNext, configWithoutFirecrawl, envScrub, model, modelTarget, firecrawl: firecrawlState,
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
  for (const line of plan.moved ?? []) console.log(line);
}

export function codexStatus(plan) {
  if (!plan) { console.log("codex wiring=absent (selected pin has no Codex manifest)"); return false; }
  const ok = plan.enabled && plan.registered && plan.source;
  console.log(`codex env-scrub=${plan.envScrub}`);
  console.log(`codex model=${plan.model}`);
  if (plan.firecrawl) console.log(`codex firecrawl=${plan.firecrawl}`);
  console.log(`codex wiring=${ok ? "ok" : "drifted"} enabled=${plan.enabled} registered=${plan.registered} source=${plan.source} trust=${plan.trust} (verify definitions from plain codex with no --profile via /hooks)`);
  for (const [gate, state] of Object.entries(plan.gateTrust ?? {})) console.log(`codex ${gate} trust=${state}`);
  if (plan.outdated?.length) console.log(outdatedHint(plan));
  return !ok || plan.trust !== "present-unverified" || plan.envScrub !== "ok" || plan.model === "drifted" || Boolean(plan.firecrawl && plan.firecrawl !== "ok");
}
