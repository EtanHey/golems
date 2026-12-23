#!/usr/bin/env node
// How many commands in our own skill text do our own guards refuse?
//
//   node scripts/guards/skill-recipes.mjs                  # table of refusals, then the count
//   node scripts/guards/skill-recipes.mjs --total          # one number: refusals not on the allow list
//   node scripts/guards/skill-recipes.mjs --json           # every refusal as JSON
//   node scripts/guards/skill-recipes.mjs --skills <dir>   # measure another folder (a test fixture)
//   node scripts/guards/skill-recipes.mjs --tree <dir>     # take the guard hooks from another checkout
//
// It takes every fenced shell block (```bash, sh, shell, zsh, console) in the
// Markdown under skills/golem-powers, skipping evals, tests, fixtures and
// archive folders, splits each block into commands, and hands each command to
// the real guard hooks as a Bash PreToolUse event on stdin. It runs none of the
// commands. A hook refuses with exit 2 or a block/deny decision on stdout.
//
// Each hook gets a small explicit environment: PATH, the caller's TMPDIR (the
// temp guard judges against the live value), and a scratch HOME plus every
// guard ledger variable pointing inside <tree>/docs.local, so the real refusal
// ledgers are never written. The scratch folder is removed at the end.
//
// The allow list (skill-recipes-allow.json beside this file) names refusals that
// are meant: a deliberate bad example, or an owner-only step. Each entry is
// {file, command, guard, reason}; the command must match exactly, so an edited
// recipe has to be judged again. An entry that no longer matches is reported as
// stale and makes the run fail, so the list cannot rot.
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, readdirSync, rmSync, statSync } from "node:fs";
import { cpus } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SHELL_FENCE = /^(\s*)(`{3,}|~{3,})\s*(bash|sh|shell|zsh|console)\b/;
const SKIP_DIRS = new Set(["evals", "tests", "test", "fixtures", "archive", "node_modules"]);
const HOOK_TIMEOUT_MS = 20000;

export const GUARDS = [
  { guard: "secret-read-guard", hook: "skills/golem-powers/secret-read-guard/hooks/secret-read-guard-pretooluse.py" },
  { guard: "tmp-block", hook: "skills/golem-powers/tmp-block/hooks/tmp-block-pretooluse.py" },
  { guard: "git-guardian", hook: "skills/golem-powers/git-guardian/hooks/pre_tool_use.py" },
  { guard: "human-confirm-gate", hook: "skills/golem-powers/human-confirm-gate/hooks/human-confirm-pretooluse.py" },
];

function markdownFiles(dir, out = []) {
  for (const name of readdirSync(dir).sort()) {
    const full = path.join(dir, name);
    const info = statSync(full);
    if (info.isDirectory()) {
      if (!SKIP_DIRS.has(name) && !name.startsWith(".")) markdownFiles(full, out);
    } else if (name.endsWith(".md")) out.push(full);
  }
  return out;
}

// Fenced shell blocks: [{line, lines: [{n, text}]}], line numbers 1-based.
export function shellBlocks(text) {
  const blocks = [];
  const lines = text.split("\n");
  for (let i = 0; i < lines.length; i++) {
    const open = SHELL_FENCE.exec(lines[i]);
    if (!open) continue;
    const [, indent, fence] = open;
    const body = [];
    let j = i + 1;
    for (; j < lines.length; j++) {
      const trimmed = lines[j].trim();
      if (trimmed.startsWith(fence[0].repeat(fence.length)) && trimmed.replace(/[`~]/g, "") === "") break;
      body.push({ n: j + 1, text: lines[j].startsWith(indent) ? lines[j].slice(indent.length) : lines[j] });
    }
    blocks.push({ line: i + 1, lines: body });
    i = j;
  }
  return blocks;
}

