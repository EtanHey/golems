#!/usr/bin/env python3
"""Exercise the real ledger CLI with offline landing evidence; no network."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'weave-ledger.py'
URL = 'https://github.com/example/project/pull/1'
SHA = 'a' * 40


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='weave-ledger-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.offline = self.root / 'gh.json'
        self.offline.write_text(json.dumps({URL: {'state': 'MERGED', 'mergeCommit': {'oid': SHA}}}))

    def jsonl(self, name, rows):
        path = self.root / name
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        return path

    def cli(self, *args, ok=True):
        result = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                                capture_output=True, text=True)
        if ok:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def build(self, rows, *args):
        findings = self.root / 'findings'
        findings.mkdir()
        self.jsonl('findings/rows.jsonl', rows)
        self.cli('--findings-dir', findings, '--out-dir', self.root / 'build', *args)
        return json.loads((self.root / 'build/ledger.json').read_text())

    def rescore(self, rows, landings=(), extra_rows=()):
        sources = [self.jsonl('rows.jsonl', rows)]
        if extra_rows:
            sources.append(self.jsonl('late.jsonl', extra_rows))
        landing_file = self.jsonl('landings.jsonl', landings)
        before = {p: p.read_bytes() for p in [*sources, landing_file, self.offline]}
        self.cli('rescore', '--rows', *sources, '--landings', landing_file,
                 '--out', self.root / 'score', '--offline', self.offline)
        for path, content in before.items():
            self.assertEqual(path.read_bytes(), content)
        self.assertEqual({p.name for p in (self.root / 'score').iterdir()},
                         {'CONVERGENCE.md', 'convergence.json'})
        return json.loads((self.root / 'score/convergence.json').read_text())

    def test_skill_edit_is_proposed_not_converged(self):
        doc = self.build([{'id': 'edit', 'title': 'Edit', 'disposition': 'SKILL-EDIT'}])
        self.assertEqual(doc['metrics']['converged'], 0)
        self.assertEqual(doc['metrics']['proposed'], 1)
        self.assertEqual(doc['metrics']['actionable'], 1)
        self.assertEqual(doc['metrics']['conversion_to_change'], 0)
        self.assertIn('2026-12-13', (self.root / 'build/ACTION-LEDGER.md').read_text())

    def test_proposals_and_unverified_merged_pr_stay_in_denominator(self):
        dispositions = ['PR-FILED', 'PR-FIX', 'SKILL-NEW', 'SKILL-EDIT', 'MERGED-PR']
        rows = [{'id': str(i), 'title': disp, 'disposition': disp}
                for i, disp in enumerate(dispositions)]
        doc = self.build(rows)
        self.assertEqual(doc['metrics']['proposed'], 5)
        self.assertEqual(doc['metrics']['actionable'], 5)
        self.assertEqual(doc['metrics']['converged'], 0)
        self.assertTrue(any(v[1] == '4' for v in doc['violations']))

    def test_merged_pr_matching_sha_lands(self):
        doc = self.rescore([{'id': 'a', 'disposition': 'PR-FIX', 'track': 'tools'}],
                           [{'id': 'a', 'landed': {'pr_url': URL, 'merge_sha': SHA}}])
        self.assertEqual(doc['counts'], {'landed': 1, 'rejected': 0, 'open': 0})
        self.assertEqual(doc['rows'][0]['state'], 'landed')

    def test_mismatched_sha_and_closed_pr_are_open_with_reasons(self):
        for answer, reason in [({'state': 'MERGED', 'mergeCommit': {'oid': 'b' * 40}}, 'SHA'),
                               ({'state': 'CLOSED', 'mergeCommit': None}, 'CLOSED')]:
            with self.subTest(answer=answer):
                self.offline.write_text(json.dumps({URL: answer}))
                doc = self.rescore([{'id': 'a', 'disposition': 'MERGED-PR'}],
                                   [{'id': 'a', 'landed': {'pr_url': URL, 'merge_sha': SHA}}])
                self.assertEqual(doc['rows'][0]['state'], 'open')
                self.assertIn(reason, doc['rows'][0]['reason'])
                self.assertIn(reason, (self.root / 'score/CONVERGENCE.md').read_text())

    def test_missing_offline_answer_fails_closed(self):
        self.offline.write_text('{}')
        doc = self.rescore([{'id': 'a', 'disposition': 'PR-FIX'}],
                           [{'id': 'a', 'landed': {'pr_url': URL, 'merge_sha': SHA}}])
        self.assertEqual(doc['rows'][0]['state'], 'open')
        self.assertIn('offline', doc['rows'][0]['reason'])

    def test_installed_receipt_must_exist_and_be_a_file(self):
        for proof in ['missing.md', '.']:
            doc = self.rescore([{'id': 'a', 'disposition': 'SKILL-EDIT'}],
                               [{'id': 'a', 'installed': {'artifact': 'skill',
                                'version_or_sha': SHA, 'proof': proof}}])
            self.assertEqual(doc['rows'][0]['state'], 'open')
            self.assertIn('proof', doc['rows'][0]['reason'])

    def test_installed_receipt_relative_to_landings_file(self):
        (self.root / 'receipt.md').write_text('Installed and checked.\n')
        doc = self.rescore([{'id': 'a', 'disposition': 'SKILL-EDIT'}],
                           [{'id': 'a', 'installed': {'artifact': 'skill',
                            'version_or_sha': SHA, 'proof': 'receipt.md'}}])
        self.assertEqual(doc['counts']['landed'], 1)

    def test_fable_final_disposition_wins(self):
        doc = self.rescore([{'id': 'a', 'disposition': 'KEEP',
                            'fable_final_disposition': 'PR-FIX'},
                           {'id': 'b', 'disposition': 'PR-FIX', 'fable_final_disposition': 'KEEP'}])
        self.assertEqual(doc['actionable'], 1)
        self.assertEqual(doc['rows'][0]['final_disposition'], 'PR-FIX')
        self.assertFalse(doc['rows'][1]['actionable'])

    def test_rejection_requires_reason_not_descriptive_detail(self):
        doc = self.rescore([{'id': 'a', 'disposition': 'REJECTED', 'detail': 'Original finding'},
                           {'id': 'b', 'disposition': 'PARKED', 'reason': 'Later'},
                           {'id': 'c', 'disposition': 'DUPLICATE'}],
                          [{'id': 'c', 'rejected': {'reason': 'Covered by b'}}])
        self.assertEqual(doc['counts'], {'landed': 0, 'rejected': 2, 'open': 1})
        self.assertIn('reason', doc['rows'][0]['reason'])

    def test_partition_and_owner_fallback(self):
        doc = self.rescore([{'id': 'a', 'disposition': 'SKILL-EDIT', 'track': 'skills'},
                           {'id': 'b', 'disposition': 'FOLLOW-UP', 'track': 'tools'},
                           {'id': 'c', 'disposition': 'REJECTED', 'reason': 'Unneeded'},
                           {'id': 'd', 'disposition': 'KEEP'}],
                          [{'id': 'a', 'owner': 'alice'}])
        self.assertEqual(doc['counts'], {'landed': 0, 'rejected': 1, 'open': 2})
        self.assertEqual(doc['actionable'], sum(doc['counts'].values()))
        self.assertEqual([r['id'] for r in doc['open_by_owner']['alice']], ['a'])
        self.assertEqual([r['id'] for r in doc['open_by_owner']['tools']], ['b'])
        self.assertEqual(len(doc['rows']), 4)

    def test_update_overrides_base_without_double_counting(self):
        doc = self.rescore([{'id': 'a', 'disposition': 'KEEP', 'track': 'old'},
                           {'id': 'b', 'disposition': 'PR-FIX'}],
                          extra_rows=[{'id': 'a-r3', 'base_row_id': 'a', 'update': True,
                                       'disposition': 'SKILL-EDIT', 'track': 'new'},
                                      {'id': 'b-r3', 'base_row_id': 'b', 'update': True,
                                       'fable_final_disposition': 'KEEP'}])
        self.assertEqual(len(doc['rows']), 2)
        self.assertEqual(doc['actionable'], 1)
        self.assertEqual(doc['updates_folded'], 2)
        self.assertEqual(doc['rows'][0]['id'], 'a')
        self.assertEqual(doc['rows'][0]['owner'], 'new')
        self.assertEqual(doc['rows'][0]['final_disposition'], 'SKILL-EDIT')

    def test_updates_can_precede_bases(self):
        doc = self.rescore([{'id': 'a-r3', 'base_row_id': 'a', 'update': True,
                            'disposition': 'KEEP'}, {'id': 'a', 'disposition': 'PR-FIX'}])
        self.assertEqual(doc['actionable'], 0)
        self.assertEqual(len(doc['rows']), 1)

    def test_orphan_update_is_input_error(self):
        source = self.jsonl('rows.jsonl', [{'id': 'a-r3', 'update': True, 'base_row_id': 'a'}])
        landings = self.jsonl('landings.jsonl', [])
        result = self.cli('rescore', '--rows', source, '--landings', landings,
                          '--out', self.root / 'score', '--offline', self.offline, ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('base', result.stderr)
        self.assertFalse((self.root / 'score').exists())

    def test_build_invalid_landing_is_open_and_reported(self):
        doc = self.build([{'id': 'a', 'title': 'Fix', 'disposition': 'MERGED-PR',
                           'landed': {'pr_url': URL, 'merge_sha': 'b' * 40}}],
                         '--offline', self.offline)
        self.assertEqual(doc['metrics']['open'], 1)
        self.assertEqual(doc['metrics']['converged'], 0)
        self.assertIn('SHA', (self.root / 'build/ACTION-LEDGER.md').read_text())
        result = self.cli('build', '--findings-dir', self.root / 'findings',
                          '--out-dir', self.root / 'build', '--offline', self.offline,
                          '--strict', ok=False)
        self.assertEqual(result.returncode, 2)

    def test_repeated_rows_flags_and_read_only_output_collision(self):
        first = self.jsonl('one.jsonl', [{'id': 'a', 'disposition': 'PR-FIX'}])
        second = self.jsonl('two.jsonl', [{'id': 'b', 'disposition': 'SKILL-EDIT'}])
        landings = self.jsonl('landings.jsonl', [])
        self.cli('rescore', '--rows', first, '--rows', second, '--landings', landings,
                 '--out', self.root / 'score', '--offline', self.offline)
        doc = json.loads((self.root / 'score/convergence.json').read_text())
        self.assertEqual(doc['actionable'], 2)
        collision = self.root / 'convergence.json'
        collision.write_text('{}')
        result = self.cli('rescore', '--rows', first, '--landings', landings,
                          '--out', self.root, '--offline', collision, ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('overwrite', result.stderr)
        self.assertEqual(collision.read_text(), '{}')

    def test_build_uses_verified_evidence_and_final_disposition(self):
        doc = self.build([{'id': 'a', 'title': 'Fix', 'disposition': 'SKILL-EDIT',
                           'landed': {'pr_url': URL, 'merge_sha': SHA}},
                          {'id': 'b', 'title': 'Keep', 'disposition': 'PR-FIX',
                           'fable_final_disposition': 'KEEP'}], '--offline', self.offline)
        self.assertEqual(doc['metrics']['converged'], 1)
        self.assertEqual(doc['metrics']['confirmations'], 1)
        self.assertEqual(doc['metrics']['actionable'], 1)


if __name__ == '__main__':
    unittest.main()
