#!/usr/bin/env node
// install-hooks — wire Claude Code hooks from ONE pinned golems tree (GO-5 S14).
// scripts/hooks/install-hooks.sh --host mbp|client [--source <release dir>] [--apply] [--update [<sha>]] [--python <abs path>] [--node <abs path>] [--restore-live]
// scripts/hooks/install-hooks.sh --host mbp --status [--python <abs path>]
// node scripts/hooks/install-hooks.mjs --host client --source <release dir> --migrate-owner-install [--apply]
// Only --update moves the locked, detached hooks-live pin (default origin/master).
// Even dry runs use its manifest unless --manifest overrides it. Symlink hooks
// to preserve shared imports. Leave external scripts alone, wrapping only as declared.
// Dry-run by default. Apply backs up displaced files and changed settings.
import { spawnSync } from "node:child_process";
import { chmodSync, copyFileSync, existsSync, lstatSync, mkdirSync, readdirSync, readFileSync, readlinkSync, realpathSync, renameSync,
  rmSync, statSync, symlinkSync, unlinkSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import { hookDriftPaths } from "./hook-paths.mjs";
import { installContextFleetJobs, reportFleetJobsStatus } from "./fleet-jobs.mjs";
import { prepareFirecrawlConfig, reportFirecrawlStatus } from "./firecrawl-services.mjs";
import { fileURLToPath, pathToFileURL } from "node:url";
import { isDeepStrictEqual } from "node:util";
import { machineHost } from "./machine-host.mjs";
import { REPAIR_REASON, failClosedCommand, permissionGuardCommand } from "./command-guards.mjs";
import { planCheckoutCodex, applyCodexHooks, assertCodexConfig, codexStatus, logCodexPlan, CODEX_TRUST_HINT } from "./codex-hooks-install.mjs";
import { MIN_HOOK_PYTHON, HOOK_PYTHON_CANDIDATES, pathPython, pythonProblem, resolveHookPython, resolveCheckoutNode, recordHookNode } from "./hook-interpreters.mjs";
export { MIN_HOOK_PYTHON, HOOK_PYTHON_CANDIDATES, pathPython, pythonVersion, resolveHookPython } from "./hook-interpreters.mjs";

// E1 deletions are forbidden anywhere in the manifest.
export const E1_DELETED = [
  "concurrency-budget-gate", "monitor-law-gate", "idle-dwell-gate", "/tmp/.claude_voice_disabled",
  "subagent_start.py", "subagent_stop.py", "post_tool_use_format.py", "orc-precompact-trigger.py",
];

const here = path.dirname(fileURLToPath(import.meta.url));
const WRAPPER_SRC = path.join(here, "fail-open.py");
const LOCK_REASON = "GO-5 pinned hook source; move only with scripts/hooks/install-hooks.sh --update";
// Protocol 2 = --budget watchdog (#656 R1 F2); an older launcher would read --budget as the hook path.
const supportsFailClosed = (bytes) => /^FAIL_CLOSED_PROTOCOL = 2\b/m.test(bytes.toString());

// The fail-closed (policy gate) and fail-open (PermissionRequest) /bin/sh guards live in command-guards.mjs; re-exported here.
export { REPAIR_REASON, failClosedCommand, permissionGuardCommand };
// The interpreter a registered launcher command runs, guarded or not.
const commandPython = (command) => /(?:^|\s)(\S+)(?: -[A-Za-z]+)* \S*golems-fail-open\.py/
  .exec(String(command).replace(/'|\$\(/g, " "))?.[1] ?? String(command).split(" ")[0];

function die(message, code = 1) {
  process.stderr.write(`install-hooks: ${message}\n`);
  process.exit(code);
}

function gitProcess(cwd, args, options = {}) {
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith("GIT_")));
  return spawnSync("git", ["--no-optional-locks", "-C", cwd, "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
    "--no-replace-objects", ...args], { encoding: "utf8", ...options, env });
}
function git(cwd, ...args) {
  const r = gitProcess(cwd, args);
  return r.status === 0 ? r.stdout.trim() : null;
}

function mustGit(cwd, ...args) {
  const r = gitProcess(cwd, args);
  if (r.status !== 0) die(`git ${args.join(" ")} failed: ${r.stderr.trim()}`);
  return r.stdout.trim();
}

function parseArgs(argv) {
  const o = { apply: false, status: false, update: null, host: null,
    repo: path.join(homedir(), "Gits/golems"), manifest: null, python: null, node: null };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--apply") o.apply = true;
    else if (a === "--dry-run") o.apply = false;
    else if (a === "--status") o.status = true;
    else if (a === "--migrate-owner-install") o.migrateOwnerInstall = true;
    else if (a === "--restore-live") o.restoreLive = true;
    else if (a === "--update") o.update = argv[i + 1] && !argv[i + 1].startsWith("--") ? argv[++i] : "origin/master";
    else if (["--host", "--repo", "--manifest", "--python", "--node", "--source"].includes(a) && argv[i + 1]) o[a.slice(2)] = argv[++i];
    else die(`unknown or incomplete argument: ${a}`, 64);
  }
  if (!o.host) die("--host <mbp|client> is required", 64);
  if (o.node && (o.status || o.source)) die("--node repairs owner installations; use it without --status or --source", 64);
  if (o.migrateOwnerInstall && (!o.source || o.host !== "client")) die("--migrate-owner-install requires --host client --source <release dir>", 64);
  return o;
}

function stamp() {
  return new Date().toISOString().replace(/[:.]/g, "").replace("T", "-").slice(0, 17);
}

const NO_PYTHON = `no acceptable hook interpreter (absolute, Python >= ${MIN_HOOK_PYTHON.join(".")}; tried `;
const tried = (o) => (o.python ? [o.python] : [...HOOK_PYTHON_CANDIDATES, "PATH python3"]).join(", ");

const retiredList = "standards/retired-layers.json";
function retiredHookNames(text) {
  if (text === null) return new Set(); // Older pins predate the list.
  const { layers } = JSON.parse(text);
  return new Set(layers.flatMap(({ hooks = [] }) => {
    if (!Array.isArray(hooks) || hooks.some(name => typeof name !== "string" || !/^[\w-][\w.-]*$/.test(name)))
      die("invalid hooks in " + retiredList + ": expected a list of file names");
    return hooks;
  }));
}

