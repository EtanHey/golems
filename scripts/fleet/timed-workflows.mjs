import { bad, label, retired, runTime, workflowList } from './red-main.mjs';

function owned(api, account) {
  const list = [], seen = new Set();
  for (let page = 1; ; page++) {
    const rows = api(`user/repos?affiliation=owner&sort=full_name&per_page=100&page=${page}`);
    if (!Array.isArray(rows) || rows.length > 100) throw Error('invalid repositories');
    for (const { name, default_branch: branch, archived, fork, owner } of rows) {
      if (owner.login.toLowerCase() !== account.toLowerCase() || !/^[\w.-]+$/.test(name) ||
          typeof name !== 'string' || typeof archived !== 'boolean' || typeof fork !== 'boolean' ||
          typeof branch !== 'string' || !branch || seen.has(name)) throw Error('invalid repository');
      seen.add(name);
      if (!fork) list.push({ name, branch, archived });
    }
    if (rows.length < 100) return list;
  }
}

function observe(repo, data, root, api, post) {
  const { active } = data;
  if (repo.archived) {
    for (const spell of Object.values(active)) post('CLOSED', spell);
    data.active = {};
    return;
  }
  const { workflow_runs: runs, total_count: count } = api(
    `${root}/actions/runs?event=schedule&branch=${encodeURIComponent(repo.branch)}&status=completed&per_page=100`);
  if (!Array.isArray(runs) || runs.length > 100 || (count !== undefined && Math.min(count, 100) !== runs.length))
    throw Error('incomplete runs');
  const groups = new Map(), seen = new Set();
  for (const run of runs) {
    if (![run.event, run.head_branch, run.status, run.conclusion].every(v => typeof v === 'string' && v))
      throw Error('incomplete run');
    if (run.event !== 'schedule' || run.head_branch !== repo.branch || run.status !== 'completed') continue;
    if (!bad.has(run.conclusion) && !['success', 'cancelled'].includes(run.conclusion)) continue;
    if (!Number.isSafeInteger(run.workflow_id) || !Number.isSafeInteger(run.id) || seen.has(run.id)) throw Error('invalid run');
    seen.add(run.id);
    if (!groups.has(run.workflow_id)) groups.set(run.workflow_id, []);
    groups.get(run.workflow_id).push(run);
  }
  // Runs survive retirement. Check once per repository before any transition.
  let workflows;
  const inactive = id => retired((workflows ??= workflowList(api, root)).get(id));
  for (const [id, spell] of Object.entries(active)) {
    if (!inactive(Number(id))) continue;
    post('CLOSED', spell);
    delete active[id];
  }
  for (const [id, history] of groups) {
    history.sort((a, b) => b.id - a.id);
    const latest = history[0];
    if (latest.id < active[id]?.id) continue;
    const success = history.findIndex(run => run.conclusion === 'success');
    const n = success < 0 ? history.length : success;
    if (active[id] && !n) {
      post('GREEN', { ...active[id], id: latest.id, last: 'success', n: 0 });
      delete active[id];
    } else if (active[id] || n >= 3) {
      if (inactive(id)) continue;
      const spell = { id: latest.id, name: label(latest.name) + ' (' + label(latest.path) + ')',
        since: active[id]?.since ?? runTime(history[n - 1]), last: latest.conclusion, n };
      if (!active[id]) post('RED', spell);
      active[id] = spell;
    }
  }
}

export function watchTimed(state, settings, now, api, account) {
  const timed = state.timed ??= { repos: [], cursor: 0, observations: {} };
  state.branchQueue ??= [];
  if (timed.checked === undefined || now - timed.checked >= 86400000) {
    try {
      timed.repos = owned(api, account).filter(r => !r.archived || Object.keys(timed.observations['/' + r.name]?.active ?? {}).length);
      timed.checked = now;
      timed.listFailures = 0;
    } catch {
      console.error('timed-workflow: repository list unavailable, keeping last complete list');
      timed.listFailures = (timed.listFailures ?? 0) + 1;
      if (timed.listFailures === 3) state.branchQueue.push({ route: settings.escalate,
        text: `\n### timed-workflow → @${settings.escalate.name} — repository list READ FAILED three times\n` });
    }
  }
  const { repos, observations } = timed;
  for (let i = 0; i < Math.min(10, repos.length); i++) {
    const repo = repos[timed.cursor % repos.length];
    timed.cursor = (timed.cursor + 1) % repos.length;
    const key = '/' + repo.name, slug = account + key;
    const previous = observations[key] ??= { active: {} };
    const queue = [];
    const send = ({ name, host, inbox }, body) => queue.push({ route: { name, host, inbox },
      text: `\n### timed-workflow → @${name} — ${label(repo.name)} ${body}\n` });
    const post = (status, spell) => {
      const body = `${status} ${spell.name} | ${spell.n} runs in a row, last ${spell.last} | since ${spell.since} | https://github.com/${slug}/actions/runs/${spell.id}`;
      send(settings.redMain.shared, body);
      if (repo.name !== 'shared' && Object.hasOwn(settings.redMain, repo.name)) send(settings.redMain[repo.name], body);
    };
    try {
      const next = { active: structuredClone(previous.active) };
      observe(repo, next, 'repos/' + slug, api, post);
      next.failures = 0;
      observations[key] = next;
    } catch {
      queue.length = 0;
      previous.failures = (previous.failures ?? 0) + 1;
      if (previous.failures === 3) send(settings.escalate, 'READ FAILED three times');
    }
    state.branchQueue.push(...queue);
  }
}
