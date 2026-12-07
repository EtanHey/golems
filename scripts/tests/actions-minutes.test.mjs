import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, mkdirSync, readFileSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve, dirname } from 'node:path';
import { spawnSync } from 'node:child_process';
import { lintWorkflow, lintRepo, visibility } from '../ci/actions-minutes-lint.mjs';
import { collect, jobUsage, runMeter, thresholds } from '../actions-minutes.mjs';
import { syncClones } from '../ci/boundary-clones.mjs';
const template = readFileSync(new URL('../../templates/github-actions/private-repo-ci.yml', import.meta.url), 'utf8');
const synthetic = `name: Synthetic runaway\non: [push, pull_request]\njobs:\n  e2e:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo synthetic 286 tests\n`;
const now = Date.parse('2026-12-06T12:00:00Z');
const usageJob = (id = 1, label = 'ubuntu-latest', seconds = 61) => ({ id, labels: [label], started_at: '2026-12-02T00:00:00Z', completed_at: new Date(Date.parse('2026-12-02T00:00:00Z') + seconds*1000).toISOString(), conclusion: 'success' });
function fixtures({ bad = false, count = 2 } = {}) {
  const calls = [];
  const api = path => {
    calls.push(path);
    if (path === 'user') return { login: 'fixture-owner', plan: { name: 'free' } };
    if (path.startsWith('user/repos?')) return [[{ full_name: 'fixture-owner/synthetic', private: true, owner: { login: 'fixture-owner' } }]];
    if (path.includes('/actions/runs?')) return [{ workflow_runs: [{ id: 1, run_attempt: 2, status: 'completed', updated_at: '2026-12-06T00:00:00Z' }] }];
    if (path.endsWith('/timing')) return { billable: { UBUNTU: { total_ms: 0 } } };
    if (path.includes('/jobs?filter=all')) { if (bad) throw Error('sensitive API body'); return [{ jobs: Array.from({length:count}, (_,i)=>usageJob(i+1)) }]; }
    throw Error('unexpected request');
  };
  return { api, calls };
}
test('synthetic incident fails every missing guard; template passes', async () => {
  const errors = await lintWorkflow(synthetic, 'synthetic.yml');
  for (const guard of ['concurrency', 'timeout-minutes', 'minutes-per-day', 'draft exclusion', 'pull_request types', 'push on main', 'pull_request code paths', 'push code paths']) assert(errors.some(e=>e.includes(guard)), guard);
  assert(errors.every(e=>e.includes('synthetic.yml')));
  assert.deepEqual(await lintWorkflow(template, 'template.yml'), []);
  assert((await lintWorkflow(template.replace("'!**/docs/**']", "'!**/docs/**', 'src/**']"), 'reinclude.yml')).some(e=>e.includes('code paths')));

  assert((await lintWorkflow(template.replace("draft == false", "draft == false || true"), 'bad.yml')).some(e=>e.includes('draft exclusion')));
  assert((await lintWorkflow('jobs: [', 'bad.yml')).some(e=>e.includes('invalid YAML')));
});
test('visibility public skip, unknown private, reusable contract', async () => {
  const pub = () => ({ status: 0, stdout: JSON.stringify({ full_name:'fixture-owner/example', private:false }) });
  assert.deepEqual(await lintRepo({ target:'fixture-owner/example', files:['.github/workflows/bad.yml'], read:()=>synthetic, run:pub, log(){} }), []);
  assert.equal(visibility('fixture-owner/example', ()=>({status:1})), 'unknown');
  assert((await lintRepo({ target:'fixture-owner/example', files:['.github/workflows/bad.yml'], read:()=>synthetic, run:()=>({status:1}), log(){} })).length > 0);
  const reusable = template.replace('# minutes-per-day: 120', '# minutes-per-day: 120\n  # minutes-guard-callee: reviewed-v1').replace('    runs-on: ubuntu-latest\n    timeout-minutes: 15\n    steps:\n      - uses: actions/checkout@v4\n      - uses: oven-sh/setup-bun@v2\n      - run: bun install --frozen-lockfile\n      - run: bun test', '    uses: example/repo/.github/workflows/ci.yml@v1');
  assert.deepEqual(await lintWorkflow(reusable, 'reuse.yml'), []);
  assert((await lintWorkflow(reusable.replace('minutes-guard-callee:', 'unreviewed:'), 'reuse.yml')).some(e=>e.includes('callee')));
});
test('per-job rounding, current OS rates, self-hosted and unknown runner', () => {
  assert.equal(jobUsage(usageJob(), now).minutes, 2);
  assert.equal(jobUsage(usageJob(1,'windows-latest',1),now).minutes, .010/.006);
  assert.equal(jobUsage(usageJob(1,'macos-14',1),now).minutes, .062/.006);
  assert.equal(jobUsage({...usageJob(),labels:['self-hosted','linux']},now),null);
  assert.equal(jobUsage({...usageJob(),conclusion:'skipped'},now),null);
  assert.throws(()=>jobUsage(usageJob(1,'custom-large'),now));
});
test('sum all attempts, daily per repo and completed-run cache', async () => {
  const cache = {}, f = fixtures();
  const result = await collect({ api:f.api, now, cache });
  assert.equal(result.used,4); assert.equal(result.days['2026-12-02']['fixture-owner/synthetic'],4);
  assert.equal(Object.keys(cache).length,1);
  assert.equal(result.timingProbes['fixture-owner/synthetic'],'empty/all-zero; jobs fallback');
  f.calls.length = 0;
  assert.equal((await collect({api:f.api,now,cache})).used,4);
  assert(!f.calls.some(c=>c.includes('/jobs')||c.endsWith('/timing')));
});
test('meter thresholds dedupe incl 100%, crash readback, unknown and exits', async () => {
  const home = mkdtempSync(join(tmpdir(),'actions-meter-'));
  const configDir=join(home,'.golems/actions-minutes');mkdirSync(configDir,{recursive:true});
  const configPath=join(configDir,'config.json');
  const output=join(home,'synthetic-output');
  const config = (allowance,status='CONFIRMED') => writeFileSync(configPath,JSON.stringify({owner:'fixture-owner',dashboard_dir:output,inbox_path:inbox,allowance_minutes:allowance,allowance_confirmed:status==='CONFIRMED'}));
  const inbox = join(home,'synthetic-inbox.md');
  try {
    config(8); assert.equal(await runMeter({home,api:fixtures().api,now,log(){}}),3);
    assert.equal(await runMeter({home,api:fixtures().api,now,log(){}}),3);
    assert.equal(readFileSync(inbox,'utf8').trim().split('\n').length,1);
    writeFileSync(join(configDir,'sent.json'),'[]');
    await runMeter({home,api:fixtures().api,now,log(){}});
    assert.equal(readFileSync(inbox,'utf8').trim().split('\n').length,1);
    config(4); assert.equal(await runMeter({home,api:fixtures().api,now,log(){}}),4);
    assert.equal(readFileSync(inbox,'utf8').trim().split('\n').length,3);
    config(100); assert.equal(await runMeter({home,api:fixtures().api,now,log(){}}),0);
    config(100,'UNCONFIRMED'); assert.equal(await runMeter({home,api:fixtures().api,now,log(){}}),0);
    writeFileSync(join(configDir,'cache.json'),'{}'); config(100);
    assert.equal(await runMeter({home,api:fixtures({bad:true}).api,now,log(){}}),2);
    assert.equal(JSON.parse(readFileSync(join(output,'actions-minutes.json'))).state,'UNKNOWN');
    assert.equal(await runMeter({home,api(){throw Error('token body');},now,log(){} }),2);
    assert.deepEqual(thresholds(100,100,'2026-12',[]),[50,75,100]);
  } finally { rmSync(home,{recursive:true,force:true}); }
});
for (const legacy of [false, true]) test(`config path: ${legacy ? 'legacy-only stays UNKNOWN' : 'new location supplies allowance and inbox'}`, async () => {
    const home=mkdtempSync(join(tmpdir(),'actions-config-path-'));
    const configPath=legacy ? join(home,'.config','golems','actions-minutes.json') : join(home,'.golems/actions-minutes/config.json');
    const output=join(home,'output'), inbox=join(home,'chosen-inbox.md'), logs=[], f=fixtures();
    try {
      mkdirSync(dirname(configPath),{recursive:true});
      writeFileSync(configPath,JSON.stringify({owner:'fixture-owner',dashboard_dir:output,inbox_path:inbox,allowance_minutes:8,allowance_confirmed:true}));
      const exit=await runMeter({home,api:f.api,now,log:line=>logs.push(line)});
      if (legacy) {
        assert.equal(exit,2);
        assert.match(logs[0],/UNKNOWN/);
        assert(logs[0].includes(join(home,'.golems/actions-minutes/config.json')));
        assert.deepEqual(f.calls,[]);
        assert.equal(existsSync(inbox),false);
        assert.equal(existsSync(join(output,'actions-minutes.json')),false);
      } else {
        assert.equal(exit,3);
        const result=JSON.parse(readFileSync(join(output,'actions-minutes.json'),'utf8'));
        assert.equal(result.allowance.allowance_minutes,8);
        assert.equal(result.state,'50%');
        assert.match(readFileSync(inbox,'utf8'),/50% of the monthly Actions allowance: 4.00\/8 min/);
      }
    } finally { rmSync(home,{recursive:true,force:true}); }
});
test('missing config/paths fail before API calls; null allowance stays unknown', async () => {
  const home=mkdtempSync(join(tmpdir(),'actions-config-'));
  const logs=[];
  const options={home,now,log:line=>logs.push(line),api(){throw Error('API must not run');}};
  try {
    assert.equal(await runMeter(options),2);
    assert.deepEqual(logs,[`actions-minutes: UNKNOWN missing configuration key: config (${join(home,'.golems/actions-minutes/config.json')})`]);
    const directory=join(home,'.golems/actions-minutes');mkdirSync(directory,{recursive:true});
    const configPath=join(directory,'config.json');
    const config={dashboard_dir:join(home,'output'),inbox_path:join(home,'inbox.md'),allowance_minutes:null,allowance_confirmed:false};
    writeFileSync(configPath,JSON.stringify({...config,dashboard_dir:undefined}));logs.length=0;
    assert.equal(await runMeter(options),2);assert(logs[0].endsWith('dashboard_dir'));
    writeFileSync(configPath,JSON.stringify({...config,inbox_path:undefined}));logs.length=0;
    assert.equal(await runMeter(options),2);assert(logs[0].endsWith('inbox_path'));
    writeFileSync(configPath,JSON.stringify(config));
    assert.equal(await runMeter({...options,api:fixtures().api}),2);
    const result=JSON.parse(readFileSync(join(home,'output/actions-minutes.json')));
    assert.equal(result.used,4);assert.equal(result.allowance.allowance_minutes,null);
    assert.equal(existsSync(join(home,'inbox.md')),false);
  } finally { rmSync(home,{recursive:true,force:true}); }
});
test('real installed pre-push refuses unsafe committed private workflow; baseline allowed it', () => {
  const scratch = mkdtempSync(join(tmpdir(),'actions-push-'));
  const clones = join(scratch,'clones'), repo=join(clones,'repo'), remote=join(scratch,'remote.git'), bin=join(scratch,'bin');
  mkdirSync(repo,{recursive:true});mkdirSync(bin);
  writeFileSync(join(bin,'gh'), '#!/bin/sh\nprintf \'%s\\n\' \'{"full_name":"fixture-owner/private-fixture","private":true,"fork":false}\'\n',{mode:0o755});
  // The real transport keeps a GitHub push URL (so private visibility is
  // exercised), while a synthetic SSH command serves a local bare repository.
  const ssh = join(bin, 'fixture-ssh');
  writeFileSync(ssh, '#!/bin/sh\ncase "$*" in *git-upload-pack*) exec git-upload-pack "$ACTIONS_FIXTURE_REMOTE";; *) exec git-receive-pack "$ACTIONS_FIXTURE_REMOTE";; esac\n', {mode:0o755});
  const env={...process.env,PATH:bin+':'+process.env.PATH,GIT_SSH_COMMAND:ssh,GIT_SSH_VARIANT:'ssh'};
  const git=(...args)=>spawnSync('git',args,{cwd:repo,env,encoding:'utf8'});
  const ok=(...args)=>{ const r=git(...args);assert.equal(r.status,0,r.stderr);return r.stdout.trim(); };
  try {
    ok('init','-q');ok('config','user.name','Fixture');ok('config','user.email','fixture@example.com');
    mkdirSync(join(repo,'.github/workflows'),{recursive:true});writeFileSync(join(repo,'.github/workflows/ci.yml'),synthetic);
    ok('add','.');ok('commit','-qm','synthetic workflow');ok('init','--bare','-q',remote);
    ok('push',remote,'HEAD:refs/heads/baseline'); // RED: unguarded push accepted.
    const head=ok('rev-parse','HEAD');
    const proofRemote=join(scratch,'proof.git');ok('init','--bare','-q',proofRemote);
    const input=`refs/heads/main ${head} refs/heads/main ${'0'.repeat(40)}\n`;
    { // Pinned public baseline is mandatory in every normal test run.
      const baseline=join(scratch,'baseline/scripts/ci/boundary-prepush.mjs');mkdirSync(dirname(baseline),{recursive:true});
      writeFileSync(baseline,readFileSync(new URL('./fixtures/actions-minutes/boundary-prepush-6993c23d.mjs', import.meta.url)));
      writeFileSync(join(scratch,'baseline/scripts/publish-boundary-policy.yaml'),readFileSync(resolve('scripts/publish-boundary-policy.yaml')));
      writeFileSync(join(scratch,'baseline/.publish-boundary-allow'),readFileSync(resolve('.publish-boundary-allow')));
      const old=spawnSync(process.execPath,[baseline,'origin','git@github.com:fixture-owner/private-fixture.git'],{cwd:repo,env:{...env,ACTIONS_FIXTURE_REMOTE:proofRemote},encoding:'utf8',input});
      assert.equal(old.status,0,old.stderr);console.log('PASS-old origin/master boundary on identical bad workflow input');
    }
    // Explicit private visibility stub, bound to the hook push destination.
    const check=spawnSync(process.execPath,[resolve('scripts/ci/boundary-prepush.mjs'),'origin','git@github.com:fixture-owner/private-fixture.git'],{cwd:repo,env:{...env,ACTIONS_FIXTURE_REMOTE:proofRemote},encoding:'utf8',input});
    assert.equal(check.status,1);assert.match(check.stderr,/job e2e: missing\/invalid timeout-minutes/);
    syncClones({root:clones,apply:true,report(){}});
    // A fresh destination has no history exemptions; real installed hook runs.
    const fresh=join(scratch,'fresh.git');ok('init','--bare','-q',fresh);
    env.ACTIONS_FIXTURE_REMOTE=fresh;
    const privateURL='git@github.com:fixture-owner/private-fixture.git';
    const rejected=git('push',privateURL,'HEAD:refs/heads/main');
    assert.notEqual(rejected.status,0);assert.match(rejected.stderr,/Actions minutes guards missing/);assert(!rejected.stderr.includes('visibility unknown'));console.log('REFUSED-new installed private-stub push');
    writeFileSync(join(repo,'.github/workflows/ci.yml'),template);ok('add','.');ok('commit','-qm','fix');
    // Actions runs only the pushed tip; repaired intermediate trees are allowed.
    ok('push',privateURL,'HEAD:refs/heads/main');
    ok('switch','--orphan','guarded');
    mkdirSync(join(repo,'.github/workflows'),{recursive:true});
    writeFileSync(join(repo,'.github/workflows/ci.yml'),template);ok('add','.');ok('commit','-qm','guarded workflow');
    ok('push',privateURL,'HEAD:refs/heads/guarded');

  } finally { rmSync(scratch,{recursive:true,force:true}); }
});
test('literal [self-hosted, golems-mac] jobs are light; a lone self-hosted or an expression stays heavy', async () => {
  const wf = runsOn => `name: Self-hosted\non:\n  pull_request:\n  push:\n    branches: [main]\nconcurrency:\n  group: \${{ github.workflow }}-\${{ github.ref }}\n  cancel-in-progress: true\njobs:\n  test:\n    runs-on: ${runsOn}\n    timeout-minutes: 30\n    strategy:\n      matrix:\n        n: [1, 2]\n    steps:\n      - run: npm test\n`;
  assert.deepEqual(await lintWorkflow(wf('[self-hosted, golems-mac]'), 'sh.yml'), []);
  for (const heavy of ['self-hosted', '[self-hosted]', '[self-hosted, linux]', "\${{ vars.RUNS_ON || 'golems-mac' }}", '[golems-mac]', "[self-hosted, '\${{ vars.X }}']", 'macos-14']) {
    const errors = await lintWorkflow(wf(heavy), 'sh.yml');
    assert(errors.some(e => e.includes('draft exclusion')), heavy);
  }
  assert((await lintWorkflow(wf('[self-hosted, golems-mac]').replace('    timeout-minutes: 30\n', ''), 'sh.yml')).some(e => e.includes('timeout-minutes')));
});
