#!/usr/bin/env bun
import { chmod, copyFile, mkdir, readFile, rename, rm, stat, lstat, readlink, writeFile } from "node:fs/promises";
import { constants, existsSync } from "node:fs";
import { createHash, randomUUID } from "node:crypto";
import { homedir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { addEnvScrub, envScrubState, ENV_SCRUB_OVERRIDE } from "./codex-env-scrub.mjs";
const AGENT_FILES = ["recon.toml", "packet.toml"];

// Find the checkout or complete standalone bundle; never substitute a stale literal.
async function render(sourceDir, text, internalKey) {
  let root = resolve(sourceDir);
  while (!existsSync(join(root, "scripts/model-roles.mjs"))) {
    const parent = dirname(root);
    if (parent === root) throw new Error("Missing model-role resolver; use a complete golems checkout or bundle");
    root = parent;
  }
  const { resolveModelRole } = await import(pathToFileURL(join(root, "scripts/model-roles.mjs")).href);
  return text.replace(/\{\{([\w.-]+)\}\}/g, (_, role, offset) => {
    // JSON string encoding is also valid inside a TOML basic string.
    return JSON.stringify(resolveModelRole(role, root, { use: internalKey &&
      new RegExp(`^\\s*${internalKey}\\s*=\\s*"$`).test(text.slice(text.lastIndexOf("\n", offset) + 1, offset))
      ? "codex-internal-subagent" : undefined })).slice(1, -1);
  });
}

// Locate whole TOML statements, ignoring header/key lookalikes inside multiline
// strings and arrays. Bun's parser validates both input and final output.
function statements(text) {
  const out = []; let start = 0, quote = "", depth = 0, comment = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (comment) { if (c !== "\n") continue; comment = false; }
    else if (quote) {
      if (quote[0] === '"' && c === "\\") { i++; continue; }
      if (text.startsWith(quote, i)) { i += quote.length - 1; quote = ""; }
      continue;
    } else if (c === "#") { comment = true; continue; }
    else if (c === '"' || c === "'") {
      quote = text.startsWith(c.repeat(3), i) ? c.repeat(3) : c; i += quote.length - 1; continue;
    } else if (c === "[" || c === "{") depth++;
    else if (c === "]" || c === "}") depth--;
    if (c === "\n" && depth === 0) { out.push({ start, end: i + 1, text: text.slice(start, i + 1) }); start = i + 1; }
  }
  if (start < text.length) out.push({ start, end: text.length, text: text.slice(start) });
  return out;
}

