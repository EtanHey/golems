"""The real merge-gate -> real merge-preflight -> real review-head.mjs, from folders without golems history.

Only GitHub is replaced: `gh` is a stand-in, and the PR's repository is a local bare one."""
import base64
import http.server
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

REPO = Path(__file__).resolve().parents[2]
REVIEW_HEAD = REPO / 'scripts/ci/review-head.mjs'
RECORD = 'Loop-record: implementer=codex/model/medium reviewer=claude/model rounds=1/0 defects=0 role=worker'
SECURITY = [('CodeQL', 'Analyze (javascript-typescript)'), ('CodeQL', 'Analyze (python)'),
            ('Security Checks', 'Bun Dependency Audit'), ('Security Checks', 'Secret Scanning')]

FAKE_GH = r'''#!{python}
import json, os, subprocess, sys
state = json.load(open(os.environ['FAKE_GH_STATE']))
args = sys.argv[1:]
if args[:2] == ['auth', 'git-credential']:
    print('username=x-access-token\npassword=gh-login'); sys.exit(0)
if args[:1] == ['--repo']:
    args = args[2:]
if args[:2] == ['pr', 'view']:
    if 'body' not in args[4]:  # merge-gate resolving the PR, before preflight; it knows only github.com
        state['pr']['url'] = 'https://github.com/EtanHey/golems/pull/5'
    print(json.dumps(state['pr'])); sys.exit(0)
path = args[1].split('?')[0].replace('repos/EtanHey/golems', '', 1)
if path.startswith('/tarball/'):
    # GitHub's side, so the caller's Git settings do not reach it.
    sys.exit(subprocess.run(['git', '-C', state['bare'], 'archive', '--prefix=x/', path[9:]],
                            env={'PATH': os.environ['PATH']}).returncode)
if path == '':
    print('master'); sys.exit(0)
print(json.dumps(state['api'][path]))
'''


