"""Synthetic planner and deadline tests; no model or private recording."""
import importlib.util
import math
from pathlib import Path
import subprocess
import sys

import pytest
SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/debrief.py'
def load():
    spec = importlib.util.spec_from_file_location('debrief', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def test_25_minute_planner():
    transcript = '\n\n'.join(f'{i+1}\n00:{i:02d}:00,000 --> 00:{i+1:02d}:00,000\n'
                            f'Why does this slide claim {i+10} percent improvement?'
                            for i in range(25))
    plan = load().plan(transcript, 3)
    assert 0 < len(plan['moments']) <= 12
    assert plan['call_waves'] <= math.ceil(24/3)
    assert plan['estimated_wall_seconds'] == 120 + plan['call_waves']*90
    assert plan['scene_sweep'] is False
    assert plan['frame_count'] == 2*len(plan['moments'])
    assert all(m['sampling'] == 'cue start and midpoint' for m in plan['moments'])
    assert len({m['start'] for m in plan['moments']}) == len(plan['moments'])
    assert plan['moments'][-1]['start'] >= 1200, 'do not spend the cap entirely on early speech'

def test_no_visual_reference_does_not_sweep():
    plan = load().plan('1\n00:01:00,000 --> 00:01:05,000\nThe budget is 300 dollars.', 99)
    assert len(plan['moments']) == 1 and plan['concurrency'] == 4
    assert not plan['moments'][0]['visual_reference'] and not plan['scene_sweep']
    assert load().plan('', 3)['moments'] == []

def test_whole_run_deadline_kills_child(tmp_path):
    import time
    module = load()
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        module.command([sys.executable, '-c', 'import time; time.sleep(20)'], tmp_path/'log', started+.1)
    # Allow 10s to kill and reap. Waiting for natural exit takes 20s.
    assert time.monotonic()-started < 10

def test_command_spends_only_remaining_budget(tmp_path, monkeypatch):
    from types import SimpleNamespace

    module = load()
    waits = []
    child = SimpleNamespace(wait=lambda timeout: waits.append(timeout), returncode=0)
    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: 10.05))
    monkeypatch.setattr(module.subprocess, 'Popen', lambda *a, **kw: child)
    module.command(['synthetic'], tmp_path/'log', 10.15)
    assert waits == pytest.approx([.1]), 'wrong debrief wait budget'


def test_timeout_reaps_leader_and_stops_descendant(tmp_path, monkeypatch):
    import os
    import select
    import signal
    from contextlib import suppress

    module = load()
    launch = subprocess.Popen
    children = []
    read_fd, write_fd = os.pipe()

    def ready():
        return bool(select.select([read_fd], [], [], 5)[0])

    def start(*args, **kwargs):
        assert kwargs.get('start_new_session')
        child = launch(*args, **kwargs, pass_fds=(write_fd,))
        children.append(child)
        os.close(write_fd)
        # Delay the first wait until the descendant holds the only writer.
        assert ready() and os.read(read_fd, 1) == b'R'
        return child

    monkeypatch.setattr(module.subprocess, 'Popen', start)
    script = f"""import os, signal
if os.fork() == 0:
    os.write({write_fd}, b'R')
else:
    os.close({write_fd})
signal.pause()
"""
    cleaned = False
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            module.command([sys.executable, '-c', script], tmp_path/'log', module.time.monotonic()+.1)
        leader, = children
        assert leader.returncode == -signal.SIGKILL, 'leader was not killed and reaped'
        with pytest.raises(ChildProcessError):
            os.waitpid(leader.pid, os.WNOHANG)
        assert ready() and os.read(read_fd, 1) == b'', 'descendant survived timeout'
        cleaned = True
    finally:
        try:
            if not children:
                os.close(write_fd)
            elif not cleaned:
                # macOS can deny a second signal to a dead, unreaped group.
                # Verify both exits independently even if the signal failed.
                with suppress(ProcessLookupError, PermissionError):
                    os.killpg(children[0].pid, signal.SIGKILL)
                children[0].wait(timeout=5)
                assert ready() and os.read(read_fd, 1) == b'', 'fixture descendant still alive'
        finally:
            os.close(read_fd)


