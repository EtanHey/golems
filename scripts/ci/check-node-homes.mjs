#!/usr/bin/env node
// Look for a launcher and a replacement HOME in the same test command.
// Deliberately skip opaque wrappers and unrelated HOME assignments elsewhere.
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync, realpathSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const launch = /\b(?:spawn|execFile|exec|run|Popen|check_output|check_call)(?:Sync)?\(/;
const home = /\bHOME\b['"]?\s*[:=]\s*(?!\s|process\.env\.HOME|os\.environ|env\.HOME|["']?\$HOME)/;
const resolved = /\b(?:nodePath|node_path|realNode|real_node|fixture_node)\b/;
const reason = /(?:#|\/\/)\s*node-home:\s*\S/;

// Existing calls owned by concurrent repairs. Match only that call, never a whole file.
const pending = new Map([
  ['scripts/tests/build-release.test.mjs', "const decide = target => JSON.parse(execFileSync('node',"], // node-home: release fixture owned by the removal repair
  ['scripts/tests/test_merge_gate_history.py', "proc = subprocess.Popen(['node', str(REVIEW_HEAD)],"], // node-home: history fixture owned by the guard repair
]);

export function findings(source, file, isNodeScript = () => false) {
  const lines = source.split('\n');
  const hits = [];
  const shell = /\.(?:sh|bash|bats|zsh)$/.test(file);
  const variables = new Map();
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (/^\s*(?:#|\/\/)/.test(line) || (pending.has(file) && line.trim().startsWith(pending.get(file)))) continue;
    const assignment = line.match(/^\s*(?:(?:const|let|var)\s+)?([\w.]+)\s*=\s*[{]/);
    if (assignment) variables.set(assignment[1], line.slice(line.indexOf('{')));
    if (shell) {
      if (!/\bHOME=/.test(line)) continue;
    } else if (!launch.test(line)) continue;
    let command = line;
    for (let j = i + 1; j < lines.length && j <= i + 10; j++) {
      if (shell ? !/\\\s*$/.test(command) : /\)\s*;?\s*$/.test(command)) break;
      command += '\n' + lines[j];
    }
    const executable = command.split(launch, 2)[1]?.match(/^\s*(?:\[\s*)?(?:Bun\.which\(\s*)?['"](?:\.\/)?([\w./-]+)/)?.[1];
    if (shell) {
      if (!/(?:^|\s)(?:node|npm|npx)(?=\s|$)|\$\(command -v node\)/m.test(command)
          && ![...command.matchAll(/(?:^|[\s'"])(?:\.\/)?([\w.-]+\/[\w./-]+)/g)].some(m => isNodeScript(m[1]))) continue;
    } else if (!executable || (!['node', 'npm', 'npx'].includes(executable) && !isNodeScript(executable))) continue;
    const env = command.match(/\benv\s*[:=]\s*([\w.]+)/)?.[1];
    const context = command + '\n' + (variables.get(env) ?? '');
    if (home.test(context) && !resolved.test(context) && !reason.test(line)) hits.push(i + 1);
  }
  return hits;
}

export function check() {
  const files = execFileSync('git', ['ls-files', '-z'], {
    encoding: 'utf8', env: { PATH: process.env.PATH }, maxBuffer: 16 * 1024 * 1024,
  }).split('\0');
  const errors = [];
  const tracked = new Set(files);
  const isNodeScript = path => tracked.has(path) && !/(^|\/)secrets\//.test(path)
    && /^#![^\n]*\bnode\b/.test(readFileSync(path, 'utf8'));
  for (const file of files) {
    if (!/(?:^|\/)(?:__tests__|tests|evals)\/|(?:^|\/)test[_-]|[.]test[.]|[.]spec[.]|[.]bats$/.test(file)
        || !/\.(?:[mc]?[jt]sx?|py|sh|bash|bats|zsh)$/.test(file) || /(^|\/)secrets\//.test(file)) continue;
    const source = readFileSync(file, 'utf8');
    if (!source.includes('HOME')) continue;
    for (const line of findings(source, file, isNodeScript))
      errors.push(file + ':' + line + ': resolve Node before replacing HOME or explain with node-home: <reason>');
  }
  return errors;
}

if (process.argv[1] && existsSync(process.argv[1]) && realpathSync(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const errors = check();
  if (errors.length) {
    console.error(errors.join('\n'));
    process.exitCode = 1;
  }
}
