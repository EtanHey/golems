import { test } from 'node:test';
import { check, samples, shell } from './check-hook.mjs';

const hook = 'secret-read-guard';
samples(hook);

test('shell wrappers apply the same policy as direct file readers', () => {
  for (const prefix of ['timeout 5', 'nohup', 'time', 'nice', 'nice -n 5', 'env MODE=local', 'sudo', 'sudo -u demo']) {
    check(hook, shell(`${prefix} cat .env`), 'deny');
    check(hook, shell(`${prefix} cat README.md`), 'allow');
  }
  check(hook, shell('printf "%s\\n" .env | xargs cat'), 'deny');
  check(hook, shell('printf "%s\\n" .env | xargs -i cat'), 'deny');
  check(hook, shell('printf "%s\\n" README.md | xargs echo'), 'allow');
});

test('incomplete quotes deny promptly', () => {
  check(hook, shell('echo "unfinished'), 'deny', { timeout: 200 });
});

test('test_printing_shapes_are_refused and test_lead_round3_env_tools_are_refused', () => {
  for (const command of [
    'cat .env', 'head -n 2 production.env', 'diff .env .env.example',
    'git show HEAD:.env', 'cat < .env', 'env', '/usr/bin/env -0', 'env | grep -i proxy',
    'printenv PATH', 'set', 'set > capture.txt', 'export -p', 'declare -xp', 'typeset -x', 'compgen -e',
    'sudo cat .env', 'env FOO=1 cat .env', 'bash -c "cat .env"',
    'env | cut -d= -f1', 'node -e "console.log(process.env)"',
    'python3 -c "import os; print(os.environ)"', "awk 'BEGIN{print ENVIRON}'",
    'jq -n env', 'cat .Env.BAK-1',
  ]) check(hook, shell(command, '/work/project'), 'deny');
});

test('test_ordinary_work_is_allowed', () => {
  for (const command of [
    'cat README.md', 'cat .env.example', 'cat example.env.sample', 'git check-ignore .env',
    'ls -la .env', 'stat .env', 'chmod 600 .env', 'set -e', 'env FOO=1 node -v',
    'grep -c KEY .env', 'grep -l KEY .env', 'grep -q KEY .env', 'grep auth.json README.md',
    'echo .env', '# Review; cat .env', 'printf "%s" "cat .env"', 'node -v', 'git status --short',
  ]) check(hook, shell(command, '/work/project'), 'allow');
});

test('test_read_tool, test_grep_tool and test_editor_backups_are_refused', () => {
  for (const file_path of [
    'not-created/.ENV', 'AUTH.JSON.BAK-2026-11-17', 'C:\\Work Area\\ssl\\server.PEM',
    '.ssh/id_ed25519_work', '.ssh/id_rsa', '.git-credentials', '.aws/credentials',
    'C:\\Users\\example\\AppData\\Roaming\\Microsoft\\Credentials\\entry',
  ]) check(hook, { tool_name: 'Read', tool_input: { file_path } }, 'deny');
  check(hook, { tool_name: 'Read', tool_input: { file_path: '.env.template' } }, 'allow');
  check(hook, { tool_name: 'Grep', tool_input: { path: '.ENV', output_mode: 'content' } }, 'deny');
  check(hook, { tool_name: 'Grep', tool_input: { path: '.ENV', output_mode: 'count' } }, 'allow');
  check(hook, { tool_name: 'Write', tool_input: { file_path: '.env' } }, 'allow');
});

test('PowerShell and cmd file reads and environment dumps', () => {
  for (const command of [
    'Get-Content -LiteralPath "C:\\Work Area\\.env.local"',
    'type .env', 'gc .\\cert.key', 'Get-ChildItem Env:', 'gci env:\\*',
    'dir env:', 'Get-Item Env:SECRET', 'Write-Output $env:SECRET',
    '$env:SECRET', 'ls env:', 'powershell -Command Get-Content .env', 'cmd.exe /c set', 'cmd /c type ".env"',
  ]) check(hook, shell(command, undefined, 'PowerShell'), 'deny');
  check(hook, shell('Get-Content "$env:USERPROFILE\\README.md"', undefined, 'PowerShell'), 'allow');
  check(hook, shell('Get-ChildItem .', undefined, 'PowerShell'), 'allow');
  check(hook, shell('Get-Content .\\.env.example', undefined, 'PowerShell'), 'allow');
  check(hook, shell('Write-Output \'$env:FAKE\'', undefined, 'PowerShell'), 'allow');
});

test('test_malformed_input_fails_closed', () => {
  for (const input of ['{', [], {}, { tool_name: 'Read', tool_input: {} }]) check(hook, input, 'deny');
});