@pytest.mark.parametrize('collision', [False, True])
def test_cli_requires_fresh_workdir(tmp_path, collision):
    work = tmp_path/'used'; work.mkdir()
    (work/'transcript.srt').write_text('stale')
    video = str(work/'transcript.srt') if collision else '/missing.mp4'
    result = subprocess.run([sys.executable, str(SCRIPT), video, '--workdir', str(work)],
                            capture_output=True, text=True)
    assert result.returncode != 0 and 'fresh' in result.stderr
    assert (work/'transcript.srt').read_text() == 'stale'

@pytest.mark.parametrize('mode', ['debrief', 'review'])
@pytest.mark.parametrize('prior', [None, 'visual/findings.jsonl', 'briefs/findings.jsonl'])
def test_planned_judge_step(tmp_path, monkeypatch, mode, prior):
    import shlex
    import shutil

    scripts = tmp_path/'scripts'
    scripts.mkdir()
    for name in ('default.sh', 'run-step.sh', 'debrief.py', 'reader-policy.py', 'provenance.py'):
        shutil.copy(SCRIPT.with_name(name), scripts)
    (scripts/'model-role.py').write_text("print('fixture')")
    (scripts/'extract.sh').write_text(
        'printf "1\\n00:00:00,000 --> 00:00:01,000\\nHello.\\n" > "$2/transcript.srt"\n')
    video = tmp_path/'source.mp4'
    video.touch()
    work = tmp_path/'judge work'
    plan = subprocess.check_output(['bash', scripts/'default.sh', 'plan', video, work, mode], text=True)
    brief = work/'briefs/qa-judge.md'
    assert str(brief) in plan
    brief.parent.mkdir()
    brief.write_text('Synthetic judge instructions')
    if prior:
        (work/prior).write_text('preserve')
    step = next(line for line in plan.splitlines() if 'run-step.sh' in line and 'debrief.py' in line)
    monkeypatch.setenv('RUN_STEP_FOREGROUND', '1')
    result = subprocess.run(shlex.split(step.replace('${remaining_seconds:?}', '30')))
    log = (work/f'logs/{mode}.log').read_text()
    transcript = work/'transcript.srt'
    if prior:
        assert result.returncode == 2 and 'prior evidence' in log
        assert (work/prior).read_text() == 'preserve' and not transcript.exists()
    else:
        assert transcript.exists(), f'planned judge never reached transcription: {log}'
        assert result.returncode == 0 and 'Hello.' in transcript.read_text()
    assert brief.read_text() == 'Synthetic judge instructions'


from test_prepare import media  # real ffmpeg, synthetic speech-transcriber fixture
from test_visual_batch import setup

def test_end_to_end_evidence_and_phase_progress(media, setup, monkeypatch):
    import json
    video, work, env = media
    import shutil
    work.mkdir(); shutil.copy(video, work/'source.mp4'); video = work/'source.mp4'
    (work/'source.info.json').write_text('{"synthetic":true}')
    module = load()
    whisper = Path(env['PATH'].split(':')[0])/'whisper-cli'
    whisper.write_text(whisper.read_text().replace('Now I click here.', 'The slide is 42 percent.'))
    monkeypatch.setenv('PATH', env['PATH']); monkeypatch.setenv('WHISPER_MODEL', env['WHISPER_MODEL'])
    monkeypatch.setattr(sys, 'argv', [str(SCRIPT), str(video), '--workdir', str(work)])
    assert module.main() == 0
    receipt = json.loads((work/'timing.json').read_text())
    assert receipt['status'] == 'STILLS_READY' and receipt['wall_seconds'] < 600
    assert any('transcribed' in phase for phase in receipt['phases'])
    assert any('compiling' in phase for phase in receipt['phases'])
    assert not (work/'visual/findings.jsonl').exists()
    assert len((work/'frames.tsv').read_text().splitlines()) == 2
    assert float((work/'frames.tsv').read_text().split('\t')[2]) >= .5
    assert '42 percent' in (work/'debrief.md').read_text()