class HistoryTests(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home, self.bare, self.seat = self.root / 'home', self.root / 'golems', self.root / 'other-Mac'
        self.env = {'HOME': str(self.home), 'PATH': f'{self.root / "bin"}:{os.environ["PATH"]}',
                    'FAKE_GH_STATE': str(self.root / 'state.json')}
        (self.root / 'bin').mkdir()
        (self.home / '.golems').mkdir(parents=True)
        (self.home / '.golems/current').symlink_to(REPO)
        self.history = self.home / '.golems/review-history.git'
        gh = self.root / 'bin/gh'
        gh.write_text(FAKE_GH.replace('{python}', sys.executable))
        gh.chmod(0o755)
        self.git(self.root, 'init', '-q', '--bare', str(self.bare))
        self.git(self.bare, 'config', 'uploadpack.allowAnySHA1InWant', 'true')  # as GitHub does
        self.make_repo(self.seat)
        # The revision's own Codex hook planner, which preflight runs from GitHub's tarball.
        hooks = self.seat / 'scripts/hooks'
        hooks.mkdir(parents=True)
        (hooks / 'manifest.json').write_text('{"codex_hosts": {}}')
        (hooks / 'codex-hooks-install.mjs').write_text('export const planCodexHooks = () => null;\n')
        self.base = self.commit('base')
        self.git(self.seat, 'switch', '-qc', 'topic')
        self.head = self.commit('feature')
        self.reviewed = self.head
        self.url = self.bare.as_uri()

    def git(self, where, *args):
        return subprocess.run(['git', *args], cwd=where, env=self.env, check=True, capture_output=True,
                              text=True).stdout.strip()

    def make_repo(self, where):
        self.git(self.root, 'init', '-q', '-b', 'master', str(where))
        self.git(where, 'config', 'user.name', 'Test')
        self.git(where, 'config', 'user.email', 'test@example.org')

    def commit(self, name, text=None, where=None):
        where = where or self.seat
        (where / name).write_text(text or name)
        self.git(where, 'add', '.')
        self.git(where, 'commit', '-qm', name)
        return self.git(where, 'rev-parse', 'HEAD')

    def github(self):
        """Push what the other Mac has, and answer gh for a PR whose checks are all green."""
        self.git(self.seat, 'push', '-qf', str(self.bare), 'master', 'topic')
        done = dict(status='completed', conclusion='success', head_sha=self.head)
        suites = {'CodeQL': 1, 'Security Checks': 2}
        runs = [dict(done, id=n, check_suite_id=n, workflow_id=n, name=name) for name, n in suites.items()]
        checks = [dict(done, id=10 + i, name=name, app={'id': 1}, check_suite={'id': suites[workflow]})
                  for i, (workflow, name) in enumerate(SECURITY)]
        verdict = f'Review-verdict: APPROVE head={self.reviewed} reviewer=claude/model round=1'
        api = {
            '/rules/branches/master': [dict(type='required_status_checks', parameters=dict(
                strict_required_status_checks_policy=True, required_status_checks=[dict(context=SECURITY[0][1])]))],
            f'/commits/{self.head}/check-runs': {'check_runs': checks},
            f'/commits/{self.head}/statuses': [],
            '/actions/runs': {'workflow_runs': runs},
            '/actions/runs/1/jobs': {'jobs': []}, '/actions/runs/2/jobs': {'jobs': []},
            '/pulls/5/files': [dict(filename='feature', status='added')],
            '/issues/5/comments': [dict(id=1, body=verdict, author_association='OWNER',
                                        created_at='2026-01-01T00:00:00Z')]}
        pr = dict(number=5, url=f'{self.url}/pull/5', baseRefName='master', baseRefOid=self.base,
                  headRefOid=self.head, state='OPEN', isDraft=False, mergeStateStatus='CLEAN', body=RECORD,
                  changedFiles=1, author={'login': 'builder'})
        (self.root / 'state.json').write_text(json.dumps(dict(pr=pr, bare=str(self.bare), api=api)))

    def gate(self):
        """One pinned merge through the registered launcher: '' when allowed, else the refusal."""
        self.github()
        event = dict(session_id='t', hook_event_name='PreToolUse', cwd=str(self.root), tool_name='Bash', tool_input=dict(
            command=f'gh pr merge 5 -R EtanHey/golems --merge --match-head-commit {self.head}'))
        proc = subprocess.run([sys.executable, '-I', '-B', str(REPO / 'scripts/hooks/fail-open.py'), '--fail-closed',
                               '--budget', '44', str(REPO / 'hooks/merge-gate.py')], input=json.dumps(event),
                              capture_output=True, text=True, cwd=self.root, env=self.env, timeout=60)
        reason = json.loads(proc.stdout).get('hookSpecificOutput', {}).get('permissionDecisionReason', '')
        self.assertEqual(proc.returncode, 2 if reason else 0, proc.stdout + proc.stderr)
        return reason

    def review(self, seconds=20, url=None, history=None):
        """review-head.mjs alone, called as merge-preflight calls it."""
        self.github()
        state = json.loads((self.root / 'state.json').read_text())
        payload = dict(body=RECORD, comments=state['api']['/issues/5/comments'], base=self.base, head=self.head,
                       history=dict(dir=str(history or self.history), url=url or self.url, seconds=seconds))
        proc = subprocess.Popen(['node', str(REVIEW_HEAD)], cwd=self.root, env=self.env, text=True,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        proc.stdin.write(json.dumps(payload))
        proc.stdin.close()
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.stderr.close)
        return proc

    def said(self, proc):
        out = proc.stdout.read() + proc.stderr.read()
        self.assertEqual(proc.wait(30), 0 if out == 'OK review-head\n' else 1, out)
        return out.strip()

    def test_approved_head_passes_where_there_is_no_history(self):
        self.assertEqual(self.gate(), '')
        # A refresh onto a newer base, pushed later from the other Mac, passes too.
        self.git(self.seat, 'switch', '-q', 'master')
        self.base = self.commit('newer base')
        self.git(self.seat, 'switch', '-q', 'topic')
        self.git(self.seat, 'merge', '-q', '--no-edit', 'master')
        self.head = self.git(self.seat, 'rev-parse', 'HEAD')
        self.assertEqual(self.gate(), '')

    def test_content_changed_after_the_review_refuses(self):
        self.head = self.commit('feature', 'edited after the review')
        self.assertIn('NOT READY: The PR diff changed after verification', self.gate())

    def test_missing_commit_refuses_with_its_own_sentence(self):
        self.reviewed = 'f' * 40
        reason = self.gate()
        self.assertIn(f'NOT READY: Commit {self.reviewed} is not on GitHub, so push it', reason)
        self.assertNotIn('Could not fetch', reason)

    def test_failed_fetch_refuses_with_its_own_sentence(self):
        self.url = (self.root / 'offline').as_uri()
        reason = self.gate()
        self.assertIn('NOT READY: Could not fetch the commits from GitHub', reason)
        self.assertNotIn('fresh review', reason)

    def test_same_answer_from_another_repo_and_nothing_changes_there(self):
        other = self.root / 'other-repo'
        self.make_repo(other)
        self.commit('unrelated', where=other)
        (other / 'staged').write_text('mine')
        self.git(other, 'add', 'staged')
        def snapshot():
            return {path: path.read_bytes() for path in sorted(other.rglob('*'))
                    if path.is_file() and 'docs.local' not in path.parts}
        before = snapshot()
        # The caller's own Git settings point at that repo and send every address nowhere.
        (self.home / '.gitconfig').write_text(f'[url "file:///nowhere/"]\n\tinsteadOf = {self.root.as_uri()}/\n')
        env = {**self.env, 'GIT_DIR': str(other / '.git'), 'GIT_OBJECT_DIRECTORY': str(other / '.git/objects')}
        self.github()
        def preflight():
            return subprocess.run([sys.executable, '-B', str(self.home / '.golems/current/scripts/merge-preflight'),
                                   'EtanHey/golems', '5', '--head', self.head], cwd=other, env=env,
                                  capture_output=True, text=True, timeout=60)
        proc = preflight()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn('OK review-head', proc.stdout.splitlines())
        self.assertEqual(snapshot(), before)
        # No address for the PR means no commits to compare.
        state = json.loads((self.root / 'state.json').read_text())
        del state['pr']['url']
        (self.root / 'state.json').write_text(json.dumps(state))
        proc = preflight()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn('NOT READY: Could not read the PR address from GitHub, so retry.', proc.stdout.splitlines())

    def test_merges_at_the_same_moment_all_pass(self):
        # The first merge ever is still creating the copy (a slow `git init`) when five more arrive.
        started, slow = self.root / 'started', self.root / 'bin/git'
        slow.write_text(f'#!/bin/sh\nif [ "$1" = init ]; then\n  for last; do :; done\n  mkdir -p "$last"\n'
                        f'  : > "{started}"\n  sleep 1\nfi\nexec "{shutil.which("git")}" "$@"\n')
        slow.chmod(0o755)
        merges = [self.review()]
        while not started.exists() and merges[0].poll() is None:
            time.sleep(.01)
        merges += [self.review() for _ in range(5)]
        self.assertEqual([self.said(proc) for proc in merges], ['OK review-head'] * 6)
        # Another merge is just writing down the same new commit: Git's lock on that name is taken.
        self.git(self.seat, 'commit', '-q', '--amend', '-m', 'same content, new commit')
        self.head = self.git(self.seat, 'rev-parse', 'HEAD')
        (self.history / f'refs/commits/{self.head}.lock').touch()
        self.assertEqual([self.said(proc) for proc in [self.review() for _ in range(6)]], ['OK review-head'] * 6)
        self.assertEqual([path.name for path in self.history.parent.glob('review-history*')], ['review-history.git'])

    def test_no_time_left_refuses_with_its_own_sentence(self):
        release = threading.Event()
        url = self.serve(lambda request: release.wait(20))
        self.addCleanup(release.set)
        self.assertEqual(self.said(self.review(seconds=2, url=url)),
                         'The time to fetch and compare the commits ran out, so retry in a minute.')

    def test_unusable_history_folder_refuses_with_its_own_sentence(self):
        self.history.mkdir()
        self.assertRegex(self.said(self.review()), r'^Git could not compare the commits in .* delete that folder')
        self.assertRegex(self.said(self.review(history=self.root / 'state.json/history.git')), '^Could not create ')

    def test_fetch_signs_in_with_the_gh_login(self):
        seen = []
        def ask(request):
            seen.append(request.headers.get('Authorization'))
            request.send_response(401 if seen[-1] is None else 503)
            request.send_header('WWW-Authenticate', 'Basic realm="GitHub"')
            request.send_header('Content-Length', '0')
            request.end_headers()
        self.assertIn('Could not fetch the commits from GitHub', self.said(self.review(url=self.serve(ask))))
        self.assertIn('Basic ' + base64.b64encode(b'x-access-token:gh-login').decode(), seen)

    def serve(self, answer):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                answer(self)

            def log_message(self, *args):
                pass
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_port}/EtanHey/golems'


if __name__ == '__main__':
    unittest.main()
