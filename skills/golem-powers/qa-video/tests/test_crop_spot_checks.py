"""Two crop spot-checks finalize a run: real finalize chain, crop.sh and inspected.sh.

Only `t3 thread show` is a stub on PATH; T3's state database, the media and
every qa-video script are real. No provider calls.
"""
import csv
import json
import os
from pathlib import Path
import subprocess

import pytest
from test_t3_read_receipt import FakeT3, PNG, SCRIPTS, fixture, record, t3_home

ROOT = SCRIPTS.parent


def tool_path():
    """PATH without version-manager shims: under a scratch HOME they download node and bun on every run."""
    return os.pathsep.join(folder for folder in os.environ['PATH'].split(os.pathsep)
                           if all((Path(folder)/tool).resolve().name == tool for tool in ('node', 'bun')))


class Run:
    """A gathered run with one before/after finding and full-size frames nobody opened yet."""

    def __init__(self, tmp_path):
        self.work = tmp_path.resolve()/'qa-video/run'
        self.work.mkdir(parents=True)
        record(self.work, fixture(self.work))  # One verified gatherer read.
        t3 = FakeT3(self.work)
        stub = tmp_path/'bin'
        stub.mkdir()
        for thread in ('child', 'parent'):
            (stub/f'{thread}.json').write_text(json.dumps(t3.thread(thread)))
        (stub/'t3').write_text(f'#!/bin/sh\nexec cat "{stub}/$3.json"\n')
        (stub/'t3').chmod(0o755)
        # A minimal allow-listed environment; never the parent's (CONTRIBUTING: Python tests).
        self.env = {'PATH': f'{stub}:{tool_path()}', 'HOME': str(tmp_path/'home'), 'LANG': 'C.UTF-8',
                    'TMPDIR': str(tmp_path), 'T3CODE_HOME': str(t3_home(self.work)), 'T3CODE_THREAD_ID': 'parent'}
        video = tmp_path/'synthetic.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc=size=160x90:rate=10', '-t', '31',
                        '-pix_fmt', 'yuv420p', str(video)], check=True, env=self.env)
        assert self.call('coverage.sh', video, self.work).returncode == 0
        self.frames = [self.work/f'frames/interval-{t}s.png' for t in (0, 30)]
        self.crops = [self.crop(frame, self.work/f'{side}.png')
                      for frame, side in zip(self.frames, ('before', 'after'))]

    def call(self, name, *args):
        return subprocess.run(['bash' if name.endswith('.sh') else 'python3', str(SCRIPTS/name), *map(str, args)],
                              capture_output=True, text=True, env=self.env)

    def crop(self, frame, out):
        result = self.call('crop.sh', frame, 10, 10, 40, 30, out)
        assert result.returncode == 0, result.stderr
        return out

    def spot(self, *images, why='spot: cited state'):
        for image in images:
            result = self.call('inspected.sh', self.work, image, why, 'F1')
            assert result.returncode == 0, result.stderr

    def opened(self):
        with (self.work/'inspected.tsv').open() as stream:
            return [row[1] for row in csv.reader(stream, delimiter='\t')]

    def finalize(self, cited, pts='30.000'):
        report = self.work/'qa-report.md'
        text = ('## Checklist\n- [x] F1 FAIL: the badge is gone after the click\n- [x] F2 PASS: the page loads\n'
                f'## Findings\nFINDING\tF1\titem-1\tmissing badge\t{cited}\t{pts}\tThe badge is absent after the click.\n')
        report.write_text(text)
        rows = self.call('fail-evidence.sh', self.work).stdout
        turn = [{'type': 'user', 'message': {'role': 'user', 'content': 'QA this recording'}},
                {'type': 'assistant', 'message': {'role': 'assistant', 'content': [
                    {'type': 'tool_use', 'id': 'w', 'name': 'Write', 'input': {'file_path': str(report), 'content': text}},
                    {'type': 'tool_use', 'id': 'e', 'name': 'Bash', 'input': {'command': 'fail-evidence.sh'}}]}},
                {'type': 'user', 'message': {'role': 'user', 'content': [
                    {'type': 'tool_result', 'tool_use_id': 'e', 'content': rows}]}},
                {'type': 'assistant', 'message': {'role': 'assistant', 'content': [
                    {'type': 'text', 'text': 'Verdict: FAIL. F1 FAIL, seen in the recording.'}]}}]
        session = self.work/'judge.jsonl'
        session.write_text('\n'.join(map(json.dumps, turn))+'\n')
        return self.call('default.sh', 'finalize', self.work, report, '--transcript', session)


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setenv('T3CODE_THREAD_ID', 'parent')
    monkeypatch.delenv('T3CODE_HOME', raising=False)
    return Run(tmp_path)


