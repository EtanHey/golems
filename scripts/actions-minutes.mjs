#!/usr/bin/env node
// Read-only GitHub requests. Local status/cache/alert files are the only writes.
import { spawnSync } from 'node:child_process';
import { readFileSync, writeFileSync, mkdirSync, renameSync, openSync, closeSync, unlinkSync } from 'node:fs';
import { homedir } from 'node:os';
import { join, dirname, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

export function ghApi(endpoint, paginate = false) {
  const r = spawnSync('gh', ['api', '--hostname', 'github.com', endpoint, ...(paginate ? ['--paginate', '--slurp'] : [])], { encoding: 'utf8', timeout: 120_000, maxBuffer: 64 * 1024 * 1024 });
  if (r.status !== 0) throw Error('GitHub request unavailable');
  return JSON.parse(r.stdout);
}
const array = value => { if (!Array.isArray(value)) throw Error('invalid list'); return value; };
const iso = value => { const time = Date.parse(value); if (!Number.isFinite(time)) throw Error('invalid timestamp'); return time; };
// Current documented standard-runner rates, normalized to one Linux baseline
// minute. These are estimates of compute value, NOT invoice/billing API totals.
export const rates = { linux: 1, windows: 0.010 / 0.006, macos: 0.062 / 0.006, 'linux-arm': 0.005 / 0.006, slim: 0.002 / 0.006 };
export function jobUsage(job, now) {
  const labels = array(job.labels);
  if (labels.includes('self-hosted') || job.conclusion === 'skipped' || !job.started_at) return null;
  let kind;
  for (const label of labels) {
    if (/^ubuntu-(latest|20\.04|22\.04|24\.04)(-arm)?$/.test(label)) kind = label.endsWith('-arm') ? 'linux-arm' : 'linux';
    else if (label === 'ubuntu-slim') kind = 'slim';
    else if (/^windows-(latest|2019|2022|2025)(-arm)?$/.test(label)) kind = 'windows';
    else if (/^macos-(latest|13|14|15|26)(-intel)?$/.test(label)) kind = 'macos';
  }
  if (!kind) throw Error('unknown runner rate');
  const start = iso(job.started_at), end = job.completed_at ? iso(job.completed_at) : now;
  if (end < start) throw Error('invalid duration');
  return { day: new Date(start).toISOString().slice(0, 10), minutes: Math.ceil((end - start) / 60000) * rates[kind], rawMinutes: Math.ceil((end - start) / 60000), provisional: !job.completed_at };
}
export function thresholds(used, allowance, month, sent) {
  return [50, 75, 100].filter(n => used >= allowance * n / 100 && !sent.includes(`${month}:${n}`));
}
export async function collect({ api = ghApi, now = Date.now(), cache = {}, owner } = {}) {
  const month = new Date(now).toISOString().slice(0, 7), days = {}, repos = {}, unknown = [], probes = {};
  const user = api('user');
  const plan = user?.plan?.name ?? null;
  owner ??= user?.login;
  if (typeof owner !== 'string' || !/^[A-Za-z0-9-]+$/.test(owner)) throw Error('owner unavailable');
  const allRepos = array(api('user/repos?affiliation=owner&visibility=private&per_page=100', true)).flatMap(array);
  let provisional = false;
  for (const repo of allRepos) {
    if (repo.owner?.login?.toLowerCase() !== owner.toLowerCase()) continue;
    if (repo.private !== true || !new RegExp('^' + owner + '/[A-Za-z0-9_.-]+$', 'i').test(repo.full_name)) throw Error('invalid repository');
    const name = repo.full_name; repos[name] = 0;
    try {
      // No created filter: a rerun this month of an older run still costs minutes.
      const runs = array(api(`repos/${name}/actions/runs?per_page=100`, true)).flatMap(p => array(p.workflow_runs));
      const seen = new Set();
      for (const run of runs) {
        if (!Number.isSafeInteger(run.id) || !Number.isSafeInteger(run.run_attempt)) throw Error('invalid run');
        if (seen.has(run.id)) continue; seen.add(run.id);
        if (iso(run.updated_at) < Date.parse(month + '-01T00:00:00Z')) continue;
        const key = `rates-2026-12/${name}/${run.id}/${run.run_attempt}/${run.updated_at}`;
        let usage = cache[key];
        if (!usage) {
          // Probe once per repo. GitHub currently returns all-zero billable
          // timings for successful runs; jobs supply per-job rounding and labels.
          if (!Object.hasOwn(probes, name)) {
            try {
              const timing = api(`repos/${name}/actions/runs/${run.id}/timing`);
              probes[name] = Object.values(timing.billable ?? {}).some(v => v.total_ms > 0) ? 'populated (jobs used for runner rates)' : 'empty/all-zero; jobs fallback';
            } catch { probes[name] = 'unavailable; jobs fallback'; }
          }
          const jobs = array(api(`repos/${name}/actions/runs/${run.id}/jobs?filter=all&per_page=100`, true)).flatMap(p => array(p.jobs));
          const ids = new Set();
          usage = jobs.filter(j => { if (!Number.isSafeInteger(j.id)) throw Error('invalid job'); if (ids.has(j.id)) return false; ids.add(j.id); return true; }).map(j => jobUsage(j, now)).filter(Boolean);
          if (run.status === 'completed' && !usage.some(u => u.provisional)) cache[key] = usage;
          if (run.status !== 'completed') provisional = true;
        }
        for (const u of usage) {
          if (!u.day.startsWith(month)) continue;
          if (!Number.isFinite(u.minutes) || u.minutes < 0) throw Error('invalid cached usage');
          days[u.day] ??= {}; days[u.day][name] = (days[u.day][name] ?? 0) + u.minutes;
          repos[name] += u.minutes; provisional ||= u.provisional;
        }
      }
    } catch { unknown.push(name); }
  }
  const used = Object.values(repos).reduce((a, b) => a + b, 0);
  return { month, at: new Date(now).toISOString(), plan, used, repos, days, unknown, provisional, timingProbes: probes, unit: 'estimated Linux-equivalent compute minutes (current standard runner rates)' };
}
function readJSON(file, fallback) {
  try { return JSON.parse(readFileSync(file, 'utf8')); } catch (e) { if (e.code === 'ENOENT') return fallback; throw e; }
}
function atomic(file, value) {
  mkdirSync(dirname(file), { recursive: true, mode: 0o700 });
  const stage = file + '.candidate';
  writeFileSync(stage, value, { mode: 0o600 }); renameSync(stage, file);
}
export async function runMeter({ home = homedir(), api = ghApi, now = Date.now(), log = console.log } = {}) {
  const stateDir = join(home, '.golems/actions-minutes');
  let lock, dashboard;
  try {
    const config = readJSON(join(home, '.config/golems/actions-minutes.json'), null);
    if (!config) { log('actions-minutes: UNKNOWN missing configuration key: config'); return 2; }
    for (const key of ['dashboard_dir', 'inbox_path']) {
      if (typeof config[key] !== 'string' || !config[key].startsWith('/') || config[key].includes('\0')) {
        log(`actions-minutes: UNKNOWN missing/invalid configuration key: ${key}`); return 2;
      }
    }
    if (!Object.hasOwn(config, 'allowance_minutes') || !(config.allowance_minutes === null || Number.isFinite(config.allowance_minutes) && config.allowance_minutes > 0)) {
      log('actions-minutes: UNKNOWN missing/invalid configuration key: allowance_minutes'); return 2;
    }
    if (typeof config.allowance_confirmed !== 'boolean') { log('actions-minutes: UNKNOWN missing/invalid configuration key: allowance_confirmed'); return 2; }
    if (config.owner !== undefined && (typeof config.owner !== 'string' || !/^[A-Za-z0-9-]+$/.test(config.owner))) {
      log('actions-minutes: UNKNOWN missing/invalid configuration key: owner'); return 2;
    }
    dashboard = join(config.dashboard_dir, 'actions-minutes');
    mkdirSync(stateDir, { recursive: true, mode: 0o700 });
    lock = openSync(join(stateDir, 'lock'), 'wx', 0o600);
    const allowance = config.allowance_minutes;
    const allowanceStatus = config.allowance_confirmed ? 'CONFIRMED' : 'UNCONFIRMED';
    const cache = readJSON(join(stateDir, 'cache.json'), {});
    const result = await collect({ api, now, cache, owner: config.owner });
    const unknown = result.unknown.length || result.provisional || !result.plan || !config.allowance_confirmed || allowance === null;
    const state = unknown ? 'UNKNOWN' : result.used >= allowance ? '100%' : result.used >= allowance * .75 ? '75%' : result.used >= allowance * .5 ? '50%' : 'OK';
    const summary = `actions-minutes: ${result.used.toFixed(2)}/${allowance ?? 'UNKNOWN'} min ${state}; allowance ${allowanceStatus}; plan ${result.plan ?? 'UNKNOWN'}; repos ${Object.keys(result.repos).length}; unknown ${result.unknown.length}`;
    const top = Object.entries(result.repos).sort((a,b) => b[1]-a[1])[0] ?? ['none', 0];
    atomic(dashboard + '.json', JSON.stringify({ ...result, allowance: config, state }, null, 2) + '\n');
    const rows = Object.entries(result.days).sort().flatMap(([day, repos]) => Object.entries(repos).map(([repo, minutes]) => `| ${day} | ${repo} | ${minutes.toFixed(2)} |`));
    atomic(dashboard + '.md', `# Actions minutes — ${result.month}\n\n${summary}\n\nUpdated ${result.at}. ${result.unit}. Not an invoice or exact billable total. Calendar UTC month; allowance and billing-cycle alignment require owner confirmation.\n\n## Month to date\n\n| Repo | Minutes |\n|---|---:|\n${Object.entries(result.repos).sort((a,b)=>b[1]-a[1]).map(([r,m])=>`| ${r} | ${m.toFixed(2)} |`).join('\n')}\n\n## Per day, per repo\n\n| UTC day (job start) | Repo | Minutes |\n|---|---|---:|\n${rows.join('\n')}\n\nUnknown repos: ${result.unknown.join(', ') || 'none'}. In-progress usage: ${result.provisional}.\n`);
    atomic(join(stateDir, 'cache.json'), JSON.stringify(cache));
    const sentFile = join(stateDir, 'sent.json'), sent = readJSON(sentFile, []);
    const inbox = config.inbox_path;
    mkdirSync(dirname(inbox), { recursive: true });
    let contents;
    try { contents = readFileSync(inbox, 'utf8'); } catch(e) { if (e.code !== 'ENOENT') throw e; contents = ''; }
    // Read the inbox too: a crash after append but before saving sent state must
    // not duplicate the alert on restart. One cooperating process holds the lock.
    for (const n of allowance === null ? [] : thresholds(result.used, allowance, result.month, sent)) {
      const pattern = new RegExp(`^### @actions-minutes → @orc — ${result.month}-[^\\n]+ ${n}% of the monthly Actions allowance:`, 'm');
      if (!pattern.test(contents)) {
        const line = `### @actions-minutes → @orc — ${result.at} ${n}% of the monthly Actions allowance: ${result.used.toFixed(2)}/${allowance ?? 'UNKNOWN'} min; top repo ${top[0]} ${top[1].toFixed(2)}\n`;
        writeFileSync(inbox, line, { flag: 'a', mode: 0o600 }); contents += line;
      }
      sent.push(`${result.month}:${n}`);
    }
    atomic(sentFile, JSON.stringify(sent));
    log(summary); log(`top repo ${top[0]} ${top[1].toFixed(2)} min; timing ${JSON.stringify(result.timingProbes)}`);
    return unknown ? 2 : result.used >= allowance * .75 ? 4 : result.used >= allowance * .5 ? 3 : 0;
  } catch {
    const summary = 'actions-minutes: UNKNOWN (authentication, network, rate, state, or API schema unavailable; details withheld)';
    try { if (dashboard) { atomic(dashboard + '.md', summary + '\n'); atomic(dashboard + '.json', JSON.stringify({ state: 'UNKNOWN', at: new Date(now).toISOString() }) + '\n'); } } catch { /* stdout still reports unknown */ }
    log(summary); return 2;
  } finally { if (lock !== undefined) { closeSync(lock); unlinkSync(join(stateDir, 'lock')); } }
}
if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) process.exitCode = await runMeter();
