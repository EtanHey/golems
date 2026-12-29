// Which files a ratchet row's command reaches, and which of those run Python. It follows the
// command's file arguments, then every local import, require and script path in each reached file,
// transitively, through symlinks (by real path). scripts/tests/ratchet-python-env.test.mjs uses it
// to keep INDIRECT_PYTHON_ROWS complete: a row that reaches Python must name Python in its command
// or be on that list. Files in HOST_INTERPRETER_INSPECTION are reached but neither flagged nor
// followed: they run host interpreters only to inspect them.

import { existsSync, readdirSync, readFileSync, realpathSync, statSync } from "node:fs";
import { dirname, extname, join, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

import { HOST_INTERPRETER_INSPECTION } from "./python-env.mjs";

export const REPO_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const JS = new Set([".mjs", ".js", ".cjs", ".ts", ".mts", ".cts"]);
const CODE = new Set([...JS, ".sh", ".bash", ".zsh", ".bats", ".py"]);
const MAX_BYTES = 2_000_000;
// Running Python: python3/python as a command word or quoted argv entry, PYTHON_BIN, pytest,
// pyflakes, or a python shebang. A .py file that is reached counts too.
export const RUNS_PYTHON = /(?:^|[\s"'`(;&|])python3?(?=$|[\s"'`,;)])|\bPYTHON_BIN\b|\bpytest\b|\bpyflakes\b|^#!.*\bpython/m;
// References reviewed as NOT running the repo file they spell: the path names a fixture's own copy.
// Keyed "from -> to" (repo-relative real paths). The test fails when an entry is no longer a live
// edge, so the inventory cannot outlive the code it describes.
export const NOT_EXECUTED_EDGES = new Map([
  ["scripts/tests/boundary-clones-node.test.mjs -> .githooks/pre-push",
    "writes and pushes through a fixture repo's own .githooks/pre-push, never this repo's"],
  ["scripts/ratchet/boundary-custody.mjs -> .githooks/pre-push",
    "writes a fixture clone's own .githooks/pre-push and checks it ran; never this repo's"],
  ["scripts/tests/boundary-prepush.test.mjs -> scripts/tests/check-publish-boundary.test.sh",
    "names a file it writes inside its fixture repo (an allowed path for the guard), never runs it"],
  ["scripts/ratchet/table.mjs -> scripts/ratchet/local-run.sh",
    "olderThanLine() reads the text of a checkout's local-run.sh to see whether it takes a line slot; never runs it"],
]);
const STRING = /(["'`])((?:(?!\1)[^\n\\])+)\1/g;
const WORD = /[^\s"'`;|&()<>=]+/g;

const real = (path) => {
  try {
    return realpathSync(path);
  } catch {
    return null;
  }
};
const isFile = (path) => {
  try {
    return statSync(path).isFile();
  } catch {
    return false;
  }
};
const executableScript = (path) => {
  try {
    return (statSync(path).mode & 0o111) !== 0 && readFileSync(path, "utf8").startsWith("#!");
  } catch {
    return false;
  }
};

// A repo file worth following: code by extension, or an executable script with a shebang.
function followable(path, root) {
  if (!path || !isFile(path)) return false;
  const rel = relative(root, path);
  if (rel.startsWith("..") || rel.split(sep).includes("node_modules") || rel.split(sep).includes(".git")) return false;
  return CODE.has(extname(path)) || executableScript(path);
}

// Every repo file a reference can name: relative to the referring file's directory, or to the repo
// root, after dropping leading shell-variable directories ($BATS_TEST_DIRNAME/, ${here}/).
function resolveRef(ref, fromDir, root) {
  const cleaned = ref.replace(/^(?:\$\{?[A-Za-z_][A-Za-z0-9_]*\}?\/)+/, "").replace(/^file:\/\//, "");
  if (!cleaned || cleaned.includes("$") || cleaned.includes("*") || cleaned.length > 300) return [];
  if (!cleaned.includes("/") && !CODE.has(extname(cleaned))) return [];
  const found = [];
  for (const base of [fromDir, root]) {
    const path = real(resolve(base, cleaned));
    if (followable(path, root)) found.push(path);
  }
  return found;
}

function references(file, root, text) {
  const refs = new Set();
  for (const match of text.matchAll(STRING)) refs.add(match[2]);
  if (!JS.has(extname(file))) for (const match of text.matchAll(WORD)) refs.add(match[0]);
  return [...refs].flatMap((ref) => resolveRef(ref, dirname(file), root));
}

// The files a command names directly: file arguments, and the code files of directory arguments.
function seeds(command, cwd, root) {
  const found = new Set();
  for (const [word] of String(command).matchAll(WORD)) {
    const path = real(resolve(cwd, word.replace(/^(?:\$\{?[A-Za-z_][A-Za-z0-9_]*\}?\/)+/, "")));
    if (!path) continue;
    if (followable(path, root)) found.add(path);
    else if (existsSync(path) && statSync(path).isDirectory() && !relative(root, path).startsWith("..") && path !== root) {
      for (const name of readdirSync(path)) {
        const child = real(join(path, name));
        if (followable(child, root)) found.add(child);
      }
    }
  }
  return [...found];
}

// { python: [{ file, via }], hostInspection: [file] } for one command. `via` is the chain of
// repo-relative files from the command to the file that runs Python.
export function pythonReach(command, { root = REPO_ROOT, cwd = root } = {}) {
  const inspection = new Set([...HOST_INTERPRETER_INSPECTION.keys()].map((path) => real(join(root, path))).filter(Boolean));
  const parent = new Map();
  const queue = [];
  for (const seed of seeds(command, cwd, root)) {
    parent.set(seed, null);
    queue.push(seed);
  }
  const python = [];
  const hostInspection = [];
  const skippedEdges = [];
  const chain = (file) => {
    const out = [];
    for (let at = file; at; at = parent.get(at)) out.unshift(relative(root, at));
    return out;
  };
  while (queue.length) {
    const file = queue.shift();
    let text = "";
    try {
      if (statSync(file).size <= MAX_BYTES) text = readFileSync(file, "utf8");
    } catch {}
    if (inspection.has(file)) {
      // Reviewed as host inspection: not flagged, and followed only into other reviewed files.
      hostInspection.push(relative(root, file));
      for (const next of references(file, root, text)) {
        if (!inspection.has(next) || parent.has(next)) continue;
        parent.set(next, file);
        queue.push(next);
      }
      continue;
    }
    if (extname(file) === ".py" || RUNS_PYTHON.test(text)) python.push({ file: relative(root, file), via: chain(file) });
    for (const next of references(file, root, text)) {
      const edge = `${relative(root, file)} -> ${relative(root, next)}`;
      if (NOT_EXECUTED_EDGES.has(edge)) {
        skippedEdges.push(edge);
        continue;
      }
      if (parent.has(next)) continue;
      parent.set(next, file);
      queue.push(next);
    }
  }
  return { python, hostInspection, skippedEdges };
}

// Rows that reach Python but neither name it in their command nor are listed as Python rows.
export function unlistedPythonRows(rows, isPythonRow, options = {}) {
  return rows.filter((row) => !isPythonRow(row)).map((row) => ({ id: row.id, ...pythonReach(row.command, options) }))
    .filter((reach) => reach.python.length);
}