export function mergeCodexConfig(existing, fragment) {
  const defaults = Bun.TOML.parse(fragment);
  if (typeof defaults.model !== "string" || typeof defaults.agents?.default_subagent_model !== "string") throw new Error("Missing rendered model defaults");
  if (!existing.trim()) return fragment;
  if (existing.startsWith("\uFEFF")) throw new Error("Refusing Codex config with BOM; remove the BOM before installing");
  Bun.TOML.parse(existing);
  const newline = existing.includes("\r\n") ? "\r\n" : "\n";
  const edits = []; let rootAgents = false, section = "root", header = null, rootFound = false, childFound = false;
  for (const s of statements(existing)) {
    if (/^\s*\[/.test(s.text)) {
      section = /^\s*\[\s*(?:agents|"agents"|'agents')\s*\]\s*(?:#.*)?(?:\r?\n)?$/.test(s.text) ? "agents" : "other";
      if (section === "agents") header = s;
    } else {
      if (section === "root" && /^\s*(?:agents|"agents"|'agents')\s*[.=]/.test(s.text)) rootAgents = true;
      const key = section === "root" ? "model" : section === "agents" ? "default_subagent_model" : null;
      if (key && new RegExp(`^\\s*(?:${key}|"${key}"|'${key}')\\s*=`).test(s.text)) {
        const value = key === "model" ? defaults.model : defaults.agents.default_subagent_model;
        const prefix = s.text.match(/^(\s*(?:[\w-]+|"[^"\n]+"|'[^'\n]+')\s*=\s*)/)[0];
        const rest = s.text.slice(prefix.length);
        const quoted = rest[0] === '"' || rest[0] === String.fromCharCode(39);
        const q = quoted && rest.startsWith(rest[0].repeat(3)) ? rest[0].repeat(3) : rest[0];
        let end = quoted ? q.length : 0;
        if (end) {
          while (end < rest.length) {
            if (q[0] === '"' && rest[end] === "\\") { end += 2; continue; }
            if (rest.startsWith(q, end)) { end += q.length; break; }
            end++;
          }
        } else end = rest.search(/\s|#/);
        if (end < 0) end = rest.length;
        edits.push({ start: s.start, end: s.end, text: prefix + JSON.stringify(value) + rest.slice(end) });
        if (key === "model") rootFound = true; else childFound = true;
      }
    }
  }
  if (!header && rootAgents) throw new Error("Refusing root dotted agents key or inline agents table");
  if (!rootFound) edits.push({ start: 0, end: 0, text: `model = ${JSON.stringify(defaults.model)}${newline}` });
  if (!childFound) {
    const text = `default_subagent_model = ${JSON.stringify(defaults.agents.default_subagent_model)}${newline}`;
    const at = header ? header.end : existing.length;
    edits.push({ start: at, end: at, text: header ? `${header.text.endsWith("\n") ? "" : newline}${text}` : `${newline}[agents]${newline}${text}` });
  }
  let merged = existing;
  for (const e of edits.sort((a, b) => b.start - a.start)) merged = merged.slice(0, e.start) + e.text + merged.slice(e.end);
  const installed = Bun.TOML.parse(merged);
  if (installed.model !== defaults.model || installed.agents?.default_subagent_model !== defaults.agents.default_subagent_model) throw new Error("Rendered Codex model invariant failed");
  return merged;
}

async function replaceWithBackup(path, content) {
  const exists = existsSync(path);
  const old = exists ? await readFile(path) : null;
  if (old?.equals(Buffer.from(content))) return;
  const mode = exists ? (await stat(path)).mode & 0o777 : 0o600;
  if (exists) {
    const backup = `${path}.golems-backup-${createHash("sha256").update(old).digest("hex")}`;
    try { await copyFile(path, backup, constants.COPYFILE_EXCL); await chmod(backup, mode); }
    catch (e) { if (e.code !== "EEXIST" || !(await readFile(backup)).equals(old)) throw e; }
  }
  const stage = `${path}.golems-new-${randomUUID()}`;
  try { await writeFile(stage, content, { flag: "wx", mode }); await chmod(stage, mode); await rename(stage, path); }
  finally { await rm(stage, { force: true }); }
}

export async function installCodexConfig({ sourceDir, codexHome }) {
  // Read/render every source and validate before touching any destination.
  const fragment = await render(sourceDir, await readFile(join(sourceDir, "config.toml"), "utf8"), "default_subagent_model");
  const agents = await Promise.all(AGENT_FILES.map(async name => {
    const text = await render(sourceDir, await readFile(join(sourceDir, "agents", name), "utf8"), name === "packet.toml" ? "model" : undefined); Bun.TOML.parse(text); return [name, text];
  }));
  const configPath = join(codexHome, "config.toml");
  const metadata = await lstat(configPath).catch(e => { if (e.code !== "ENOENT") throw e; return null; });
  if (metadata?.isSymbolicLink()) throw new Error(`Refusing Codex config symlink: ${configPath} -> ${await readlink(configPath)}`);
  const existing = existsSync(configPath) ? await readFile(configPath, "utf8") : "";
  const merged = mergeCodexConfig(existing, fragment);
  const state = envScrubState(Bun.TOML.parse(merged).shell_environment_policy);
  if (state === "overridden") throw new Error(ENV_SCRUB_OVERRIDE);
  if (state === "invalid") throw new Error("Invalid Codex shell_environment_policy.ignore_default_excludes; refusing installation");
  const config = state === "ok" ? merged : addEnvScrub(merged, text => {
    try { return envScrubState(Bun.TOML.parse(text).shell_environment_policy); }
    catch { return "invalid"; }
  });
  await mkdir(codexHome, { recursive: true });
  await replaceWithBackup(configPath, config);
  await mkdir(join(codexHome, "agents"), { recursive: true });
  for (const [name, text] of agents) await replaceWithBackup(join(codexHome, "agents", name), text);
}

export function parseArgs(argv) {
  const args = new Map();
  for (let i = 0; i < argv.length; i += 2) {
    if (!["--source-dir", "--codex-home"].includes(argv[i]) || argv[i + 1] === undefined) throw new Error("Usage: install-codex-config.mjs [--source-dir PATH] [--codex-home PATH]");
    args.set(argv[i], argv[i + 1]);
  }
  return args;
}
if (import.meta.main) {
  const args = parseArgs(process.argv.slice(2));
  const sourceDir = resolve(args.get("--source-dir") ?? resolve(dirname(fileURLToPath(import.meta.url)), "../../../../config/codex"));
  installCodexConfig({ sourceDir, codexHome: resolve(args.get("--codex-home") ?? join(homedir(), ".codex")) }).catch(e => { console.error(e.message); process.exitCode = 1; });
}