function context(o, sha) {
  const retiredHooks = retiredHookNames(git(o.repo, "show", sha + ":" + retiredList));
  const text = o.manifest ? readFileSync(o.manifest, "utf8") : git(o.repo, "show", `${sha}:scripts/hooks/manifest.json`);
  if (text === null) die(`pinned manifest missing at ${sha}; refusing invoking-checkout fallback`);
  for (const name of E1_DELETED) {
    if (text.includes(name)) die(`REFUSED: ${name} is E1-deleted; it is never linked or registered`);
  }
  const manifest = JSON.parse(text);
  const hosts = manifest.hosts;
  // Validate every host before status, dry-run, or apply can use the manifest.
  // Claude Code reads seconds; millisecond-looking values can stall for hours.
  for (const [host, hooks] of Object.entries(hosts ?? {})) {
    for (const e of hooks) {
      if (e.timeout === undefined && e.event !== "PreToolUse") continue;
      if (!Number.isInteger(e.timeout) || e.timeout < 1 || e.timeout > 120) {
        die(`REFUSED: ${host}/${e.id} timeout must be an integer in 1..120 seconds${e.timeout === undefined ? " (required for PreToolUse)" : `; got ${JSON.stringify(e.timeout)}`}`);
      }
      // The watchdog budget (timeout - 1 s) must be >= 1 s and under the timeout.
      if (e.command?.includes(" --fail-closed ") && e.timeout < 2) {
        die(`REFUSED: ${host}/${e.id} is fail-closed and needs a timeout >= 2 seconds for its watchdog budget`);
      }
      // A fail-closed PermissionRequest would deny every prompt in every session.
      if (e.event === "PermissionRequest" && e.command?.includes("--fail-closed")) {
        die(`REFUSED: ${host}/${e.id} is a PermissionRequest hook and must fail open (no --fail-closed)`);
      }
    }
  }
  const entries = hosts?.[o.host];
  if (!Array.isArray(entries)) die(`manifest ${o.manifest ?? sha} has no host "${o.host}"`);
  const hooksDir = path.join(homedir(), ".claude", "hooks");
  const live = path.join(o.repo, ".worktrees", "hooks-live");
  const settingsPath = path.join(homedir(), ".claude", "settings.json");
  const { hookNode, cloneRoot } = resolveCheckoutNode(entries, hooksDir, settingsPath, o);
  if (hookNode?.problem && !o.status) die(`hook-node BAD: ${hookNode.problem}; refusing installation; repair with --node <path> (absolute executable Node)`);
  const node = hookNode?.path ?? "";
  // --python overrides the candidates for this run; it is validated the same way.
  const hookPython = resolveHookPython({ override: o.python, pathPython: pathPython() });
  // Refuse before anything (the Codex config check included) runs an interpreter.
  if (!hookPython && !o.status) die(`${NO_PYTHON}${tried(o)}); refusing installation`);
  const python = hookPython?.python ?? "python3";
  const expand = (s) => s.replaceAll("{home}", homedir()).replaceAll("{hooks}", hooksDir).replaceAll("{live}", live)
    .replaceAll("{node}", node).replaceAll("{python}", python);
  // A harness timeout fails OPEN, so a fail-closed gate's watchdog budget sits
  // 1 s under its manifest timeout (5 s -> 4 s, 10 s -> 9 s; #656 R1 F2).
  const claudeCommand = (e) => (e.command.includes(" --fail-closed ")
    ? failClosedCommand(expand(e.command.replace(" --fail-closed ", ` --fail-closed --budget ${Math.max(1, e.timeout - 1)} `)))
    : e.event === "PermissionRequest" ? permissionGuardCommand(expand(e.command)) : expand(e.command));
  const golems = entries.filter((e) => e.kind === "golems").map((e) => ({
    ...e, at: path.join(hooksDir, e.link), to: path.join(live, e.source), cmd: claudeCommand(e),
  }));
  const wrapped = entries.filter((e) => e.kind === "wrapped-external").map((e) => ({ ...e, cmd: expand(e.command) }));
  // A pinned Codex gate (human-confirm) is refused, never registered, until its
  // anchor pin carries an owner fingerprint at the selected sha, as on Claude.
  const codexRefused = (manifest.codex_hosts?.[o.host] ?? []).filter((e) => e.requiresPin && !pinReady(o, sha, e)).map((e) => e.gate);
  const codexContext = planCheckoutCodex(manifest, o.host, { live, hookPython, refused: codexRefused });
  return { ...codexContext, retiredHooks, fleetJobs: manifest.fleet_hosts?.includes(o.host) === true, entries, golems, wrapped, hooksDir, live, hookPython, hookNode, settingsPath, cloneRoot, driftPaths: hookDriftPaths(manifest) };
}

export function readSettings(settingsPath) {
  if (!existsSync(settingsPath)) return { text: "", json: {}, canonical: true, mode: 0o600 };
  const text = readFileSync(settingsPath, "utf8");
  const json = JSON.parse(text);
  const mode = statSync(settingsPath).mode & 0o777;
  return { text, json, canonical: `${JSON.stringify(json, null, 2)}\n` === text, mode };
}

function checkSettings(ctx, settings, pending) {
  let current;
  try { current = readSettings(ctx.settingsPath); } catch { /* An edit may still be in progress. */ }
  if (current?.text !== settings.text || current.mode !== settings.mode) {
    if (pending) unlinkSync(pending);
    die("settings.json changed or became unreadable during installation. Check the file and run the installer again.");
  }
}

export function hookSpec(e) {
  let command = e.cmd;
  if (e.event === "Stop" && command.includes("stop-telemetry.mjs ")) {
    if (!Number.isInteger(e.timeout) || e.timeout < 1) throw new Error(`Stop telemetry ${e.id} requires a manifest timeout`);
    const outerMs = e.timeout * 1000;
    const budgetMs = e.async === true ? 30000 : outerMs - Math.min(2000, outerMs / 2);
    command = command.replace(`stop-telemetry.mjs ${e.id} --`, `stop-telemetry.mjs ${e.id} --timeout-ms ${budgetMs} --`);
  }
  return { type: "command", command, ...(e.timeout ? { timeout: e.timeout } : {}),
    ...(e.async === undefined ? {} : { async: e.async }) };
}

// Replace each managed hook's command in place (same event + matcher), drop
// stale duplicates of it, append a new matcher group if none matched.
export function desiredHooks(current, managed, ctx) {
  const hooks = structuredClone(current ?? {});
  // A filename alone cannot establish ownership on another event.
  const misplaced = [];
  for (const e of managed) {
    const want = hookSpec(e);
    for (const { event, hook } of registrationMatches(hooks, e)) {
      if (managed.some(other => other.event === event && other.match === e.match)) continue;
      if (hook.command === want.command || (ctx && golemsOwned(ctx, hook.command))) {
        misplaced.push({ event, command: hook.command });
      }
    }
  }
  withoutRetired(hooks, misplaced);
  for (const e of managed) {
    const want = hookSpec(e);
    let placed = false;
    const groups = hooks[e.event] ?? [];
    for (const g of groups) {
      g.hooks = g.hooks.flatMap((h) => {
        if (!String(h.command ?? "").includes(e.match)) return [h];
        if (!placed && (g.matcher ?? null) === (e.matcher ?? null)) {
          placed = true;
          return [want];
        }
        return [];
      });
    }
    hooks[e.event] = groups.filter((g) => g.hooks.length > 0);
    if (!placed) hooks[e.event].push({ ...(e.matcher ? { matcher: e.matcher } : {}), hooks: [want] });
  }
  return hooks;
}

