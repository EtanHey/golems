#!/usr/bin/env node
import { spawnSync } from 'node:child_process';
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { homedir } from 'node:os';
import { pathToFileURL } from 'node:url';

export function githubRepo(url) {
  const m = /^(?:https:\/\/github\.com\/|git@github\.com:|ssh:\/\/git@github\.com\/)([\w-]+\/[\w.-]+?)\/?$/.exec(url ?? '');
  return m?.[1].replace(/\.git$/, '');
}
export function visibility(target, run = spawnSync) {
  if (!target) return 'unknown';
  try {
    const r = run('gh', ['api', '--hostname', 'github.com', 'repos/' + target], { encoding: 'utf8', timeout: 10_000, maxBuffer: 1024 * 1024 });
    const data = JSON.parse(r.stdout);
    if (r.status !== 0 || data.full_name?.toLowerCase() !== target.toLowerCase() || typeof data.private !== 'boolean') return 'unknown';
    return data.private ? 'private' : 'public';
  } catch { return 'unknown'; }
}
const draftGate = value => {
  // Accept only this documented, conservative gate; arbitrary expression text
  // containing the words "draft" or "false" is not evidence of a guard.
  const expression = String(value ?? '').trim().replace(/^\$\{\{\s*|\s*\}\}$/g, '').replace(/\s+/g, ' ');
  return expression === "github.event_name != 'pull_request' || github.event.pull_request.draft == false";
};
export async function lintWorkflow(text, name) {
  const { parseDocument } = await import('yaml');
  const errors = [], fail = (job, guard) => errors.push(`${name}${job ? ': job ' + job : ''}: missing/invalid ${guard}`);
  const doc = parseDocument(text, { uniqueKeys: true });
  if (doc.errors.length) return [`${name}: invalid YAML`];
  const w = doc.toJS();
  if (!w || typeof w !== 'object' || !w.jobs || typeof w.jobs !== 'object' || Array.isArray(w.jobs)) return [`${name}: missing jobs`];
  const concurrency = w.concurrency;
  if (!concurrency || typeof concurrency.group !== 'string' || !concurrency.group.includes('github.workflow') || !/github\.(ref|head_ref)|github\.event\.pull_request\.number/.test(concurrency.group) || concurrency['cancel-in-progress'] !== true) fail('', 'concurrency group + cancel-in-progress: true');
  const jobNodes = doc.get('jobs', true);
  const comments = id => {
    const index = jobNodes.items.findIndex(pair => pair.key?.value === id);
    return (index === 0 ? jobNodes.commentBefore ?? '' : '') + '\n' + (jobNodes.items[index]?.key?.commentBefore ?? '');
  };
  const events = w.on;
  const pr = events && typeof events === 'object' ? events.pull_request : undefined;
  const types = pr?.types;
  const push = events && typeof events === 'object' ? events.push : undefined;
  for (const [id, job] of Object.entries(w.jobs)) {
    if (!job || typeof job !== 'object') { fail(id, 'job mapping'); continue; }
    const reusable = typeof job.uses === 'string';
    if (reusable) {
      // The caller cannot set timeout; an explicit reviewed callee contract is owed.
      const comment = comments(id);
      if (!/minutes-guard-callee:\s*\S+/.test(comment)) fail(id, 'minutes-guard-callee review comment');
    } else if (!Number.isInteger(job['timeout-minutes']) || job['timeout-minutes'] <= 0) fail(id, 'timeout-minutes (positive integer)');
    const heavy = reusable || !Number.isInteger(job['timeout-minutes']) || job['timeout-minutes'] > 5;
    if (!heavy) continue;
    const comment = comments(id);
    if (!/minutes-per-day:\s*(?:0|[1-9]\d*)(?:\.\d+)?(?:\s|$)/.test(comment)) fail(id, 'minutes-per-day estimate comment');
    if (!draftGate(job.if)) fail(id, 'draft exclusion if (documented expression)');
    if (!Array.isArray(types) || !['opened', 'synchronize', 'reopened', 'ready_for_review'].every(t => types.includes(t))) fail(id, 'pull_request types including ready_for_review');
    if (!push || !Array.isArray(push.branches) || !push.branches.some(b => ['main', 'master'].includes(b))) fail(id, 'push on main/master');
    for (const [event, config] of [['pull_request', pr], ['push', push]]) {
      // Positive code-path allowlists make docs-only pushes impossible. Broad
      // globs / negative patterns cannot prove that; keep the policy mechanical.
      const paths = config?.paths;
      const exclusions = ['!**/*.md', '!**/docs/**'];
      if (!Array.isArray(paths) || !paths.length || !exclusions.every((p, i) => paths[paths.length - 2 + i] === p) || paths.some(p => typeof p !== 'string' || !exclusions.includes(p) && !/^(?:src|app|apps|packages|tests|test|e2e|scripts|\.github)\//.test(p) && !/^(?:package\.json|bun\.lock|bun\.lockb|[^/]+\.lock|[^/]+\.config\.[\w]+)$/.test(p))) fail(id, `${event} code paths allowlist`);
    }
  }
  return errors;
}
export async function lintRepo({ dir = '.', target, files, read, state, run = spawnSync, log = console.error } = {}) {
  target ??= githubRepo(run('git', ['-C', dir, 'remote', 'get-url', 'origin'], { encoding: 'utf8' }).stdout?.trim());
  state ??= visibility(target, run);
  if (state === 'public') { log(`actions-minutes-lint: ${target} public; skipped`); return []; }
  if (state === 'unknown') log('actions-minutes-lint: visibility unknown; linting as private');
  const workflowDir = join(dir, '.github/workflows');
  files ??= existsSync(workflowDir) ? readdirSync(workflowDir).filter(n => /\.ya?ml$/.test(n)).map(n => '.github/workflows/' + n) : [];
  const errors = [];
  for (const file of files) errors.push(...await lintWorkflow(read ? read(file) : readFileSync(join(dir, file), 'utf8'), file));
  errors.forEach(error => log(error));
  log(`actions-minutes-lint: ${target ?? 'unknown target'} ${errors.length ? 'FAIL' : 'PASS'} (${files.length} workflows)`);
  return errors;
}
export async function main(args = process.argv.slice(2)) {
  try {
    if (args[0] === '--all') {
      const root = resolve(args[1] ?? join(homedir(), 'Gits'));
      let failing = 0;
      for (const name of readdirSync(root)) {
        const dir = join(root, name);
        if (statSync(dir).isDirectory() && existsSync(join(dir, '.git'))) {
          console.error(`actions-minutes-lint: clone ${name}`);
          failing += (await lintRepo({ dir })).length ? 1 : 0;
        }
      }
      console.error(`actions-minutes-lint: failing clones=${failing}`);
      return failing ? 1 : 0;
    }
    if (args.length > 1) throw Error();
    return (await lintRepo({ dir: resolve(args[0] ?? '.') })).length ? 1 : 0;
  } catch { console.error('actions-minutes-lint: REFUSED: workflow or visibility evidence unavailable'); return 1; }
}
if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) process.exitCode = await main();