@pytest.fixture
def failure_pipeline(tmp_path, monkeypatch):
    module = load()
    scripts = tmp_path/'scripts'; scripts.mkdir()
    for name in ('visual-batch.py', 'visual-gather.py'):
        (scripts/name).symlink_to(SCRIPT.with_name(name))
    transcript = ('1\n00:00:00,000 --> 00:00:05,000\nThe claim is 42 percent.\n\n'
                  '2\n00:07:00,000 --> 00:07:05,000\nWhy should we verify 99 percent?\n')
    extract = scripts/'extract.sh'
    extract.write_text('#!/bin/bash\ncat > "$2/transcript.srt" <<\'SRT\'\n'+transcript+'SRT\n')
    probe = scripts/'ffprobe'; probe.write_text('#!/bin/bash\necho 5400\n'); probe.chmod(0o755)
    frame = scripts/'ffmpeg'
    frame.write_text('#!/bin/bash\necho "pts_time:0" >&2\nprintf synthetic > "${@: -1}"\n')
    frame.chmod(0o755)
    monkeypatch.setattr(module, 'HERE', scripts)
    import os
    monkeypatch.setenv('PATH', str(scripts)+':'+os.environ['PATH'])
    video = tmp_path/'synthetic.mp4'; video.touch()
    work = tmp_path/'work'
    return module, scripts, video, work

@pytest.mark.parametrize('stage,status', [('extract_timeout', 'BUDGET_EXCEEDED'),
                                         ('frame_failure', 'PARTIAL')])
def test_failure_preserves_transcript_note(failure_pipeline, monkeypatch, stage, status):
    import json
    module, scripts, video, work = failure_pipeline
    if stage == 'extract_timeout':
        with (scripts/'extract.sh').open('a') as f:
            f.write('sleep 2\n')
    if stage == 'frame_failure':
        (scripts/'ffmpeg').write_text('#!/bin/bash\nexit 1\n')
    monkeypatch.setattr(sys, 'argv', [str(SCRIPT), str(video), '--workdir', str(work),
                                    '--budget-seconds', '.15' if stage == 'extract_timeout' else '1'])
    assert module.main() == 2
    assert json.loads((work/'timing.json').read_text())['status'] == status
    assert json.loads((work/'timing.json').read_text())['budget_seconds'] == (.15 if stage == 'extract_timeout' else 1)
    note = (work/'debrief.md').read_text()
    assert 'Status: '+status in note and '42 percent' in note and '99 percent' in note
    assert note.count('visual: NOT DETERMINED (budget/failed)') == 4
    assert not (work/'visual/findings.jsonl').exists()
    assert len(json.loads((work/'plan.json').read_text())['moments']) == 2

@pytest.mark.parametrize('seconds,budget', [('5400', 2160), ('1500', 600)])
def test_duration_scales_default_budget(failure_pipeline, monkeypatch, seconds, budget):
    import json
    module, scripts, video, work = failure_pipeline
    (scripts/'ffprobe').write_text('#!/bin/bash\necho '+seconds+'\n')
    (scripts/'extract.sh').write_text('#!/bin/bash\ncat > "$2/transcript.srt" <<\'SRT\'\n'
                                    '1\n00:00:00,000 --> 00:00:05,000\nHello friend.\nSRT\n')
    monkeypatch.setattr(sys, 'argv', [str(SCRIPT), str(video), '--workdir', str(work)])
    assert module.main() == 0
    timing = json.loads((work/'timing.json').read_text())
    assert timing['budget_seconds'] == budget and timing['status'] == 'TRANSCRIPT_ONLY'
    assert any('transcribing' in p and f'budget {budget}s' in p for p in timing['phases'])
    assert f'budget {budget}s' in (work/'progress.txt').read_text()

