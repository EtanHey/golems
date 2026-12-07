import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { homedir, tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { check, samples, shell } from './check-hook.mjs';

const hook = 'git-guardian';
samples(hook);

test('shell wrappers apply the same policy as direct Git commands', () => {
  for (const prefix of ['time', 'time -p', 'nohup', 'timeout 5', 'nice -n 5', 'env MODE=local', 'sudo', 'xargs -n 1']) {
    check(hook, shell(`${prefix} git reset --hard HEAD`), 'deny');
  }
  check(hook, shell('time git push -f origin feature'), 'deny');
  check(hook, shell('nohup git push --force origin feature'), 'deny');
  check(hook, shell('xargs git push -f'), 'deny');
  check(hook, shell('time git status --short'), 'allow');
});

test('incomplete quotes deny promptly and long well-formed path data stays allowed', () => {
  check(hook, shell('echo "unfinished'), 'deny', { timeout: 200 });
  const path = 'C:\\\\' + 'Example\\\\'.repeat(4000) + 'notes.txt';
  check(hook, shell(`echo "${path}"`), 'allow', { timeout: 200 });
  check(hook, shell(`echo "${path}"; git push --force origin feature`), 'deny', {
    timeout: 200, reason: /force pushing/,
  });
});

test('generic commands from test_destructive_git_flags_are_parsed_structurally and test_unauthorized_no_verify_is_flagged', () => {
  for (const command of [
    'true && git reset --hard HEAD', 'env -S "git reset --hard"', 'git clean --force -d', 'git clean -dfx',
    'git -C "/repo with space" clean -d -f', 'git branch -D feature',
    'git branch --delete --force feature', 'git branch -d -f feature',
    'git -c color.ui=never commit --no-verify -m example', 'git commit -nm example',
    'git push -f origin feature', 'git push --force-with-lease origin feature',
    'git push origin +feature:feature',
  ]) check(hook, shell(command), 'deny');
});

test('quoted data and dry run from test_no_verify_false_positives_avoided and test_no_verify_inside_commit_message_not_flagged', () => {
  for (const command of [
    'echo "a; git clean -f was quoted"', 'git clean -n', 'git clean -nfd',
    'git commit -m "--no-verify"', 'git commit -m "fix: never run\ngit reset --hard here"',
    '# Notes; git clean -f', 'git branch -d feature', 'git branch -f feature HEAD',
    'git reset --soft HEAD~1', 'git push origin feature',
  ]) check(hook, shell(command), 'allow');
});

test('test_r2_home_and_agent_roots: protect home and the discovered repo above a subdirectory', () => {
  const root = mkdtempSync(join(tmpdir(), 'kit-guardian-'));
  try {
    mkdirSync(join(root, '.git'));
    mkdirSync(join(root, 'src'));
    const cwd = join(root, 'src');
    for (const command of ['rm -rf ..', 'cd .. && rm -fr .', 'rm -rf ~', `rm -rf "${homedir()}"`]) {
      check(hook, shell(command, cwd), 'deny');
    }
    check(hook, shell('rm -rf ./cache', cwd), 'allow');
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('test_r2_casefold_default_protected_and_spelling: cached default and push refspecs', () => {
  const root = mkdtempSync(join(tmpdir(), 'kit-default-'));
  try {
    mkdirSync(join(root, '.git', 'refs', 'remotes', 'origin'), { recursive: true });
    writeFileSync(join(root, '.git', 'refs', 'remotes', 'origin', 'HEAD'), 'ref: refs/remotes/origin/trunk\n');
    writeFileSync(join(root, '.git', 'HEAD'), 'ref: refs/heads/trunk\n');
    for (const command of ['git push', 'git push -u origin trunk', 'git push origin HEAD', 'git push origin topic:refs/heads/trunk', 'git push --repo=origin trunk']) {
      check(hook, shell(command, root), 'deny');
    }
    check(hook, shell('git push origin trunk:topic', root), 'allow');
    check(hook, shell('git push origin refs/tags/trunk', root), 'allow');
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('Windows recursive deletion, case insensitive paths and child cleanup', () => {
  const cwd = 'C:\\Work Area\\project';
  for (const command of [
    'Remove-Item -LiteralPath "c:\\work area\\PROJECT" -Recurse -Force',
    'rm -Recurse -Force .', 'Remove-Item "$env:USERPROFILE" -Recurse -Force',
    'cmd.exe /d /c rd /S /Q "."', 'cmd /c del /s /q ".\\*"',
    'cmd /c rd /s %USERPROFILE%', 'powershell -Command Remove-Item . -Recurse -Force', 'del /s /q ".\\*"', 'rmdir /s "."',
  ]) check(hook, shell(command, cwd, 'PowerShell'), 'deny');
  check(hook, shell('Remove-Item .\\build -Recurse -Force', cwd, 'PowerShell'), 'allow');
  check(hook, shell('cmd /c del /s /q ".\\build\\*"', cwd, 'PowerShell'), 'allow');
});

test('malformed transport has a value-free denial', () => check(hook, '{', 'deny'));
