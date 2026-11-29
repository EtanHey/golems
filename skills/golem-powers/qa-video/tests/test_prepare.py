"""Real ffmpeg media preparation; whisper output is deterministic in tests."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'extract.sh'


@pytest.fixture
def media(tmp_path):
    if not shutil.which('ffmpeg'):
        pytest.skip('ffmpeg missing: synthetic media prep requires ffmpeg')
    video = tmp_path / 'synthetic video.mp4'
    subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y',
                    '-f', 'lavfi', '-i', 'testsrc=size=160x90:rate=10',
                    '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=16000',
                    '-t', '4', '-pix_fmt', 'yuv420p', str(video)], check=True)
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    whisper = bin_dir / 'whisper-cli'
    whisper.write_text('''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
if '--version' in sys.argv:
    print('whisper test stub version 1.0'); sys.exit(0)
if os.environ.get('WHISPER_TEST_FAIL'):
    sys.exit(7)
if os.environ.get('WHISPER_TEST_ARGV'):
    Path(os.environ['WHISPER_TEST_ARGV']).write_text(json.dumps(sys.argv[1:]))
p = sys.argv[sys.argv.index('-of') + 1]
Path(p + '.srt').write_text('1\\n00:00:00,500 --> 00:00:01,500\\nNow I click here.\\n\\n')
Path(p + '.txt').write_text('Now I click here.\\n')
''')
    whisper.chmod(0o755)
    model = tmp_path / 'ggml-small.bin'
    model.write_text('synthetic model placeholder')
    env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ['PATH'],
               WHISPER_MODEL=str(model))
    return video, tmp_path / 'work dir', env


def background(scripts, work, step, command, env):
    result = subprocess.run(['bash', str(scripts/'run-step.sh'), str(work), step, '--', *command],
                            env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    logs = work/'logs'
    assert int((logs/f'{step}.pid').read_text()) > 0
    deadline = time.monotonic() + 20
    receipt = logs/f'{step}.exit'
    while not receipt.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert receipt.exists(), f'missing exit receipt: {step}'
    assert (logs/f'{step}.log').is_file()
    return int(receipt.read_text())


def test_extract_and_redensify(media):
    video, work, env = media
    scripts = SCRIPT.parent
    assert background(scripts, work, 'extract', ['bash', str(scripts/'extract.sh'), str(video), str(work)], env) == 0
    assert (work/'audio.wav').stat().st_size > 0
    assert 'Now I click' in (work/'transcript.srt').read_text()
    assert (work/'transcript.txt').is_file()
    scene = subprocess.run(['bash', str(scripts/'scene-cues.sh'), str(video)],
                           env=env, capture_output=True, text=True)
    assert scene.returncode == 0, scene.stderr
    cues = work/'cues.tsv'
    cues.write_text('0.5\t1.5\taction\n' + scene.stdout)
    for fps, start, end, name in [(10, 0.5, 1.5, 'dense'), (20, 1, 1.5, 'refine')]:
        cues.write_text(f'{start}\t{end}\t{name}\n')
        out = work/name
        assert background(scripts, work, name,
                          ['bash', str(scripts/'dense-windows.sh'), str(video),
                           str(cues), str(out), str(fps), '0', '0'], env) == 0
        rows = [row.split('\t') for row in (out/'index.tsv').read_text().splitlines()]
        assert rows and all(int(row[2]) == fps for row in rows)
        assert all((out/row[0]).stat().st_size > 0 for row in rows)
        times = [float(row.split('\t')[2]) for row in (out/'frames.tsv').read_text().splitlines()]
        assert times and min(times) >= start and max(times) < end
        assert times[1] - times[0] == pytest.approx(1/fps)
    env['WHISPER_TEST_FAIL'] = '1'
    assert background(scripts, work, 'extract', ['bash', str(scripts/'extract.sh'), str(video), str(work)], env) != 0
    assert not (work/'transcript.srt').exists()


def test_missing_model(media):
    video, work, env = media
    work.mkdir()
    (work/'transcript.srt').write_text('stale')
    (work/'transcript.txt').write_text('stale')
    env['WHISPER_MODEL'] = '/nonexistent/ggml-small.bin'
    result = subprocess.run(['bash', str(SCRIPT.parent/'extract.sh'), str(video), str(work)],
                            env=env, capture_output=True, text=True)
    assert result.returncode != 0 and 'model' in result.stderr
    assert not (work/'transcript.srt').exists() and not (work/'transcript.txt').exists()


@pytest.mark.parametrize('language', [None, 'auto'])
def test_whisper_language_and_repetition_settings(media, language):
    video, work, env = media
    work.mkdir()
    argv = work/'whisper-argv.json'
    env.pop('WHISPER_LANGUAGE', None)
    if language:
        env['WHISPER_LANGUAGE'] = language
    env['WHISPER_TEST_ARGV'] = str(argv)
    subprocess.run(['bash', str(SCRIPT), str(video), str(work)], env=env,
                   check=True, capture_output=True, text=True)
    args = json.loads(argv.read_text())
    for flag, value in [('-l', language or 'en'), ('--max-context', '0'),
                        ('--entropy-thold', '2.4'), ('--logprob-thold', '-1.0'),
                        ('--no-speech-thold', '0.6'), ('--temperature', '0'),
                        ('--temperature-inc', '0.2')]:
        assert args[args.index(flag)+1] == value
    assert '--suppress-nst' in args and '--no-fallback' not in args


def test_skill_owns_iterative_loop():
    root=SCRIPT.parents[1]
    for name in ['SKILL.md','workflows/process.md','workflows/gems.md']:
        text=(root/name).read_text()
        for required in ['own shell','delegate_task','t3_thread_send_attachments','NEEDS_READERS','NOT DETERMINED','re-densify']:
            assert required in text, (name, required)
        assert 'never open a terminal pane' in text.lower()
        assert 'run `visual-batch.py`' not in text


def test_one_judge_child_gatherers_read_the_frames():
    # 2026-11-12 (Etan via orc): the requesting seat dispatches ONE Opus judge as a delegate child,
    # never a top-level thread; gatherers read the frames; the judge judges text and spot-checks.
    root = SCRIPT.parents[1]
    skill = (root/'SKILL.md').read_text()
    head = '\n'.join(skill.split('\n')[:20])
    for term in ('One judge, gatherers under it', 'ONE `claude.judgment` judge', 'never a top-level thread', 'spot-checks at most 2 frames',
                 'default.sh plan', 'read the frames yourself'):
        assert term in head, term
    for term in ('where the recording lives', 'Never copy the recording', 'environmentId',
                 'claude-image-helper.py', 'claude.subagent.cheap',
                 'providerInstanceId: "claudeAgent"', 'fastMode: false', 'Never `t3_thread_launch`',
                 'TOOLING FAILURE', 'missing measurement', 'scripts/crop.sh',
                 'gatherers never form a verdict', 'no single runner', 'NEEDS_READERS'):
        assert term in skill, term
    for gone in ('fans out itself', 'their reads count as viewed', 'never fewer than 2', 'Each helper\n**reads'):
        assert gone not in skill, gone
    assert 'Agent(qa-video-runner)' not in skill
    for f in ('workflows/process.md', 'workflows/gems.md'):
        assert 'Agent(qa-video-runner)' not in (root/f).read_text(), f
    assert 'default judge is a visible' in (root/'agents/qa-video-runner.md').read_text()


def test_qa_pipeline_agent_contract():
    root=SCRIPT.parents[1]
    agent=(root/'agents/qa-video-runner.md').read_text()
    for required in ['role: claude.subagent.cheap','tools: Bash, Write, Read','NEEDS_READERS',
                     'delegate_task','t3_thread_send_attachments','Never launch model inference in a shell',
                     'reader-policy.py','10 fps','no QA verdict','NOT DETERMINED',
                     'crop.sh','inspected.sh','coverage-count.sh','source-fps.sh','pts_s',
                     'Narration / user says','Screen shows','named values','negative gatherer claims',
                     'STILLS_READY','do not use --presort','never claim coverage nobody read']:
        assert required in agent,required
    process=(root/'workflows/process.md').read_text()
    for required in ['stays a confirmed FAIL','can never earn a full-coverage PASS',
                     '≥1 full-size frame or crop before','re-check that window at full size']:
        assert required in process,required


def test_extract_aligns_a_late_audio_track_to_the_frame_timeline(media, tmp_path):
    # w70 2026-11-12: a real recording's audio started 0.159 s after the video; extract dropped that
    # lead-in, so every transcript time sat early against frames.tsv pts_s.
    _, work, env = media
    video = tmp_path / 'late audio.mp4'
    subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y',
                    '-f', 'lavfi', '-i', 'testsrc=size=160x90:rate=10:duration=3',
                    '-itsoffset', '0.5', '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=16000:duration=2',
                    '-map', '0:v', '-map', '1:a', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac',
                    str(video)], check=True)
    result = subprocess.run(['bash', str(SCRIPT), str(video), str(work)], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    offset = int((work / 'audio-offset-ms.txt').read_text())
    assert 400 <= offset <= 600, offset
    import wave, array
    with wave.open(str(work / 'audio.wav')) as wav:
        rate = wav.getframerate()
        samples = array.array('h', wav.readframes(wav.getnframes()))
    peak = lambda a, b: max(abs(s) for s in samples[int(a * rate):int(b * rate)])
    assert peak(0.0, 0.35) < 200, 'the lead-in must be silence, not shifted speech'
    assert peak(0.65, 1.0) > 2000, 'the tone starts where the video says it does'


def test_plan_prints_the_selected_modes_route(tmp_path):
    # R70-5: `plan ... debrief|review` printed the QA sweep (coverage, scene cues, 10 fps dense).
    # QA planning now persists its marker before transcription; use an owned writable workdir.
    plan = lambda mode: subprocess.run(['bash', str(SCRIPT.parent/'default.sh'), 'plan', '/f/clip.mp4', str(tmp_path/'work'), mode],
                                       capture_output=True, text=True)
    qa = plan('qa')
    assert qa.returncode == 0 and 'dense-windows.sh' in qa.stdout and 'coverage.sh' in qa.stdout
    assert 'debrief.py' not in qa.stdout
    for mode in ('debrief', 'review'):
        out = plan(mode)
        assert out.returncode == 0, out.stderr
        assert f'debrief.py" "/f/clip.mp4" --workdir "{tmp_path / "work"}" --mode {mode}' in out.stdout
        assert '<=12 moments' in out.stdout and 'moment-NN-start.jpg' in out.stdout
        assert 'one still' not in out.stdout and 'midpoint' in out.stdout
        assert 'containing transcript segment plus preceding three' in out.stdout
        assert 'moment-NN-start.jpg' in out.stdout and 'moment-NN-midpoint.jpg' in out.stdout
        assert '<=24 stills' in out.stdout and 'visible T3 child' in out.stdout
        for sweep in ('coverage.sh', 'scene-cues.sh', 'dense-windows.sh'):
            assert sweep not in out.stdout, (mode, sweep)
    for out in (qa, plan('debrief')):
        assert 't3_thread_send_attachments' in out.stdout and 'TOOLING FAILURE' in out.stdout
        assert 'remaining call/stage/parent deadline' in out.stdout and 'PARTIAL' in out.stdout
        assert '45000 ms' in out.stdout and 'cancel' in out.stdout and 't3_thread_wait' in out.stdout
        assert 'Zero valid reads: STOP with "no frames were read" and no QA verdict' in out.stdout
    assert plan('gems').returncode == 2


def test_exhaustive_debrief_review_never_ends_in_a_self_reader():
    gems=(SCRIPT.parents[1]/'workflows/gems.md').read_text()
    for required in ['visible T3 delegate_task','t3_thread_send_attachments',
                     'Without dispatch anywhere, stop','no\nsingle-reader or shell inference fallback',
                     'fresh visible children','NEEDS_READERS','unread IDs']:
        assert required in gems,required
    assert 'or read them in the no-dispatch fallback' not in gems


def test_wait_budget_is_a_bounded_wait_not_a_wake():
    skill=(SCRIPT.parents[1]/'SKILL.md').read_text()
    for required in ['Each call/stage/parent deadline','supported bounded calls',
                     'cancel\nan expired owned child','NOT DETERMINED','dated addendum',
                     'Zero valid reads means TOOLING FAILURE']:
        assert required in skill,required
    assert 'first wake past' not in skill
