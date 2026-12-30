#!/usr/bin/env node
import { createHash, randomUUID } from 'node:crypto';
import { spawnSync } from 'node:child_process';
import { appendFileSync, readFileSync, writeFileSync, renameSync, mkdirSync, openSync, closeSync, unlinkSync, linkSync, fstatSync, lstatSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { basename, dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { guardedPrefixes, manifestsAt } from '../ratchet/guarded-set.mjs';
import { parseRows, expectedReporting, findSticky, readVerdict } from '../ratchet/table.mjs';
import { checkLiveFreshness } from '../ratchet/live-freshness.mjs';
import { watchBranches, repositories } from './red-main.mjs';
import { watchTimed } from './timed-workflows.mjs';
const HOUR = 3600000;
const repo = 'EtanHey/golems';
const marker = '<!-- golems-ratchet-schedule -->';
const refresh = pr => `scripts/ratchet/post-merge-live.sh --merged-pr ${pr} --lease-pr <open PR>`;

export function planRelay({ incident, rows, mergedPR, guardedHead, receiptFresh = false, reasons = {}, now = Date.now(), state = {}, owner, receiptExpiry }) {
  const next = structuredClone(state); next.warned ??= []; next.pending ??= [];
  const posts = [];
  const stamp = new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Jerusalem', hour: '2-digit', minute: '2-digit' }).format(now);
  const queued = [];
  const post = (text, target = 'owner') => {
    const name = target === 'escalate' ? 'orc' : (owner?.name ?? 'orc');
    const body = `\n### golems-ratchet → @${name} — ${stamp} IST ${text}\n`;
    posts.push(body); queued.push(owner ? { target, text: body } : body);
  };
  if (incident) {
    const [head, ids] = JSON.parse(incident.causeKey);
    if (!/^[a-f0-9]{40}$/.test(head) || !Array.isArray(ids) || ids.some(id => typeof id !== 'string' || !/^[A-Za-z0-9_.:-]+$/.test(id))) throw Error('invalid cause');
    const names = ids.join(', ');
    if (incident.active) {
      const changed = !next.active || next.causeKey !== incident.causeKey;
      if (changed) delete next.lastEscalation;
      if (changed || now - next.lastPost >= 24 * HOUR) {
        const since = changed ? new Date(now).toISOString() : next.first;
        post(`${changed ? 'RED:' : `STILL RED since ${since}:`} ${ids.map(id => `${id}: ${reasons[id] ? 'scheduled row FAIL (see run)' : incident.firstRunUrl}`).join('; ')}\nRefresh: ${refresh(mergedPR)}; run: ${incident.firstRunUrl}`);
        next.lastPost = now; next.first = since;
      }
      if (owner && now - Date.parse(next.first) > 24 * HOUR
        && (next.lastEscalation === undefined || now - next.lastEscalation >= 24 * HOUR)) {
        post(`RED for ${Math.floor((now - Date.parse(next.first)) / HOUR)} h: ${names}\nRefresh: ${refresh(mergedPR)}; run: ${incident.firstRunUrl}`, 'escalate');
        next.lastEscalation = now; next.escalated = true;
      }
    } else if (next.active) {
      post(`GREEN: ${names} cleared\nRun: ${incident.firstRunUrl}`);
      if (owner && next.escalated) post(`GREEN: ${names} cleared\nRun: ${incident.firstRunUrl}`, 'escalate');
      next.escalated = false; delete next.lastEscalation;
    }
    next.active = incident.active; next.causeKey = incident.causeKey;
  }
  for (const row of rows) {
    if (!row.report_only_until) continue;
    const deadline = Date.parse(row.report_only_until);
    if (!Number.isFinite(deadline)) throw Error(`invalid expiry: ${row.id}`);
    const key = JSON.stringify([row.id, row.report_only_until, guardedHead]);
    if (deadline - now <= 48 * HOUR && !(deadline <= now && receiptFresh) && !next.warned.includes(key)) {
      post(`WARN: ${row.id} stops being report-only at ${row.report_only_until}; refresh the live receipt for guarded merge #${mergedPR} (${guardedHead.slice(0, 8)}) with: ${refresh(mergedPR)}`);
      next.warned.push(key);
    }
  }
  if (receiptExpiry && now < Date.parse(receiptExpiry.at) && Date.parse(receiptExpiry.at) - now <= 24 * HOUR
    && !next.warned.includes(receiptExpiry.key)) {
    post(`WARN: live receipt for #${mergedPR} goes stale at ${receiptExpiry.at}; refresh with: ${refresh(mergedPR)}`);
    next.warned.push(receiptExpiry.key);
  }
  next.pending.push(...queued);
  return { posts, state: next };
}

// Persist before delivery. Ambiguous SSH failures can duplicate an append, never lose it.
export function deliverPending(state, ssh, outbox, save) {
  if (!state.pending.length) return;
  try { ssh(state.pending.join('')); }
  catch { outbox(state.pending.join('')); save(state); return; }
  state.pending = []; save(state);
}
function run(binary, args, input, timeout = 60000) {
  const result = spawnSync(binary, args, { input, encoding: 'utf8', timeout, maxBuffer: 64 * 1024 * 1024 });
  if (result.status !== 0) throw Error(`${binary} ${args[0]} failed`); // never echo ambient auth or stderr
  return result.stdout.trim();
}
// A receipt has no age TTL. Only dated report-only allowances can make a currently
// valid receipt expire at a known time. Ask the same freshness validator at that boundary.
export function liveReceiptExpiry({ rows, ...input }) {
  const expectedReal = rows.rows.filter(r => r.runner === 'live' && r.kind === 'real').length;
  const check = now => checkLiveFreshness({ ...input, now, expectedReal, expectedReportOnly: expectedReporting(rows, 'live', now) });
  if (!check(input.now).ok) return;
  const comment = findSticky(input.comments, 'golems-ratchet-live', ['EtanHey']);
  const verdict = readVerdict(comment?.body, 'golems-ratchet-live');
  const deadlines = (verdict?.report_only ?? []).map(r => Date.parse(r.until)).filter(t => Number.isFinite(t) && t > input.now).sort((a, b) => a - b);
  const deadline = deadlines.find(t => !check(t).ok);
  if (deadline === undefined) return;
  return { at: new Date(deadline).toISOString(), key: `receipt:${createHash('sha256').update(JSON.stringify([input.guardedHead, comment.id, comment.updated_at, comment.body])).digest('hex')}` };
}
export function collect({ gh = args => run('gh', args), git = args => run('git', args), now = Date.now() } = {}) {
  const api = path => JSON.parse(gh(['api', '--paginate', '--slurp', `repos/${repo}/${path}`])).flat();
  const issues = api('issues?state=all&labels=ratchet-red&per_page=100').filter(i => !i.pull_request && i.user?.login === 'github-actions[bot]' && i.body?.split('\n')[0] === marker);
  if (issues.length !== 1) throw Error('expected exactly one scheduled incident');
  const incident = JSON.parse(issues[0].body.split('\n')[1]);
  if (incident.schema !== 1 || typeof incident.active !== 'boolean' || !/^https:\/\/github.com\/EtanHey\/golems\/actions\/runs\/\d+$/.test(incident.firstRunUrl)) throw Error('invalid incident');
  const guardedHead = git(['log', '--first-parent', '-1', '--format=%H', 'origin/master', '--', ...guardedPrefixes(manifestsAt(['origin/master']))]);
  const rows = parseRows(JSON.parse(git(['show', 'origin/master:scripts/ratchet/rows.json'])), { base: true });
  const pulls = api(`commits/${guardedHead}/pulls`);
  const pr = pulls.find(p => p.merged_at && p.base?.ref === 'master' && p.merge_commit_sha === guardedHead);
  if (!pr) throw Error('guarded merge PR not found');
  const comments = api(`issues/${pr.number}/comments`);
  const freshnessInput = { guardedHead, pulls, comments, now,
    allowedHeads: git(['rev-list', '--first-parent', 'origin/master', `^${guardedHead}^`]).split('\n'),
    expectedReal: rows.rows.filter(r => r.runner === 'live' && r.kind === 'real').length,
    expectedReportOnly: expectedReporting(rows, 'live', now) };
  const receiptFresh = checkLiveFreshness(freshnessInput).ok;
  const receiptExpiry = liveReceiptExpiry({ ...freshnessInput, rows });
  const reasons = {};
  if (incident.active) {
    try {
      const log = gh(['run', 'view', incident.firstRunUrl.split('/').at(-1), '--repo', repo, '--log']);
      for (const id of JSON.parse(incident.causeKey)[1]) {
        const lines = log.split('\n');
        const line = (id === 'live-tier-freshness' && lines.find(line => /live-tier freshness.*(?:FAIL|invalid|stale)/.test(line)))
          || lines.find(line => line.includes(id) && /FAIL|MISSING|CANNOT RUN HERE/.test(line));
        if (line) reasons[id] = line.slice(-1500);
      }
    } catch { /* run URL remains an explicit fallback */ }
  }
  return { incident, rows: rows.rows, guardedHead, mergedPR: pr.number, receiptFresh, receiptExpiry, reasons, now };
}
const validPath = p => typeof p === 'string' && p.startsWith('/') && !/[\x00-\x1f\x7f]/.test(p);
const validHost = host => typeof host === 'string' && /^[a-zA-Z0-9][a-zA-Z0-9_.@-]*$/.test(host);
const validRoute = route => route && /^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(route.name ?? '') && validPath(route.inbox) && validHost(route.host);
export function readConfig(path, home = homedir()) {
  let raw;
  if (path === undefined) {
    path = `${home}/.golems/ratchet/relay.json`;
    try { raw = readFileSync(path, 'utf8'); }
    catch (e) {
      if (e.code !== 'ENOENT') throw e;
      path = `${home}/.config/golems/ratchet-relay.json`;
    }
  }
  const value = JSON.parse(raw ?? readFileSync(path, 'utf8'));
  if (!value || !validPath(value.localOutbox) || !validHost(value.sshHost) || !validPath(value.remoteInbox)
    || (value.escalate && (!validRoute(value.escalate) || value.escalate.name !== 'orc'))
    || (value.owner && (!validRoute(value.owner) || !validRoute(value.escalate)))) throw Error('invalid config');
  if (value.redMain !== undefined && (!value.redMain || !value.escalate ||
    !['shared', ...repositories, ...Object.keys(value.redMain)].every(key => {
      const route = value.redMain[key];
      return typeof route?.name === 'string' && validRoute(route);
    }))) throw Error('invalid config');
  Object.defineProperty(value, 'configPath', { value: path });
  return value;
}
const healthPost = (now, text, owner) => `\n### golems-ratchet → @${owner?.name ?? 'orc'} — ${new Date(now).toISOString()} ${text}\n`;
const pendingText = pending => pending.map(p => typeof p === 'string' ? p : p.text).join('');
// A legacy SSH alias named local is distinct from an explicit local append.
const destinationKey = (route, local) => JSON.stringify([route.host, route.inbox, route.host === 'local' && Boolean(local)]);

// Store only canonical public routing fields, never arbitrary config properties.
function routingFor(settings) {
  const route = r => ({ name: r.name, inbox: r.inbox, host: r.host });
  const legacy = { name: 'orc', host: settings.sshHost, inbox: settings.remoteInbox };
  const escalate = settings.escalate ?? legacy;
  const routing = { owner: route(settings.owner ?? legacy), escalate: route(escalate),
    ownerLocal: Boolean(settings.owner), escalationLocal: Boolean(settings.escalate),
    configPath: settings.configPath ?? `${homedir()}/.golems/ratchet/relay.json` };
  return { ...routing, fingerprint: createHash('sha256').update(JSON.stringify(routing)).digest('hex') };
}

function processStart(pid) {
  const result = spawnSync('/bin/ps', ['-p', String(pid), '-o', 'lstart='], {
    encoding: 'utf8', env: { LC_ALL: 'C', TZ: 'UTC' },
  });
  return result.status === 0 ? result.stdout.trim() : '';
}

function ownerGone(text) {
  let owner;
  try { owner = JSON.parse(text); } catch { return false; }
  if (!Number.isSafeInteger(owner?.pid) || owner.pid <= 0 ||
      typeof owner.start !== 'string' || !owner.start) return false;
  try { process.kill(owner.pid, 0); } catch (error) { return error.code === 'ESRCH'; }
  const start = processStart(owner.pid);
  return Boolean(start && start !== owner.start);
}

// Serialize the identity check and replacement on the observed inode, including
// normal release. The kernel drops this short lock even on abrupt termination.
function changeObserved(path, fd, replacement) {
  const result = spawnSync('python3', ['-I', '-c', `
import fcntl, os, sys
fcntl.flock(3, fcntl.LOCK_EX)
try:
    if not os.path.samestat(os.fstat(3), os.lstat(sys.argv[1])):
        print("changed")
        sys.exit()
    if len(sys.argv) == 3:
        if sys.argv[2]:
            os.replace(sys.argv[2], sys.argv[1])
    else:
        os.unlink(sys.argv[1])
    print("ok")
except FileNotFoundError:
    print("changed")
`, path, ...replacement === undefined ? [] : [replacement]], {
    stdio: ['ignore', 'pipe', 'pipe', fd], env: { PATH: process.env.PATH },
  });
  if (result.status === 0) {
    const reply = result.stdout.toString().trim();
    if (reply === 'ok' || reply === 'changed') return reply === 'ok';
  } // undefined means the helper failed, distinct from a changed lock.
}

function stillHeld(path, fd) {
  const current = lstatSync(path, { throwIfNoEntry: false }), held = fstatSync(fd);
  return current?.ino === held.ino && current.dev === held.dev;
}

function pruneCandidates(path, now) {
  const prefix = basename(path) + '.';
  for (const name of readdirSync(dirname(path))) {
    if (!name.startsWith(prefix) || !/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(name.slice(prefix.length))) continue;
    const file = join(dirname(path), name);
    const stat = lstatSync(file, { throwIfNoEntry: false });
    if (stat?.isFile() && now - stat.mtimeMs > 24 * HOUR) unlinkSync(file);
  }
}

function acquire(path, now) {
  const start = processStart(process.pid);
  const failure = start ? undefined : 'lock identity failed';
  const candidate = path + '.' + randomUUID();
  const fd = openSync(candidate, 'wx', 0o600);
  let held = false;
  try {
    // Publish only a complete record. An empty legacy lock means wait.
    writeFileSync(fd, JSON.stringify({ pid: process.pid, start }));
    try {
      linkSync(candidate, path);
      held = true;
      return { fd, recovered: false, failure };
    } catch (error) {
      if (error.code !== 'EEXIST') throw error;
    }
    let prior;
    try { prior = openSync(path, 'r'); } catch (error) {
      if (error.code === 'ENOENT') return;
      throw error;
    }
    try {
      const young = now - fstatSync(prior).mtimeMs <= 90 * 60000;
      if (young && !ownerGone(readFileSync(prior, 'utf8'))) return;
      const changed = changeObserved(path, prior, candidate);
      if (changed === false) return;
      if (changed === undefined) {
        if (young || !stillHeld(path, prior)) return;
        unlinkSync(path);
        try { linkSync(candidate, path); } catch (e) { if (e.code === 'EEXIST') return; throw e; }
      }
      held = true;
      return { fd, recovered: true, failure: changed ? failure : 'lock helper failed' };
    } finally { closeSync(prior); }
  } finally {
    if (!held) closeSync(fd);
    try { unlinkSync(candidate); } catch (error) { if (error.code !== 'ENOENT') throw error; }
  }
}

export function executeRelay({ path, now = Date.now(), config = readConfig, fetch = () => run('git', ['fetch', 'origin', 'master']),
  collect: gather = collect, ssh, outbox, dry = false, scheduled = false,
  api = endpoint => JSON.parse(run('gh', ['api', endpoint], undefined, 10000)) }) {
  mkdirSync(dirname(path), { recursive: true });
  let lock; let recovered = false; let state; let stage = 'state read failed'; let due = true;
  let lockFailure, previousFailures;
  const lockPath = path + '.lock';
  const save = value => { writeFileSync(`${path}.new`, JSON.stringify(value), { mode: 0o600 }); renameSync(`${path}.new`, path); };
  const failure = reason => ({ count: (previousFailures?.count ?? 0) + 1, since: previousFailures?.since ?? new Date(now).toISOString(), reason });
  try {
    if (!dry) {
      stage = 'lock acquisition failed';
      const claim = acquire(lockPath, now);
      if (!claim) {
        console.error('ratchet inbox relay: lock held or changed, skipping this run');
        return 0;
      }
      lock = claim.fd;
      lockFailure = claim.failure;
      try { pruneCandidates(lockPath, now); } catch { console.error('relay lock cleanup failed'); }
      recovered = claim.recovered;
      stage = 'state read failed';
    }
    try {
      const saved = JSON.parse(readFileSync(path, 'utf8'));
      if (!saved || typeof saved !== 'object' || Array.isArray(saved)) throw Error('invalid relay state');
      state = saved;
    } catch (e) {
      if (e.code !== 'ENOENT') throw e;
      state = {};
    }
    state.pending ??= [];
    previousFailures = state.failures;
    due = !scheduled || state.lastRatchet === undefined || now - state.lastRatchet >= 55 * 60000;
    if (scheduled && due && !dry) state.lastRatchet = now;
    stage = 'config missing or invalid'; const settings = config();
    const deliver = (body, route, local = true, queued) => {
      stage = 'SSH delivery failed';
      try {
        if (!route?.host || !route?.inbox) throw Error('missing delivery route');
        if (local && route.host === 'local') {
          mkdirSync(dirname(route.inbox), { recursive: true });
          appendFileSync(route.inbox, body, { mode: 0o600 });
        } else if (ssh) ssh(body, { ...settings, sshHost: route.host, remoteInbox: route.inbox });
        else run('ssh', ['-o', 'BatchMode=yes', route.host, `cat >> '${route.inbox.replaceAll("'", "'\\''")}'`], body);
      } catch {
        if (!queued?.audited) {
          if (outbox) outbox(body, settings);
          else { mkdirSync(dirname(settings.localOutbox), { recursive: true }); appendFileSync(settings.localOutbox, body); }
          if (queued) queued.audited = true;
        }
        throw Error('delivery failed');
      }
    };
    const drainRouting = () => {
      if (!state.routingChange) return;
      while (state.routingChange.pending.length) {
        const item = state.routingChange.pending[0];
        deliver(item.text, item.route, item.local);
        state.routingChange.pending.shift(); stage = 'state write failed'; save(state);
      }
      state.routing = state.routingChange.routing;
      delete state.routingChange; stage = 'state write failed'; save(state);
    };
    let watcherFailed = false;
    if (settings.redMain) for (const watch of [watchBranches, watchTimed]) {
      try { watch(state, settings, now, api, repo.split('/')[0]); }
      catch { watcherFailed = true; }
    }
    const drainBranches = () => {
      if (!state.branchQueue?.length) return;
      if (dry) { console.log(pendingText(state.branchQueue)); return; }
      const blocked = new Set();
      for (const item of [...state.branchQueue]) {
        const destination = JSON.stringify([item.route.host, item.route.inbox]);
        if (blocked.has(destination)) continue;
        try { deliver(item.text, item.route, true, item); }
        catch {
          blocked.add(destination); watcherFailed = true;
          stage = 'state write failed'; save(state);
          continue;
        }
        state.branchQueue.splice(state.branchQueue.indexOf(item), 1);
        stage = 'state write failed'; save(state);
      }
    };
    if (!due && recovered) state.recoveredLock = true;
    if (!dry && (settings.redMain || state.recoveredLock)) { stage = 'state write failed'; save(state); }
    if (!due) {
      if (!state.routingChange) drainBranches();
      return Number(watcherFailed);
    }
    // Finish the previous transaction at its pinned destinations even if config changed again.
    if (!dry) drainRouting();
    const routing = routingFor(settings);
    const knownRouting = dry && state.routingChange ? state.routingChange.routing : state.routing;
    if (dry && state.routingChange) console.log(pendingText(state.routingChange.pending));
    if (knownRouting?.fingerprint !== routing.fingerprint) {
      const text = `\n### golems-ratchet → @orc — ${new Date(now).toISOString()} ROUTING: warnings now go to @${routing.owner.name} (${routing.owner.inbox}); escalation to @${routing.escalate.name} (${routing.escalate.inbox}); config ${routing.configPath}\n`;
      const routes = [state.routing, routing].filter(Boolean).map(r => ({ route: r.escalate, local: r.escalationLocal }));
      const key = item => destinationKey(item.route, item.local);
      const unique = routes.filter((r, i) => routes.findIndex(other => key(other) === key(r)) === i);
      if (dry) console.log(text);
      else {
        state.routingChange = { routing, pending: unique.map(item => ({ ...item, text })) };
        stage = 'state write failed'; save(state); drainRouting();
      }
    }
    drainBranches();
    const backlog = state.pending.length;
    const queueHealth = text => {
      const body = healthPost(now, text, settings.owner);
      state.pending.push(settings.owner ? { target: 'owner', text: body } : body);
    };
    if (recovered || state.recoveredLock) {
      queueHealth('RELAY stale lock recovered');
      delete state.recoveredLock;
    }
    if (!settings.owner && !state.ownerUnconfiguredNoted) {
      queueHealth('RELAY owner is not configured; using legacy orc inbox'); state.ownerUnconfiguredNoted = true;
    }
    stage = 'git fetch failed'; fetch();
    stage = 'incident collection or planning failed'; state = planRelay({ ...gather(), now, state, owner: settings.owner }).state;
    if (state.failures?.count >= 3) {
      // An empty replacement verifies the helper before announcing recovery.
      if (!dry && changeObserved(lockPath, lock, '') === undefined) lockFailure = 'lock helper failed';
      // A recovery append can itself fail: replace its queued summary with the
      // latest count rather than accumulating one health post per failed run.
      state.pending = state.pending.filter(p => !pendingText([p]).includes('RELAY was failing for '));
      if (!lockFailure) queueHealth(`RELAY was failing for ${state.failures.count} runs since ${state.failures.since}: ${state.failures.reason}`);
    }
    const text = pendingText(state.pending);
    if (dry) { console.log(text || 'No posts due.'); return 0; }
    stage = 'state write failed'; save(state);
    const blocked = new Set();
    let index = 0, visited = 0;
    while (index < state.pending.length) {
      const item = state.pending[index];
      // Old queued strings retain their original legacy destination across config migration.
      const route = typeof item === 'string'
        ? { host: settings.sshHost ?? settings.escalate?.host, inbox: settings.remoteInbox ?? settings.escalate?.inbox }
        : settings[item.target];
      const target = typeof item === 'string' ? 'legacy' : item.target;
      const local = typeof item !== 'string';
      const destination = route?.host && route?.inbox ? destinationKey(route, local) : JSON.stringify([target]);
      // A later recovery must not arrive ahead of the failed alert.
      if (blocked.has(destination)) { index++; visited++; continue; }
      // Retry older posts individually. Keep the usual batch for fresh notices to one route.
      let end = index + 1;
      while (visited >= backlog && end < state.pending.length &&
        (typeof state.pending[end] === 'string' ? 'legacy' : state.pending[end].target) === target) end++;
      const body = pendingText(state.pending.slice(index, end));
      visited += end - index;
      try { deliver(body, route, local); }
      catch {
        blocked.add(destination);
        const label = ['legacy', 'owner', 'escalate'].includes(target) ? target : 'unknown';
        const position = end === index + 1 ? `post #${end}` : `posts #${index + 1}-${end}`;
        console.error(`ratchet inbox relay: pending ${position} for ${label} retained (${route ? 'delivery failed' : 'route missing'})`);
        index = end;
        continue;
      }
      state.pending.splice(index, end - index); stage = 'state write failed'; save(state);
    }
    if (state.pending.length) { stage = 'SSH delivery failed'; throw Error(stage); }
    delete state.failures; stage = 'state write failed'; save(state); return Number(watcherFailed);
  } catch {
    if (!dry && state) {
      if (due) state.failures = failure(stage);
      save(state);
    }
    console.error(`ratchet inbox relay: ${stage}; configure ~/.golems/ratchet/relay.json; pending state retained`);
    return 1;
  } finally {
    if (lock !== undefined) {
      try {
        if ((lockFailure || changeObserved(lockPath, lock) === undefined) && stillHeld(lockPath, lock)) {
          try {
            const reason = lockFailure ?? 'lock helper failed';
            console.error(`ratchet inbox relay: ${reason}`);
            if (state) { state.failures = failure(reason); save(state); }
            return 1;
          } finally {
            if ((!lockFailure || changeObserved(lockPath, lock) === undefined) && stillHeld(lockPath, lock)) unlinkSync(lockPath);
          }
        }
      }
      finally { closeSync(lock); }
    }
  }
}
export function main(argv, { check = fileURLToPath(new URL('../sync/worker-setup.mjs', import.meta.url)), limit = 5 * 60000 } = {}) {
  if (argv.some(a => !['--dry-run', '--scheduled'].includes(a))) throw Error('usage: ratchet-inbox-relay.mjs [--dry-run] [--scheduled]');
  const dry = argv.includes('--dry-run'), scheduled = argv.includes('--scheduled');
  try { return executeRelay({ path: `${homedir()}/.golems/ratchet/inbox-relay-state.json`, dry, scheduled }); }
  finally {
    // The worker setup check rides along. It decides itself whether it is due; its result never counts here.
    if (scheduled && !dry) {
      const { error } = spawnSync(process.execPath, [check, '--daily'], { stdio: ['ignore', 'inherit', 'inherit'], timeout: limit, killSignal: 'SIGKILL' });
      if (error) console.error(`worker setup check: ${error.code}`);
    }
  }
}
if (process.argv[1] === fileURLToPath(import.meta.url)) {
  try { process.exitCode = main(process.argv.slice(2)); } catch { console.error('ratchet inbox relay failed; pending state retained; inspect source/state (no credentials logged)'); process.exitCode = 1; }
}
