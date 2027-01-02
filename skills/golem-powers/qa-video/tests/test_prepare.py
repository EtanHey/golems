"""Real ffmpeg media preparation; whisper output is deterministic in tests."""
import json
import os
import re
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


def test_qa_pipeline_agent_contract():
    root = SCRIPT.parents[1]
    agent = (root/'agents/qa-video-runner.md').read_text()
    import json
    roles = json.loads((root.parents[2]/'standards/model-roles.json').read_text())
    assert '\nrole: claude.subagent.cheap\n' in agent
    assert '\nmodel: ' + roles['roles']['claude.subagent.cheap']['alias'] + '\n' in agent
    assert '\ntools: Bash, Write, Read\n' in agent
    for f in ('SKILL.md', 'workflows/process.md', 'workflows/gems.md', 'agents/qa-video-runner.md'):
        text = (root/f).read_text()
        for name in set(re.findall(r'(?<![\w-]/)scripts/([\w.-]+\.(?:sh|py))', text)):
            assert (root/'scripts'/name).is_file(), (f, name)
        for name in set(re.findall(r'(?<![\w-]/)references/([\w.-]+\.md)', text)):
            assert (root/'references'/name).is_file(), (f, name)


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


@pytest.mark.parametrize("mode", ["debrief", "review"])
def test_judge_startup_command_uses_declared_mode(tmp_path, mode):
    skill = SCRIPT.parents[1]
    intro = (skill / "SKILL.md").read_text().split("**Declare mode")[0]
    command = re.search(r"`(bash scripts/default.sh plan [^`]+)`", intro)[1].split()
    values = {"<video>": "unused.mp4", "<workdir>": str(tmp_path), "<mode>": mode}
    result = subprocess.run([values.get(word, word) for word in command], cwd=skill,
                            env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)}, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert f"--mode {mode}" in result.stdout and "dense-windows.sh" not in result.stdout
    assert not (tmp_path / ".qa-mode").exists()
    assert "workflows/gems.md" in intro


@pytest.mark.parametrize("mode", ["review", "debrief", "qa"])
def test_transcript_plan_shares_the_parent_deadline(tmp_path, mode):
    plan = subprocess.run(["bash", SCRIPT.parent / "default.sh", "plan", "unused.mp4", tmp_path, mode],
                          env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)}, capture_output=True, text=True)
    assert plan.returncode == 0, plan.stderr
    if mode == "qa":
        assert "+ 300 s synthesis" in plan.stdout and "--budget-seconds" not in plan.stdout
        return
    assert "max(600, 24 x video minutes) s total including synthesis" in plan.stdout
    assert "parent deadline overrides" in plan.stdout and "+ 300" not in plan.stdout
    command = next(line for line in plan.stdout.splitlines() if "debrief.py" in line)
    assert '--budget-seconds "${remaining_seconds:?}"' in command