@pytest.mark.parametrize('mode', ['debrief', 'review', 'gems'])
def test_removed_presort_cannot_launch_model_cli(tmp_path, mode):
    import os
    marker = tmp_path/'called'
    bindir = tmp_path/'bin'; bindir.mkdir()
    for name in ['agy', 'claude']:
        cli = bindir/name
        cli.write_text('#!/bin/sh\ntouch "'+str(marker)+'"\nexit 99\n'); cli.chmod(0o700)
    result = subprocess.run([sys.executable, str(SCRIPT), '/missing.mp4', '--workdir', str(tmp_path/'work'),
                             '--mode', mode, '--presort'], capture_output=True, text=True,
                             env={**os.environ, 'PATH': str(bindir)+os.pathsep+os.environ['PATH']})
    assert result.returncode == 2 and 'unrecognized arguments: --presort' in result.stderr
    assert not marker.exists() and not (tmp_path/'work').exists()


def tripwire(path, marker):
    import os
    pending = path.with_name(path.name + '.tripwire')
    pending.write_text(f'from pathlib import Path\nPath({str(marker)!r}).write_text("called")\nraise SystemExit(9)\n')
    os.replace(pending, path)  # swaps the fixture symlink itself, never its real target


def test_direct_route_returns_stills_without_helper(failure_pipeline, monkeypatch):
    import json
    module, scripts, video, work = failure_pipeline
    marker = scripts.parent/'helper-called'
    for name in ('visual-batch.py', 'visual-gather.py'):
        tripwire(scripts/name, marker)  # FAILS loudly if imported or launched
    monkeypatch.setattr(sys, 'argv', [str(SCRIPT), str(video), '--workdir', str(work), '--budget-seconds', '1'])
    assert module.main() == 0
    assert not marker.exists(), 'direct route invoked a visual helper'
    timing = json.loads((work/'timing.json').read_text())
    assert timing['status'] == 'STILLS_READY' and timing['presort'] is False
    assert [row.split('\t')[0] for row in (work/'frames.tsv').read_text().splitlines()] == ['moment-00-start.jpg', 'moment-00-midpoint.jpg', 'moment-01-start.jpg', 'moment-01-midpoint.jpg']
    assert all((work/f'moment-0{i}-{position}.jpg').is_file() for i in range(2) for position in ('start', 'midpoint'))
    assert not (work/'visual').exists()
    note = (work/'debrief.md').read_text()
    assert note.count('NOT YET VIEWED; send moment-0') == 4 and 'NOT DETERMINED' not in note


def test_helper_override_requires_presort(failure_pipeline, monkeypatch, capsys):
    module, scripts, video, work = failure_pipeline
    monkeypatch.setattr(sys, 'argv', [str(SCRIPT), str(video), '--workdir', str(work), '--helper', str(scripts/'visual-gather.py')])
    with pytest.raises(SystemExit):
        module.main()
    assert 'unrecognized arguments: --helper' in capsys.readouterr().err and not work.exists()


def test_removed_helper_override_never_runs(failure_pipeline, setup, monkeypatch):
    module, _, video, work = failure_pipeline
    helper = setup[0]/'helper.py'
    monkeypatch.setattr(sys, 'argv', [str(SCRIPT), str(video), '--workdir', str(work),
                                      '--presort', '--helper', str(helper)])
    with pytest.raises(SystemExit): module.main()
    assert not work.exists()


def test_out_of_window_pts_retains_receipt_without_earning_coverage(failure_pipeline, monkeypatch):
    import json
    module, scripts, video, work = failure_pipeline
    (scripts/'ffmpeg').write_text('#!/bin/bash\necho "pts_time:999" >&2\nprintf synthetic > "${@: -1}"\n')
    monkeypatch.setattr(sys, 'argv', [str(SCRIPT), str(video), '--workdir', str(work), '--budget-seconds', '1'])
    assert module.main() == 2
    assert json.loads((work/'timing.json').read_text())['status'] == 'PARTIAL'
    assert 'outside cue window' in (work/'failure.txt').read_text()
    assert float((work/'frames.tsv').read_text().split('\t')[2]) == 999
    assert (work/'moment-00-start.jpg').exists(), 'retain adverse extraction evidence'
    note = (work/'debrief.md').read_text()
    assert '42 percent' in note and note.count('Frame: NOT DETERMINED') == 4
    assert 'real PTS' not in note and not (work/'visual').exists()
