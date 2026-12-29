import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, rmSync, symlinkSync, lstatSync, utimesSync, chmodSync, existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { lintWorkflow, lintRepo, main } from '../ci/actions-minutes-lint.mjs';
import { runMeter, collect } from '../actions-minutes.mjs';
const t=readFileSync(new URL('../../templates/github-actions/private-repo-ci.yml',import.meta.url),'utf8');
const job=`jobs:\n  # minutes-per-day: 20\n  heavy:\n    runs-on: ubuntu-latest\n    timeout-minutes: 20\n    steps:\n      - run: echo synthetic\n`;
for (const [name,value] of [['glob',"branches: [main, '**']"],['feature','branches: [main, feature]'],['tags','branches: [main]\n    tags: [v*]'],['ignore','branches-ignore: [docs]']]) {
 test(`B1 rejects heavy push ${name}`,async()=>assert((await lintWorkflow(t.replace('branches: [main]',value),'b1.yml')).some(e=>e.includes('push on main'))));
}
for(const [name,extra,runner] of [['matrix','    strategy:\n      matrix:\n        leg: [1, 2, 3]\n','ubuntu-latest'],['strategy','    strategy: {}\n','ubuntu-latest'],['macos','','macos-latest'],['unknown','','custom-runner']]) {
 test(`B2 ${name} is heavy at timeout 5`,async()=>{
  const text=`on: [push, pull_request]\nconcurrency:\n  group: \${{ github.workflow }}-\${{ github.ref }}\n  cancel-in-progress: true\njobs:\n  heavy:\n    runs-on: ${runner}\n    timeout-minutes: 5\n${extra}    steps: []\n`;
  assert((await lintWorkflow(text,'b2.yml')).some(e=>e.includes('minutes-per-day')));
 });
}
for(const event of ['pull_request_target','merge_group','workflow_run','issue_comment']) test(`B3 rejects trigger ${event} by name`,async()=>assert((await lintWorkflow(t.replace('on:\n',`on:\n  ${event}: {}\n`),'b3.yml')).some(e=>e.includes(event))));
test('B3 rejects frequent cron; accepts parsed daily and disjoint weekly cron',async()=>{
 assert((await lintWorkflow(t.replace('on:\n',"on:\n  schedule:\n    - cron: '*/5 * * * *'\n"),'cron.yml')).some(e=>e.includes('schedule')));
 assert.deepEqual(await lintWorkflow("on:\n  schedule:\n    - cron: '0 3 * * MON-FRI'\n    - cron: '0 4 * * SAT,SUN'\nconcurrency:\n  group: \${{ github.workflow }}-\${{ github.ref }}\n  cancel-in-progress: true\n"+job,'weekly.yml'),[]);
});
test('B4 workflow_call-only callee needs timeout/estimate, no caller concurrency/triggers',async()=>{
 assert.deepEqual(await lintWorkflow('on: workflow_call\n'+job,'callee.yml'),[]);
 assert((await lintWorkflow('on: workflow_call\n'+job.replace('  # minutes-per-day: 20\n',''),'callee.yml')).some(e=>e.includes('estimate')));
});
for(const event of ["schedule:\n    - cron: '0 3 * * *'",'workflow_dispatch: {}']) test(`B4 standalone ${event.split(':')[0]} can pass`,async()=>assert.deepEqual(await lintWorkflow('on:\n  '+event+'\nconcurrency:\n  group: \${{ github.workflow }}-\${{ github.ref }}\n  cancel-in-progress: true\n'+job,'standalone.yml'),[]));
function setup() {
 const home=mkdtempSync(join(tmpdir(),'actions-review-'));const state=join(home,'.golems/actions-minutes');mkdirSync(state,{recursive:true});
 const dashboard=join(home,'output/actions-minutes.md');mkdirSync(join(home,'output'));writeFileSync(dashboard,'previous valid dashboard');
 writeFileSync(join(state,'config.json'),JSON.stringify({owner:'fixture-owner',dashboard_dir:join(home,'output'),inbox_path:join(home,'inbox.md'),allowance_minutes:4,allowance_confirmed:false}));
 const now=Date.parse('2026-12-06T12:00:00Z');
 const api=path=>{
  if(path==='user')return {login:'fixture-owner'};
  if(path.startsWith('user/repos'))return [[...['known','unknown'].map(name=>({full_name:'fixture-owner/'+name,private:true,owner:{login:'fixture-owner'}}))]];
  if(path.includes('/unknown/'))throw Error('fixture unavailable');
  if(path.includes('/actions/runs?'))return [{workflow_runs:[{id:1,run_attempt:1,updated_at:'2026-12-06T00:00:00Z',status:'completed'}]}];
  if(path.endsWith('/timing'))return {billable:{}};
  if(path.includes('/jobs?'))return [{jobs:[{id:1,labels:['ubuntu-latest'],started_at:'2026-12-02T00:00:00Z',completed_at:'2026-12-02T00:04:00Z'}]}];
  throw Error('unexpected API');
 };return {home,state,dashboard,now,api};
}
test('B5 healthy lock reports owner and leaves dashboard intact',async()=>{
 const f=setup(),since=new Date(f.now-1000).toISOString(),logs=[];
 try {writeFileSync(join(f.state,'lock'),JSON.stringify({pid:process.pid,started_at:since}));
  assert.equal(await runMeter({...f,log:line=>logs.push(line)}),2);
  assert(logs[0].includes(`lock held since ${since} by pid ${process.pid}`));
  assert.equal(readFileSync(f.dashboard,'utf8'),'previous valid dashboard');
 }finally{rmSync(f.home,{recursive:true,force:true});}
});
for(const [name,pid,age] of [['dead',2147483647,1000],['expired',process.pid,7*3600000]])test(`B5 recovers ${name} lock`,async()=>{
 const f=setup();try{writeFileSync(join(f.state,'lock'),JSON.stringify({pid,started_at:new Date(f.now-age).toISOString()}));assert.equal(await runMeter({...f,log(){}}),4);}finally{rmSync(f.home,{recursive:true,force:true});}
});
test('N3 stale reclaim preserves a fresh owner with the same inode',async t=>{
 const f=setup(),file=join(f.state,'lock'),logs=[];
 const fresh=JSON.stringify({pid:process.pid,started_at:new Date(f.now).toISOString(),token:'fresh-owner'});
 let replaced=false;
 try{
  writeFileSync(file,JSON.stringify({pid:process.pid,started_at:new Date(f.now-7*3600000).toISOString(),token:'stale-owner'}));
  const before=lstatSync(file);
  t.mock.method(process,'kill',()=>{
   if(!replaced){
    // Model an inode reused by a new lock between inspection and reclaim.
    writeFileSync(file,fresh);replaced=true;
    const after=lstatSync(file);assert.equal(after.ino,before.ino);assert.equal(after.dev,before.dev);
   }
   return true;
  });
  assert.equal(await runMeter({...f,api(){assert.fail('fresh lock must prevent collection');},log:line=>logs.push(line)}),2);
  assert(replaced);assert.equal(readFileSync(file,'utf8'),fresh);
  assert(logs[0].includes('lock held since'));
  assert.equal(readFileSync(f.dashboard,'utf8'),'previous valid dashboard');
 }finally{t.mock.restoreAll();rmSync(f.home,{recursive:true,force:true});}
});
test('N3 cleanup preserves a different token with the same pid, start and inode',async()=>{
 const f=setup(),file=join(f.state,'lock');let replacement,owned;
 try{
  assert.equal(await runMeter({...f,api(path){
   if(path==='user'){
    owned=JSON.parse(readFileSync(file,'utf8'));
    replacement=JSON.stringify({...owned,token:'replacement-owner'});
    const before=lstatSync(file);writeFileSync(file,replacement);
    const after=lstatSync(file);assert.equal(after.ino,before.ino);assert.equal(after.dev,before.dev);
   }
   return f.api(path);
  },log(){}}),4);
  assert.equal(readFileSync(file,'utf8'),replacement);
  assert.equal(typeof owned.token,'string');assert(owned.token.length>=32);
 }finally{rmSync(f.home,{recursive:true,force:true});}
});
test('N3 an unreadable stale lock is refused by name, never reported as a race',async t=>{
 if(process.getuid?.()===0)return t.skip('root reads mode-000 files');
 const f=setup(),file=join(f.state,'lock'),logs=[];
 try{writeFileSync(file,JSON.stringify({pid:process.pid,started_at:new Date(f.now-8*3600000).toISOString()}));
  utimesSync(file,new Date(f.now-8*3600000),new Date(f.now-8*3600000));chmodSync(file,0o000);
  assert.equal(await runMeter({...f,log:line=>logs.push(line)}),2);
  assert.match(logs[0],/stale lock unreadable \(EACCES\)/);assert(existsSync(file));
 }finally{chmodSync(file,0o600);rmSync(f.home,{recursive:true,force:true});}
});
test('meter skips an unavailable inbox when all alerts were sent',async()=>{
 const f=setup();
 try {
  mkdirSync(join(f.home,'inbox.md'));
  writeFileSync(join(f.state,'sent.json'),JSON.stringify(['2026-12:50','2026-12:75','2026-12:100']));
  assert.equal(await runMeter({...f,log(){}}),4);
  writeFileSync(join(f.state,'sent.json'),'[]');
  assert.equal(await runMeter({...f,log(){}}),2);
 } finally {rmSync(f.home,{recursive:true,force:true});}
});

