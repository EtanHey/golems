import { realNode } from './lib/node-home.mjs';
import { test, expect } from 'bun:test';
import { mkdirSync, mkdtempSync, cpSync, writeFileSync, rmSync } from 'node:fs';
import { resolve, join } from 'node:path';
import { spawnSync } from 'node:child_process';

test('batch producer refuses wrong or dirty instrument checkout even with --no-post, before scratch setup', () => {
  mkdirSync(resolve('docs.local/l3-tests'), { recursive: true });
  const dir = mkdtempSync(resolve('docs.local/l3-tests/batch-instrument-'));
  const env = { PATH: process.env.PATH, GIT_AUTHOR_NAME:'fixture', GIT_AUTHOR_EMAIL:'fixture@localhost', GIT_COMMITTER_NAME:'fixture', GIT_COMMITTER_EMAIL:'fixture@localhost' };
  const git = (...args) => {
    const r = spawnSync('git', args, { cwd:dir, env, encoding:'utf8' });
    if(r.status !== 0) throw Error(r.stderr); return r.stdout.trim();
  };
  try {
    mkdirSync(join(dir,'scripts/ratchet'), {recursive:true});
    for(const f of ['local-run.sh','lib.sh']) cpSync(resolve('scripts/ratchet',f),join(dir,'scripts/ratchet',f));
    git('init','-q'); git('add','.'); git('commit','-qm','tip'); const tip = git('rev-parse','HEAD');
    writeFileSync(join(dir,'tracked'),'next'); git('add','.'); git('commit','-qm','later'); const later = git('rev-parse','HEAD');
    git('checkout','-q','--detach',later);
    const bin = join(dir,'bin'); mkdirSync(bin);
    const realGit = spawnSync('sh', ['-c', 'command -v git'], { env, encoding:'utf8' }).stdout.trim();
    writeFileSync(join(bin,'git'), `#!/bin/sh
if [ "$1" = ls-remote ]; then printf '%s\\trefs/heads/lease\\n' '${tip}'; exit; fi
exec "$REAL_GIT" "$@"
`,{mode:0o755});
    env.REAL_GIT = realGit;
    const node = realNode;
    writeFileSync(join(bin,'node'), `#!/bin/sh\nexec '${node.replaceAll("'", "'\\''")}' \"$@\"\n`,{mode:0o755});
    writeFileSync(join(bin,'gh'), `#!/bin/sh\nprintf '%s\\n' '${tip} lease OPEN ${tip}'\n`,{mode:0o755});
    writeFileSync(join(dir,'.git/info/exclude'),'bin/\n.home/\n');
    const invoke = install => spawnSync('bash',[join(dir,'scripts/ratchet/local-run.sh'),'--pr','7','--install',install,'--batch-tip',install,'--no-post'],
      {cwd:dir, env:{...env,HOME:join(dir,'.home'),PATH:bin+':'+env.PATH},encoding:'utf8',timeout:10000});
    const wrong = invoke(tip); expect(wrong.status).toBe(2); expect(wrong.stderr).toContain('batch row scripts must be clean at tip');
    // The wrong-head case above is clean; this case changes only tracked contents.
    writeFileSync(join(dir,'tracked'),'dirty');
    const dirty = invoke(later); expect(dirty.status).toBe(2); expect(dirty.stderr).toContain('batch row scripts must be clean at tip');
    for(const r of [wrong,dirty]) expect(r.stdout).not.toContain('local-run: run dir');
  } finally { rmSync(dir,{recursive:true,force:true}); }
},30000);
