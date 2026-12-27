import { test, expect } from 'bun:test';
import { mkdirSync, mkdtempSync, writeFileSync, cpSync, readFileSync, realpathSync, rmSync } from 'node:fs';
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
  // The fixture repo's worktrees. Only the repo itself may be listed: the CLI must remove every
  // instrument worktree it adds. The repo's own path sits under .worktrees/ when the caller's does.
  const worktrees = () => git('worktree', 'list', '--porcelain').split('\n').filter(line => line.startsWith('worktree ')).map(line => line.slice(9));
  try {
    mkdirSync(join(dir, 'scripts/ratchet'), { recursive: true });
    mkdirSync(join(dir, 'scripts/hooks'), { recursive: true });
    for (const f of ['post-merge-live.mjs', 'live-freshness.mjs', 'check-comment.mjs', 'table.mjs', 'guarded-set.mjs', 'local-run.sh', 'lib.sh'])
      cpSync(resolve('scripts/ratchet', f), join(dir, 'scripts/ratchet', f));
    cpSync(resolve('scripts/hooks/hook-paths.mjs'), join(dir, 'scripts/hooks/hook-paths.mjs'));
    writeFileSync(join(dir, 'scripts/ratchet/rows.json'), JSON.stringify({ schema: 1, rows: [
      { id: 'mac', metric: 'mac', runner: 'mac', kind: 'real', direction: 'pass', ceiling: true, bug_sha: 'a'.repeat(40), fix_sha: 'b'.repeat(40), command: 'false' },
      { id: 'live', metric: 'live', runner: 'live', kind: 'real', direction: 'pass', ceiling: true, bug_sha: 'a'.repeat(40), fix_sha: 'b'.repeat(40), command: 'false' },
    ] }));
    git('init', '-q'); git('add', '.'); git('commit', '-qm', 'base');
    const base = git('rev-parse', 'HEAD');
    const heads = [];
    for (let i = 1; i <= 3; i++) {
      writeFileSync(join(dir, 'scripts/hooks/change'), String(i)); git('add', '.'); git('commit', '-qm', `guarded ${i}\n\nBatch: cli ${i}/3`);
      heads.push(git('rev-parse', 'HEAD'));
    }
    git('update-ref', 'refs/remotes/origin/master', heads[1]);
    const pulls = heads.map((head, i) => ({ number: i + 1, body: `Batch: cli ${i + 1}/3`, merged_at: new Date(Date.now() - (60 - i) * 60000).toISOString(), base: { ref: 'master' }, merge_commit_sha: head }));
    const marker = '<!-- ratchet-table: golems-ratchet-live -->';
    const state = join(dir, 'sticky.json'), macState = join(dir, 'mac.json'), log = join(dir, 'calls');
    writeFileSync(state, 'null'); writeFileSync(macState, 'null'); writeFileSync(log, '');
    const map = Object.fromEntries(pulls.flatMap(p => [[`commits/${p.merge_commit_sha}/pulls`, [p]], [`issues/${p.number}/comments`, []]]));
    map['issues/0/comments'] = [];
    map[`commits/${base}/pulls`] = [{ number: 0, merged_at: new Date().toISOString(), base: { ref: 'master' }, merge_commit_sha: base }];
    map[`commits/${heads[2]}/pulls`].push({ number: 7, state: 'open', head: { sha: heads[2] }, body: 'Batch: cli 3/3' });
    const bin = join(dir, 'bin'); mkdirSync(bin);
    writeFileSync(join(bin, 'gh'), `#!/usr/bin/env node
const fs=require('fs'), a=process.argv.slice(2), e=process.env;
fs.appendFileSync(e.LOG, 'gh '+a.join(' ')+'\\n');
if(a[0]==='pr') { console.log(JSON.stringify([{number:7,headRefName:'lease',headRefOid:e.HEAD}])); process.exit(0); }
const path=a.find(x=>x.startsWith('repos/'))?.replace('repos/EtanHey/golems/','');
if(a.includes('PATCH') || a.includes('POST')) { const b=JSON.parse(fs.readFileSync(0,'utf8')); const target=b.body.startsWith('<!-- ratchet-table: golems-ratchet-mac -->')?e.MAC_STATE:e.STATE; let s=JSON.parse(fs.readFileSync(target))||{id:124,user:{login:'EtanHey'}}; s.body=b.body; fs.writeFileSync(target,JSON.stringify(s)); console.log('{}'); process.exit(0); }
if(path==='pulls/7') { console.log(JSON.stringify({state:'open',head:{sha:e.HEAD},body:'Batch: cli 3/3'})); process.exit(0); }
if(path==='issues/'+e.TIP_PR+'/comments') {const s=JSON.parse(fs.readFileSync(e.STATE)),m=JSON.parse(fs.readFileSync(e.MAC_STATE)); console.log(JSON.stringify([[s,m].filter(Boolean)])); process.exit(0);}
const map=JSON.parse(e.MAP); if(!(path in map)) process.exit(9); console.log(JSON.stringify(path.startsWith('pulls/') ? map[path] : [map[path]]));
`, { mode: 0o755 });
    // Delegate real history reads to real git; stub only network fetch and lease inventory.
    const realGit = spawnSync('which', ['git'], { encoding: 'utf8' }).stdout.trim();
    writeFileSync(join(bin, 'git'), `#!/usr/bin/env node
const a=process.argv.slice(2),e=process.env;
if(a[0]==='fetch') process.exit(0);
if(a[0]==='worktree' && a[1]==='list'){process.stdout.write('worktree '+e.LEASE+'\\0HEAD '+e.HEAD+'\\0branch refs/heads/lease\\0\\0');process.exit(0);}
if(a[0]==='-C' && a[1].includes('/.worktrees/') && e.BAD_MAC_CHECKOUT==='wrong-head' && a[2]==='rev-parse') {console.log('f'.repeat(40));process.exit(0);}
if(a[0]==='-C' && a[2]==='status' && a[1].includes('/.worktrees/') && e.BAD_MAC_CHECKOUT==='dirty'){console.log(' M scripts/ratchet/rows.json');process.exit(0);}
if(a[0]==='-C' && a[2]==='status' && a[1]===e.LEASE)process.exit(0);
const r=require('child_process').spawnSync(${JSON.stringify(realGit)},a,{stdio:'inherit'});process.exit(r.status??1);
`, { mode: 0o755 });
    writeFileSync(join(bin, 'bash'), `#!/usr/bin/env node
const fs=require('fs'),a=process.argv.slice(2),e=process.env;
fs.appendFileSync(e.LOG,'bash '+a.join(' ')+'\\n');
if(a.includes('--status')) console.log('codex wiring=ok trust=ok');
if(a[0].endsWith('local-run.sh')) { if(!a[0].includes('/.worktrees/') || process.cwd()!==require('path').resolve(a[0],'../../..') || a.includes('--no-post') || !a.includes('--batch-tip'))process.exit(9); console.log('local-run: fixture only'); console.log('<!-- ratchet-table: golems-ratchet-mac -->'+ '\\n<!-- ratchet-verdict: '+JSON.stringify({head:e.TIP,ok:!e.MAC_FAIL,real_pass:e.MAC_FAIL?0:1,real_total:1,bootstrap:false})+' -->'); console.log('<!-- ratchet-table-end: golems-ratchet-mac -->'); console.log('fixture trailer must never post'); if(e.MAC_FAIL)process.exit(Number(e.MAC_FAIL)); }
if(a[0].endsWith('live-rows.sh')) fs.writeFileSync(e.STATE,JSON.stringify({id:123,updated_at:'new',html_url:'https://example.invalid/receipt',user:{login:'EtanHey'},body:${JSON.stringify(marker)}+'\\n<!-- ratchet-verdict: '+JSON.stringify({head:e.TIP,ok:true,real_pass:1,real_total:1,bootstrap:false})+' -->'}));
`, { mode: 0o755 });
    const run = (file, args = [], more = {}) => spawnSync('node', [join(dir, 'scripts/ratchet', file), ...args], { cwd: dir, encoding: 'utf8', timeout: 60000,
      env: { ...env, PATH: bin + ':' + env.PATH, MAP: JSON.stringify(map), LOG: log, STATE: state, MAC_STATE: macState, TIP: heads[1], TIP_PR: '2', HEAD: heads[2], LEASE: dir, ...more } });
    const scope = { RATCHET_PR_BASE: heads[1], RATCHET_PR_HEAD: heads[2] };
    for (const BAD_MAC_CHECKOUT of ['dirty', 'wrong-head']) {
      const bad = run('post-merge-live.mjs', ['--batch','cli','--close-short','abandoned','--lease-pr','7','--no-sync-m1','fixture'], { BAD_MAC_CHECKOUT });
      expect(bad.status).toBe(1);
      expect(readFileSync(macState,'utf8')).toBe('null');
    }
    pulls[1].body = 'Batch: forged-by-body-edit 1/4'; // merged declaration stays bound to commit message
    const edited = run('live-freshness.mjs', [], scope);
    expect(edited.status).toBe(1); expect(edited.stdout).toContain('Batch declaration disagreement');
    pulls[1].body = 'Batch: cli 2/3';
    expect(run('live-freshness.mjs', [], scope).status).toBe(0);
    expect(run('check-comment.mjs', ['--repo','EtanHey/golems','--pr','7','--marker','golems-ratchet-mac','--head',heads[2],'--base-ref',heads[1],'--rows',join(dir,'scripts/ratchet/rows.json'),'--runner','mac','--author','EtanHey']).status).toBe(0);
    map[`commits/${heads[2]}/pulls`].at(-1).body = '';
    expect(run('live-freshness.mjs', [], scope).status).toBe(1);
    expect(run('post-merge-live.mjs', ['--batch','cli','--merged-pr','1','--lease-pr','7']).status).toBe(1);
    expect(readFileSync(log,'utf8')).not.toContain('install-hooks.sh');
    expect(run('post-merge-live.mjs', ['--batch','cli','--lease-pr','7','--no-sync-m1','fixture']).status).toBe(1);
    const short = run('post-merge-live.mjs', ['--batch','cli','--close-short','member 3 abandoned','--lease-pr','7','--no-sync-m1','fixture']);
    expect(short.stderr).toBe(''); expect(short.status).toBe(0);
    expect(JSON.parse(readFileSync(state,'utf8')).body).toContain('"close_short":"member 3 abandoned"');
    expect(run('live-freshness.mjs', [], scope).status).toBe(0);
    // A new unreceipted tip cannot inherit the earlier Mac verdict.
    git('update-ref', 'refs/remotes/origin/master', heads[2]);
    writeFileSync(state, 'null'); writeFileSync(macState, 'null');
    const complete = { TIP: heads[2], TIP_PR: '3' };
    const failedMac = run('post-merge-live.mjs', ['--batch','cli','--lease-pr','7','--no-sync-m1','fixture'], { ...complete, MAC_FAIL: '1' });
    expect(failedMac.status).toBe(1); expect(failedMac.stderr).toContain('batch Mac rows failed');
    expect(readFileSync(state,'utf8')).toBe('null');
    // Exit 75: the table never got a heavy slot. The receipt stops with the same code, posts nothing and calls no row failed.
    writeFileSync(macState, 'null');
    const waited = run('post-merge-live.mjs', ['--batch','cli','--lease-pr','7','--no-sync-m1','fixture'], { ...complete, MAC_FAIL: '75' });
    expect(waited.status).toBe(75); expect(waited.stderr).toContain('batch Mac rows NOT RUN'); expect(waited.stderr).not.toContain('rows failed');
    expect(readFileSync(state,'utf8')).toBe('null'); expect(readFileSync(macState,'utf8')).toBe('null');
    const result = run('post-merge-live.mjs', ['--batch','cli','--lease-pr','7','--no-sync-m1','fixture'], complete);
    expect(result.stderr).toBe(''); expect(result.status).toBe(0);
    expect(result.stdout).toContain('https://example.invalid/receipt');
    const sticky = JSON.parse(readFileSync(state,'utf8'));
    expect(sticky.body).toContain('"merges":[{"pr":1,"head":"'+heads[0]);
    expect(run('live-freshness.mjs', [], { ...scope, ...complete }).status).toBe(0); // undeclared candidate resumes after receipt
    expect(JSON.parse(readFileSync(macState,'utf8')).body).not.toContain('fixture trailer');
    expect(worktrees()).toEqual([realpathSync(dir)]);
    // Real forgotten-message histories at member 1 and at a middle member; PR bodies still declare them.
    for (const forgotten of [1, 2]) {
      git('checkout','-q','--detach',base);
      const recovered = [];
      for (let ordinal = 1; ordinal <= (forgotten === 2 ? 3 : 1); ordinal++) {
        writeFileSync(join(dir,'scripts/hooks/change'), `forgotten-${forgotten}-${ordinal}`); git('add','scripts/hooks/change');
        git('commit','-qm', ordinal === forgotten ? 'forgotten Batch line' : `Batch: recovery-${forgotten} ${ordinal}/3`);
        const head = git('rev-parse','HEAD'), number = 10 * forgotten + ordinal;
        const pr = {number, body:`Batch: recovery-${forgotten} ${ordinal}/3`, merged_at:new Date().toISOString(), base:{ref:'master'}, merge_commit_sha:head};
        map[`commits/${head}/pulls`] = [pr]; map[`pulls/${number}`] = pr; map[`issues/${number}/comments`] = [];
        recovered.push(pr);
      }
      git('checkout','-q','--detach',heads[2]);
      const tip = recovered.at(-1); git('update-ref','refs/remotes/origin/master',tip.merge_commit_sha);
      writeFileSync(state,'null'); writeFileSync(macState,'null');
      const boundary = { TIP:tip.merge_commit_sha, TIP_PR:String(tip.number) };
      const red = run('live-freshness.mjs', [], boundary);
      expect(red.status).toBe(1); expect(red.stdout).toContain('Batch declaration disagreement');
      const normal = run('post-merge-live.mjs',['--merged-pr',String(tip.number),'--lease-pr','7'],boundary);
      expect(normal.status).toBe(1); expect(normal.stderr).toContain('use --batch');
      const close = run('post-merge-live.mjs',['--batch',`recovery-${forgotten}`,'--close-short','merge message omitted declaration','--lease-pr','7','--no-sync-m1','fixture'],boundary);
      expect(close.stderr).toBe(''); expect(close.status).toBe(0);
      expect(run('live-freshness.mjs',[],boundary).status).toBe(0);
      expect(JSON.parse(readFileSync(state,'utf8')).body).toContain('declaration_mismatches');
      expect(worktrees()).toEqual([realpathSync(dir)]);
    }
    // A batch tip whose table script is older than the line: nothing is measured, posted or installed.
    git('checkout','-q','--detach',base);
    const before = spawnSync('git', ['show','d631857eccee0aed379cf4a41d758cfc4dc7aaac:scripts/ratchet/local-run.sh'], { encoding: 'utf8' });
    writeFileSync(join(dir,'scripts/ratchet/local-run.sh'), before.status === 0 ? before.stdout : '#!/usr/bin/env bash\nset -euo pipefail\n');
    git('add','scripts/ratchet/local-run.sh'); git('commit','-qm','older\n\nBatch: older 1/2');
    const older = git('rev-parse','HEAD');
    map[`commits/${older}/pulls`] = [{number:31, body:'Batch: older 1/2', merged_at:new Date().toISOString(), base:{ref:'master'}, merge_commit_sha:older}];
    map['issues/31/comments'] = [];
    git('checkout','-q','--detach',heads[2]); git('update-ref','refs/remotes/origin/master',older);
    writeFileSync(state,'null'); writeFileSync(macState,'null'); writeFileSync(log,'');
    const stopped = run('post-merge-live.mjs',['--batch','older','--close-short','fixture','--lease-pr','7','--no-sync-m1','fixture'],{ TIP:older, TIP_PR:'31' });
    expect(stopped.stderr).toContain("NOT RUN: this branch's table script is older than the heavy line. Merge master into it and push again.");
    expect(stopped.status).toBe(1);
    expect(readFileSync(log,'utf8')).not.toMatch(/local-run\.sh|install-hooks\.sh|live-rows\.sh/);
    expect([state, macState].map(path => readFileSync(path,'utf8'))).toEqual(['null','null']);
    expect(worktrees()).toEqual([realpathSync(dir)]);
  } finally { rmSync(dir, { recursive: true, force: true }); }
}, 300000);
