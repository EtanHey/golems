"""Bounded synthetic R2 regressions; individual test names work on constrained Macs."""
from datetime import datetime, timezone, timedelta
import importlib.util
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def module(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS/(name+'.py'))
    result = importlib.util.module_from_spec(spec)
    sys.path.insert(0,str(SCRIPTS))
    try:
        spec.loader.exec_module(result)
    finally:
        sys.path.pop(0)
    return result


class R2(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.wd=Path(self.temp.name)

    def loop(self,*args):
        result=subprocess.run([sys.executable,'-B',str(SCRIPTS/'weave_loop.py'),*args,
                               '--workdir',str(self.wd)],capture_output=True,text=True,timeout=5)
        self.assertEqual(result.returncode,0,result.stderr)
        return json.loads((self.wd/'loop/state.json').read_text())

    def test_remining_reused_id_keeps_new_claim_novel(self):
        (self.wd/'batch-manifest.json').write_text(json.dumps(dict(batches=[dict(sessions=[dict(label='A')])])))
        self.loop('init')
        first=self.loop('next')['rounds'][-1]['items'][0]
        Path(first['out']).write_text(json.dumps(dict(id='A#1',title='First synthetic hook finding',
            followups=[dict(kind='regather',target='A',why='Re-mine session')]))+'\n')
        self.loop('ingest','--round','1')
        second=self.loop('next')['rounds'][-1]['items'][0]
        Path(second['out']).write_text(json.dumps(dict(id='A#1',title='Ratchet runner test flaked on timeout'))+'\n')
        state=self.loop('ingest','--round','2')
        self.assertEqual(state['rounds'][-1]['new_findings'],1)
        self.assertFalse(state['rounds'][-1]['dry'])
        self.assertEqual(state['dry_streak'],0)

    def test_runner_signals_leave_zero_workers_and_resume_once(self):
        # A FIFO is a readiness latch: signal only after both process ids exist.
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=sig):
                root=self.wd/str(sig);root.mkdir()
                ready=root/'ready';os.mkfifo(ready)
                read_fd=os.open(ready,os.O_RDONLY|os.O_NONBLOCK)
                self.addCleanup(os.close,read_fd)
                worker=root/'worker.py'
                worker.write_text('''import json,os,pathlib,signal,subprocess,sys,time
p=json.load(sys.stdin)
r=pathlib.Path(__file__).parent
with (r/'calls').open('a') as h: h.write('call\\n')
if not (r/'finish').exists():
 signal.signal(signal.SIGTERM,signal.SIG_IGN)
 child=subprocess.Popen([sys.executable,'-c','import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(30)'])
 with (r/'ready').open('w') as h: h.write(f'{os.getpid()} {child.pid}\\n')
 time.sleep(30)
print(json.dumps(dict(result=p['unit'],processed=1,total=1)))
''')
                (root/'units.json').write_text(json.dumps([dict(id='one')]))
                (root/'instructions').write_text('Synthetic work')
                (root/'usage.json').write_text(json.dumps(dict(observed_at=datetime.now(timezone.utc).isoformat(),
                    vendors=dict(codex=dict(stale=False,pct=10,resets_at='2027-01-01')))))
                argv=[sys.executable,'-B',str(SCRIPTS/'weave-run.py'),'run','--workdir',str(root/'run'),
                      '--units',str(root/'units.json'),'--instructions',str(root/'instructions'),
                      '--usage',str(root/'usage.json'),'--pool','codex','--unit-timeout','10']
                runner=subprocess.Popen(argv+['--worker',sys.executable,'-B',str(worker)],
                                        stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
                workers=[]
                try:
                    self.assertTrue(select.select([read_fd],[],[],5)[0],'workers never reached readiness latch')
                    workers=list(map(int,os.read(read_fd,1024).decode().split()))
                    os.killpg(runner.pid,sig)
                    try:
                        runner.communicate(timeout=1)
                    except subprocess.TimeoutExpired:
                        pass
                    def alive(pid):
                        try: os.kill(pid,0)
                        except ProcessLookupError: return False
                        # A zombie has exited and consumes no worker resources.
                        state=subprocess.run(['ps','-o','stat=','-p',str(pid)],capture_output=True,text=True).stdout.strip()
                        return bool(state) and not state.startswith('Z')
                    self.assertEqual(sum(alive(pid) for pid in workers),0,'orphaned paid workers survive runner exit')
                    self.assertFalse(list((root/'run/units').glob('*/done.json')))
                    (root/'finish').touch()
                    resumed=subprocess.run(argv+['--resume','--worker',sys.executable,'-B',str(worker)],
                                           capture_output=True,text=True,timeout=5)
                    self.assertEqual(resumed.returncode,0,resumed.stderr)
                    self.assertEqual((root/'calls').read_text().splitlines(),['call','call'])
                finally:
                    for pid in workers:
                        try: os.kill(pid,signal.SIGKILL)
                        except ProcessLookupError: pass
                    if runner.poll() is None:
                        os.killpg(runner.pid,signal.SIGKILL)
                    runner.communicate(timeout=5)

    def test_worker_registry_cleans_normal_return_and_exception(self):
        runner=module('batch_runner')
        for fails in (False, True):
            children=[]
            def work(_args,_wd,groups):
                child=groups.launch([sys.executable,'-u','-c',
                    'import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); print("ready",flush=True); time.sleep(30)'])
                children.append(child)
                self.assertEqual(child.stdout.readline().strip(),'ready')
                if fails: raise RuntimeError('synthetic failure')
                return 0
            args=type('Args',(),dict(workdir=str(self.wd)))()
            with mock.patch.object(runner,'execute_locked',side_effect=work):
                if fails:
                    with self.assertRaisesRegex(RuntimeError,'synthetic failure'): runner.execute(args)
                else:
                    self.assertEqual(runner.execute(args),0)
            for child in children:
                self.assertLess(child.wait(timeout=1),0)
                child.communicate()

    def test_timeout_term_exit_race_keeps_deadline_outcome(self):
        runner=module('batch_runner')
        state=dict(term=False,reaped=False,calls=0,sibling='running')
        class TermExitingWorker:
            pid=76543210
            returncode=None
            def communicate(self,*args,**kwargs):
                state['calls']+=1
                if state['calls']==1:
                    raise subprocess.TimeoutExpired('synthetic worker',kwargs.get('timeout'))
                return '', ''
            def poll(self):
                if state['term']:
                    state['reaped']=True
                    self.returncode=-signal.SIGTERM
                return self.returncode
            def wait(self):
                state['reaped']=True
                return -signal.SIGTERM
        def kill_group(_pid,sig):
            if sig==signal.SIGTERM:
                state['term']=True  # exits during grace while sibling completes
            elif not state['reaped']:
                raise PermissionError(1,'synthetic Darwin zombie-only group')
            else:
                raise ProcessLookupError(3,'owned leader was reaped; group gone')
        def sibling_finishes(_grace):
            state['sibling']='done'
        worker=TermExitingWorker()
        with mock.patch.object(runner.subprocess,'Popen',return_value=worker), \
             mock.patch.object(runner.os,'killpg',side_effect=kill_group), \
             mock.patch.object(runner.threading,'Event') as grace:
            grace.return_value.wait.side_effect=sibling_finishes
            outcome=runner.run_unit(self.wd,dict(id='deadline'),'synthetic',['worker'],
                                    'fingerprint',1,runner.WorkerGroups())
        self.assertEqual(outcome,'timeout')
        self.assertEqual(state['sibling'],'done')
        self.assertTrue(state['reaped'])
        self.assertFalse(list((self.wd/'units').glob('*/done.json')))

    def test_family_cap_refills_5000_unit_fanout(self):
        sampler=module('sample-slices')
        rows=[dict(unit_id=f'fan-{i}',session_id=f'child-{i}',parent_session_id='parent',era='unknown',mac='m4')
              for i in range(5000)]
        rows += [dict(unit_id=f'other-{i}',session_id=f'other-{i}',era='unknown',mac='m4') for i in range(1000)]
        result=sampler.sample(rows,[],.1,42)
        self.assertEqual(result['selected'],600)
        stratum=result['strata'][0]
        self.assertEqual(stratum['family_cap'],30)
        self.assertLessEqual(stratum['max_family_units'],30)
        self.assertEqual(sum(r.get('parent_session_id')=='parent' for r in result['sessions']),30)
        self.assertTrue(stratum['families_clipped'])
        capped=sampler.sample(rows,[],.1,42,max_per_family=2)
        self.assertEqual(capped['selected'],600)
        self.assertLessEqual(capped['strata'][0]['max_family_units'],2)
        self.assertEqual(capped,sampler.sample(rows,[],.1,42,max_per_family=2))

    def test_family_unit_parents_and_forced_centerpiece_policy(self):
        sampler=module('sample-slices')
        rows=[dict(unit_id='parent',session_id='native-parent',era='t3',mac='m1')]
        rows += [dict(unit_id=f'child-{i}',session_id='native-parent',parent_unit_id='parent',era='t3',mac='m1') for i in range(5)]
        sampled=sampler.sample(rows,['parent'],1,42)
        self.assertEqual(sampled['selected'],1)
        self.assertEqual(sampled['strata'][0]['shortfall'],5)
        with self.assertRaises(ValueError): sampler.sample(rows,['parent','child-0'],1,42)

    def test_raw_path_join_native_codex_id_and_other_mac_count(self):
        loop=module('weave_loop')
        uuid='12345678-1234-5678-9abc-123456789abc'
        native='87654321-1234-5678-9abc-123456789abc'
        stem='rollout-2026-12-01-'+native
        state=dict(sessions={'golems/'+uuid[:8]:dict(src='/synthetic/m1/claude.jsonl'),
                             'codex/'+stem:dict(src='/synthetic/m1/'+stem+'.jsonl')})
        index=self.wd/'index.jsonl'
        rows=[dict(unit_id=json.dumps(['m1',path]),session_id=sid,raw_path=path,text='ratchet runner')
              for sid,path in [(uuid,'/synthetic/m1/claude.jsonl'),(native,'/synthetic/m1/'+stem+'.jsonl')]]
        index.write_text(''.join(json.dumps(r)+'\n' for r in rows))
        self.assertEqual(set(loop.select_sessions(state,'ratchet runner',index,0,42)[0]),set(state['sessions']))
        self.assertEqual(state['index_join'],dict(matched=2,unmatched=0))
        for row in rows: row['raw_path']=row['raw_path'].replace('/m1/','/m4/')
        index.write_text(''.join(json.dumps(r)+'\n' for r in rows))
        self.assertEqual(loop.select_sessions(state,'ratchet runner',index,0,42)[0],['golems/'+uuid[:8]])
        self.assertEqual(state['index_join'],dict(matched=1,unmatched=1))

    def test_owner_token_skew_and_random_default_shuffle(self):
        loop=module('weave_loop')
        self.assertIn('owner',loop.tokens('owner corrections'))
        runner=module('batch_runner')
        runner.check_age(dict(observed_at=(datetime.now(timezone.utc)+timedelta(seconds=30)).isoformat()),{},1800)
        with self.assertRaises(ValueError):
            runner.check_age(dict(observed_at=(datetime.now(timezone.utc)+timedelta(seconds=90)).isoformat()),{},1800)
        scorer=module('team-score')
        with mock.patch.object(scorer.secrets,'randbits',return_value=12345):
            self.assertEqual(scorer.score({'a':[],'b':[]})[0]['adjudication_seed'],12345)


if __name__=='__main__':
    unittest.main()
