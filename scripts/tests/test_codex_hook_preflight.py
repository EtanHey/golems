"""Offline real-preflight regression. --source-revision SHA selects the fail-first arm."""
import argparse
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
MERGE = 'd854fafe20db5bd1f8905af32b3eb4aab3d6b121'
HEAD = 'a' * 40
BASE = 'b' * 40
MANIFEST = 'scripts/hooks/manifest.json'
PLANNER = 'scripts/hooks/codex-hooks-install.mjs'
SOURCE_REVISION = None
ENV = {'PATH': '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin', 'HOME': '/nonexistent'}


def git(*args):
    return subprocess.run(['git', *args], cwd=ROOT, env=ENV, check=True,
                          capture_output=True).stdout


def archive(files):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode='w') as snapshot:
        for name, data in files.items():
            member = tarfile.TarInfo('snapshot/' + name)
            member.size = len(data)
            snapshot.addfile(member, io.BytesIO(data))
    return output.getvalue()


class CodexHookPreflightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raw = git('archive', 'HEAD')
        with tarfile.open(fileobj=io.BytesIO(raw)) as snapshot:
            cls.files = {m.name: snapshot.extractfile(m).read() for m in snapshot if m.isfile()}

    def setUp(self):
        script = ROOT / 'scripts/merge-preflight'
        source = (git('show', f'{SOURCE_REVISION}:scripts/merge-preflight').decode()
                  if SOURCE_REVISION else script.read_text())
        self.target = {'__file__': str(script), '__name__': 'preflight_test_target'}
        exec(compile(source, str(script), 'exec'), self.target)
        self.before = dict(headRefOid=HEAD, baseRefOid=BASE, baseRefName='master', state='OPEN',
                           isDraft=False, mergeStateStatus='CLEAN', body='', changedFiles=1)
        self.target['watch'].update(
            gh_json=lambda *a, **kw: self.before.copy(),
            read_required_policy=lambda *a: ([], False), read_checks=lambda *a: [],
            latest_checks=lambda checks: checks)
        self.target['classify_checks'] = lambda *a: (True, [])
        self.target['ui_skills_gate'] = lambda *a: True
        self.target['review_head_gate'] = lambda *a: True

    def pair(self, change):
        before, after = self.files.copy(), self.files.copy()
        if change == 'added':
            manifest = json.loads(before[MANIFEST])
            for host, entries in manifest['codex_hosts'].items():
                manifest['codex_hosts'][host] = [e for e in entries if e['gate'] != 'secret-result-guard']
            before[MANIFEST] = json.dumps(manifest).encode()
        elif change == 'matcher':
            manifest = json.loads(after[MANIFEST])
            for entries in manifest['codex_hosts'].values():
                for entry in entries:
                    if entry['gate'] == 'secret-result-guard':
                        entry['matcher'] = '^mcp__.*$'
            after[MANIFEST] = json.dumps(manifest).encode()
            after[PLANNER] = after[PLANNER].replace(b'"mcp__.*"', b'"^mcp__.*$"')
        elif change == 'status':
            after[PLANNER] = after[PLANNER].replace(b'golems tmp-block: keeps work out of /tmp',
                                                    b'golems tmp-block: changed status text')
        elif change == 'command':
            after[PLANNER] = after[PLANNER].replace(b'path.basename(adapter),', b'path.basename(adapter), "--new-option",')
        elif change == 'body':
            after['scripts/hooks/codex-policy-hook.py'] += b'\n# adapter-only change\n'
        elif change == 'broken':
            after[PLANNER] = b'this is not valid JavaScript\n'
        return archive(before), archive(after)

    def run_preflight(self, pair, acknowledged=False):
        self.target['revision_archive'] = lambda repo, ref, deadline: pair[0 if ref == BASE else 1]
        output = io.StringIO()
        with redirect_stdout(output):
            args = ('EtanHey/golems', 1, HEAD)
            result = (self.target['preflight'](*args, codex_hooks_owner_present=True)
                      if acknowledged else self.target['preflight'](*args))
        return result, output.getvalue()

    def assert_change(self, change, acknowledged=False):
        result, output = self.run_preflight(self.pair(change), acknowledged)
        self.assertEqual(result, 0 if acknowledged else 1, output)
        self.assertIn('OWNER-STEP acknowledged:' if acknowledged else 'NOT READY: OWNER-STEP', output)
        self.assertIn('/hooks in plain codex on each Mac', output)
        if acknowledged:
            self.assertIn('--codex-hooks-owner-present', output)

    def test_added_definition(self): self.assert_change('added')
    def test_added_acknowledged(self): self.assert_change('added', True)
    def test_changed_matcher(self): self.assert_change('matcher')
    def test_matcher_acknowledged(self): self.assert_change('matcher', True)
    def test_changed_status(self): self.assert_change('status')
    def test_status_acknowledged(self): self.assert_change('status', True)
    def test_changed_command(self): self.assert_change('command')
    def test_command_acknowledged(self): self.assert_change('command', True)

    def test_adapter_body_does_not_flag(self):
        result, output = self.run_preflight(self.pair('body'))
        self.assertEqual(result, 0, output)
        self.assertNotIn('OWNER-STEP', output)

    def test_unchanged_definitions(self):
        result, output = self.run_preflight(self.pair('unchanged'))
        self.assertEqual(result, 0, output)
        self.assertNotIn('OWNER-STEP', output)

    def test_uncomputable_head_even_with_acknowledgment(self):
        for acknowledged in (False, True):
            with self.subTest(acknowledged=acknowledged):
                result, output = self.run_preflight(self.pair('broken'), acknowledged)
                self.assertEqual(result, 1, output)
                self.assertIn('cannot compute head', output)

    def test_uncomputable_base(self):
        good, broken = self.pair('broken')
        result, output = self.run_preflight((broken, good))
        self.assertEqual(result, 1, output)
        self.assertIn('cannot compute base', output)

    def test_acknowledgment_does_not_override_other_checks(self):
        self.target['classify_checks'] = lambda *a: (False, [])
        result, output = self.run_preflight(self.pair('added'), True)
        self.assertEqual(result, 1, output)
        self.assertIn('OWNER-STEP acknowledged:', output)

    def test_actual_1537_merge(self):
        available = subprocess.run(['git', 'cat-file', '-e', MERGE + '^1'], cwd=ROOT,
                                   env=ENV, capture_output=True)
        if available.returncode:
            self.skipTest('historical #1537 objects unavailable in this checkout')
        def revision(repo, ref, deadline):
            raw = git('archive', MERGE + '^1' if ref == BASE else MERGE)
            # Local archives omit GitHub's root directory: wrap the same bytes.
            with tarfile.open(fileobj=io.BytesIO(raw)) as snapshot:
                return archive({m.name: snapshot.extractfile(m).read() for m in snapshot if m.isfile()})
        self.target['revision_archive'] = revision
        output = io.StringIO()
        with redirect_stdout(output):
            result = self.target['preflight']('EtanHey/golems', 1537, HEAD)
        self.assertEqual(result, 1, output.getvalue())
        self.assertIn('codex hook definitions change on', output.getvalue())
        self.assertNotIn('cannot compute', output.getvalue())
        print(f'#1537 {MERGE}^1 -> {MERGE}: {output.getvalue().strip()}')

    def test_cli_documents_flag(self):
        with patch.object(sys, 'argv', ['merge-preflight', '--help']):
            output = io.StringIO()
            with redirect_stdout(output), self.assertRaises(SystemExit) as stopped:
                self.target['main']()
        self.assertEqual(stopped.exception.code, 0)
        self.assertIn('--codex-hooks-owner-present', output.getvalue())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--source-revision')
    args, remaining = parser.parse_known_args()
    SOURCE_REVISION = args.source_revision
    unittest.main(argv=[sys.argv[0], *remaining])