// Deregister refused gates: drop every command of theirs from their event.
export function withoutHooks(hooks, refused) {
  for (const e of refused) {
    hooks[e.event] = (hooks[e.event] ?? []).map((g) => ({
      ...g, hooks: (g.hooks ?? []).filter((h) => !String(h.command ?? "").includes(e.match)) }))
      .filter((g) => g.hooks.length > 0);
    if (hooks[e.event].length === 0) delete hooks[e.event];
  }
  return hooks;
}

// Ownership follows executed paths, never paths passed as data (#661).
const INTERPRETER = /^(python[0-9.]*|node|bun|bash|sh|zsh)$/;
// Match a literal executable or script operand. Never search arguments for a filename.
export function retiredScript(command, dir, names) {
  if (!names?.size || typeof command !== "string") return;
  const words = command.trim().match(/"[^"]*"(?=\s|$)|'[^']*'(?=\s|$)|\S+/g)?.map(word => word.replace(/^(['"])(.*)\1$/, "$2"));
  if (!words) return;
  let script = words[0];
  if (INTERPRETER.test(path.basename(script))) {
    let i = 1;
    if (path.basename(script).startsWith("python")) while (/^-[BIOSsuE]+$/.test(words[i])) i++;
    if (words[i] === "--") i++;
    script = words[i];
  }
  if (!script) return;
  const name = path.basename(script);
  if (names.has(name) && script === path.join(dir, name)) return name;
}
function unwrapFailClosed(command) {
  const body = /^\/bin\/sh -c '([\s\S]*)'$/.exec(command)?.[1]?.replaceAll("'\\''", "'");
  const run = /^out=\$\(([\s\S]*)\); s=\$\?;/.exec(body ?? "")?.[1];
  // Only our exact generated guards grant ownership of their inner command.
  return run && (failClosedCommand(run) === command || permissionGuardCommand(run) === command) ? run : command;
}
function executedPaths(command) {
  const tokens = unwrapFailClosed(String(command ?? "")).trim().split(/\s+/).map((t) => t.replace(/^['"]|['"]$/g, "")).filter(Boolean);
  if (!tokens.length) return [];
  if (!INTERPRETER.test(path.basename(tokens[0]))) return [tokens[0]];
  const script = tokens.slice(1).find((t) => !t.startsWith("-"));
  return script ? [tokens[0], script] : [tokens[0]];
}
// The executed path, as an owned location: launcher, hooks-live, or a hooks-dir link into it.
function ownedPath(ctx, p) {
  if (p === path.join(ctx.hooksDir, "golems-fail-open.py") || p.startsWith(`${ctx.live}/`)) return true;
  const prefix = `${ctx.hooksDir}/`;
  return p.startsWith(prefix) && intoLive(ctx, path.join(ctx.hooksDir, p.slice(prefix.length).split("/")[0]));
}
function golemsOwned(ctx, command) {
  return executedPaths(command).some((p) => ownedPath(ctx, p));
}
// Lexical: `..` is normalized before the prefix test, so a link that resolves
// outside hooks-live is not golems' (#661 review F3).
function intoLive(ctx, at) {
  try {
    return lstatSync(at).isSymbolicLink() && path.resolve(path.dirname(at), readlinkSync(at)).startsWith(`${ctx.live}/`);
  } catch { return false; }
}
// A readable name: the launcher's target under hooks/, else the executed path under hooks/ or hooks-live.
function retiredName(ctx, command) {
  const tokens = unwrapFailClosed(String(command)).split(/\s+/).map((t) => t.replace(/^['"]|['"]$/g, ""));
  const launcher = tokens.indexOf(path.join(ctx.hooksDir, "golems-fail-open.py"));
  const target = launcher >= 0 ? tokens.slice(launcher + 1).find((t, i, args) => !t.startsWith("-") && args[i - 1] !== "--budget") : null;
  const p = target ?? executedPaths(command).find((x) => ownedPath(ctx, x)) ?? tokens.at(-1);
  for (const root of [ctx.hooksDir, ctx.live]) if (p.startsWith(`${root}/`)) return p.slice(root.length + 1);
  return p;
}
const groupsOf = (groups) => (Array.isArray(groups) ? groups : []);
const handlersOf = (group) => (Array.isArray(group?.hooks) ? group.hooks : []);
export function retiredRegistrations(ctx, hooks) {
  const found = [];
  for (const [event, groups] of Object.entries(hooks ?? {})) {
    for (const g of groupsOf(groups)) {
      for (const h of handlersOf(g)) {
        const command = String(h?.command ?? "");
        const name = retiredScript(h?.command, ctx.hooksDir, ctx.retiredHooks);
        if (name) {
          found.push({ event, command, name });
          continue;
        }
        if (ctx.entries.some((e) => e.match && command.includes(e.match))) continue;
        if (!golemsOwned(ctx, command)) {
          const script = executedPaths(command).at(-1);
          if (event === "SessionStart" && script && /^[\w.-]+\.py$/.test(path.basename(script)))
            console.log(`${path.basename(script)} external(registered) (${event})`);
          continue;
        }
        found.push({ event, command, name: retiredName(ctx, command) });
      }
    }
  }
  return found;
}
// Preserve mixed groups and pre-existing empty or malformed foreign entries (#661).
export function withoutRetired(hooks, retired) {
  const drop = new Set(retired.map((r) => `${r.event}\0${r.command}`));
  for (const event of new Set(retired.map((r) => r.event))) {
    if (!Array.isArray(hooks[event])) continue;
    let emptied = false;
    hooks[event] = hooks[event].flatMap((g) => {
      const kept = handlersOf(g).filter((h) => !drop.has(`${event}\0${String(h?.command ?? "")}`));
      if (kept.length === handlersOf(g).length) return [g];
      if (kept.length) return [{ ...g, hooks: kept }];
      emptied = true;
      return [];
    });
    if (emptied && hooks[event].length === 0) delete hooks[event];
  }
  return hooks;
}
export function danglingGolemsLinks(ctx) {
  if (!existsSync(ctx.hooksDir)) return [];
  const linked = new Set(ctx.entries.filter((e) => e.link).map((e) => e.link));
  return readdirSync(ctx.hooksDir).filter((name) => !linked.has(name) && !ctx.retiredHooks?.has(name) && !/\.bak/.test(name))
    .filter((name) => intoLive(ctx, path.join(ctx.hooksDir, name)) && !existsSync(path.join(ctx.hooksDir, name)));
}

export function linkState(at, to) {
  let st;
  try {
    st = lstatSync(at);
  } catch {
    return "missing";
  }
  if (!st.isSymbolicLink()) return "copy(not link)";
  if (!existsSync(at)) return "dangling";
  return readlinkSync(at) === to ? "ok" : `foreign(${readlinkSync(at)})`;
}

// hooks-live's HEAD only when hooks-live IS a worktree root. rev-parse walks up,
// so a stray non-worktree dir would otherwise report, and --update would then
// move, the main checkout (#488-b N2).
function liveHead(live) {
  if (!existsSync(live)) return null;
  const top = git(live, "rev-parse", "--show-toplevel");
  if (!top || realpathSync(top) !== realpathSync(live)) return null;
  return git(live, "rev-parse", "HEAD");
}

function selectedPin(o, live) {
  const current = liveHead(live);
  if (current && (!o.update || o.status)) return current;
  if (o.apply && !o.status) mustGit(o.repo, "fetch", "-q", "origin", "master");
  const sha = git(o.repo, "rev-parse", "--verify", `${o.status ? "origin/master" : o.update ?? "origin/master"}^{commit}`);
  if (!sha) die(`cannot resolve selected hook pin in ${o.repo}`);
  return sha;
}
function pinLive(o, live, sha, dirs = []) {
  const current = liveHead(live);
  if (current && !o.update) {
    if (o.apply) { purgeBytecode(live, dirs); relock(o.repo, live); }
    return `hooks-live: keep ${current}`;
  }
  if (!o.apply) {
    if (current) return `hooks-live: move ${current} -> ${sha}`;
    return `hooks-live: create at ${sha}${existsSync(live) ? " (a non-worktree dir there would be moved aside)" : ""}`;
  }
  if (!current) {
    if (spawnSync("python3", [path.join(here, "../repogolem/worktree-disk-floor.py"), live], { stdio: "inherit" }).status !== 0) die("worktree creation refused: disk floor");
    if (existsSync(live)) {
      const aside = `${live}.bak-${stamp()}`;
      renameSync(live, aside);
      console.log(`hooks-live: not a worktree; moved aside to ${aside}`);
    }
    // A registration of this path may survive (missing, maybe locked). Unlock
    // only this path (git resolves symlinks) and add over its record; never a
    // repo-wide prune, never another tree's lock (#488 F1, #488-b N3/N4).
    gitProcess(o.repo, ["worktree", "unlock", live]);
    mustGit(o.repo, "worktree", "add", "-q", "-f", "--detach", live, sha);
  } else if (current !== sha) {
    assertLiveClean(live, dirs);
    purgeBytecode(live, dirs);
    mustGit(live, "checkout", "-q", "--detach", sha);
  }
  purgeBytecode(live, dirs);
  relock(o.repo, live);
  return `hooks-live: pinned at ${sha}`;
}

// AIDEV-NOTE: never install-and-deny. An entry with `requiresPin` (the
// human-confirm gate's committed anchor fingerprints) is only active when that
// file at the pinned sha holds >=1 fingerprint; otherwise it is unlinked and
// deregistered. Grammar shared with tokens.parse_pins via
// skills/golem-powers/human-confirm-gate/tests/pin-vectors.json.
// Order: gate merges -> owner runs golems-confirm-pin -> pin PR merges -> install.
const PIN_LINE = /^(?:#[\x20-\x7e]*|[0-9a-f]{64}(?: +[A-Za-z0-9._-]+)?)?$/;
export function pinnedFingerprints(raw) {
  if (raw === undefined || raw === null) return 0;
  const bytes = Buffer.isBuffer(raw) ? raw : Buffer.from(String(raw), "utf8");
  if (bytes.some((b) => b !== 0x0a && (b < 0x20 || b > 0x7e))) return 0;
  const lines = bytes.toString("latin1").split("\n");
  if (!lines.every((l) => PIN_LINE.test(l))) return 0;
  return new Set(lines.filter((l) => l && !l.startsWith("#")).map((l) => l.slice(0, 64))).size;
}

function pinReady(o, sha, e) {
  if (!e.requiresPin) return true;
  const r = gitProcess(o.repo, ["show", `${sha}:${e.requiresPin}`], { encoding: null });
  return r.status === 0 && pinnedFingerprints(r.stdout) > 0;
}

// git as --status must run it against hooks-live: repo config cannot answer for
// the worktree (fsmonitor/untracked cache) and replace refs cannot swap objects.
function liveGitProcess(live, args, options = {}) {
  const dir = git(live, "rev-parse", "--absolute-git-dir");
  if (!dir) return { status: 1, stdout: "", stderr: "cannot resolve live git directory" };
  return gitProcess(live, [`--git-dir=${dir}`, `--work-tree=${path.resolve(live)}`, ...args], options);
}
function liveGit(live, ...args) {
  const r = liveGitProcess(live, args);
  return r.status === 0 ? r.stdout.trim() : null;
}
function mustLiveGit(live, ...args) {
  const r = liveGitProcess(live, args);
  if (r.status !== 0) die(`live git ${args.join(" ")} failed: ${r.stderr?.trim()}`);
  return r.stdout.trim();
}

// Import dirs of every launcher-run Python hook (its source dir, or the dir of
// a single-file source) plus _shared. Hooks run with -B, so nothing in
// hooks-live legitimately writes bytecode there.
function importDirs(ctx) {
  const dirs = new Set(["skills/golem-powers/_shared"]);
  for (const e of ctx.golems.filter((g) => g.command?.includes("golems-fail-open.py"))) {
    dirs.add(e.source.endsWith(".py") ? path.posix.dirname(e.source) : e.source);
  }
  return [...dirs];
}

// AIDEV-NOTE: porcelain alone trusts the index. Index flags and replace refs
// are reported, and every Python hook's import dirs (see importDirs) are
// compared byte-for-byte with HEAD, so hidden edits and ignored extras
// (compiled modules, caches, shadow packages) show.
function treeIntegrity(ctx, head) {
  const problems = [];
  const flags = liveGit(ctx.live, "ls-files", "-v");
  const hidden = flags === null ? null : flags.split("\n").filter((l) => /^(S|[a-z]) /.test(l)).map((l) => l.slice(2));
  if (hidden === null || hidden.length) problems.push(`INDEX FLAGS hide ${hidden === null ? "? (ls-files failed)" : `${hidden.length} path(s): ${hidden.slice(0, 5).join(", ")}`}`);
  const replaced = liveGit(ctx.live, "for-each-ref", "--format=%(refname)", "refs/replace/");
  if (replaced === null || replaced) problems.push(`REPLACE REFS present: ${replaced === null ? "? (for-each-ref failed)" : replaced.split("\n").length}`);
  {
    const id = "hooks";
    const dirs = importDirs(ctx);
    const listing = liveGit(ctx.live, "ls-tree", "-r", "-z", "--full-tree", head, "--", ...dirs);
    if (listing === null) return [...problems, `${id} cannot list HEAD`];
    const tracked = new Map(listing.split("\0").filter(Boolean).map((row) => {
      const [meta, file] = row.split("\t");
      const [mode, , sha] = meta.split(" ");
      return [file, { mode, sha }];
    }));
    const onDisk = [];
    const walk = (rel) => {
      for (const name of readdirSync(path.join(ctx.live, rel))) {
        const child = path.posix.join(rel, name);
        const st = lstatSync(path.join(ctx.live, child));
        if (st.isDirectory()) walk(child);
        else onDisk.push(child);
      }
    };
    for (const dir of dirs) if (existsSync(path.join(ctx.live, dir))) walk(dir);
    const extra = onDisk.filter((f) => !tracked.has(f));
    const missing = [...tracked.keys()].filter((f) => !onDisk.includes(f));
    const regular = onDisk.filter((f) => tracked.has(f) && !lstatSync(path.join(ctx.live, f)).isSymbolicLink());
    const r = regular.length === 0 ? { status: 0, stdout: "" }
      : liveGitProcess(ctx.live, ["hash-object", "--no-filters", "--stdin-paths"],
        { input: `${regular.join("\n")}\n` });
    const hashes = r.status === 0 ? r.stdout.trim().split("\n") : [];
    const changed = regular.filter((f, i) => hashes[i] !== tracked.get(f).sha || tracked.get(f).mode === "120000");
    changed.push(...onDisk.filter((f) => tracked.has(f) && lstatSync(path.join(ctx.live, f)).isSymbolicLink()
      && tracked.get(f).mode !== "120000"));
    if (r.status !== 0) problems.push(`${id} cannot hash its import dirs`);
    for (const [label, list] of [["differ from HEAD", changed], ["unexpected (untracked or ignored)", extra], ["missing", missing]]) {
      if (list.length) problems.push(`${id} import files ${label}: ${list.length} (${list.slice(0, 5).join(", ")})`);
    }
  }
  return problems;
}

// The recorded pin lets --status notice a hooks-live HEAD moved outside --apply.
const pinRecord = (ctx) => path.join(ctx.hooksDir, "golems-hooks-live.sha");

function relock(repo, live) {
  gitProcess(repo, ["worktree", "unlock", live]);
  mustGit(repo, "worktree", "lock", "--reason", LOCK_REASON, live);
}

// Only untracked regular bytecode / real cache directories are disposable, never a symlink or a tracked edit.
function derivedPath(live, rel) {
  const parts = rel.split("/");
  const cache = parts.indexOf("__pycache__");
  if (cache < 0 && !rel.endsWith(".pyc")) return null;
  const limit = cache < 0 ? parts.length : cache + 1;
  let prefix = live;
  for (const part of parts.slice(0, limit)) {
    prefix = path.join(prefix, part);
    try { if (lstatSync(prefix).isSymbolicLink()) return null; }
    catch (error) { if (error.code !== "ENOENT") throw error; }
  }
  return parts.slice(0, limit).join("/");
}
function liveDirty(live, dirs = []) {
  if (!liveHead(live)) return false;
  const rows = mustLiveGit(live, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored=no").split("\0").filter(Boolean);
  const dirty = rows.some((row) => !row.startsWith("?? ") || !derivedPath(live, row.slice(3)));
  const flags = mustLiveGit(live, "ls-files", "-v", "-z");
  const ignoredHooks = mustLiveGit(live, "ls-files", "--others", "--ignored", "--exclude-standard", "-z",
    "--", "scripts/hooks", "skills/golem-powers", ...dirs).split("\0").filter(Boolean);
  return dirty || /(^|\0)[a-zS]/.test(flags) || ignoredHooks.some((rel) => !derivedPath(live, rel));
}
export function assertLiveClean(live, dirs = []) {
  if (liveDirty(live, dirs)) {
    die(`live source is dirty (local changes or hidden index flags); refusing installation. Inspect ${live}, then re-run with --restore-live to reset it to its pin`);
  }
}
// hooks-live is a pinned tree nobody edits. A dirty tree refuses by default
// (it may be tamper evidence); after inspecting it, --restore-live resets local
// damage (deleted/edited tracked files, hidden index flags, planted extras in
// the hook dirs) to its pinned HEAD, so recovery never needs hand-run git (#488-b N1).
function restoreLive(live, dirs = [], pin) {
  const hidden = mustLiveGit(live, "ls-files", "-v", "-z").split("\0").filter((l) => /^(S|[a-z]) /.test(l)).map((l) => l.slice(2));
  if (hidden.length) mustLiveGit(live, "update-index", "--no-assume-unchanged", "--no-skip-worktree", "--", ...hidden);
  mustLiveGit(live, "checkout", "-q", "-f", "--detach", pin);
  mustLiveGit(live, "clean", "-q", "-ffdx", "--", ...new Set(["scripts/hooks", "skills/golem-powers", ".claude/hooks", "hooks", ...dirs]));
}

function bytecodePaths(live, dirs = []) {
  if (!liveHead(live)) return [];
  const files = [mustLiveGit(live, "ls-files", "--others", "--exclude-standard", "-z"),
    mustLiveGit(live, "ls-files", "--others", "--ignored", "--exclude-standard", "-z")];
  const derived = new Set(files.flatMap((s) => s.split("\0").filter(Boolean)).map((rel) => derivedPath(live, rel)).filter(Boolean));
  const walk = (rel) => {
    const at = path.join(live, rel);
    if (!existsSync(at) || !lstatSync(at).isDirectory()) return;
    if (path.basename(rel) === "__pycache__") { derived.add(rel); return; }
    for (const name of readdirSync(at)) walk(path.join(rel, name));
  };
  for (const rel of new Set(["scripts/hooks", "skills/golem-powers", ".claude/hooks", "hooks", ...dirs])) walk(rel);
  return [...derived];
}
function purgeBytecode(live, dirs = []) {
  if (!liveHead(live)) return;
  const derived = bytecodePaths(live, dirs);
  const tracked = mustLiveGit(live, "ls-files", "-z").split("\0").filter(Boolean);
  if ([...derived].some((rel) => tracked.some((file) => file === rel || file.startsWith(rel + "/")))) {
    die("tracked cache content cannot be purged; refusing installation");
  }
  const caches = derived.filter((rel) => path.basename(rel) === "__pycache__");
  if (caches.length) console.log(`hooks-live: clearing ${caches.length} stale __pycache__ dir(s) (hooks run -B)`);
  for (const rel of derived) rmSync(path.join(live, rel), { recursive: true, force: true });
}

// Clone expectations come from the selected live pin, never the invoking
// checkout or origin/master. Empty clone sets need no boundary module.
async function syncBoundaryClones(ctx, apply = false) {
  if (!ctx.cloneRoot) {
    console.log('boundary-prepush-drift=0 clones=0');
    return 0;
  }
  // Never let syncClones default to the caller or trust a path from a clone.
  if (!ctx.hookNode?.executable) throw new Error('invalid hook Node pin');
  const boundary = await import(pathToFileURL(path.join(ctx.live, 'scripts/ci/boundary-clones.mjs')).href);
  return boundary.syncClones({ root: ctx.cloneRoot, apply, node: ctx.hookNode.executable });
}

async function install(o) {
  const machine = o.apply ? machineHost() : o.host;
  if (!machine) die("machine identity unavailable or unmapped; refusing installation");
  if (o.apply && machine !== o.host) die(`machine identity ${machine} does not match requested host ${o.host}; refusing installation`);
  const catalogLinks = o.host === "mbp" && o.update
    ? (await import("../../skills/golem-powers/golem-install/scripts/repoint-skills.mjs")).linkOwnerCatalog : null;
  const sha = selectedPin(o, path.join(o.repo, ".worktrees", "hooks-live"));
  const linkCatalog = apply => { try { return catalogLinks({ home: homedir(), source: o.repo, apply, pin: sha, checkout: git(o.repo, "rev-parse", "HEAD") }).linked; } catch (error) { die(error.message); } };
  if (catalogLinks) console.log(`catalog skills: missing=${linkCatalog(false)}`);
  // Read/validate the immutable selected manifest before creating or moving the pin.
  const ctx = context(o, sha);
  if (ctx.golems.some((e) => e.command.includes("--fail-closed")) && !supportsFailClosed(readFileSync(WRAPPER_SRC))) {
    die("REFUSED: source launcher lacks fail-closed protocol; update the installer checkout before applying");
  }
  console.log(`hook python: ${ctx.hookPython.python} (${ctx.hookPython.version})`);
  const settings = readSettings(ctx.settingsPath);
  // Validate Codex destinations and sources from the selected pin before config writes (#505/#577).
  if (ctx.codex) {
    assertCodexConfig(ctx.codex, { checkFirecrawl: false });
    if (!ctx.codex.enabled) die("Codex hooks disabled by existing config; review that setting before installation");
    if (git(o.repo, "show", `${sha}:scripts/hooks/codex-policy-hook.py`) === null) die("Codex adapter absent from selected pin");
    if (git(o.repo, "show", `${sha}:scripts/hooks/codex-gate.sh`) === null) die("Codex launcher absent from selected pin");
  }
  if (!settings.canonical) {
    const msg = `${ctx.settingsPath} is not canonical 2-space JSON; rewriting it would change unrelated bytes`;
    if (o.apply) die(`${msg}. Refusing.`);
    console.log(`WARN ${msg}; --apply will refuse.`);
  }
  const gate = path.join(here, "private-regression-gate.py");
  const gateArgs = ["-I", "-B", gate, o.repo, sha, ...(machine === "mbp" ? ["--require-private"] : [])];
  console.log(`private regression gate: python3 ${gateArgs.join(" ")}; suites=${o.repo}/docs.local/private-guard-suites`);
  // Never adopt a moved HEAD during --restore-live (#656, #665).
  if (o.restoreLive && liveHead(ctx.live)) {
    const recorded = existsSync(pinRecord(ctx)) ? readFileSync(pinRecord(ctx), "utf8").trim() : null;
    const head = liveHead(ctx.live);
    if (head !== recorded) {
      die(`refusing --restore-live: hooks-live HEAD ${head} is not the recorded pin ${recorded ?? "(none recorded)"}; inspect ${ctx.live} (it may have been tampered with)`);
    }
  }
  if (o.restoreLive && liveDirty(ctx.live, importDirs(ctx))) {
    if (o.apply) restoreLive(ctx.live, importDirs(ctx), liveHead(ctx.live));
    console.log(`hooks-live: ${o.apply ? "restored" : "would restore"} local damage to its pinned HEAD (--restore-live)`);
  }
  if (o.apply) {
    assertLiveClean(ctx.live, importDirs(ctx));
    purgeBytecode(ctx.live, importDirs(ctx));
    const env = { ...process.env };
    for (const key of ["PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"]) delete env[key];
    const resolved = spawnSync("sh", ["-c", "command -v python3"], { env, encoding: "utf8" });
    const python = resolved.stdout?.trim();
    if (resolved.status !== 0 || !python || !path.isAbsolute(python)) die("isolated Python runner unavailable");
    const query = "import runpy, sys; print(runpy.run_path(sys.argv[1])['INSTALL_TIMEOUT_SECONDS'])";
    const budget = spawnSync(python, ["-I", "-B", "-c", query, gate], { env, encoding: "utf8", timeout: 30_000 });
    const timeout = Number(budget.stdout) * 1000;
    if (budget.status !== 0 || !Number.isSafeInteger(timeout) || timeout <= 0) die("cannot determine private regression gate timeout");
    const result = spawnSync(python, gateArgs, { env, stdio: "inherit", timeout });
    assertLiveClean(ctx.live, importDirs(ctx));
    purgeBytecode(ctx.live, importDirs(ctx));
    if (result.status === 75) die("NOT RUN: the private regression gate never got a heavy slot (its WAIT EXPIRED line names the place and the holder); hooks-live and host configuration untouched; run this again later", 75);
    if (result.status !== 0) die("private regression gate refused; hooks-live and host configuration untouched");
    checkSettings(ctx, settings);
  }
  console.log(pinLive(o, ctx.live, sha, importDirs(ctx)));
  const refused = ctx.golems.filter((g) => !pinReady(o, sha, g));
  for (const e of refused) {
    console.log(`REFUSED ${e.id}: ${e.requiresPin} has no owner fingerprint at ${sha}; ${o.apply ? "unlinked and deregistered" : "would be unlinked and deregistered"}. `
      + "Owner runs scripts/golems-confirm-pin, the fingerprint PR merges, then re-run --update.");
  }
  ctx.golems = ctx.golems.filter((g) => !refused.includes(g));
  for (const e of ctx.golems) {
    if (o.apply && !existsSync(e.to)) die(`source missing in hooks-live: ${e.source} (for ${e.id})`);
    const state = linkState(e.at, e.to);
    console.log(`link ${e.id}: ${state === "ok" ? "ok" : `${state} -> link ${e.at} -> ${e.to}`}`);
  }
  const retired = retiredRegistrations(ctx, settings.json.hooks);
  const dangling = danglingGolemsLinks(ctx);
  const verb = o.apply ? "removing" : "would remove";
  for (const r of retired) console.log(`${verb} retired registration: ${r.name} (${r.event})`);
  for (const name of dangling) console.log(`${verb} dangling golems link: ${name}`);
  const next = { ...settings.json, hooks: withoutRetired(withoutHooks(desiredHooks(settings.json.hooks, [...ctx.golems, ...ctx.wrapped], ctx), refused), retired) };
  const nextText = `${JSON.stringify(next, null, 2)}\n`;
  const changed = nextText !== settings.text;
  console.log(`settings.json: ${changed ? "would change" : "unchanged"} (${ctx.golems.length + ctx.wrapped.length} managed hooks)`);
  const caches = !o.apply ? bytecodePaths(ctx.live, importDirs(ctx)).filter((rel) => path.basename(rel) === "__pycache__") : [];
  if (caches.length) console.log(`hooks-live: ${o.apply ? "clearing" : "would clear"} ${caches.length} stale __pycache__ dir(s) (hooks run -B)`);
  for (const gate of ctx.codex?.refused ?? []) {
    console.log(`REFUSED codex ${gate}: its anchor pin has no owner fingerprint at ${sha}; ${o.apply ? "not registered" : "would not be registered"}.`);
  }
  if (ctx.codex) logCodexPlan(ctx.codex);
  if (!o.apply) {
    console.log("dry-run: nothing written (pass --apply)");
    return 0;
  }
  ctx.codex = prepareFirecrawlConfig(ctx.codex, ctx.live, { node: ctx.hookNode?.path });
  if (catalogLinks) console.log(`catalog skills: linked=${linkCatalog(true)}`);
  mkdirSync(ctx.hooksDir, { recursive: true });
  const wrapper = path.join(ctx.hooksDir, "golems-fail-open.py");
  if (!existsSync(wrapper) || !readFileSync(wrapper).equals(readFileSync(WRAPPER_SRC))) {
    copyFileSync(WRAPPER_SRC, wrapper);
    chmodSync(wrapper, 0o755);
  }
  for (const e of refused) {
    const state = linkState(e.at, e.to);
    if (state === "copy(not link)") renameSync(e.at, `${e.at}.bak-${stamp()}`);
    else if (state !== "missing") unlinkSync(e.at);
  }
  for (const name of dangling) unlinkSync(path.join(ctx.hooksDir, name));
  writeFileSync(pinRecord(ctx), `${sha}\n`);
  for (const e of ctx.golems) {
    const state = linkState(e.at, e.to);
    if (state === "ok") continue;
    if (state === "copy(not link)") renameSync(e.at, `${e.at}.bak-${stamp()}`);
    else if (state !== "missing") unlinkSync(e.at);
    mkdirSync(path.dirname(e.at), { recursive: true });
    symlinkSync(e.to, e.at);
  }
  if (changed) {
    if (settings.text) {
      let bak = `${ctx.settingsPath}.bak-${new Date().toISOString().slice(0, 10)}-hooks`;
      if (existsSync(bak)) bak = `${ctx.settingsPath}.bak-${stamp()}-hooks`;
      writeFileSync(bak, settings.text, { mode: settings.mode });
      chmodSync(bak, settings.mode);
      console.log(`backup: ${bak}`);
    }
    // settings.json can hold secrets (env); keep its mode (often 0600) exactly.
    const tmp = `${ctx.settingsPath}.install-hooks-tmp`;
    writeFileSync(tmp, nextText, { mode: settings.mode });
    chmodSync(tmp, settings.mode);
    // Checkout and link installation can take time after the gate's first check.
    checkSettings(ctx, settings, tmp);
    renameSync(tmp, ctx.settingsPath);
  }
  installContextFleetJobs(ctx);
  recordHookNode(ctx.hookNode);
  if (await syncBoundaryClones(ctx, true)) die('boundary-prepush: clone hook drift remains after apply');
  console.log("applied");
  if (ctx.codex) {
    ctx.codex.source = existsSync(path.join(ctx.live, "scripts/hooks/codex-policy-hook.py")) && existsSync(path.join(ctx.live, "scripts/hooks/codex-gate.sh"));
    applyCodexHooks(ctx.codex);
    console.log(CODEX_TRUST_HINT);
  }
  try {
    const { emitSkillsReceipt, emitHooksReceipt, probeOwnerStatus } = await import('../lib/skills-sync-receipt.mjs');
    const ownerArgs = ['--host', o.host, '--repo', o.repo, ...['manifest', 'python'].flatMap(key => o[key] ? ['--' + key, o[key]] : [])];
    const args = { mode: 'checkout', source: o.repo, alias: o.host, ownerArgs, owner: probeOwnerStatus(ownerArgs) };
    for (const [kind, emit] of [['hooks-sync', emitHooksReceipt], ['skills-sync', emitSkillsReceipt]]) {
      try { emit(args); } catch (error) { console.error(`${kind.toUpperCase()} RECEIPT FAILED (install succeeded): ${error.message}`); }
    }
  } catch (error) { console.error(`SKILLS-SYNC RECEIPT FAILED (install succeeded): ${error.message}`); }
  return 0;
}
function registrationMatches(hooks, e) {
  return Object.entries(hooks).flatMap(([event, groups]) => groupsOf(groups).flatMap((group) => handlersOf(group)
    .filter((hook) => String(hook?.command ?? "").includes(e.match))
    .map((hook) => ({ event, matcher: group.matcher ?? null, hook }))));
}
function registeredExactly(hooks, e, managed) {
  const matches = registrationMatches(hooks, e).filter(({ event }) => event === e.event ||
    !managed.some(other => other.event === event && other.match === e.match));
  return matches.length === 1 && matches[0].event === e.event && matches[0].matcher === (e.matcher ?? null)
    && isDeepStrictEqual(matches[0].hook, hookSpec(e));
}

// Use the registry itself so newly registered hook sources join the drift check.
export { hookDriftPaths };

async function status(o) {
  const sha = selectedPin(o, path.join(o.repo, ".worktrees", "hooks-live"));
  const ctx = context(o, sha);
  const current = liveHead(ctx.live);
  const master = git(o.repo, "rev-parse", "--verify", "origin/master");
  const behind = current && master ? git(o.repo, "rev-list", "--count", `${current}..${master}`) ?? "?" : "?";
  const drift = current && master ? git(o.repo, "rev-list", "--count", `${current}..${master}`, "--", ...ctx.driftPaths) ?? "?" : "?";
  const stray = !current && existsSync(ctx.live);
  console.log(`hooks-live=${current ?? (stray ? "NOT-A-WORKTREE" : "absent")} master=${master ?? "unknown"} drift=${drift} behind=${behind}`);
  let bad = stray || Boolean(ctx.hookNode?.problem);
  if (ctx.hookNode) console.log(ctx.hookNode.problem ? `hook-node BAD: ${ctx.hookNode.problem}`
    : `hook-node=${ctx.hookNode.path} (${ctx.hookNode.version})${ctx.hookNode.legacy ? " legacy registration; version baseline recorded on --apply" : ""}`);
  if (ctx.hookPython) console.log(`hook-python=${ctx.hookPython.python} (${ctx.hookPython.version})`);
  else {
    bad = true;
    console.log(`hook-python=NONE: ${NO_PYTHON}${tried(o)})`);
  }
  // Check the recorded pin, ancestry and actual files. Transient edits can escape status.
  if (current) {
    const dirty = liveGit(ctx.live, "status", "--porcelain", "--untracked-files=all");
    if (dirty === null || dirty) {
      bad = true;
      console.log(`hooks-live DIRTY: ${dirty === null ? "git status failed" : `${dirty.split("\n").length} changed/untracked path(s)`}`);
    }
    if (!master || gitProcess(o.repo, ["merge-base", "--is-ancestor", current, master]).status !== 0) {
      bad = true;
      console.log("hooks-live HEAD is not on origin/master");
    }
    const recorded = existsSync(pinRecord(ctx)) ? readFileSync(pinRecord(ctx), "utf8").trim() : null;
    if (recorded !== current) {
      bad = true;
      console.log(`hooks-live HEAD ${recorded ? `!= recorded pin ${recorded}` : "has no recorded pin (re-run --apply)"}`);
    }
    for (const problem of treeIntegrity(ctx, current)) {
      bad = true;
      console.log(`hooks-live ${problem}`);
    }
  }
  const windowGate = ctx.entries.find((e) => e.id === "m1-window-gate");
  if (windowGate) {
    console.log(windowGate.command.endsWith(" --mode seat") ? "m1-window-gate seat (procedure lock checked per call)"
      : `m1-window-gate ${existsSync(path.join(homedir(), ".golems/m1-window-gate.json")) ? "configured (validation occurs per call)" : "unconfigured"}`);
  }
  const helper = path.join(ctx.live, "scripts/hooks/heavy-suite.py");
  console.log(`heavy-suite ${existsSync(helper) && statSync(helper).isFile() ? `available ${helper}` : "missing (suites run unqueued)"}`);
  // Only registered hook commands count: a hook name in permissions or env is not a registration.
  const hooks = existsSync(ctx.settingsPath) ? JSON.parse(readFileSync(ctx.settingsPath, "utf8")).hooks ?? {} : {};
  const commands = Object.values(hooks).flatMap(groupsOf).flatMap(handlersOf).map((h) => String(h?.command ?? ""));
  const text = commands.join("\n");
  if (ctx.codex === undefined) {
    bad = true;
    console.log("codex wiring=unchecked (no acceptable hook interpreter to read config.toml)");
  } else if (codexStatus(ctx.codex)) bad = true;
  for (const gate of ctx.codex?.refused ?? []) console.log(`codex ${gate} refused(unpinned)`);
  const wrapper = path.join(ctx.hooksDir, "golems-fail-open.py");
  const source = readFileSync(WRAPPER_SRC);
  const wrapperState = !existsSync(wrapper) ? "dangling" : readFileSync(wrapper).equals(source) ? "ok" : "stale";
  const managed = [...ctx.golems, ...ctx.wrapped];
  for (const e of ctx.entries) {
    if (e.kind === "wrapped-external") {
      const expected = ctx.wrapped.find((x) => x.id === e.id);
      const ok = registeredExactly(hooks, expected, managed);
      if (!ok) bad = true;
      console.log(`${e.id} ${ok ? "ok" : "drifted"}`);
      continue;
    }
    if (e.kind !== "golems") {
      console.log(`${e.id} external(${text.includes(e.match) ? "registered" : "unregistered"})`);
      continue;
    }
    const g = ctx.golems.find((x) => x.id === e.id);
    let state = linkState(g.at, g.to);
    if (current && !pinReady(o, current, g)) {
      // A refused (unpinned) gate is deliberately unregistered: not drift.
      const active = state !== "missing" || registrationMatches(hooks, g).length > 0;
      if (active) bad = true;
      state = active ? "refused(unpinned) but STILL ACTIVE" : "refused(unpinned)";
    } else if (state === "ok" && !registeredExactly(hooks, g, managed)) {
      state = registrationMatches(hooks, g).length ? "drifted" : "unregistered";
      bad = true;
    }
    if (state === "dangling" || state === "copy(not link)") bad = true;
    const closed = e.command.includes("--fail-closed");
    const closedOk = state === "ok" && wrapperState === "ok" && supportsFailClosed(source);
    if (closed && !closedOk) bad = true;
    console.log(`${e.id} ${state}${closed ? ` fail-closed=${closedOk ? "yes" : "no"}` : ""}`);
    // A registered command's own interpreter, whatever the expected one is.
    if (e.command?.startsWith("{python} ")) {
      for (const { hook } of registrationMatches(hooks, g)) {
        const python = commandPython(hook.command);
        const problem = pythonProblem(python);
        if (!problem) continue;
        bad = true;
        console.log(`${e.id} interpreter BAD: ${python} (${problem})`);
      }
    }
  }
  for (const r of retiredRegistrations(ctx, hooks)) {
    bad = true;
    console.log(`retired-registered: ${r.name} (${r.event})`);
  }
  for (const name of danglingGolemsLinks(ctx)) {
    bad = true;
    console.log(`dangling golems link: ${name}`);
  }
  const active = ctx.golems.filter((g) => !(current && !pinReady(o, current, g)));
  const settingsDrift = [...active, ...ctx.wrapped].filter((e) => !registeredExactly(hooks, e, managed)).length;
  console.log(`settings-drift=${settingsDrift}`);
  if (current && settingsDrift) bad = true;
  if (text.includes(wrapper)) {
    if (wrapperState !== "ok") bad = true;
    console.log(`golems-fail-open ${wrapperState}`);
  }
  for (const name of E1_DELETED) {
    if (text.includes(name)) {
      bad = true;
      console.log(`E1 ${name} PRESENT in settings.json`);
    }
  }
  if (reportFleetJobsStatus(ctx, current)) bad = true;
  if (ctx.firecrawl && reportFirecrawlStatus({ node: ctx.hookNode?.path })) bad = true;
  try {
    if (await syncBoundaryClones(ctx)) bad = true;
  } catch (error) { bad = true; console.log(`boundary-prepush drift: ${error.message}`); }
  return bad ? 1 : 0;
}
// realpath: run through a symlinked path (~/Gits as a link), the guard must still match import.meta.url (#488-b N3).
if (process.argv[1] && existsSync(process.argv[1]) && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  const o = parseArgs(process.argv.slice(2));
  if (!o.source) process.exit(o.status ? await status(o) : await install(o));
  const list = path.join(o.source, retiredList);
  const retiredHooks = retiredHookNames(existsSync(list) ? readFileSync(list, "utf8") : null);
  const { runReleaseHooks } = await import("./release-hooks.mjs");
  process.exit(runReleaseHooks(o, { E1_DELETED, desiredHooks, failClosedCommand, permissionGuardCommand, hookSpec,
    linkState, pathPython, pinnedFingerprints, readSettings, resolveHookPython, withoutHooks, withoutRetired,
    retiredRegistrations(ctx, hooks) {
      const retired = retiredRegistrations({ ...ctx, retiredHooks }, hooks);
      const label = o.status ? "retired-registered" : (o.apply ? "removing" : "would remove") + " retired registration";
      for (const r of retired) if (retiredHooks.has(r.name)) console.log(`${label}: ${r.name} (${r.event})`);
      return retired;
    } }));
}
