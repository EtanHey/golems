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
// Fences are read the way Markdown reads them: a fence inside a blockquote
// counts, and a fence shown inside a longer fence (an example of Markdown) is
// part of that outer block, not a shell block of its own.
//
// A guard that is broken must never look like a guard that allows. Before the
// real run each guard is asked one command it must refuse and one it must
// allow; a wrong answer stops the run. During the run, a crash, a timeout, an
// exit other than 0 or 2, an unreadable answer or a "hook error" advisory is a
// hook error: it is reported, the allow list never exempts it, and the run
// exits 2.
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
// stale and makes the run exit 1, so the list cannot rot.
//
// Exit: 0 = measured, 1 = stale allow entry, 2 = a guard failed its self-check,
// a hook errored, or the run could not start.
import { spawn } from "node:child_process";
import { realpathSync, existsSync, mkdirSync, readFileSync, readdirSync, rmSync, statSync } from "node:fs";
import { cpus } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const FENCE = /^(\s*)(`{3,}|~{3,})(.*)$/;
const SHELL_INFO = /^\s*(bash|sh|shell|zsh|console)\b/;
const BLOCKQUOTE = /^(?:[ \t]{0,3}>[ \t]?)+/;
const SKIP_DIRS = new Set(["evals", "tests", "test", "fixtures", "archive", "node_modules"]);
const HOOK_TIMEOUT_MS = 20000;

export const GUARDS = [
  { guard: "secret-read-guard", hook: "skills/golem-powers/secret-read-guard/hooks/secret-read-guard-pretooluse.py",
    refuse: "pgrep -fl skill-recipes-probe", allow: "ls" },
  { guard: "tmp-block", hook: "skills/golem-powers/tmp-block/hooks/tmp-block-pretooluse.py",
    refuse: "echo probe > /tmp/skill-recipes-probe.txt", allow: "ls" },
  { guard: "git-guardian", hook: "skills/golem-powers/git-guardian/hooks/pre_tool_use.py",
    refuse: "git reset --hard HEAD~1", allow: "git status" },
  { guard: "human-confirm-gate", hook: "skills/golem-powers/human-confirm-gate/hooks/human-confirm-pretooluse.py",
    refuse: "git push --force origin skill-recipes-probe", allow: "git status" },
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

// How many blockquote markers (`>`) a line starts with.
const quoteDepth = line => (BLOCKQUOTE.exec(line)?.[0].match(/>/g) ?? []).length;
// The line with its first `depth` blockquote markers removed.
function unquote(line, depth) {
  let rest = line;
  for (let d = 0; d < depth; d++) rest = rest.replace(/^[ \t]{0,3}>[ \t]?/, "");
  return rest;
}

// Fenced shell blocks: [{line, lines: [{n, text}]}], line numbers 1-based.
// A fence closes on the same character, at least as long, with nothing after
// it. A fence opened inside a blockquote also ends at the first line that no
// longer carries that quote prefix; that line is then read as a new line. Only
// a fence opened inside a quote has `>` markers removed from its body, so a
// body line starting with `>` in an unquoted block stays code.
export function shellBlocks(text) {
  const blocks = [];
  let open = null;
  const close = () => { if (open.block) blocks.push(open.block); open = null; };
  text.split("\n").forEach((raw, i) => {
    if (open && open.depth > 0 && quoteDepth(raw) < open.depth) close();
    if (open) {
      const line = unquote(raw, open.depth);
      const fence = FENCE.exec(line);
      if (fence && fence[2][0] === open.char && fence[2].length >= open.len && fence[3].trim() === "") { close(); return; }
      if (open.block) {
        const body = line.startsWith(open.indent) ? line.slice(open.indent.length) : line.trimStart();
        open.block.lines.push({ n: i + 1, text: body });
      }
      return;
    }
    const depth = quoteDepth(raw);
    const fence = FENCE.exec(unquote(raw, depth));
    if (!fence || (fence[2][0] === "`" && fence[3].includes("`"))) return;
    open = { char: fence[2][0], len: fence[2].length, indent: fence[1], depth,
      block: SHELL_INFO.test(fence[3]) ? { line: i + 1, lines: [] } : null };
  });
  if (open?.block) blocks.push(open.block);
  return blocks;
}

// Is a shell command still open after these lines: an unclosed quote, a
// heredoc whose body has not ended, a trailing operator or continuation, or an
// unclosed compound (if/for/while/case/{/( )? Heredoc bodies are data and
// comments are not code, so neither is scanned for quotes or operators.
function openState(text) {
  let single = false, double = false, depth = 0, compound = 0;
  const pending = [];
  let body = null;
  let lastCode = "";
  for (const line of text.split("\n")) {
    if (body) {
      if ((body.strip ? line.replace(/^\t+/, "") : line) === body.word) body = pending.shift() ?? null;
      continue;
    }
    let code = "";
    let word = "";
    const words = [];
    const flush = () => { if (word) { words.push(word); word = ""; } };
    for (let i = 0; i < line.length; i++) {
      const c = line[i];
      if (single) { code += c; if (c === "'") single = false; continue; }
      if (double) {
        code += c;
        if (c === "\\") { code += line[i + 1] ?? ""; i++; continue; }
        if (c === '"') double = false;
        continue;
      }
      if (c === "\\") { code += c + (line[i + 1] ?? ""); word += line[i + 1] ?? ""; i++; continue; }
      if (c === "#" && (i === 0 || /[\s;&|(]/.test(line[i - 1]))) break;
      code += c;
      if (c === "'") { single = true; word += "\0"; continue; }
      if (c === '"') { double = true; word += "\0"; continue; }
      if (c === "<" && line[i + 1] === "<") {
        // Consume a here-string before its last two characters can start a heredoc.
        if (line[i + 2] === "<") { code += "<<"; word += "<<<"; i += 2; continue; }
        const m = /^<<(-?)\s*(['"]?)([A-Za-z_][A-Za-z0-9_]*)\2/.exec(line.slice(i));
        if (m) { pending.push({ strip: m[1] === "-", word: m[3] }); code += m[0].slice(1); i += m[0].length - 1; continue; }
      }
      if (c === "(") depth++;
      if (c === ")") depth--;
      if (/\s|;|&|\|/.test(c)) { flush(); if (/[;&|]/.test(c)) words.push(c); continue; }
      word += c;
    }
    flush();
    let start = true;
    for (const w of words) {
      if (start && /^(if|for|while|until|case|select)$/.test(w)) compound++;
      if (start && /^(fi|done|esac)$/.test(w)) compound--;
      if (w === "{") compound++;
      if (w === "}") compound--;
      start = /^(then|do|else|elif|\{|!|time|;)$/.test(w) || /[;&|]$/.test(w);
    }
    if (code.trim()) lastCode = code.trimEnd();
    if (!single && !double && pending.length) body = pending.shift();
  }
  // The enclosing compound keeps then/do/else open. As arguments they end a command.
  const trailing = /(\\|\||&&|\()$/.test(lastCode);
  return single || double || body !== null || pending.length > 0 || trailing || depth > 0 || compound > 0;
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
// refuses the syntax, not the recipe. Each one outside quotes becomes the
// literal word PLACEHOLDER; inside quotes it is already a literal string and is
// left alone. A real redirection has a space or a second `<` after `<`.
const PLACEHOLDER = /<([A-Za-z](?:[A-Za-z0-9 _./|:@#,-]*[A-Za-z0-9_.)|-])?)>/g;
export function fillPlaceholders(command) {
  let out = "";
  let plain = "";
  for (let i = 0; i < command.length; i++) {
    const c = command[i];
    if (c === "\\") { plain += c + (command[i + 1] ?? ""); i++; continue; }
    if (c !== "'" && c !== '"') { plain += c; continue; }
    out += plain.replace(PLACEHOLDER, "PLACEHOLDER");
    plain = "";
    let j = i + 1;
    while (j < command.length && command[j] !== c) j += c === '"' && command[j] === "\\" ? 2 : 1;
    out += command.slice(i, j + 1);
    i = j;
  }
  return out + plain.replace(PLACEHOLDER, "PLACEHOLDER");
}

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

// The only decision values the four guards write (checked in their hooks):
// `decision: "block"` and `hookSpecificOutput.permissionDecision: "deny"`.
// Any other value is a hook error, never an allow.
const KNOWN_DECISION = new Set(["block"]);
const KNOWN_PERMISSION = new Set(["deny"]);
const plainObject = v => v !== null && typeof v === "object" && !Array.isArray(v);

// One hook answer: {verdict: "refused" | "allowed" | "error", reason}.
// Exit 2 is a refusal whatever the body says.
export function verdict(code, stdout) {
  const text = stdout.trim();
  let parsed;
  try { parsed = JSON.parse(text.split("\n").pop()); } catch { parsed = undefined; }
  if (code !== 0 && code !== 2) return { verdict: "error", reason: `hook error: exit ${code}` };
  const answer = plainObject(parsed) ? parsed : null;
  const hso = answer && "hookSpecificOutput" in answer ? answer.hookSpecificOutput : {};
  const reason = (answer && (answer.reason || (plainObject(hso) && hso.permissionDecisionReason))) || "";
  if (code === 2) return { verdict: "refused", reason: reason || "exit 2" };
  if (!answer) return { verdict: "error", reason: "hook error: answer is not a JSON object" };
  if (!plainObject(hso)) return { verdict: "error", reason: "hook error: hookSpecificOutput is not an object" };
  if ("decision" in answer && !KNOWN_DECISION.has(answer.decision)) {
    return { verdict: "error", reason: `hook error: unknown decision ${JSON.stringify(answer.decision)}` };
  }
  if ("permissionDecision" in hso && !KNOWN_PERMISSION.has(hso.permissionDecision)) {
    return { verdict: "error", reason: `hook error: unknown permissionDecision ${JSON.stringify(hso.permissionDecision)}` };
  }
  if (answer.decision === "block" || hso.permissionDecision === "deny") return { verdict: "refused", reason: reason || "exit 0" };
  const advisory = [hso.additionalContext, parsed.systemMessage].filter(Boolean).join(" ");
  if (/hook error|could not (run|check)|couldn't (run|check)/i.test(advisory)) return { verdict: "error", reason: `hook error advisory: ${advisory}` };
  return { verdict: "allowed" };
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
    child.on("error", err => { clearTimeout(timer); resolve({ verdict: "error", reason: `hook error: ${err.message}` }); });
    child.on("close", (code, signal) => {
      clearTimeout(timer);
      resolve(signal ? { verdict: "error", reason: `hook error: killed (${signal})` } : verdict(code, stdout));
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
    const selfCheck = [];
    for (const guard of GUARDS) {
      const [refuse, allow] = await Promise.all([guard.refuse, guard.allow].map(c => askHook(tree, guard, env, work, c)));
      if (refuse.verdict !== "refused") selfCheck.push(`${guard.guard} did not refuse \`${guard.refuse}\` (${refuse.verdict}${refuse.reason ? `: ${refuse.reason}` : ""})`);
      if (allow.verdict !== "allowed") selfCheck.push(`${guard.guard} did not allow \`${guard.allow}\` (${allow.verdict}${allow.reason ? `: ${allow.reason}` : ""})`);
    }
    if (selfCheck.length) return { selfCheck, commands: 0, unique: 0, refusals: [], errors: [], stale: [] };

    const recipes = collect(skillsDir);
    const unique = [...new Set(recipes.map(r => r.asked))];
    const tasks = [];
    for (const command of unique) for (const guard of GUARDS) {
      tasks.push(async () => ({ command, guard: guard.guard, ...(await askHook(tree, guard, env, work, command)) }));
    }
    const answers = await pool(tasks, jobs);
    const byCommand = new Map();
    for (const a of answers) if (a.verdict !== "allowed") {
      if (!byCommand.has(a.command)) byCommand.set(a.command, []);
      byCommand.get(a.command).push(a);
    }
    const allow = existsSync(allowFile) ? JSON.parse(readFileSync(allowFile, "utf8")).entries : [];
    const used = new Set();
    const refusals = [];
    const errors = [];
    for (const r of recipes) for (const a of byCommand.get(r.asked) ?? []) {
      const row = { file: r.file, line: r.line, command: r.command, guard: a.guard, reason: a.reason };
      if (a.verdict === "error") { errors.push(row); continue; }
      const hit = allow.findIndex(e => e.file === r.file && e.command === r.command && e.guard === a.guard);
      if (hit >= 0) used.add(hit);
      refusals.push({ ...row, allowed: hit >= 0 ? allow[hit].reason : null });
    }
    const stale = allow.filter((_, i) => !used.has(i));
    return { selfCheck, commands: recipes.length, unique: unique.length, refusals, errors, stale };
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
  if (result.selfCheck.length) {
    for (const s of result.selfCheck) process.stderr.write(`guard self-check failed: ${s}\n`);
    return 2;
  }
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
  for (const e of result.errors) process.stderr.write(`hook error: ${e.file}:${e.line} [${e.guard}] ${e.reason}\n`);
  for (const s of result.stale) process.stderr.write(`stale allow entry (no longer refused or changed): ${s.file} [${s.guard}] ${s.command}\n`);
  if (result.errors.length) return 2;
  return result.stale.length ? 1 : 0;
}

function isMain() {
  if (!process.argv[1]) return false;
  try { return realpathSync(process.argv[1]) === fileURLToPath(import.meta.url); }
  catch { return false; }
}

if (isMain()) {
  main(process.argv.slice(2)).then(code => process.exit(code), err => { process.stderr.write(`skill-recipes: ${err.message}\n`); process.exit(2); });
}
