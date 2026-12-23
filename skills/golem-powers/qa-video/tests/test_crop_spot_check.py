"""Crop spot-checks through the real `default.sh finalize`, on real frames, sheets and crops.

Only the `t3 thread show` command is a stub; every gate finalize chains runs for real.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest
import test_t3_read_receipt as t3
from test_provenance import p

S = Path(__file__).resolve().parents[1]/'scripts'


class Run:
    def __init__(self, work, env):
        self.work, self.env, self.logged = work, env, []
        rows = [r for r in p.rows(work) if r['source'] == 'dense']
        # Before and after: two different source frames.
        self.before, self.after = rows[0], rows[10]
        self.sheet = work/'dense/sheet_001.jpg'

    def sh(self, name, *args):
        runner = 'python3' if name.endswith('.py') else 'bash'
        return subprocess.run([runner, str(S/name), *map(str, args)], env=self.env, capture_output=True, text=True)

    def ok(self, name, *args):
        result = self.sh(name, *args)
        assert result.returncode == 0, result.stderr
        return result

    def crop(self, row, name, x=0):
        out = self.work/f'{name}.png'
        self.ok('crop.sh', row['frame'], x, 0, 40, 30, out)
        return next(r for r in p.rows(self.work) if r['frame'] == str(out))

    def spot(self, row, why='spot: before', finding='F1'):
        self.ok('inspected.sh', self.work, row['frame'], why, *([finding] if finding else []))

    def finalize(self, *cited, extra=''):
        """Write the report as the judge does, then run every gate finalize chains."""
        findings = ''.join(f'FINDING\t{f}\titem-1\toverlap\t{r["frame"]}\t{r["pts_s"]}\t'
                           'The save control overlaps the menu edge.\n' for f, r in cited)
        text = f'# QA Report\n\n- [x] Save control\n- [x] Menu edge\n\n### F1: Overlap — **FAIL**\n\n{extra}## Findings\n{findings}'
        report = self.work/'qa-report.md'
        report.write_text(text)
        evidence = self.sh('fail-evidence.sh', self.work).stdout
        turns = [
            {'type': 'user', 'message': {'role': 'user', 'content': 'QA the recorded screen and report the findings.'}},
            {'type': 'assistant', 'message': {'role': 'assistant', 'content': [
                {'type': 'tool_use', 'id': 'w', 'name': 'Write', 'input': {'file_path': str(report), 'content': text}},
                {'type': 'tool_use', 'id': 'e', 'name': 'Bash', 'input': {'command': 'bash fail-evidence.sh'}}]}},
            {'type': 'user', 'message': {'role': 'user', 'content': [
                {'type': 'tool_result', 'tool_use_id': 'w', 'content': 'File created'},
                {'type': 'tool_result', 'tool_use_id': 'e', 'content': evidence}]}},
            {'type': 'assistant', 'message': {'role': 'assistant', 'content': [
                {'type': 'text', 'text': 'Verdict: FAIL — F1 FAIL. Evidence: dense/sheet_001.jpg frames above.'}]}}]
        session = self.work/'judge.jsonl'
        session.write_text('\n'.join(map(json.dumps, turns)))
        return self.sh('default.sh', 'finalize', self.work, report, '--transcript', session)

    def accepted(self, *cited, **kwargs):
        result = self.finalize(*cited, **kwargs)
        assert result.returncode == 0, result.stderr + result.stdout

    def rejected(self, message, *cited, **kwargs):
        result = self.finalize(*cited, **kwargs)
        assert result.returncode == 3, result.stderr + result.stdout
        assert message in result.stderr, result.stderr


@pytest.fixture
def run(tmp_path, monkeypatch):
    if not shutil.which('ffmpeg'):
        pytest.skip('ffmpeg missing')
    video, work = tmp_path/'video.mp4', tmp_path/'qa-video/run'
    work.mkdir(parents=True)
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc=size=160x90:rate=10', '-t', '3',
                    '-pix_fmt', 'yuv420p', str(video)], check=True)
    # Verified gather evidence for one window, from the receipt suite's T3 state.
    monkeypatch.setenv('T3CODE_THREAD_ID', 'parent')
    t3.record(work, t3.fixture(work))
    stub = tmp_path/'bin/t3'
    stub.parent.mkdir()
    stub.write_text('#!/usr/bin/env python3\nimport json, sys\n'
                    f'print(json.dumps(json.load(open({str(work/"t3.json")!r}))["threads"][sys.argv[3]]))\n')
    stub.chmod(0o755)
    env = dict(os.environ, PATH=f'{stub.parent}{os.pathsep}{os.environ["PATH"]}', T3CODE_HOME=str(t3.t3_home(work)))
    (work/'transcript.srt').write_text('1\n00:00:00,500 --> 00:00:01,500\nThe save button overlaps the menu.\n')
    for name, *args in (('coverage.sh', video, work), ('must-read.py', 'plan', work),
                        ('narration-evidence.py', 'plan', work),
                        ('dense-windows.sh', video, work/'cues.tsv', work/'dense', 10)):
        result = subprocess.run(['python3' if name.endswith('.py') else 'bash', str(S/name), *map(str, args)],
                                env=env, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
    return Run(work, env)


# Accepted: the two spot-checks are crops and nothing else is read.

def test_two_crop_spot_checks_finalize_without_a_third_read(run):
    before, after = run.crop(run.before, 'before'), run.crop(run.after, 'after')
    run.spot(before)
    run.spot(after, 'spot: after')
    # The report may cite the crops themselves or the frames they were cut from.
    run.accepted(('F1', before), ('F1', after))
    run.accepted(('F1', run.before), ('F1', run.after))
    assert len((run.work/'inspected.tsv').read_text().splitlines()) == 2


@pytest.mark.parametrize('why', ['spot: before', 'judge: overlap visible'])
def test_full_size_spot_check_still_finalizes(run, why):
    run.spot(run.before, why)
    run.accepted(('F1', run.before))


def test_crop_of_a_crop_checks_the_original_frame(run):
    inner = run.work/'inner.png'
    run.ok('crop.sh', run.crop(run.before, 'outer')['frame'], 0, 0, 10, 10, inner)
    run.spot({'frame': str(inner)})
    run.accepted(('F1', run.before))


# Rejected: everything that is not a recorded judge read of a crop of that frame.

def test_no_spot_check_is_rejected(run):
    crop = run.crop(run.before, 'before')
    run.spot(run.after, 'spot: after')
    for cited in (crop, run.before):
        run.rejected('judge inspection missing', ('F1', cited))


def test_reading_the_frame_or_a_sibling_crop_does_not_read_a_cited_crop(run):
    crop, sibling = run.crop(run.before, 'cited'), run.crop(run.before, 'sibling', x=60)
    run.spot(run.before)
    run.spot(sibling)
    run.rejected('judge inspection missing', ('F1', crop))


@pytest.mark.parametrize('cite', ['crop', 'parent frame'])
@pytest.mark.parametrize('why', ['judge: before', 'spot: before'])
def test_a_crop_read_for_another_finding_does_not_check_this_one(run, why, cite):
    crop = run.crop(run.before, 'other')
    cited = crop if cite == 'crop' else run.before
    run.spot(crop, why, finding='F2')
    # F1's own second read is valid, so only the missing first read can stop finalize.
    run.spot(run.after, 'spot: after')
    run.rejected('judge inspection missing', ('F1', cited), ('F1', run.after))
    run.spot(crop, why, finding='F1')
    run.accepted(('F1', cited), ('F1', run.after))


@pytest.mark.parametrize('why', ['judge: before', 'spot: before'])
def test_a_read_logged_without_an_id_counts(run, why):
    crop = run.crop(run.before, 'blank')
    run.spot(crop, why, finding='')
    run.spot(run.after, 'spot: after')
    run.accepted(('F1', crop), ('F1', run.after))
    run.accepted(('F1', run.before), ('F1', run.after))


def test_only_a_full_size_judge_read_counts_across_findings(run):
    run.spot(run.after, 'spot: after')
    run.spot(run.before, 'spot: before', finding='F2')
    run.rejected('judge inspection missing', ('F1', run.before), ('F1', run.after))
    run.spot(run.before, 'judge: before', finding='F2')
    run.accepted(('F1', run.before), ('F1', run.after))


def test_a_log_that_is_not_a_judge_read_is_rejected(run):
    crop = run.crop(run.before, 'before')
    run.spot(crop, 'gathered: before')
    run.rejected('judge inspection missing', ('F1', crop))


def test_changed_crop_or_changed_parent_is_rejected(run):
    crop = run.crop(run.before, 'before')
    run.spot(crop)
    for changed in (crop, run.before):
        path = Path(changed['frame'])
        original = path.read_bytes()
        path.write_bytes(original + b'changed')
        for cited in (crop, run.before):
            assert run.finalize(('F1', cited)).returncode == 3
        path.write_bytes(original)
    run.accepted(('F1', crop))
    # A damaged crop covers nothing, but it does not cancel a sound read of the same frame.
    run.spot(run.crop(run.before, 'second', x=60))
    Path(crop['frame']).write_bytes(b'changed')
    run.accepted(('F1', run.before))


def cut_while_swapped(run, parent, other, name):
    """Run crop.sh on `parent` while its path holds the bytes of `other`, then restore it."""
    path, out = Path(parent['frame']), run.work/f'{name}.png'
    original = path.read_bytes()
    path.write_bytes(Path(other['frame']).read_bytes())
    result = run.sh('crop.sh', path, 0, 0, 30, 20, out)
    path.write_bytes(original)
    return result, out


def ledgers(run):
    return {path: path.read_text() for path in run.work.rglob('frames.tsv')}


@pytest.mark.parametrize('kind', ['frame', 'crop'])
def test_a_cut_from_swapped_parent_bytes_is_refused(run, kind):
    parent, other = run.before, run.after
    if kind == 'crop':
        parent, other = run.crop(run.before, 'outer'), run.crop(run.after, 'other')
    recorded = ledgers(run)
    result, out = cut_while_swapped(run, parent, other, 'swapped')
    assert result.returncode != 0 and 'differ from its recorded digest' in result.stderr
    assert not out.exists() and not out.with_suffix('.log').exists()
    assert ledgers(run) == recorded
    # Nothing is left behind that blocks the honest cut.
    run.ok('crop.sh', parent['frame'], 0, 0, 30, 20, out)


def test_two_reads_of_the_after_image_never_prove_before_and_after(run):
    _, out = cut_while_swapped(run, run.before, run.after, 'fake-before')
    run.sh('inspected.sh', run.work, out, 'spot: before', 'F1')
    after = run.crop(run.after, 'after')
    run.spot(after, 'spot: after')
    for cited in (run.before, {**run.before, 'frame': str(out)}):
        assert run.finalize(('F1', cited), ('F1', after)).returncode == 3


def test_a_parent_without_a_recorded_digest_is_refused(run):
    for path, text in ledgers(run).items():
        path.write_text(text.replace(run.before['sha256'], ''))
    result = run.sh('crop.sh', run.before['frame'], 0, 0, 30, 20, run.work/'undigested.png')
    assert result.returncode != 0 and 'no recorded digest' in result.stderr
    assert not (run.work/'undigested.png').exists()


@pytest.mark.parametrize('kind', ['frame', 'crop'])
def test_an_untouched_parent_crops_to_the_same_pixels_as_a_direct_cut(run, kind):
    parent = run.before if kind == 'frame' else run.crop(run.before, 'outer')
    out, direct = run.work/'piped.png', run.work/'direct.png'
    run.ok('crop.sh', parent['frame'], 3, 5, 30, 20, out)
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-i', parent['frame'], '-vf', 'crop=30:20:3:5:exact=1',
                    '-frames:v', '1', str(direct)], check=True)
    def pixels(image):
        return subprocess.check_output(['ffmpeg', '-loglevel', 'error', '-i', str(image), '-f', 'framemd5', '-'])
    assert pixels(out) == pixels(direct)


def record_image(run, name, crop_of, source='crop', pts=None):
    """A ledger row that crop.sh would never write."""
    out = run.work/name
    out.write_bytes(b'not cut by crop.sh ' + name.encode())
    p.record(run.work, [(out, pts or run.before['pts_s'], source, '', '', crop_of)])
    row = p.rows(run.work)[-1]
    run.spot(row)
    return row


def test_crop_without_a_sound_parent_is_rejected(run):
    run.rejected('no recorded parent', ('F1', record_image(run, 'orphan.png', '')))
    run.rejected('no recorded parent', ('F1', record_image(run, 'stray.png', str(run.sheet))))
    # Hiding the crop behind another source does not turn it into a frame.
    run.rejected('no recorded parent', ('F1', record_image(run, 'renamed.png', str(run.sheet), 'refine')))
    run.rejected('PTS differs', ('F1', record_image(run, 'shifted.png', run.before['frame'], pts='2.900')))
    loop = str(run.work/'loop.png')
    run.rejected('own ancestor', ('F1', record_image(run, 'loop.png', loop)))


def test_contact_sheet_is_never_a_frame(run):
    # crop.sh and inspected.sh refuse an unrecorded sheet, so its tile earns no row at all.
    assert run.sh('crop.sh', run.sheet, 0, 0, 20, 20, run.work/'tile.png').returncode != 0
    assert run.sh('inspected.sh', run.work, run.sheet, 'spot: before', 'F1').returncode != 0
    # Even registered as a frame, the sheet and a tile cut from it stay rejected.
    p.record(run.work, [(run.sheet, run.before['pts_s'], 'dense', '', '', '')])
    sheet = p.rows(run.work)[-1]
    tile = run.crop(sheet, 'tile')
    run.spot(sheet)
    run.spot(tile)
    for cited in (sheet, tile):
        run.rejected('contact sheet', ('F1', cited))


def test_wrong_citation_time_is_rejected(run):
    crop = run.crop(run.before, 'before')
    run.spot(crop)
    run.rejected('PTS differs', ('F1', {**crop, 'pts_s': '2.500'}))


# Unchanged: the mandatory reads outside the cap still need the full-size frame.

def test_negative_claims_still_need_the_full_size_frame(run):
    crop = run.crop(run.before, 'before')
    run.spot(crop, 'judge: control hidden')
    def claim(row):
        return f'GATHER_CLAIM\tg1\thidden\t{row["frame"]}\t{row["pts_s"]}\tconfirmed-hidden\n\n'
    for row in (crop, run.before):
        run.rejected('', ('F1', crop), extra=claim(row))
    run.spot(run.before, 'judge: control hidden')
    run.accepted(('F1', crop), extra=claim(run.before))


def test_coverage_counts_source_frames_not_crops(run):
    def inspected():
        return run.ok('coverage-count.sh', run.work).stdout.split('inspected=')[1].split()[0]
    first, second = run.crop(run.before, 'left'), run.crop(run.before, 'right', x=60)
    run.spot(first)
    run.spot(second)
    assert inspected() == '1'
    run.spot(run.before)
    assert inspected() == '1'
    run.spot(run.crop(run.after, 'after'), 'spot: after')
    assert inspected() == '2'
