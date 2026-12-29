export const repositories = ['golems', 'brainlayer', 'voicelayer', 'tokenlayer'];
export const bad = new Set(['failure', 'timed_out', 'startup_failure', 'action_required']);

export function runTime(run) {
  const stamp = run.run_started_at ?? run.created_at;
  if (typeof stamp !== 'string' || !Number.isFinite(Date.parse(stamp))) throw Error('invalid run time');
  return new Date(stamp).toISOString();
}

export function label(value) {
  if (typeof value !== 'string') throw Error('missing name');
  return [...value.replace(/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu, ' ')
    .replace(/[@|`[\]<>#]/g, ch => String.fromCharCode(ch.charCodeAt(0) + 0xfee0))
    .trim()].slice(0, 80).join('');
}

// Recognize only simple event names and maps. Aliases, merges, expressions
// and unfamiliar syntax must never be evidence for silencing a failure.
function clearlyWithoutPush(source) {
  const lines = source.split(/\r?\n/).map(line => line.replace(/(?:^|\s+)#.*$/, '').trimEnd()).filter(Boolean);
  const keys = lines.filter(line => /^(?:on|'on'|"on")\s*:/.test(line));
  if (keys.length !== 1 || lines.some(line => /^(?:<<|\?|---|\.\.\.)/.test(line))) return false;
  const value = keys[0].slice(keys[0].indexOf(':') + 1).trim();
  const body = [];
  for (const line of lines.slice(lines.indexOf(keys[0]) + 1)) {
    if (!/^(?: +|-\s)/.test(line)) break;
    body.push(line);
  }
  const event = token => {
    const match = /^(['"]?)([a-z_]+)\1$/.exec(token.trim());
    return match && match[2] !== 'push';
  };
  if (value) {
    if (body.length) return false;
    if (value.startsWith('[') && value.endsWith(']')) return value.slice(1, -1).split(',').every(event);
    if (value.startsWith('{') && value.endsWith('}')) {
      return value.slice(1, -1).split(',').every(entry => {
        const pair = /^([^:]+):\s*(?:\{\}|null)?$/.exec(entry);
        return pair && event(pair[1]);
      });
    }
    return event(value);
  }
  if (!body.length) return false;
  const indent = body[0].search(/\S/);
  const list = body[0].trimStart().startsWith('-');
  return body.every(line => {
    const depth = line.search(/\S/);
    if (depth > indent) return !list;
    if (depth < indent) return false;
    const item = line.trimStart();
    if (list) return /^-\s/.test(item) && event(item.slice(1));
    const colon = item.indexOf(':');
    return colon > 0 && event(item.slice(0, colon));
  });
}

export function workflowList(api, root) {
  const { workflows, total_count } = api(`${root}/actions/workflows?per_page=100`);
  if (!Array.isArray(workflows) || workflows.length > 100 || total_count !== workflows.length ||
      workflows.some(w => !Number.isSafeInteger(w.id) || typeof w.state !== 'string')) throw Error('incomplete workflow list');
  const inventory = new Map(workflows.map(w => [w.id, w]));
  if (inventory.size !== total_count) throw Error('duplicate workflow');
  return inventory;
}

export function retired(workflow) {
  return !workflow || workflow.state === 'deleted' || workflow.state.startsWith('disabled_');
}

function snapshot(slug, previous, now, api, post) {
  const root = `repos/${slug}`;
  const branch = api(root).default_branch;
  if (typeof branch !== 'string' || !branch) throw Error('missing branch');
  const readRuns = (prefix = '') => {
    const runs = api(`${root}/actions/${prefix}runs?event=push&branch=${encodeURIComponent(branch)}&status=completed&per_page=100`).workflow_runs;
    if (!Array.isArray(runs) || runs.length > 100) throw Error('invalid runs');
    return runs;
  };
  let runs = readRuns();
  let inventory;
  const workflowsById = () => inventory ??= workflowList(api, root);
  // Busy workflows can crowd a less frequent one off the repository page.
  if (runs.length === 100) {
    for (const { id } of workflowsById().values()) {
      if (previous?.branch === branch && previous.active[id] &&
          runs.some(r => r.workflow_id === id && bad.has(r.conclusion))) continue;
      if (!runs.some(r => r.workflow_id === id && r.conclusion === 'success')) {
        const history = readRuns(`workflows/${id}/`);
        if (history.some(r => r.workflow_id !== id)) throw Error('wrong workflow');
        runs = runs.filter(r => r.workflow_id !== id).concat(history);
      }
    }
  }
  const groups = new Map();
  for (const run of runs) {
    if (run.event !== 'push' || run.head_branch !== branch || run.status !== 'completed') continue;
    if (!bad.has(run.conclusion) && run.conclusion !== 'success') continue;
    if (!Number.isSafeInteger(run.workflow_id) || !Number.isSafeInteger(run.id) ||
        typeof run.head_sha !== 'string' ||
        !/^[a-f0-9]{40}$/.test(run.head_sha)) throw Error('invalid run');
    runTime(run);
    if (!groups.has(run.workflow_id)) groups.set(run.workflow_id, []);
    groups.get(run.workflow_id).push(run);
  }
  const active = previous?.branch === branch ? structuredClone(previous.active) : {};
  const closed = new Map();
  function closure(id) {
    if (retired(workflowsById().get(id))) return 'workflow removed';
    if (closed.has(id)) return closed.get(id);
    const path = workflowsById().get(id).path ?? groups.get(id)?.[0]?.path;
    let reason;
    if (typeof path === 'string' && /^\.github\/workflows\/[^/]+\.ya?ml$/.test(path)) {
      try {
        const file = api(root + '/contents/' + path.split('/').map(encodeURIComponent).join('/') +
          '?ref=' + encodeURIComponent(branch));
        if (file.encoding === 'base64' && typeof file.content === 'string') {
          const encoded = file.content.replace(/\s/g, '');
          const bytes = Buffer.from(encoded, 'base64');
          if (encoded && bytes.toString('base64') === encoded && (file.size == null || file.size === bytes.length) &&
              clearlyWithoutPush(new TextDecoder('utf-8', { fatal: true }).decode(bytes))) {
            reason = 'workflow no longer runs on pushes';
          }
        }
      } catch { /* An optional file read cannot suppress RED. */ }
    }
    closed.set(id, reason);
    return reason;
  }
  for (const [id, spell] of Object.entries(active)) {
    const reason = closure(Number(id));
    if (reason) {
      post('CLOSED: ' + reason, spell, spell.id);
      delete active[id];
    }
  }
  for (const [id, history] of groups) {
    history.sort((a, b) => b.id - a.id);
    const latest = history[0];
    // Correct legacy update times once, without restarting the clock on reruns.
    if (active[id] && !active[id].fromStart) {
      const original = history.find(run => run.id === active[id].id);
      if (original) {
        active[id].since = runTime(original);
        active[id].fromStart = true;
      }
    }
    const success = history.find(run => run.conclusion === 'success');
    if (active[id] && latest.conclusion === 'success' && success.id >= active[id].id) {
      post('GREEN', active[id], success.id);
      delete active[id];
    }
    if (!active[id] && bad.has(latest.conclusion)) {
      if (closure(id)) continue; // Historical pushes can outlive the trigger.
      const first = success ? history[history.indexOf(success) - 1] : history.at(-1);
      const { jobs } = api(`${root}/actions/runs/${first.id}/jobs?per_page=100`);
      if (!Array.isArray(jobs)) throw Error('invalid jobs');
      const names = jobs.filter(job => bad.has(job.conclusion)).slice(0, 8).map(job => label(job.name));
      const path = latest.path ?? workflowsById().get(id)?.path;
      const name = label(first.name) + (path ? ` (${label(path)})` : '');
      active[id] = { id: first.id, name, jobs: names.join(', ') || '—',
        since: runTime(first), fromStart: true, sha: first.head_sha };
      post('RED', active[id], first.id);
    }
  }
  for (const spell of Object.values(active)) {
    if (!spell.escalated && now - Date.parse(spell.since) >= 7200000) {
      post('STILL RED', spell, spell.id);
      spell.escalated = true;
    }
  }
  return { branch, active };
}

export function watchBranches(state, settings, now, api, account) {
  state.branches ??= {};
  state.branchQueue ??= [];
  state.readFailures ??= {};
  for (const name of repositories) {
    const slug = `${account}/${name}`;
    const queue = [];
    const send = ({ name: recipient, host, inbox }, body) => queue.push({
      route: { name: recipient, host, inbox }, text: `\n### red-main → @${recipient} — ${name} ${body}\n`,
    });
    const post = (status, spell, run) => {
      const body = `${status} ${spell.name} | ${spell.jobs} | since ${spell.since} | ${spell.sha} | https://github.com/${slug}/actions/runs/${run}`;
      if (status === 'STILL RED') send(settings.escalate, body);
      else {
        send(settings.redMain[name], body);
        send(settings.redMain.shared, body);
      }
    };
    // Commit observations and posts together after all required reads succeed.
    try {
      const deadline = performance.now() + 60000;
      state.branches[name] = snapshot(slug, state.branches[name], now, endpoint => {
        if (performance.now() >= deadline) throw Error('repository read timeout');
        return api(endpoint);
      }, post);
      delete state.readFailures[name];
    } catch {
      queue.length = 0;
      const count = (state.readFailures[name] ?? 0) + 1;
      state.readFailures[name] = count;
      if (count === 2) send(settings.escalate, 'READ FAILED twice');
    }
    state.branchQueue.push(...queue);
  }
}