// Is a shell line still open: an unclosed quote, a heredoc, a trailing
// operator or continuation, or an unclosed compound (if/for/while/case/{/( )?
function openState(text) {
  let single = false, double = false, depth = 0;
  const words = [];
  let word = "";
  const heredocs = [];
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (single) { if (c === "'") single = false; else word += c; continue; }
    if (double) {
      if (c === "\\") { i++; continue; }
      if (c === '"') double = false;
      continue;
    }
    if (c === "\\") { i++; continue; }
    if (c === "'") { single = true; continue; }
    if (c === '"') { double = true; continue; }
    if (c === "#" && (i === 0 || /\s/.test(text[i - 1]))) {
      while (i < text.length && text[i] !== "\n") i++;
      if (word) { words.push(word); word = ""; }
      continue;
    }
    if (c === "<" && text[i + 1] === "<" && text[i + 2] !== "<") {
      const m = /^<<-?\s*(['"]?)([A-Za-z_][A-Za-z0-9_]*)\1/.exec(text.slice(i));
      if (m) { heredocs.push({ word: m[2], from: i }); i += m[0].length - 1; continue; }
    }
    if (c === "(" ) depth++;
    if (c === ")" ) depth--;
    if (/\s|;|&|\|/.test(c)) { if (word) { words.push(word); word = ""; } if (c === "\n") words.push("\n"); continue; }
    word += c;
  }
  if (word) words.push(word);
  let compound = 0;
  let start = true;
  for (const w of words) {
    if (w === "\n") { start = true; continue; }
    if (start && /^(if|for|while|until|case|select)$/.test(w)) compound++;
    if (start && /^(fi|done|esac)$/.test(w)) compound--;
    if (w === "{") compound++;
    if (w === "}") compound--;
    start = /^(then|do|else|elif|\{|!|time)$/.test(w) || /[;&|]$/.test(w);
  }
  // A heredoc is closed when a later line is exactly its word.
  const unclosedHeredoc = heredocs.some(h => {
    const after = text.slice(h.from).split("\n").slice(1);
    return !after.some(l => l.replace(/^\t+/, "") === h.word);
  });
  const tail = text.replace(/\s+$/, "");
  const trailing = /(\\|\||&&|\|\||\(|\bthen|\bdo|\belse)$/.test(tail);
  return single || double || unclosedHeredoc || trailing || depth > 0 || compound > 0;
}

// `NAME='literal'`: an assignment the guard can resolve. A later command in the
// same block is asked with these in front, as a whole-block run would see them
// (a Bash tool call keeps no shell state, so a block runs as one call).
const LITERAL_ASSIGNMENT = /^(export\s+)?[A-Za-z_][A-Za-z0-9_]*=('[^'\n]*'|"[^"$`\\\n]*"|[^\s'"$`;&|()<>\\]*)$/;

// Split one block into commands: [{line, command, context}].
export function blockCommands(block) {
  const out = [];
  const assignments = [];
  let current = null;
  for (const { n, text } of block.lines) {
    let line = text;
    if (current === null) {
      if (!line.trim() || /^\s*#/.test(line)) continue;
      line = line.replace(/^\s*\$\s+/, "");
      current = { line: n, command: line };
    } else current.command += "\n" + line;
    if (!openState(current.command)) {
      const command = current.command.trim();
      out.push({ line: current.line, command, context: [...assignments] });
      if (LITERAL_ASSIGNMENT.test(command)) assignments.push(command);
      current = null;
    }
  }
  if (current && current.command.trim()) out.push({ line: current.line, command: current.command.trim(), context: [...assignments] });
  return out;
}

// `<pid>`, `<owner/repo>`, `<transcript.jsonl|->`: a word the agent fills in
// before running. Left in, the shell reads it as a redirection and the guard
// refuses the syntax, not the recipe. Each one becomes the literal word
// PLACEHOLDER. A real redirection has a space or a second `<` after `<`.
const PLACEHOLDER = /<([A-Za-z](?:[A-Za-z0-9 _./|:@#,'-]*[A-Za-z0-9_.)|-])?)>/g;
export const fillPlaceholders = command => command.replace(PLACEHOLDER, "PLACEHOLDER");

export function collect(skillsDir) {
  const recipes = [];
  for (const file of markdownFiles(skillsDir)) {
    const rel = path.relative(skillsDir, file).split(path.sep).join("/");
    for (const block of shellBlocks(readFileSync(file, "utf8"))) {
      for (const cmd of blockCommands(block)) {
        const asked = fillPlaceholders([...cmd.context, cmd.command].join("\n"));
        recipes.push({ file: rel, line: cmd.line, command: cmd.command, asked });
      }
    }
  }
  return recipes;
}

function verdict(code, stdout) {
  let parsed = null;
  try { parsed = JSON.parse(stdout.trim().split("\n").pop() || "{}"); } catch { parsed = null; }
  const hso = parsed?.hookSpecificOutput ?? {};
  const denied = code === 2 || parsed?.decision === "block" || hso.permissionDecision === "deny";
  const reason = parsed?.reason || hso.permissionDecisionReason || "";
  if (denied) return { refused: true, reason: reason || `exit ${code}` };
  if (code !== 0 || parsed === null) return { refused: true, reason: `hook error: exit ${code}, unreadable output` };
  return { refused: false };
}

function askHook(tree, guard, env, cwd, command) {
  const payload = JSON.stringify({
    session_id: "skill-recipes", hook_event_name: "PreToolUse", tool_name: "Bash", cwd,
    tool_input: { command, description: "skill recipe check" },
  });
  return new Promise(resolve => {
    const child = spawn("python3", ["-I", "-B", path.join(tree, guard.hook)], { cwd, env, stdio: ["pipe", "pipe", "pipe"] });
    let stdout = "";
    const timer = setTimeout(() => child.kill("SIGKILL"), HOOK_TIMEOUT_MS);
    child.stdout.on("data", d => { stdout += d; });
    child.stderr.on("data", () => {});
    child.on("error", err => { clearTimeout(timer); resolve({ refused: true, reason: `hook error: ${err.message}` }); });
    child.on("close", (code, signal) => {
      clearTimeout(timer);
      resolve(signal ? { refused: true, reason: `hook error: killed (${signal})` } : verdict(code, stdout));
    });
    child.stdin.on("error", () => {});
    child.stdin.end(payload);
  });
}

async function pool(tasks, jobs) {
  const results = new Array(tasks.length);
  let next = 0;
  await Promise.all(Array.from({ length: Math.min(jobs, tasks.length) }, async () => {
    while (next < tasks.length) { const i = next++; results[i] = await tasks[i](); }
  }));
  return results;
}

export async function measure({ tree, skillsDir, allowFile, jobs }) {
  const scratch = path.join(tree, "docs.local", "skill-recipes-scratch", `${process.pid}-${Date.now()}`);
  const home = path.join(scratch, "home");
  // The command's cwd is a sibling of the scratch HOME, never the tree: a cwd
  // that holds HOME would make every search look like a search of HOME.
  const work = path.join(scratch, "work");
  mkdirSync(home, { recursive: true });
  mkdirSync(work, { recursive: true });
  const env = {
    PATH: process.env.PATH ?? "/usr/bin:/bin",
    HOME: home,
    LANG: "C.UTF-8",
    GOLEMS_GUARD_LEDGER_OFF: "1",
    SECRET_READ_GUARD_LEDGER: path.join(scratch, "secret-read-guard-ledger.jsonl"),
    TMP_BLOCK_LEDGER: path.join(scratch, "tmp-block-ledger.jsonl"),
    GIT_GUARDIAN_LEDGER: path.join(scratch, "git-guardian-ledger.jsonl"),
    HUMAN_CONFIRM_GATE_LEDGER: path.join(scratch, "human-confirm-gate-ledger.jsonl"),
  };
  if (process.env.TMPDIR) env.TMPDIR = process.env.TMPDIR;
  try {
    const recipes = collect(skillsDir);
    const unique = [...new Set(recipes.map(r => r.asked))];
    const tasks = [];
    for (const command of unique) for (const guard of GUARDS) {
      tasks.push(async () => ({ command, guard: guard.guard, ...(await askHook(tree, guard, env, work, command)) }));
    }
    const answers = await pool(tasks, jobs);
    const byCommand = new Map();
    for (const a of answers) if (a.refused) {
      if (!byCommand.has(a.command)) byCommand.set(a.command, []);
      byCommand.get(a.command).push({ guard: a.guard, reason: a.reason });
    }
    const allow = existsSync(allowFile) ? JSON.parse(readFileSync(allowFile, "utf8")).entries : [];
    const used = new Set();
    const refusals = [];
    for (const r of recipes) for (const ref of byCommand.get(r.asked) ?? []) {
      const hit = allow.findIndex(e => e.file === r.file && e.command === r.command && e.guard === ref.guard);
      if (hit >= 0) used.add(hit);
      refusals.push({ ...r, ...ref, allowed: hit >= 0 ? allow[hit].reason : null });
    }
    const stale = allow.filter((_, i) => !used.has(i));
    return { commands: recipes.length, unique: unique.length, refusals, stale };
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
}

async function main(argv) {
  const opt = { tree: path.resolve(HERE, "..", ".."), jobs: Math.max(2, cpus().length) };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--total" || a === "--json") opt[a.slice(2)] = true;
    else if (["--tree", "--skills", "--allow", "--jobs"].includes(a)) {
      const v = argv[++i];
      if (v === undefined) throw new Error(`${a} needs a value`);
      opt[a.slice(2)] = a === "--jobs" ? Number(v) : path.resolve(v);
    } else throw new Error(`unknown argument ${a}`);
  }
  const skillsDir = opt.skills ?? path.join(opt.tree, "skills", "golem-powers");
  const allowFile = opt.allow ?? path.join(HERE, "skill-recipes-allow.json");
  for (const g of GUARDS) if (!existsSync(path.join(opt.tree, g.hook))) throw new Error(`missing hook ${g.hook} in ${opt.tree}`);
  const result = await measure({ tree: opt.tree, skillsDir, allowFile, jobs: opt.jobs });
  const counted = result.refusals.filter(r => !r.allowed);
  if (opt.json) process.stdout.write(JSON.stringify(result, null, 2) + "\n");
  else if (opt.total) process.stdout.write(`${counted.length}\n`);
  else {
    for (const r of result.refusals) {
      const first = r.reason.split("\n")[0].slice(0, 160);
      process.stdout.write(`${r.allowed ? "allowed " : "REFUSED "}${r.file}:${r.line} [${r.guard}] ${r.command.split("\n")[0].slice(0, 100)}\n    ${first}\n`);
    }
    process.stdout.write(`commands: ${result.commands} (${result.unique} unique), refused: ${counted.length}, allowed: ${result.refusals.length - counted.length}\n`);
  }
  for (const s of result.stale) process.stderr.write(`stale allow entry (no longer refused or changed): ${s.file} [${s.guard}] ${s.command}\n`);
  return result.stale.length ? 1 : 0;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main(process.argv.slice(2)).then(code => process.exit(code), err => { process.stderr.write(`skill-recipes: ${err.message}\n`); process.exit(2); });
}
