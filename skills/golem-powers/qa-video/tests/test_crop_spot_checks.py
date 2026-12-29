"""Judge spot-checks through the real `default.sh finalize`, on synthetic media only.

Everything finalize runs is the production script: receipts, mandatory reads,
narration evidence and qa-verdict-gate. Only the `t3` command is a stub, which
prints the synthetic thread built by the receipt tests.
"""
import csv
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest
import test_t3_read_receipt as t3
from test_t3_read_receipt import trusted_parent  # noqa: F401 (autouse: synthetic T3 parent and home)

S = Path(__file__).resolve().parents[1]/'scripts'
spec = importlib.util.spec_from_file_location('provenance', S/'provenance.py')
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)
SEEN = 'Judge sees the grid drawn over the label.'


@pytest.mark.parametrize('level', ['wrapper', 'result', 'decoded', 'image'])
@pytest.mark.parametrize('failure', [{'is_error': True}, {'success': False}])
def test_wrapped_read_failure(tmp_path, level, failure):
    module = importlib.util.spec_from_file_location('must_read', S/'must-read.py')
    reader = importlib.util.module_from_spec(module)
    module.loader.exec_module(reader)
    frame = str((tmp_path/'crop.png').resolve())
    call = dict(type='function_call', name='view_image', call_id='a', arguments={'path': frame})
    image = dict(type='input_image')
    decoded = dict(content=[image])
    result = dict(type='function_call_output', call_id='a')
    wrapper = dict(payload=result)
    session = tmp_path/'judge.jsonl'
    for flags in ({}, failure):
        dict(wrapper=wrapper, result=result, decoded=decoded, image=image)[level].update(flags)
        result['output'] = json.dumps(decoded)
        session.write_text(json.dumps(call)+'\n'+json.dumps(wrapper))
        assert reader.image_reads(session, successful=True) == (set() if flags else {frame})