test('B6 unconfirmed partial lower bound alerts despite unknown plan; retry dedupes',async()=>{
 const f=setup(),logs=[];try{
  assert.equal(await runMeter({...f,log:line=>logs.push(line)}),4);
  assert(logs[0].includes('100%'));assert(logs[0].includes('partial (1 unknown)'));assert(logs[0].includes('UNCONFIRMED'));
  const d=JSON.parse(readFileSync(join(f.home,'output/actions-minutes.json')));assert.equal(d.state,'100%');assert.equal(d.lowerBound,true);
  const inbox=join(f.home,'inbox.md');assert.equal(readFileSync(inbox,'utf8').trim().split('\n').length,3);assert(readFileSync(inbox,'utf8').includes('UNCONFIRMED'));
  await runMeter({...f,log(){}});assert.equal(readFileSync(inbox,'utf8').trim().split('\n').length,3);
 }finally{rmSync(f.home,{recursive:true,force:true});}
});

test('N3 ignores nested workflows; unknown visibility has actionable remedy',async()=>{
 const logs=[];const errors=await lintRepo({target:'fixture-owner/example',state:'unknown',files:['.github/workflows/sub/ignored.yml'],read(){throw Error('nested file read');},log:line=>logs.push(line)});
 assert.deepEqual(errors,[]);assert(logs.some(line=>line.includes('gh auth/network')));
});
test('all clones fails when a workflow cannot be read', async () => {
 const root=mkdtempSync(join(tmpdir(),'minutes-')), logs=[], previous=console.error;
 try {
  mkdirSync(join(root,'clone','.git'),{recursive:true});
  mkdirSync(join(root,'clone','.github','workflows','ci.yml'),{recursive:true});
  console.error=line=>logs.push(line);
  assert.equal(await main(['--all',root]),1);
  assert.match(logs.at(-1),/failing clones=1 skipped unreadable=0/);
 } finally { console.error=previous; rmSync(root,{recursive:true,force:true}); }
});
test('N4 all-clone inventory skips and reports broken entries',async()=>{
 const root=mkdtempSync(join(tmpdir(),'actions-inventory-')),logs=[],original=console.error;
 try{symlinkSync(join(root,'missing'),join(root,'broken'));console.error=line=>logs.push(line);assert.equal(await main(['--all',root]),0);assert(logs.some(l=>l.includes('skipped unreadable entry broken')));}
 finally{console.error=original;rmSync(root,{recursive:true,force:true});}
});
test('N7 month-filtered run listing and bounded completed cache',async()=>{
 const f=setup(),calls=[],cache={'rates-2026-12/fixture-owner/known/old/1/2026-10-01T00:00:00Z':[],'rates-2026-12/fixture-owner/known/recent/1/2026-11-01T00:00:00Z':[]};
 try{await collect({...f,cache,api:path=>{calls.push(path);return f.api(path);}});assert(calls.some(p=>p.includes('created=%3E%3D2026-12-01')));assert(!Object.keys(cache).some(k=>k.includes('/2026-10-')));assert(Object.keys(cache).some(k=>k.includes('/2026-11-')));}
 finally{rmSync(f.home,{recursive:true,force:true});}
});
test('B6 only all-unknown or missing allowance produces UNKNOWN',async()=>{
 const f=setup();try{
  const allUnknown=path=>{if(path.includes('/actions/'))throw Error('unavailable');return f.api(path);};
  assert.equal(await runMeter({...f,api:allUnknown,log(){}}),2);
  const noPlan=path=>{if(path==='user')throw Error('scope unavailable');return f.api(path);};
  assert.equal(await runMeter({...f,api:noPlan,log(){}}),4);
 }finally{rmSync(f.home,{recursive:true,force:true});}
});

test('fix3 light jobs reject frequent schedules and forbidden triggers, daily passes',async()=>{
 const light=job.replace('  # minutes-per-day: 20\n','').replace('timeout-minutes: 20','timeout-minutes: 5');
 const scheduled=cron=>'on:\n  schedule:\n    - cron: '+JSON.stringify(cron)+'\nconcurrency:\n  group: ${{ github.workflow }}-${{ github.ref }}\n  cancel-in-progress: true\n'+light;
 const errors=await lintWorkflow(scheduled('*/5 * * * *'),'light-frequent.yml');
 assert(errors.some(e=>e.includes('light-frequent.yml: job heavy:')&&e.includes('schedule')));
 assert.deepEqual(await lintWorkflow(scheduled('0 3 * * *'),'light-daily.yml'),[]);
 const forbidden=scheduled('0 3 * * *').replace('on:\n','on:\n  issue_comment: {}\n');
 assert((await lintWorkflow(forbidden,'light-trigger.yml')).some(e=>e.includes('issue_comment')));
 assert.deepEqual(await lintWorkflow(t,'template.yml'),[]);
});
