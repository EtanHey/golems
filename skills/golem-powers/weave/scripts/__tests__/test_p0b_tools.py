"""Synthetic real-CLI proofs: no account, network or model calls."""
import importlib.util
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from env_redact import RedactedEnv

SCRIPTS = Path(__file__).resolve().parents[1]


def module(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / (name + '.py'))
    obj = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec.loader.exec_module(obj)
    finally:
        sys.path.pop(0)
    return obj


class Tools(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.wd = Path(self.temp.name)

    def write(self, name, value):
        path = self.wd / name
        path.write_text(json.dumps(value))
        return path

    def cli(self, script, *args, rc=0, env=None):
        if env is not None:
            env = RedactedEnv(env)
        result = subprocess.run([sys.executable, '-B', str(SCRIPTS / script), *map(str, args)],
                                capture_output=True, text=True, env=env)
        self.assertEqual(result.returncode, rc, result.stdout + result.stderr)
        return result

    def usage(self, pct=12, stale=False):
        return self.write('usage.json', dict(observed_at=datetime.now(timezone.utc).isoformat(), vendors=dict(codex=dict(pct=pct, stale=stale,
                          resets_at='2027-01-01T00:00:00Z'))))

    def setup_runner(self, units):
        self.units = self.write('units.json', units)
        self.instructions = self.wd / 'instructions.md'
        self.instructions.write_text('Synthetic identical instructions')
        self.worker = self.wd / 'worker.py'
        self.worker.write_text('''import json, pathlib, sys
p=json.load(sys.stdin)
u=p['unit']
with pathlib.Path(__file__).with_name('calls.jsonl').open('a') as h: h.write(json.dumps(p)+'\\n')
if u.get('limit') and not pathlib.Path(__file__).with_name('healthy').exists(): sys.exit(75)
print(json.dumps(dict(result={'id':u['id']}, processed=1,total=2 if u.get('partial') else 1)))
''')
        self.usage()

    def run_units(self, *extra, rc=0):
        return self.cli('weave-run.py', 'run', '--workdir', self.wd / 'run', '--units', self.units,
                        '--instructions', self.instructions, '--pool', 'codex', '--usage', self.wd / 'usage.json',
                        *extra, '--worker', sys.executable, '-B', self.worker, rc=rc)

    def test_limit_drains_siblings_and_resume_skips_done(self):
        self.setup_runner([dict(id='healthy-a'), dict(id='limited', limit=True), dict(id='healthy-b')])
        self.run_units(rc=75)
        pause = json.loads((self.wd / 'run/pause.json').read_text())
        self.assertEqual(pause['pending'], ['limited'])
        self.assertEqual(pause['pool'], 'codex')
        self.assertEqual(len(list((self.wd / 'run/units').glob('*/done.json'))), 2)
        (self.wd / 'healthy').touch()
        self.run_units('--resume')
        calls = [json.loads(x) for x in (self.wd / 'calls.jsonl').read_text().splitlines()]
        self.assertEqual([x['unit']['id'] for x in calls].count('healthy-a'), 1)
        self.assertEqual([x['unit']['id'] for x in calls].count('healthy-b'), 1)
        self.assertEqual([x['unit']['id'] for x in calls].count('limited'), 2)
        self.assertEqual(len({x['instructions'] for x in calls}), 1)
        self.run_units('--resume')
        self.assertEqual(len((self.wd / 'calls.jsonl').read_text().splitlines()), 4)
        self.assertFalse((self.wd / 'run/pause.json').exists())
        self.assertEqual(json.loads((self.wd / 'run/batch.json').read_text()),
                         dict(processed=3, total=3, accepted=True))

    def test_stale_high_missing_and_unknown_usage_refuse_before_worker(self):
        for pct, stale in [(96, False), (12, True), (None, False), (12, None)]:
            with self.subTest(pct=pct, stale=stale):
                self.setup_runner([dict(id='a')])
                self.usage(pct, stale)
                extra = ['--resume'] if (self.wd / 'run/run.json').exists() else []
                self.run_units(*extra, rc=76)
                self.assertFalse((self.wd / 'calls.jsonl').exists())
        (self.wd / 'usage.json').unlink()
        self.run_units('--resume', rc=76)

    def test_each_wave_rechecks_usage(self):
        self.setup_runner([dict(id=str(i)) for i in range(9)])
        # All first-wave workers make the next reading stale; last unit must stay untouched.
        self.worker.write_text('''import json,pathlib,sys
p=json.load(sys.stdin)
pathlib.Path(__file__).with_name('usage.json').write_text('{}')
print(json.dumps(dict(result=p['unit'],processed=1,total=1)))
''')
        self.run_units('--size', 8, rc=76)
        self.assertEqual(json.loads((self.wd / 'run/pause.json').read_text())['pending'], ['8'])

    def test_partial_denominator_never_done_and_changed_run_refused(self):
        self.setup_runner([dict(id='a', partial=True)])
        self.run_units(rc=1)
        self.assertEqual(list((self.wd / 'run/units').glob('*/done.json')), [])
        self.instructions.write_text('changed')
        self.run_units('--resume', rc=2)

    def test_corrupt_receipt_requires_redo(self):
        self.setup_runner([dict(id='a')])
        self.run_units()
        next((self.wd / 'run/units').glob('*/result.json')).write_text('{}')
        self.run_units('--resume')
        self.assertEqual(len((self.wd / 'calls.jsonl').read_text().splitlines()), 2)

    def test_preverify_real_cli_quote_range_timestamp_and_cached_pr(self):
        source = self.wd / 'source.jsonl'
        source.write_text('2026-01-01 synthetic quote\nsecond record\n')
        rows = [dict(id='ok', claim='synthetic', quote='synthetic quote', source_path=str(source),
                     line_start=1, line_end=1, ts='2026-01-01'),
                dict(id='missing', quote='not present', source_path=str(source),line_start=1,line_end=1),
                dict(id='range', quote='synthetic', source_path=str(source),line_start=3,line_end=4),
                dict(id='timestamp', quote='second record', source_path=str(source),line_start=2,line_end=2,ts='2026-01-01')]
        findings = self.wd / 'findings.jsonl'
        findings.write_text(''.join(json.dumps(r)+'\n' for r in rows))
        self.cli('pre-verify.py', findings, '--out', self.wd / 'verdicts.jsonl', rc=1)
        verdicts = [json.loads(r)['verdict'] for r in (self.wd / 'verdicts.jsonl').read_text().splitlines()]
        self.assertEqual(verdicts, ['QUOTE_OK', 'QUOTE_MISSING', 'RANGE_INVALID', 'QUOTE_MISSING'])
        verify = module('pre-verify').verify
        row = dict(rows[0], pr=dict(url='https://example.test/pr/1', state='MERGED'))
        self.assertEqual(verify(row, self.wd, lambda _: dict(state='OPEN', mergedAt=None))['verdict'], 'PR_MISMATCH')
        self.assertEqual(verify(row, self.wd, lambda _: None)['verdict'], 'UNCHECKED')

    def test_preverify_gh_cache_and_expected_pr_state(self):
        source = self.wd/'source.txt'
        source.write_text('synthetic quote\n')
        ref = 'https://example.test/repo/pull/1'
        findings = self.wd/'findings.jsonl'
        row = dict(id='one', quote='synthetic', source_path=str(source), line_start=1, line_end=1,
                   pr=dict(url=ref, state='MERGED'))
        findings.write_text(json.dumps(row)+'\n'+json.dumps(dict(row,id='two'))+'\n')
        bindir = self.wd/'bin'
        bindir.mkdir()
        gh = bindir/'gh'
        gh.write_text('#!'+sys.executable+'\nimport json,pathlib,sys\n'
                      "p=pathlib.Path(__file__).with_name('calls')\n"
                      "with p.open('a') as h: h.write('call\\n')\n"
                      "assert sys.argv[1:] == ['pr','view','https://example.test/repo/pull/1','--json','state,mergedAt']\n"
                      "print(json.dumps(dict(state='OPEN',mergedAt=None)))\n")
        gh.chmod(0o700)
        test_env = RedactedEnv(dict(os.environ, PATH=str(bindir)+os.pathsep+os.environ.get('PATH','')))
        for _ in range(2):
            self.cli('pre-verify.py', findings, '--out', self.wd/'verdicts.jsonl',
                     '--pr-cache', self.wd/'pr-cache.json', rc=1, env=test_env)
        self.assertEqual((bindir/'calls').read_text().splitlines(), ['call'])
        verdicts = [json.loads(x)['verdict'] for x in (self.wd/'verdicts.jsonl').read_text().splitlines()]
        self.assertEqual(verdicts, ['PR_MISMATCH','PR_MISMATCH'])

    def test_account_and_mult_window_telemetry_fail_closed(self):
        runner = module('batch_runner')
        self.write('usage.json', dict(generated_at=datetime.now(timezone.utc).isoformat(),stale=False,accounts=[dict(id='synthetic', disabled=False,
            five_hour=dict(used_pct=10,resets_at='2027-01-01'),weekly=dict(used_pct=96,resets_at='2027-01-02'))]))
        reading = runner.pool_reading(self.wd/'usage.json','claude:synthetic',95)
        self.assertTrue(reading['refused'])
        self.assertEqual(reading['resets_at'],'2027-01-02')
        self.write('usage.json', dict(observed_at=datetime.now(timezone.utc).isoformat(),vendors=dict(codex=dict(stale=False,pct=10,resets_at='2027-01-01',
            windows=[dict(pct=96,resets_at='2027-01-02')]))))
        self.assertTrue(runner.pool_reading(self.wd/'usage.json','codex',95)['refused'])

    def test_real_account_label_absent_window_and_freshness(self):
        self.setup_runner([dict(id='a')])
        reading = dict(generated_at=datetime.now(timezone.utc).isoformat(),stale=False,accounts=[dict(
            label='synthetic-label',active=True,status='ready',disabled=False,stale=False,
            observed_at=datetime.now(timezone.utc).isoformat(),
            five_hour=dict(used_pct=None,resets_at=None,absent=True),
            weekly=dict(used_pct=12,resets_at='2027-01-02'))])
        self.write('usage.json',reading)
        self.run_units('--pool','claude:synthetic-label')
        reading['accounts'][0]['stale']=True
        runner=module('batch_runner')
        self.write('usage.json',reading)
        with self.assertRaises(ValueError): runner.pool_reading(self.wd/'usage.json','claude:synthetic-label',95)
        reading['accounts'][0]['stale']=False
        reading['accounts'][0]['observed_at']=(datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()
        self.write('usage.json',reading)
        with self.assertRaises(ValueError): runner.pool_reading(self.wd/'usage.json','claude:synthetic-label',95)

    def test_old_timestamp_refuses_even_with_fresh_flag(self):
        self.setup_runner([dict(id='a')])
        reading=json.loads((self.wd/'usage.json').read_text())
        reading['observed_at']=(datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()
        self.write('usage.json',reading)
        self.run_units(rc=76)
        self.assertFalse((self.wd/'calls.jsonl').exists())
        self.run_units('--resume','--max-age',7200)

    def test_unit_timeout_finishes_sibling_and_releases_lock(self):
        self.setup_runner([dict(id='hang'),dict(id='healthy')])
        self.worker.write_text("import json,pathlib,subprocess,sys,time\np=json.load(sys.stdin)\nif p['unit']['id']=='hang' and not pathlib.Path(__file__).with_name('healthy').exists():\n subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'])\n time.sleep(60)\nprint(json.dumps(dict(result=p['unit'],processed=1,total=1)))\n")
        self.run_units('--unit-timeout',.5,rc=1)
        self.assertEqual(len(list((self.wd/'run/units').glob('*/done.json'))),1)
        batch=json.loads((self.wd/'run/batch.json').read_text())
        self.assertIn('timeout',batch['outcomes'])
        (self.wd/'healthy').touch()
        self.run_units('--resume','--unit-timeout',2)

    def test_preverify_decoded_jsonl_quotes_are_verbatim(self):
        source=self.wd/'source.jsonl'
        value='Synthetic "quote" with \\path\nand another line'
        source.write_text(json.dumps(dict(message=dict(content=value)))+'\n'+json.dumps(dict(text='other'))+'\n')
        findings=self.wd/'findings.jsonl'
        row=dict(id='escaped',quote=value,source_path=str(source),line_start=1,line_end=1)
        findings.write_text(json.dumps(row)+'\n')
        self.cli('pre-verify.py',findings,'--out',self.wd/'verdict.jsonl')
        self.assertEqual(json.loads((self.wd/'verdict.jsonl').read_text())['verdict'],'QUOTE_OK')
        row.update(line_start=2,line_end=2)
        findings.write_text(json.dumps(row)+'\n')
        self.cli('pre-verify.py',findings,'--out',self.wd/'verdict.jsonl',rc=1)

    def test_sample_accepts_repeated_native_session_ids_with_unit_ids(self):
        sampler=module('sample-slices')
        rows=[dict(session_id='same-native',unit_id=f'unit-{i}',era='t3',mac='m4') for i in range(3)]
        result=sampler.sample(rows,['unit-2'],1,42,max_per_family=3)
        self.assertEqual(result['selected'],3)
        self.assertEqual({r['unit_id'] for r in result['sessions']},{'unit-0','unit-1','unit-2'})

    def test_sample_cli_is_deterministic_stratified_and_blind(self):
        rows = [dict(session_id=f'{era}-{mac}-{i}', mac=mac, era=era, harness='synthetic', path=f'/synthetic/{i}',
                     bytes=10, started_at='2026-01-01', owner_turns=1, is_subagent=False)
                for era in ['old', 'new'] for mac in ['m1', 'm4'] for i in range(20)]
        inventory = self.wd / 'inventory.jsonl'
        inventory.write_text(''.join(json.dumps(r)+'\n' for r in rows))
        center = self.write('centerpieces.json', ['new-m1-19'])
        teams = self.write('teams.json', dict(first='synthetic reader A', second='synthetic reader B'))
        questions = self.wd / 'questions.md'
        questions.write_text('Find synthetic evidence.')
        for name in ['one', 'two']:
            self.cli('sample-slices.py', inventory, '--seed', 42, '--teams', teams, '--questions', questions,
                     '--centerpieces', center, '--out', self.wd/name, '--lead-dir', self.wd/(name+'-lead'))
        a = json.loads((self.wd/'one-lead/slices.json').read_text())
        self.assertEqual(a, json.loads((self.wd/'two-lead/slices.json').read_text()))
        self.assertEqual(a['selected'], 8)
        self.assertEqual(len(a['strata']), 4)
        self.assertTrue(all(s['selected'] == 2 for s in a['strata']))
        self.assertIn('new-m1-19', [r['session_id'] for r in a['sessions']])
        codes = list(json.loads((self.wd/'one-lead/codes.json').read_text()))
        other_codes = list(json.loads((self.wd/'two-lead/codes.json').read_text()))
        self.assertTrue(set(codes).isdisjoint(other_codes))
        for code in codes:
            for file in (self.wd/'one'/code).iterdir():
                self.assertEqual(file.read_text(), (self.wd/'two'/other_codes[0]/file.name).read_text())
                if file.name == 'slices.json':
                    self.assertNotIn('seed', json.loads(file.read_text()))
                for other in codes:
                    self.assertNotIn(other, file.read_text())
                self.assertNotIn('synthetic reader', file.read_text())

    def test_adjudication_shuffle_is_seeded_and_keeps_all_evidence(self):
        scorer=module('team-score')
        teams={code:[dict(claim=f'finding-{i}',source_path=f'/synthetic/{i}',line_start=1,line_end=1)
                    for i in indexes] for code,indexes in [('code-a',range(4)),('code-b',range(4,8))]}
        first,blind=scorer.score(teams,42)
        second,again=scorer.score(teams,42)
        self.assertEqual(blind,again)
        self.assertNotEqual([r['claim'] for r in blind],[f'finding-{i}' for i in range(8)])
        self.assertEqual(first['adjudication_seed'],42)
        self.assertNotIn('code-a',json.dumps(blind))

    def test_team_score_cli_overlap_unique_and_metrics(self):
        # Team names keep a hyphen: a random temp folder name never has one, so it cannot contain a team name.
        teams = self.wd / 'teams'
        teams.mkdir()
        common = dict(claim='shared', quote='synthetic', source_path=str(self.wd/'source'),line_start=10,line_end=12)
        for name, rows in [('team-abc', [dict(common, id='team-abc-1'), dict(common, id='team-abc-2',claim='unique', line_start=30,line_end=30), dict(common,id='team-abc-3',claim='supporting unique',line_start=30,line_end=31)]),
                           ('team-xyz', [dict(common,id='team-xyz-1',source_path='../../source',line_start=12,line_end=14)])]:
            folder = teams/name
            folder.mkdir()
            (folder/'findings.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in rows))
            (folder/'metrics.json').write_text(json.dumps(dict(before='before.json',after='after.json', pool='codex',
                started_at='2026-01-01T00:00:00Z', ended_at='2026-01-01T00:01:00Z')))
            for filename, pct in [('before.json', 10), ('after.json', 13)]:
                (folder/filename).write_text(json.dumps(dict(vendors=dict(codex=dict(pct=pct, stale=False, resets_at='2027-01-01')))))
        self.cli('team-score.py', '--teams-dir', teams, '--out', self.wd/'score', '--seed', 0)
        result = json.loads((self.wd/'score/scores.json').read_text())
        self.assertEqual([r['classification'] for r in result['findings']], ['found-by-all','found-by-one-team-only'])
        self.assertEqual(result['teams']['team-abc']['unique_count'], 1)
        self.assertEqual(result['teams']['team-xyz']['cost_pct'], 3)
        self.assertEqual(result['teams']['team-xyz']['wall_seconds'], 60)
        blind = (self.wd/'score/adjudicate.jsonl').read_text()
        self.assertNotIn('team-abc', blind)
        self.assertNotIn('team-xyz', blind)
        self.assertEqual(len(blind.splitlines()), 1)
        self.assertEqual(len(json.loads(blind)['evidence']),2)
        self.assertEqual(result['adjudication_seed'],0)


if __name__ == '__main__':
    unittest.main()