def test_two_crop_spot_checks_finalize_without_a_third_read(run):
    run.spot(*run.crops)
    result = run.finalize(run.crops[1])
    assert result.returncode == 0, result.stdout + result.stderr
    assert run.opened() == [str(c) for c in run.crops], 'the two crops are the only images the judge opened'


def test_two_full_size_spot_checks_finalize_with_the_documented_log_line(run):
    run.spot(*run.frames)
    result = run.finalize(run.frames[1])
    assert result.returncode == 0, result.stdout + result.stderr


def test_zero_spot_checks_cannot_finalize(run):
    assert run.finalize(run.crops[1]).returncode == 3
    result = run.finalize(run.frames[1])
    assert result.returncode == 3 and 'judge inspection missing' in result.stderr


def test_only_a_judge_log_line_on_the_cited_image_counts(run):
    run.spot(run.crops[1], why='gatherer: read it')
    assert 'judge inspection missing' in run.finalize(run.crops[1]).stderr
    run.spot(run.crops[1])
    # The crop was opened, its whole frame was not.
    result = run.finalize(run.frames[1])
    assert result.returncode == 3 and 'judge inspection missing' in result.stderr


def test_one_crop_cannot_finalize(run):
    run.spot(run.crops[1])
    result = run.finalize(run.crops[1])
    assert result.returncode == 3 and 'F1 needs two spot-checks' in result.stderr
    run.spot(run.crops[1])
    result = run.finalize(run.crops[1])
    assert result.returncode == 3 and 'F1 needs two spot-checks' in result.stderr, 'the same crop twice is one spot-check'


def test_the_same_crop_under_two_names_is_one_spot_check(run):
    run.spot(run.crops[1], run.crop(run.frames[1], run.work/'after-again.png'))
    result = run.finalize(run.crops[1])
    assert result.returncode == 3 and 'F1 needs two spot-checks' in result.stderr


@pytest.mark.parametrize('side', ['before', 'after'])
@pytest.mark.parametrize('column,value', [(3, 'F2'), (3, ''), (2, 'spot:'), (2, 'spot:  '), (2, 'judge:'),
                                          (0, 'bogus'), (0, '12.000'), (4, '0'*64)],
                         ids=['other-finding', 'no-finding', 'bare-spot', 'blank-spot', 'bare-judge',
                              'bogus-pts', 'wrong-pts', 'wrong-hash'])
def test_an_unrelated_or_malformed_row_is_not_a_spot_check(run, side, column, value):
    """Both rows are validated: the cited after and the uncited before."""
    run.spot(*run.crops)
    ledger = run.work/'inspected.tsv'
    rows = [line.split('\t') for line in ledger.read_text().splitlines()]
    rows[['before', 'after'].index(side)][column] = value
    ledger.write_text(''.join('\t'.join(row)+'\n' for row in rows))
    result = run.finalize(run.crops[1])
    reason = 'judge inspection missing' if side == 'after' else 'F1 needs two spot-checks'
    assert result.returncode == 3 and reason in result.stderr, result.stdout + result.stderr


