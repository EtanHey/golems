import { spawnSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import * as fs from "node:fs";
import { homedir, tmpdir } from "node:os";
import { dirname, extname, isAbsolute, join, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { isDeepStrictEqual, parseArgs, TextDecoder } from "node:util";

const kit = dirname(fileURLToPath(import.meta.url));
const root = resolve(kit, "../../../..");
const apps = {
  claude: { skills: ".claude", config: ".claude", file: "settings.json" },
  codex: { skills: ".agents", config: ".codex", file: "hooks.json" },
  cursor: { skills: ".cursor" },
};
const tiers = ["small", "medium", "large"];
const macOnly = /\b(?:brew|launchctl|osascript|pbcopy)\b|\/opt\/homebrew\b|~\/Library\b|\bopen\s+-a\b/i;
const macHome = /\/Users\/[\w.-]+/i;
const executable = /\.(?:sh|ps1|py|mjs|js|ts|cjs|cmd|bat)$/i;

function stat(path) {
  const entry = fs.lstatSync(path, { throwIfNoEntry: false });
  if (entry?.isSymbolicLink()) throw new Error("Symbolic links are unsupported: " + path);
  return entry;
}

function within(base, path) {
  const fromBase = relative(base, path);
  if (isAbsolute(fromBase) || fromBase === ".." || fromBase.startsWith(".." + sep)) {
    throw new Error("Path leaves its install or source root: " + path);
  }
  for (let parent = dirname(path); parent !== dirname(base); parent = dirname(parent)) {
    const entry = stat(parent);
    if (entry && !entry.isDirectory()) throw new Error("Expected a directory: " + parent);
  }
  return stat(path);
}

function readJson(bytes, label) {
  try {
    return JSON.parse(bytes.toString("utf8").replace(/^\uFEFF/, ""));
  } catch {
    throw new Error("Invalid JSON in " + label);
  }
}

function scan(path, bytes, isHook) {
  const name = relative(root, path);
  const utf16 = bytes[0] === 255 && bytes[1] === 254 ? "utf-16le"
    : bytes[0] === 254 && bytes[1] === 255 ? "utf-16be" : "utf-8";
  let content;
  try {
    content = new TextDecoder(utf16, { fatal: true }).decode(bytes);
    if (content.includes("\0")) throw new Error("Unexpected NUL");
  } catch {
    throw new Error("Cannot scan file as text: " + name);
  }
  if (macHome.test(content)) throw new Error("Found a macOS home path in " + name);
  if ((isHook || executable.test(path) || content.startsWith("#!")) && macOnly.test(content)) {
    throw new Error("Found a macOS-only command or path in " + name);
  }
}

function planFiles(source, target, base, isHook) {
  const entry = within(root, source);
  if (!entry) throw new Error("Missing source: " + relative(root, source));
  const prior = within(base, target);
  if (entry.isDirectory() && !isHook) {
    if (prior && !prior.isDirectory()) throw new Error("Expected a directory: " + target);
    return fs.readdirSync(source).sort().flatMap((name) =>
      planFiles(join(source, name), join(target, name), base, false));
  }
  if (!entry.isFile()) throw new Error("Expected a regular source file: " + relative(root, source));
  const bytes = fs.readFileSync(source);
  scan(source, bytes, isHook);
  if (prior && (!prior.isFile() || !fs.readFileSync(target).equals(bytes))) {
    throw new Error("File already exists with different content: " + target);
  }
  return [{ target, bytes, copy: !prior }];
}

function hookHandler(app, path) {
  // Claude's argument-vector form runs Node directly, including on Windows.
  if (app === "claude") return { type: "command", command: "node", args: [path] };
  if (process.platform === "win32" && /[%!$\x60"\r\n]/.test(path)) {
    throw new Error("Codex cannot safely quote this Windows hook path: " + path);
  }
  const quoted = process.platform === "win32" ? path : path.replace(/["\\$\x60]/g, "\\$&");
  return { type: "command", command: 'node "' + quoted + '"' };
}

function object(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function planSettings(config, base, file, groups) {
  const target = join(config, file);
  const entry = within(base, target);
  if (entry && !entry.isFile()) throw new Error("Expected a settings file: " + target);
  const before = entry ? fs.readFileSync(target) : null;
  const settings = before ? readJson(before, target) : {};
  if (!object(settings) || ("hooks" in settings && !object(settings.hooks))) {
    throw new Error("Expected a settings object and a hooks map in " + target);
  }
  settings.hooks ??= {};
  if ("PreToolUse" in settings.hooks && !Array.isArray(settings.hooks.PreToolUse)) {
    throw new Error("Expected a PreToolUse array in " + target);
  }
  const existing = settings.hooks.PreToolUse ??= [];
  const add = groups.filter(({ matcher, hooks: [handler] }) => !existing.some((group) =>
    group?.matcher === matcher && Array.isArray(group.hooks) &&
    group.hooks.some((hook) => isDeepStrictEqual(hook, handler))));
  existing.push(...add);
  return { base, target, before, add, after: JSON.stringify(settings, null, 2) + "\n" };
}

function writeSettings(plan) {
  const { base, target, before, after } = plan;
  fs.mkdirSync(dirname(target), { recursive: true });
  const suffix = randomUUID();
  const stage = target + ".pending-" + suffix;
  const lock = target + ".work-machine-lock";
  try {
    fs.mkdirSync(lock);
  } catch (error) {
    if (error.code !== "EEXIST") throw error;
    throw new Error("Settings install is locked: " + lock);
  }
  try {
    const entry = within(base, target);
    if (entry && !entry.isFile()) throw new Error("Expected a settings file: " + target);
    const current = entry ? fs.readFileSync(target) : null;
    if (!isDeepStrictEqual(current, before)) throw new Error("Settings changed during install, rerun the preview: " + target);
    const mode = entry ? entry.mode & 0o777 : 0o600;
    fs.writeFileSync(stage, after, { mode, flag: "wx" });
    if (before) fs.writeFileSync(target + ".bak-" + suffix, before, { mode: 0o600, flag: "wx" });
    fs.renameSync(stage, target);
  } finally {
    fs.rmSync(stage, { force: true });
    fs.rmdirSync(lock);
  }
}

function runSamples(handler, source, home) {
  const path = source.slice(0, -extname(source).length) + ".samples.json";
  const name = relative(root, path);
  if (!within(root, path)?.isFile()) throw new Error("Missing hook samples: " + name);
  const samples = readJson(fs.readFileSync(path), name);
  if (!Array.isArray(samples) || !["allow", "deny"].every((value) => samples.some((sample) => sample?.expect === value))) {
    throw new Error("Expected both allow and deny samples in " + name);
  }
  for (const [index, sample] of samples.entries()) {
    const label = name + " sample " + (index + 1);
    if (!object(sample?.input) || !["allow", "deny"].includes(sample.expect)) throw new Error("Invalid " + label);
    const env = { HOME: home, USERPROFILE: home };
    for (const key of ["PATH", "PATHEXT", "SystemRoot", "ComSpec"]) {
      if (process.env[key] !== undefined) env[key] = process.env[key];
    }
    const result = spawnSync(handler.command, handler.args ?? [], {
      cwd: home, env, shell: !handler.args, input: JSON.stringify(sample.input), encoding: "utf8", timeout: 5000,
    });
    let actual;
    if (result.status === 2 && result.stderr.trim() && !result.stdout.trim()) actual = "deny";
    if (result.status === 0 && !result.stderr.trim()) {
      const stdout = result.stdout.trim();
      if (!stdout) {
        actual = "allow";
      } else {
        const output = readJson(stdout, label + " output");
        const hook = output?.hookSpecificOutput;
        if (hook?.hookEventName === "PreToolUse" && hook.permissionDecision === "deny" &&
            typeof hook.permissionDecisionReason === "string" && hook.permissionDecisionReason.trim()) actual = "deny";
      }
    }
    if (actual !== sample.expect) throw new Error(label + " expected " + sample.expect + ", got " + (actual ?? "a hook error"));
  }
  return samples.length;
}

function install(flags, home, alternateHome) {
  const app = apps[flags.app];
  const manifest = readJson(fs.readFileSync(join(kit, "tiers.json")), "tiers.json");
  if (manifest.version !== 1) throw new Error("Unsupported tiers.json version.");
  const ids = manifest.tiers[flags.tier];
  if (!Array.isArray(ids) || new Set(ids).size !== ids.length) throw new Error("Invalid tier: " + flags.tier);
  const config = flags.app === "codex" && !alternateHome && process.env.CODEX_HOME
    ? resolve(process.env.CODEX_HOME) : join(home, app.config ?? app.skills);
  const configBase = flags.app === "codex" && !alternateHome && process.env.CODEX_HOME ? config : home;
  const groups = [];
  const hooks = [];
  const files = [];
  const items = [];
  let hooksSkipped;
  for (const id of ids) {
    if (manifest.optIn.some((name) => name.endsWith("*") ? id.startsWith(name.slice(0, -1)) : id === name)) {
      throw new Error("Tier includes an opt-in item: " + id);
    }
    const item = manifest.items[id];
    if (!/^[a-z0-9][a-z0-9-]*$/.test(id) || !item || manifest.never.includes(id) || item.dataOut !== false) {
      throw new Error("Item is missing or ineligible for tiers: " + id);
    }
    const { kind, why, standingTokens, onUseTokens } = item;
    const source = resolve(root, item.source);
    let target;
    if (kind === "skill") {
      if (!within(root, join(source, "SKILL.md"))?.isFile()) throw new Error("Missing source SKILL.md for " + id);
      target = join(home, app.skills, "skills", id);
    } else if (kind === "hook") {
      if (!app.file) {
        hooksSkipped = "Cursor: hooks skipped, not supported";
        continue;
      }
      if (item.hook?.event !== "PreToolUse" || typeof item.hook.matcher !== "string" || extname(source) !== ".mjs") {
        throw new Error("Expected a Node PreToolUse hook: " + id);
      }
      target = join(config, "work-machine-hooks", id + ".mjs");
      const handler = hookHandler(flags.app, target);
      const names = item.hook.matcher.split("|");
      if (flags.app === "claude" && names.includes("Bash") && !names.includes("PowerShell")) {
        names.push("PowerShell");
      }
      groups.push({ matcher: names.join("|"), hooks: [handler] });
      hooks.push({ source, handler });
    } else {
      throw new Error("Unknown item kind: " + id);
    }
    const copies = planFiles(source, target, kind === "hook" ? configBase : home, kind === "hook");
    files.push(...copies);
    items.push({ id, kind, why, standingTokens, onUseTokens, source: item.source, target, filesToCopy: copies.filter(({ copy }) => copy).length });
  }
  const settings = hooks.length ? planSettings(config, configBase, app.file, groups) : null;
  const totals = { standingTokens: 0, onUseTokens: 0 };
  for (const item of items) {
    totals.standingTokens += item.standingTokens;
    totals.onUseTokens += item.onUseTokens;
  }

  let samplesChecked = 0;
  if (flags.apply || flags.rehearse) {
    for (const { target, bytes, copy } of files) {
      if (!copy) continue;
      fs.mkdirSync(dirname(target), { recursive: true });
      fs.writeFileSync(target, bytes, { flag: "wx" });
    }
    if (settings?.add.length) writeSettings(settings);
  }
  if (flags.rehearse) {
    for (const { target, bytes } of files) {
      if (!stat(target)?.isFile() || !fs.readFileSync(target).equals(bytes)) throw new Error("Copy verification failed: " + target);
    }
    if (settings && !fs.readFileSync(settings.target).equals(Buffer.from(settings.after))) {
      throw new Error("Hook settings verification failed: " + settings.target);
    }
    for (const { handler, source } of hooks) samplesChecked += runSamples(handler, source, home);
  }
  return {
    mode: flags.rehearse ? "rehearsal" : flags.apply ? "apply" : "dry run",
    app: flags.app, tier: flags.tier, items, totals, samplesChecked, hooksSkipped,
    estimate: "Standing tokens estimate description characters / 4. On-use tokens estimate skill bytes / 4 or hook reason text.",
    settings: settings ? { target: settings.target, backup: Boolean(settings.before && settings.add.length), add: settings.add } : null,
    optIn: manifest.optIn,
  };
}

function print(report) {
  console.log([report.mode, report.app, report.tier].join(" | "));
  console.log(report.estimate);
  console.table(report.items.map(({ id, kind, why, standingTokens, onUseTokens }) => ({ id, kind, why, standingTokens, onUseTokens }))
    .concat({ id: "TOTAL", ...report.totals }));
  if (report.hooksSkipped) console.log(report.hooksSkipped);
  for (const { source, target, filesToCopy } of report.items) console.log(source + " → " + target + " (" + filesToCopy + " files to copy)");
  if (report.settings) {
    const { target, backup, add } = report.settings;
    console.log(target + (add.length ? " — additions to hooks.PreToolUse" : " — no changes"));
    if (backup) console.log("Backup to " + target + ".bak-<unique id>");
    for (const entry of add) console.log("+ " + JSON.stringify(entry));
  }
  if (report.mode === "rehearsal") console.log("Verified copied files and hook settings. Hook samples passed: " + report.samplesChecked);
}

function main() {
  const { values: flags } = parseArgs({ options: {
    tier: { type: "string" }, app: { type: "string" }, home: { type: "string" },
    apply: { type: "boolean" }, rehearse: { type: "boolean" }, json: { type: "boolean" },
    help: { type: "boolean" },
  } });
  const usage = "node install.mjs --tier small|medium|large --app claude|codex|cursor [--apply | --rehearse] [--home DIR] [--json]";
  if (flags.help) return console.log(usage);
  if (!tiers.includes(flags.tier) || !Object.hasOwn(apps, flags.app)) throw new Error(usage);
  if (flags.apply && flags.rehearse) throw new Error("Choose either --apply or --rehearse.");
  if (flags.home === "") throw new Error("--home requires a directory.");
  const scratch = flags.rehearse ? fs.mkdtempSync(join(fs.realpathSync(tmpdir()), "work kit rehearsal ")) : null;
  try {
    const report = install(flags, scratch ?? resolve(flags.home ?? homedir()), Boolean(scratch || flags.home));
    if (flags.json) console.log(JSON.stringify(report, null, 2));
    else print(report);
  } finally {
    if (scratch) fs.rmSync(scratch, { recursive: true, force: true });
  }
}

try {
  main();
} catch (error) {
  console.error("Work machine install: " + error.message);
  process.exitCode = 1;
}
