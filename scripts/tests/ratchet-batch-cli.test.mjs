import { test, expect } from 'bun:test';
import { mkdirSync, mkdtempSync, writeFileSync, cpSync, readFileSync, rmSync } from 'node:fs';
import { resolve, join } from 'node:path';
import { spawnSync } from 'node:child_process';

// Real first-parent git history and real consumers; only remote GitHub + live machine ops are faked.
test('batch CLI resolves guarded history, binds coverage, rejects wrong tip and later unrelated PRs', () => {
  mkdirSync(resolve('docs.local/l3-tests'), { recursive: true });
  const dir = mkdtempSync(resolve('docs.local/l3-tests/batch-cli-'));
  const env = { ...process.env, GIT_AUTHOR_NAME: 'fixture', GIT_AUTHOR_EMAIL: 'fixture@localhost', GIT_COMMITTER_NAME: 'fixture', GIT_COMMITTER_EMAIL: 'fixture@localhost' };
  for (const key of Object.keys(env)) if (/^(GIT_DIR|GIT_WORK_TREE|GIT_INDEX_FILE|RATCHET_|GH_|GITHUB_)/.test(key)) delete env[key];
  const git = (...args) => {
    const r = spawnSync('git', args, { cwd: dir, encoding: 'utf8', env });
    if (r.status !== 0) throw Error(r.stderr);
    return r.stdout.trim();
  };
  try {
    mkdirSync(join(dir, 'scripts/ratchet'), { recursive: true });
    mkdirSync(join(dir, 'scripts/hooks'), { recursive: true });
    for (const f of ['post-merge-live.mjs', 'live-freshness.mjs', 'check-comment.mjs', 'table.mjs', 'guarded-set.mjs'])
      cpSync(resolve('scripts/ratchet', f), join(dir, 'scripts/ratchet', f));
    cpSync(resolve('scripts/hooks/hook-paths.mjs'), join(dir, 'scripts/hooks/hook-paths.mjs'));
    writeFileSync(join(dir, 'scripts/ratchet/rows.json'), JSON.stringify({ schema: 1, rows: [
      { id: 'live', metric: 'live', runner: 'live', kind: 'real', direction: 'pass', ceiling: true, bug_sha: 'a'.repeat(40), fix_sha: 'b'.repeat(40), command: 'false' },
    ] }));
    git('init', '-q'); git('add', '.'); git('commit', '-qm', 'base');
    const base = git('rev-parse', 'HEAD');
    const heads = [];
    for (let i = 1; i <= 3; i++) {
      writeFileSync(join(dir, 'scripts/hooks/change'), String(i)); git('add', '.'); git('commit', '-qm', 'guarded ' + i);
      heads.push(git('rev-parse', 'HEAD'));
    }
    git('update-ref', 'refs/remotes/origin/master', heads[2]);
    const pulls = heads.map((head, i) => ({ number: i + 1, body: `Batch: cli ${i + 1}/3`, merged_at: new Date(Date.now() - (60 - i) * 60000).toISOString(), base: { ref: 'master' }, merge_commit_sha: head }));
    const marker = '<!-- ratchet-table: golems-ratchet-live -->';
    const state = join(dir, 'sticky.json'), log = join(dir, 'calls');
    writeFileSync(state, 'null'); writeFileSync(log, '');
    const map = Object.fromEntries(pulls.flatMap(p => [[`commits/${p.merge_commit_sha}/pulls`, [p]], [`issues/${p.number}/comments`, []]]));
    map[`commits/${base}/pulls`] = [{ number: 0, merged_at: new Date().toISOString(), base: { ref: 'master' }, merge_commit_sha: base }];
    map[`commits/${heads[2]}/pulls`].push({ number: 7, state: 'open', head: { sha: heads[2] }, body: 'Batch: cli 3/3' });
    const bin = join(dir, 'bin'); mkdirSync(bin);
    writeFileSync(join(bin, 'gh'), `#!/usr/bin/env node
const fs=require('fs'), a=process.argv.slice(2), e=process.env;
fs.appendFileSync(e.LOG, 'gh '+a.join(' ')+'\\n');
if(a[0]==='pr') { console.log(JSON.stringify([{number:7,headRefName:'lease',headRefOid:e.HEAD}])); process.exit(0); }
const path=a.find(x=>x.startsWith('repos/'))?.replace('repos/EtanHey/golems/','');
if(a.includes('PATCH')) { const b=JSON.parse(fs.readFileSync(0,'utf8')); const s=JSON.parse(fs.readFileSync(e.STATE)); s.body=b.body; fs.writeFileSync(e.STATE,JSON.stringify(s)); console.log('{}'); process.exit(0); }
if(path==='pulls/7') { console.log(JSON.stringify({state:'open',head:{sha:e.HEAD},body:'Batch: cli 3/3'})); process.exit(0); }
if(path==='issues/3/comments') {const s=JSON.parse(fs.readFileSync(e.STATE)); console.log(JSON.stringify([s?[s]:[]])); process.exit(0);}
const map=JSON.parse(e.MAP); if(!(path in map)) process.exit(9); console.log(JSON.stringify([map[path]]));
`, { mode: 0o755 });
    // Delegate real history reads to real git; stub only network fetch and lease inventory.
    const realGit = spawnSync('which', ['git'], { encoding: 'utf8' }).stdout.trim();
    writeFileSync(join(bin, 'git'), `#!/usr/bin/env node
const a=process.argv.slice(2),e=process.env;
if(a[0]==='fetch') process.exit(0);
if(a[0]==='worktree'){process.stdout.write('worktree '+e.LEASE+'\\0HEAD '+e.HEAD+'\\0branch refs/heads/lease\\0\\0');process.exit(0);}
if(a[0]==='-C' && a[2]==='status') process.exit(0);
const r=require('child_process').spawnSync(${JSON.stringify(realGit)},a,{stdio:'inherit'});process.exit(r.status??1);
`, { mode: 0o755 });
    writeFileSync(join(bin, 'bash'), `#!/usr/bin/env node
const fs=require('fs'),a=process.argv.slice(2),e=process.env;
fs.appendFileSync(e.LOG,'bash '+a.join(' ')+'\\n');
if(a.includes('--status')) console.log('codex wiring=ok trust=ok');
if(a[0].endsWith('live-rows.sh')) fs.writeFileSync(e.STATE,JSON.stringify({id:123,updated_at:'new',html_url:'https://example.invalid/receipt',user:{login:'EtanHey'},body:${JSON.stringify(marker)}+'\\n<!-- ratchet-verdict: '+JSON.stringify({head:e.HEAD,ok:true,real_pass:1,real_total:1,bootstrap:false})+' -->'}));
`, { mode: 0o755 });
    const run = (file, args = [], more = {}) => spawnSync('node', [join(dir, 'scripts/ratchet', file), ...args], { cwd: dir, encoding: 'utf8', timeout: 20000,
      env: { ...env, PATH: bin + ':' + env.PATH, MAP: JSON.stringify(map), LOG: log, STATE: state, HEAD: heads[2], LEASE: dir, ...more } });
    const scope = { RATCHET_PR_BASE: base, RATCHET_PR_HEAD: heads[2] };
    expect(run('live-freshness.mjs', [], scope).status).toBe(0);
    expect(run('check-comment.mjs', ['--repo','EtanHey/golems','--pr','7','--marker','golems-ratchet-mac','--head',heads[2],'--base-ref',base,'--rows',join(dir,'scripts/ratchet/rows.json'),'--runner','mac','--author','EtanHey']).status).toBe(0);
    map[`commits/${heads[2]}/pulls`].at(-1).body = '';
    expect(run('live-freshness.mjs', [], scope).status).toBe(1);
    expect(run('post-merge-live.mjs', ['--batch','cli','--merged-pr','1','--lease-pr','7']).status).toBe(1);
    expect(readFileSync(log,'utf8')).not.toContain('install-hooks.sh');
    const result = run('post-merge-live.mjs', ['--batch','cli','--lease-pr','7','--no-sync-m1','fixture']);
    expect(result.stderr).toBe(''); expect(result.status).toBe(0);
    expect(result.stdout).toContain('https://example.invalid/receipt');
    const sticky = JSON.parse(readFileSync(state,'utf8'));
    expect(sticky.body).toContain('"merges":[{"pr":1,"head":"'+heads[0]);
    expect(run('live-freshness.mjs', [], scope).status).toBe(0); // undeclared candidate resumes after receipt
  } finally { rmSync(dir, { recursive: true, force: true }); }
}, 60000);