def test_the_uncited_crop_must_lead_back_to_its_frame_too(run):
    run.spot(*run.crops)
    assert run.finalize(run.crops[1]).returncode == 0
    run.frames[0].write_bytes(PNG)
    result = run.finalize(run.crops[1])
    assert result.returncode == 3 and 'F1 needs two spot-checks' in result.stderr
    assert 'bytes changed' in result.stderr, 'the refusal says why the other spot-check did not count'


def test_a_crop_is_only_as_good_as_its_registered_frame(run):
    nested = run.work/'nested.png'
    assert run.call('crop.sh', run.crops[1], 0, 0, 20, 20, nested).returncode == 0
    run.spot(*run.crops, nested)
    assert run.finalize(nested).returncode == 0, 'a crop of a crop still leads to a full-size frame'
    assert 'PTS differs' in run.finalize(run.crops[1], pts='0.000').stderr

    ledger = run.work/'frames.tsv'
    rows = ledger.read_text()
    for broken, reason in ((f'\t{run.frames[0]}', 'PTS differs'), (f'\t{run.work}/unknown.png', 'registered'),
                           (f'\t{run.crops[1]}', 'full-size')):
        ledger.write_text('\n'.join(line.rsplit('\t', 1)[0]+broken if line.split('\t')[3] == str(run.crops[1]) else line
                                    for line in rows.splitlines())+'\n')
        result = run.finalize(run.crops[1])
        assert result.returncode == 3 and reason in result.stderr, result.stderr
    ledger.write_text(rows)

    run.frames[1].write_bytes(PNG)
    result = run.finalize(run.crops[1])
    assert result.returncode == 3 and 'bytes changed' in result.stderr


@pytest.mark.parametrize('kind', ['crop', 'spot'])
def test_mandatory_reads_still_need_a_judge_logged_full_size_frame(run, kind):
    """Named levels and negative claims sit outside the cap, so a spot-check never replaces them."""
    (run.work/'transcript.srt').write_text('1\n00:00:29,000 --> 00:00:30,000\nZoom is 125%.\n')
    image = run.crops[1] if kind == 'crop' else run.frames[1]
    run.spot(image, why='judge: zoom badge' if kind == 'crop' else 'spot: zoom badge')
    report = run.work/'levels.md'
    claim = f'GATHER_CLAIM\tb1\thidden\t{image}\t30.000\tconfirmed-hidden\n'
    level = f'LEVEL\t1:0\t{image}\t30.000\n'
    report.write_text(level)
    assert run.call('narration-evidence.py', 'check-levels', run.work, report).returncode == 3
    run.spot(run.frames[1], why='judge: zoom badge')
    level = level.replace(str(image), str(run.frames[1]))
    report.write_text(level)
    assert run.call('narration-evidence.py', 'check-levels', run.work, report).returncode == 0
    if kind == 'crop':
        report.write_text(level+claim)
        assert run.call('narration-evidence.py', 'check-levels', run.work, report).returncode == 3


def test_every_copy_of_the_cap_says_a_crop_counts():
    for name in ('SKILL.md', 'workflows/process.md', 'workflows/gems.md', 'references/narration-evidence.md',
                 'scripts/default.sh'):
        text = ' '.join((ROOT/name).read_text().split())
        assert 'a crop counts as one of the two' in text, name
        assert 'full-size before/after findings' not in text, name


def test_the_plan_and_skill_state_the_minimum_of_two(run):
    plan = run.call('default.sh', 'plan', run.work.parent.parent/'synthetic.mp4', run.work.parent/'planned')
    assert plan.returncode == 0, plan.stderr
    for text in (plan.stdout, (ROOT/'SKILL.md').read_text(), (ROOT/'workflows/process.md').read_text()):
        text = ' '.join(text.replace('*', '').split())
        assert 'Two is also the minimum: finalize refuses a finding without two different images logged' in text