class Run:
    """One finished QA run: gathered reads are verified, two full-size frames are recorded."""

    def __init__(self, tmp_path):
        self.work = tmp_path/'qa-video'/'run'
        self.work.mkdir(parents=True)
        t3.record(self.work, t3.fixture(self.work))
        stub = tmp_path/'bin'/'t3'
        stub.parent.mkdir()
        stub.write_text('#!/usr/bin/env python3\nimport json, sys\n'
                        f'print(json.dumps(json.load(open({str(self.work/"t3.json")!r}))["threads"][sys.argv[3]]))\n')
        stub.chmod(0o755)
        self.env = {name: os.environ[name] for name in ('HOME', 'TMPDIR') if name in os.environ}
        self.env.update(PATH=f'{stub.parent}{os.pathsep}{os.environ["PATH"]}', T3CODE_THREAD_ID='parent',
                        T3CODE_HOME=str(t3.t3_home(self.work)))
        self.video = tmp_path/'synthetic.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc=size=160x90:rate=10', '-t', '5',
                        '-pix_fmt', 'yuv420p', str(self.video)], check=True, env=self.env)
        self.frames = []
        for pts in (1, 3):
            frame = self.work/f'full-{pts}.png'
            subprocess.run(['ffmpeg', '-v', 'error', '-ss', str(pts), '-i', str(self.video), '-frames:v', '1',
                            str(frame)], check=True, env=self.env)
            p.record(self.work, [(frame, pts, 'refine', '', '', '')])
            self.frames.append(frame)
        self.reads, self.rows = [], []

    def call(self, name, *args):
        return subprocess.run(['bash' if name.endswith('.sh') else 'python3', str(S/name), *map(str, args)],
                              capture_output=True, text=True, env=self.env)

    def ok(self, name, *args):
        result = self.call(name, *args)
        assert result.returncode == 0, result.stderr
        return result

    def crop(self, frame, size=40):
        out = frame.with_name(frame.stem+'-crop.png')
        self.ok('crop.sh', frame, 5, 5, size, size, out)
        return out

    def log(self, image, why='spot: before', finding='F4'):
        """Only the ledger row: what a gatherer or a script could write without the judge opening it."""
        self.ok('inspected.sh', self.work, image, why, finding)

    def read(self, image, why='spot: before', finding='F4'):
        self.reads.append((image, 'image'))
        self.log(image, why, finding)

    def finalize(self, cited, pts='3.000'):
        """Report F4 as FAIL citing one image, then finalize with this run's judge session."""
        report = self.work/'qa-report.md'
        report.write_text('\n'.join(['# QA report', '- [x] Open the panel', '- [x] Show the grid', 'F4 FAIL',
                                     *self.rows, '## Findings',
                                     f'FINDING\tF4\titem-1\tgrid\t{cited}\t{pts}\t{SEEN}'])+'\n')

        ids = iter(range(1000))

        def use(name, **args):
            call = f'call-{next(ids)}'
            return call, {'type': 'assistant', 'message': {'role': 'assistant', 'content': [
                {'type': 'tool_use', 'id': call, 'name': name, 'input': args}]}}

        def result(call, text, error=False):
            return {'type': 'user', 'message': {'role': 'user', 'content': [
                {'type': 'tool_result', 'tool_use_id': call, 'is_error': error, 'content': text}]}}

        def tool(name, text, error=False, **args):
            call, line = use(name, **args)
            return [line, result(call, text, error)]
        def codex(image, output):
            """A Codex view_image call: its item id differs from the call_id its output is keyed by."""
            call = f'call-{next(ids)}'
            return [{'type': 'response_item', 'payload': {
                        'type': 'function_call', 'name': 'view_image', 'id': f'fc-{call}', 'call_id': call,
                        'arguments': json.dumps({'path': str(image)})}},
                    {'type': 'response_item', 'payload': {
                        'type': 'function_call_output', 'call_id': call, 'output': output}}]
        picture = {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': ''}}
        results = {'image': ([picture], False),
                   'error': ('could not read the file', True),
                   'removed': ([{'type': 'text', 'text': '[media removed: request limit]'}], False)}
        lines = [{'type': 'user', 'message': {'role': 'user', 'content': 'QA the recorded screen.'}}]
        for image, outcome in self.reads:
            if outcome == 'codex-image':
                lines += codex(image, [{'type': 'input_image', 'image_url': 'data:image/png;base64,'}])
            elif outcome == 'codex-missing':
                lines += codex(image, [{'type': 'input_text', 'text': 'unable to locate image'}])
            else:
                content, error = results[outcome]
                lines += tool('Read', content, error, file_path=str(image))
        lines += [*tool('Write', 'written', file_path=str(report), content=report.read_text()),
                  *tool('Bash', self.call('fail-evidence.sh', self.work).stdout, command='fail-evidence.sh'),
                  {'type': 'assistant', 'message': {'role': 'assistant', 'content': [
                      {'type': 'text', 'text': 'F4 FAIL: the grid covers the label.\nVerdict: FAIL'}]}}]
        session = self.work/'judge.jsonl'
        session.write_text('\n'.join(map(json.dumps, lines))+'\n')
        return self.call('default.sh', 'finalize', self.work, report, '--transcript', session)


@pytest.fixture
def run(tmp_path):
    return Run(tmp_path)


def passed(result):
    assert result.returncode == 0, result.stderr+result.stdout
    assert 'qa-verdict-gate PASS' in result.stdout and 'verdict: FAIL' in result.stdout


def refused(result, reason):
    assert result.returncode == 3 and reason in result.stderr, (result.returncode, result.stderr)


@pytest.mark.parametrize('cropped', [(True, True), (True, False), (False, True), (False, False)],
                         ids=['two-crops', 'crop-then-full', 'full-then-crop', 'two-full'])
def test_two_spot_checks_finalize_without_a_third_read(run, cropped):
    before, after = (run.crop(f) if c else f for f, c in zip(run.frames, cropped))
    run.read(before)
    run.read(after, 'spot: after')
    passed(run.finalize(after))
    assert run.reads == [(before, 'image'), (after, 'image')]
    assert len((run.work/'inspected.tsv').read_text().splitlines()) == 2


@pytest.mark.parametrize('cropped', [True, False], ids=['crop', 'full'])
def test_judge_label_needs_no_spot_label(run, cropped):
    image = run.crop(run.frames[1]) if cropped else run.frames[1]
    run.read(image, 'judge: after')
    passed(run.finalize(image))


def test_judge_crop_without_a_finding_id_counts(run):
    """The before spot-check carries F4 for the verdict gate; the cited after crop has no id."""
    crop = run.crop(run.frames[1])
    run.read(run.frames[0])
    run.read(crop, 'judge: after', '')
    passed(run.finalize(crop))


def test_crop_sh_refuses_a_swapped_frame_and_records_nothing(run):
    real = run.frames[1].read_bytes()
    run.frames[1].write_bytes(run.frames[0].read_bytes())
    before = (run.work/'frames.tsv').read_text()
    result = run.call('crop.sh', run.frames[1], 5, 5, 40, 40, run.work/'swapped-crop.png')
    assert result.returncode != 0 and 'frame digest differs' in result.stderr, result.stderr
    run.frames[1].write_bytes(real)
    assert (run.work/'frames.tsv').read_text() == before
    assert not (run.work/'swapped-crop.png').exists()


def test_crop_sh_cuts_the_checked_bytes_even_if_the_file_is_swapped_and_restored(run):
    """An ffmpeg wrapper swaps in the 1s frame for the cut and puts the 3s frame back afterwards."""
    bin_dir = run.work.parent/'swap-bin'
    bin_dir.mkdir()
    real = bin_dir/'real.png'
    real.write_bytes(run.frames[1].read_bytes())
    ffmpeg = shutil.which('ffmpeg')
    (bin_dir/'ffmpeg').write_text(f'#!/bin/sh\ncp {str(run.frames[0])!r} {str(run.frames[1])!r}\n'
                                  f'{ffmpeg!r} "$@"\nstatus=$?\ncp {str(real)!r} {str(run.frames[1])!r}\n'
                                  'exit $status\n')
    (bin_dir/'ffmpeg').chmod(0o755)
    env = {**run.env, 'PATH': f'{bin_dir}{os.pathsep}{run.env["PATH"]}'}
    crop = run.work/'swapped-crop.png'
    result = subprocess.run(['bash', str(S/'crop.sh'), str(run.frames[1]), '0', '0', '160', '90', str(crop)],
                            capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stderr
    assert run.frames[1].read_bytes() == real.read_bytes()

    def cut(frame, out):
        subprocess.run([ffmpeg, '-v', 'error', '-i', str(frame), '-vf', 'crop=160:90:0:0:exact=1',
                        '-frames:v', '1', str(out)], check=True, env=run.env)
        return out.read_bytes()
    assert crop.read_bytes() == cut(real, bin_dir/'from-3s.png')
    assert crop.read_bytes() != cut(run.frames[0], bin_dir/'from-1s.png')


def test_a_codex_view_image_paired_by_call_id_counts(run):
    crop = run.crop(run.frames[1])
    run.log(crop)
    run.reads.append((crop, 'codex-image'))
    passed(run.finalize(crop))


def test_an_over_cap_read_stays_logged_and_does_not_void_the_run(run):
    """The cap is the judge's budget. The ledger is append-only, so finalize reports reads, never counts them."""
    for image in (*run.frames, run.crop(run.frames[1])):
        run.read(image, 'judge: look')
    passed(run.finalize(run.frames[1]))
    assert 'inspected=3 ' in run.ok('coverage-count.sh', run.work).stdout


def test_crop_of_a_crop_is_still_a_crop_of_the_frame(run):
    inner = run.crop(run.crop(run.frames[1]), size=20)
    run.read(inner)
    passed(run.finalize(inner))


def hand_row(run, parent, pts=3):
    """A crop row written into the ledger by hand, naming `parent`."""
    image = run.work/'hand-row.png'
    image.write_bytes(b'not cut from a recorded frame')
    p.record(run.work, [(image, pts, 'crop', '', '', parent)])
    run.read(image)
    return image


def sheet(run):
    """A contact sheet recorded at the cited time with a bare sheet name, as dense extraction does."""
    image = (run.work/'sheet_001.png').resolve()
    image.write_bytes(run.frames[1].read_bytes())
    p.record(run.work, [(image, 3, 'refine', image.name, '', '')])
    return image


def cited_sheet(run):
    image = sheet(run)
    run.read(image)
    return image


def crop_of_sheet(run):
    crop = run.crop(sheet(run))
    run.read(crop)
    return crop


def unread(run):
    return run.crop(run.frames[1])


def read_for(why, finding):
    def case(run):
        crop = run.crop(run.frames[1])
        run.read(crop, why, finding)
        return crop
    return case


def never_opened(cropped):
    def case(run):
        image = run.crop(run.frames[1]) if cropped else run.frames[1]
        run.log(image)
        return image
    return case


def opened_another_image(run):
    crop = run.crop(run.frames[1])
    run.log(crop)
    run.reads.append((run.frames[0], 'image'))
    return crop


def read_came_back(outcome):
    """The crop is logged and Read, but the result is `outcome` instead of an image."""
    def case(run):
        crop = run.crop(run.frames[1])
        run.log(crop)
        run.reads.append((crop, outcome))
        return crop
    return case


def changed(which):
    def case(run):
        crop = run.crop(run.frames[1])
        run.read(crop)
        (crop if which == 'crop' else run.frames[1]).write_bytes(b'changed after the read')
        return crop
    return case


@pytest.mark.parametrize('case,reason', [
    (unread, 'judge inspection missing'),
    (read_for('spot: after', 'F5'), 'judge inspection missing'),
    (read_for('judge: after', 'F5'), 'judge inspection missing'),
    (read_for('reader: after', 'F4'), 'judge inspection missing'),
    (never_opened(True), 'lacks a successful Read'),
    (never_opened(False), 'lacks a successful Read'),
    (opened_another_image, 'lacks a successful Read'),
    (read_came_back('error'), 'lacks a successful Read'),
    (read_came_back('removed'), 'lacks a successful Read'),
    (read_came_back('codex-missing'), 'lacks a successful Read'),
    (changed('crop'), 'cited frame bytes changed'),
    (changed('parent'), 'crop must be cut from'),
    (crop_of_sheet, 'crop must be cut from'),
    (cited_sheet, 'registered full-size judge frame required'),
    (lambda run: hand_row(run, ''), 'crop must be cut from'),
    (lambda run: hand_row(run, str(run.work/'never-recorded.png')), 'crop must be cut from'),
    (lambda run: hand_row(run, str(run.work/'hand-row.png')), 'crop must be cut from'),
    (lambda run: hand_row(run, str(run.frames[0])), 'crop must be cut from'),
], ids=['never-read', 'spot-for-another-finding', 'judge-label-for-another-finding', 'read-by-a-gatherer',
        'crop-logged-never-opened', 'frame-spot-logged-never-opened', 'opened-another-image-only', 'read-failed',
        'read-media-removed', 'codex-read-without-image',
        'crop-changed', 'parent-changed', 'crop-of-a-sheet', 'sheet-cited-directly',
        'hand-row-without-parent', 'hand-row-unrecorded-parent', 'hand-row-own-parent',
        'hand-row-parent-at-another-time'])
def test_bad_crop_evidence_is_refused(run, case, reason):
    refused(run.finalize(case(run)), reason)


def test_crops_never_replace_the_mandatory_pointer_read(run):
    (run.work/'transcript.srt').write_text('1\n00:00:01,000 --> 00:00:02,000\nMy cursor is over the grid.\n')
    run.ok('must-read.py', 'plan', run.work)
    run.ok('must-read.py', 'extract', run.video, run.work)
    run.ok('narration-evidence.py', 'plan', run.work)
    with (run.work/'must-read-frames.tsv').open() as stream:
        [cue] = csv.DictReader(stream, delimiter='\t')
    pointer = Path(cue['frame'])
    target = run.crop(pointer)
    run.rows = ['\t'.join(['MUST_READ', cue['srt_index'], str(pointer), cue['pts_s'], SEEN, str(target)])]
    before, after = map(run.crop, run.frames)
    run.read(before)
    run.read(after, 'spot: after')
    refused(run.finalize(after), 'judge must open registered cue frame')
    # A spot-check label on the pointer frame is not the mandatory read either.
    run.read(pointer)
    refused(run.finalize(after), 'judge must open registered cue frame')
    run.read(pointer, 'judge: pointer grid', cue['srt_index'])
    run.read(target, 'judge: reference grid', cue['srt_index'])
    run.ok('narration-evidence.py', 'reference', run.work, 'item-1', target)
    passed(run.finalize(after))


@pytest.mark.parametrize('row', ['LEVEL\t1:0\t{0}\t3.000',
                                 'GATHER_CLAIM\tb4\thidden\t{0}\t3.000\tconfirmed-hidden'], ids=['level', 'claim'])
def test_named_values_and_negative_claims_still_need_a_full_frame(run, row):
    if row.startswith('LEVEL'):
        (run.work/'transcript.srt').write_text('1\n00:00:02,000 --> 00:00:03,000\nZoom is 125%.\n')
    report = run.work/'levels.md'
    crop = run.crop(run.frames[1])
    for image in (crop, run.frames[1]):
        run.read(image, 'judge: after')
    report.write_text(row.format(crop)+'\n')
    refused(run.call('narration-evidence.py', 'check-levels', run.work, report), 'full-size judge frame required')
    report.write_text(row.format(run.frames[1])+'\n')
    run.ok('narration-evidence.py', 'check-levels', run.work, report)
