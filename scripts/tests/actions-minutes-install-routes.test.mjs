import { test } from 'node:test';
import assert from 'node:assert/strict';
import { cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { spawnSync } from 'node:child_process';
import { boundaryFiles } from '../ci/boundary-clones.mjs';
import { buildRelease, shipped } from '../release/build-release.mjs';
const root = resolve('.');
const run = (cwd, command, args, env = process.env) => spawnSync(command, args, { cwd, env, encoding:'utf8' });
const ok = result => { assert.equal(result.status, 0, result.stderr || result.stdout); return result.stdout.trim(); };
for (const route of ['owner hooks-live', 'unpacked client release']) test(`${route}: installed workflow push parses YAML without node_modules`, async () => {
  const scratch=mkdtempSync(join(tmpdir(),'actions-route-'));
  try {
    let source=join(scratch,'home/Gits/golems/.worktrees/hooks-live');
    mkdirSync(source,{recursive:true});
    if (route === 'owner hooks-live') {
      const seed=join(scratch,'owner-seed');mkdirSync(seed);
      for (const file of boundaryFiles) { mkdirSync(dirname(join(seed,file)),{recursive:true});cpSync(join(root,file),join(seed,file)); }
      ok(run(seed,'git',['init','-q']));ok(run(seed,'git',['add','.']));
      ok(run(seed,'git',['-c','core.hooksPath=/dev/null','-c','user.name=Fixture','-c','user.email=fixture@example.com','commit','-qm','owner candidate']));
      ok(run(seed,'git',['worktree','add','--detach',source]));

    } else {
      const candidate=join(scratch,'candidate');mkdirSync(candidate);
      const files=ok(run(root,'git',['ls-files','-z'])).split('\0').filter(file=>shipped(file)||file==='package.json');
      for(const file of files) {mkdirSync(dirname(join(candidate,file)),{recursive:true});cpSync(join(root,file),join(candidate,file));}
      ok(run(candidate,'git',['init','-q']));ok(run(candidate,'git',['add','.']));
      ok(run(candidate,'git',['-c','core.hooksPath=/dev/null','-c','user.name=Fixture','-c','user.email=fixture@example.com','commit','-qm','candidate']));
      const release=buildRelease({repo:candidate,out:join(scratch,'assets')});
      source=join(scratch,'release');mkdirSync(source);ok(run(scratch,'tar',['-xzf',release.tarball,'-C',source]));
    }
    assert.equal(existsSync(join(source,'node_modules')),false);
    const home=join(scratch,'home'),clones=join(home,'Gits'),repo=join(clones,'private-fixture'),bin=join(scratch,'bin'),remote=join(scratch,'remote.git');
    mkdirSync(repo,{recursive:true});mkdirSync(bin);
    writeFileSync(join(bin,'gh'),'#!/bin/sh\nprintf \'%s\\n\' \'{"full_name":"fixture-owner/routes","private":true,"fork":false}\'\n',{mode:0o755});
    const ssh=join(bin,'ssh');writeFileSync(ssh,'#!/bin/sh\ncase "$*" in *git-upload-pack*) exec git-upload-pack "$ACTIONS_FIXTURE_REMOTE";; *) exec git-receive-pack "$ACTIONS_FIXTURE_REMOTE";; esac\n',{mode:0o755});
    const env={...process.env,HOME:home,PATH:bin+':'+process.env.PATH,GIT_SSH_COMMAND:ssh,GIT_SSH_VARIANT:'ssh',ACTIONS_FIXTURE_REMOTE:remote};
    const git=(...args)=>run(repo,'git',args,env);
    ok(git('init','-q'));ok(git('config','user.name','Fixture'));ok(git('config','user.email','fixture@example.com'));ok(git('init','--bare','-q',remote));
    mkdirSync(join(repo,'.github/workflows'),{recursive:true});writeFileSync(join(repo,'.github/workflows/ci.yml'),'on: push\njobs:\n  heavy:\n    runs-on: ubuntu-latest\n    steps: []\n');
    ok(git('add','.'));ok(git('commit','-qm','bad workflow'));
    const { syncClones }=await import(pathToFileURL(join(source,'scripts/ci/boundary-clones.mjs')).href);
    // Install only the test clone; owner source contains no fake .git metadata.
    syncClones({root:clones,apply:true,report(){}});
    const denied=git('push','git@github.com:fixture-owner/routes.git','HEAD:refs/heads/main');
    assert.notEqual(denied.status,0);assert.match(denied.stderr,/job heavy: missing\/invalid timeout-minutes/);
    assert(!denied.stderr.includes('ERR_MODULE_NOT_FOUND'));assert(!denied.stderr.includes('visibility unknown'));
    writeFileSync(join(repo,'.github/workflows/ci.yml'),readFileSync(join(root,'templates/github-actions/private-repo-ci.yml')));
    ok(git('add','.'));ok(git('commit','-qm','guarded workflow'));ok(git('push','git@github.com:fixture-owner/routes.git','HEAD:refs/heads/main'));
  } finally {rmSync(scratch,{recursive:true,force:true});}
});
