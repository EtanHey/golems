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
// Parse POSIX cron fields (including names, lists, ranges and steps). Unknown
// syntax is refused rather than guessed. Gregorian dates repeat every 400 years.
function cronField(text, min, max, names = {}) {
  const result = new Set();
  for (let part of text.toUpperCase().split(',')) {
    part = part.replace(/[A-Z]+/g, name => names[name] ?? 'INVALID');
    const match = /^(\*|\d+(?:-\d+)?)(?:\/(\d+))?$/.exec(part);
    if (!match) throw Error();
    const step = Number(match[2] ?? 1);
    const range = match[1] === '*' ? [min, max] : match[1].split('-').map(Number);
    const [lo, hi = match[2] ? max : lo] = range;
    if (step < 1 || lo < min || hi > max || lo > hi) throw Error();
    for (let n = lo; n <= hi; n += step) result.add(n === 7 && max === 7 ? 0 : n);
  }
  return result;
}
export function scheduleAtMostDaily(schedule) {
  try {
    if (!Array.isArray(schedule) || !schedule.length || schedule.length > 31) return false;
    const crons = schedule.map(entry => {
      const fields = entry.cron.trim().split(/\s+/);
      if (fields.length !== 5 || Object.keys(entry).some(k => k !== 'cron')) throw Error();
      const minutes = cronField(fields[0], 0, 59), hours = cronField(fields[1], 0, 23);
      if (minutes.size * hours.size !== 1) throw Error();
      return { dom: cronField(fields[2], 1, 31), month: cronField(fields[3], 1, 12, {JAN:1,FEB:2,MAR:3,APR:4,MAY:5,JUN:6,JUL:7,AUG:8,SEP:9,OCT:10,NOV:11,DEC:12}),
        dow: cronField(fields[4], 0, 7, {SUN:0,MON:1,TUE:2,WED:3,THU:4,FRI:5,SAT:6}), domStar: fields[2].startsWith('*'), dowStar: fields[4].startsWith('*') };
    });
    if (crons.length === 1) return true;
    for (let day = Date.UTC(2000, 0, 1); day < Date.UTC(2400, 0, 1); day += 86400000) {
      const date = new Date(day);
      const matches = crons.filter(c => {
        if (!c.month.has(date.getUTCMonth() + 1)) return false;
        const dom = c.dom.has(date.getUTCDate()), dow = c.dow.has(date.getUTCDay());
        return c.domStar || c.dowStar ? dom && dow : dom || dow;
      });
      if (matches.length > 1) return false;
    }
    return true;
  } catch { return false; }
}
export async function lintWorkflow(text, name) {
  const { parseDocument } = await import('../lib/vendor/actions-yaml.generated.mjs');
  const errors = [], fail = (job, guard) => errors.push(`${name}${job ? ': job ' + job : ''}: missing/invalid ${guard}`);
  const doc = parseDocument(text, { uniqueKeys: true });
  if (doc.errors.length) return [`${name}: invalid YAML`];
  const w = doc.toJS();
  if (!w || typeof w !== 'object' || !w.jobs || typeof w.jobs !== 'object' || Array.isArray(w.jobs)) return [`${name}: missing jobs`];
  const events = typeof w.on === 'string' ? {[w.on]: null} : Array.isArray(w.on) ? Object.fromEntries(w.on.map(e => [e, null])) : w.on;
  if (!events || typeof events !== 'object') return [`${name}: missing triggers`];
  const eventNames = Object.keys(events), callee = eventNames.length === 1 && eventNames[0] === 'workflow_call';
  const concurrency = w.concurrency;
  if (!callee && (!concurrency || typeof concurrency.group !== 'string' || !concurrency.group.includes('github.workflow') || !/github\.(ref|head_ref)|github\.event\.pull_request\.number/.test(concurrency.group) || concurrency['cancel-in-progress'] !== true)) fail('', 'concurrency group + cancel-in-progress: true');
  const jobNodes = doc.get('jobs', true);
  const comments = id => {
    const index = jobNodes.items.findIndex(pair => pair.key?.value === id);
    return (index === 0 ? jobNodes.commentBefore ?? '' : '') + '\n' + (jobNodes.items[index]?.key?.commentBefore ?? '');
  };
  for (const [id, job] of Object.entries(w.jobs)) {
    if (!job || typeof job !== 'object') { fail(id, 'job mapping'); continue; }
    const reusable = typeof job.uses === 'string', comment = comments(id);
    if (reusable) {
      if (!/minutes-guard-callee:\s*\S+/.test(comment)) fail(id, 'minutes-guard-callee review comment');
    } else if (!Number.isInteger(job['timeout-minutes']) || job['timeout-minutes'] <= 0) fail(id, 'timeout-minutes (positive integer)');
    // Any strategy is heavy even when its matrix cardinality is dynamic. Only
    // known standard Linux scalar labels are eligible for the light-job route.
    const linux = typeof job['runs-on'] === 'string' && /^(ubuntu-(latest|20\.04|22\.04|24\.04)(-arm)?|ubuntu-slim)$/.test(job['runs-on']);
    // Our own Macs bill nothing (the meter charges self-hosted jobs zero), so such a job is light at any
    // timeout or matrix. Proof is the literal pair `self-hosted` + `golems-mac`: a hosted larger runner
    // matches only its one name label, so it can be named `self-hosted` but cannot carry both (#1497 r1).
    // Expressions, mappings and a lone `self-hosted` stay heavy.
    const runsOn = job['runs-on'];
    const selfHosted = Array.isArray(runsOn) && runsOn.includes('self-hosted') && runsOn.includes('golems-mac') && runsOn.every(l => typeof l === 'string' && !l.includes('${{'));
    const heavy = !selfHosted && (reusable || Object.hasOwn(job, 'strategy') || !linux || !Number.isInteger(job['timeout-minutes']) || job['timeout-minutes'] > 5);
    if (callee || heavy) {
      if (!/minutes-per-day:\s*(?:0|[1-9]\d*)(?:\.\d+)?(?:\s|$)/.test(comment)) fail(id, 'minutes-per-day estimate comment');
    }
    for (const event of eventNames) {
      if (!['pull_request', 'push', 'workflow_dispatch', 'workflow_call', 'schedule'].includes(event)) fail(id, `trigger ${event} (not allowed)`);
    }
    if (Object.hasOwn(events, 'schedule') && !scheduleAtMostDaily(events.schedule)) fail(id, 'schedule at most once per day (valid cron)');
    if (callee || !heavy) continue;
    if (Object.hasOwn(events, 'pull_request')) {
      if (!draftGate(job.if)) fail(id, 'draft exclusion if (documented expression)');
      const types = events.pull_request?.types;
      if (!Array.isArray(types) || !['opened', 'synchronize', 'reopened', 'ready_for_review'].every(t => types.includes(t))) fail(id, 'pull_request types including ready_for_review');
    }
    if (Object.hasOwn(events, 'push')) {
      const push = events.push;
      if (!push || !Array.isArray(push.branches) || !push.branches.length || !push.branches.every(b => ['main', 'master'].includes(b)) || Object.hasOwn(push, 'tags') || Object.hasOwn(push, 'tags-ignore') || Object.hasOwn(push, 'branches-ignore')) fail(id, 'push on main/master only (literal branches, no tags/ignores)');
    }
    for (const event of ['pull_request', 'push'].filter(e => Object.hasOwn(events, e))) {
      const paths = events[event]?.paths, exclusions = ['!**/*.md', '!**/docs/**'];
      if (!Array.isArray(paths) || !paths.length || !exclusions.every((p, i) => paths[paths.length - 2 + i] === p) || paths.some(p => typeof p !== 'string' || !exclusions.includes(p) && !/^(?:src|app|apps|packages|tests|test|e2e|scripts|\.github)\//.test(p) && !/^(?:package\.json|bun\.lock|bun\.lockb|[^/]+\.lock|[^/]+\.config\.[\w]+)$/.test(p))) fail(id, `${event} code paths allowlist`);
    }
  }
  return errors;
}
export async function lintRepo({ dir = '.', target, files, read, state, run = spawnSync, log = console.error } = {}) {
  target ??= githubRepo(run('git', ['-C', dir, 'remote', 'get-url', 'origin'], { encoding: 'utf8' }).stdout?.trim());
  state ??= visibility(target, run);
  if (state === 'public') { log(`actions-minutes-lint: ${target} public; skipped`); return []; }
  if (state === 'unknown') log('actions-minutes-lint: visibility unknown; linting as private; if refused, restore gh auth/network and retry');
  const workflowDir = join(dir, '.github/workflows');
  files ??= existsSync(workflowDir) ? readdirSync(workflowDir).filter(n => /\.ya?ml$/.test(n)).map(n => '.github/workflows/' + n) : [];
  files = files.filter(file => /^\.github\/workflows\/[^/]+\.ya?ml$/.test(file));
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
      let failing = 0, skipped = 0;
      for (const name of readdirSync(root)) {
        const dir = join(root, name);
        try {
          if (!statSync(dir).isDirectory() || !existsSync(join(dir, '.git'))) continue;
        } catch { skipped++; console.error(`actions-minutes-lint: skipped unreadable entry ${name}`); continue; }
        console.error(`actions-minutes-lint: clone ${name}`);
        try {
          failing += (await lintRepo({ dir })).length ? 1 : 0;
        } catch {
          failing++;
          console.error(`actions-minutes-lint: ${name} FAIL: workflow evidence unavailable`);
        }
      }
      console.error(`actions-minutes-lint: failing clones=${failing} skipped unreadable=${skipped}`);
      return failing ? 1 : 0;
    }
    if (args.length > 1) throw Error();
    return (await lintRepo({ dir: resolve(args[0] ?? '.') })).length ? 1 : 0;
  } catch { console.error('actions-minutes-lint: REFUSED: workflow or visibility evidence unavailable'); return 1; }
}
if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) process.exitCode = await main();
