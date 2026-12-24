"""Run the public scene and dense-window commands on silent synthetic recordings."""
import os
from pathlib import Path
import re
import subprocess

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
SCENE = SCRIPTS / 'scene-cues.sh'
STILL = 'color=white:s=360x640:r=30:d=2'
CHILD_ENV = {'PATH': os.environ['PATH']}


def clip(work, graph, crf=18):
    video = work / 'screen recording.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'lavfi', '-i', graph,
                    '-fps_mode', 'vfr', '-c:v', 'libx264', '-preset', 'ultrafast',
                    '-g', '15', '-crf', str(crf), str(video)], check=True, env=CHILD_ENV)
    return video


def scores(video):
    log = subprocess.check_output([
        'ffmpeg', '-v', 'error', '-nostdin', '-i', str(video), '-vf',
        "select='gte(scene,0)',metadata=print:key=lavfi.scene_score:file=-", '-f', 'null', '-',
    ], text=True, env=CHILD_ENV)
    values = [float(s) for s in re.findall(r'lavfi.scene_score=(\S+)', log)]
    print(f'{len(values)} frames, peak adjacent scene score {max(values):.6f}')
    return values


def detect(video, *args, empty=False):
    result = subprocess.run([str(SCENE), str(video), *args], check=True, capture_output=True,
                            text=True, env=CHILD_ENV)
    rows = result.stdout.splitlines()
    print('scene rows:', rows)
    if empty:
        assert 'no visual change was detected' in result.stderr.lower()
        assert 'does not prove nothing happened' in result.stderr.lower()
    assert all(re.fullmatch(r'\d+\.\d{3}\t\d+\.\d{3}\tscene', line) for line in rows)
    return [tuple(map(float, row.split('\t')[:2])) for row in rows]


def swipe(rate, seconds, back=False):
    # Two low-contrast cards on a page twice the viewport width.
    x = f'clip((t-0.5)/{seconds},0,1)'
    if back:
        x += f'-clip((t-0.5-{seconds})/{seconds},0,1)'
    return (f'color=white:s=720x640:r={rate}:d=2,'
            'drawbox=x=80:y=260:w=180:h=96:color=0xe0e0e0:t=fill,'
            'drawbox=x=410:y=120:w=160:h=96:color=0xe0e0e0:t=fill,'
            f"crop=360:640:x='360*({x})':y=0")


# Repeated short strokes with word breaks, no drawtext/font dependency.
SCROLL = ("color=white:s=360x800:r=60:d=5,"
          "drawgrid=w=360:h=40:t=3:c=0xeeeeee,"
          "drawgrid=w=37:h=800:t=7:c=white,"
          "crop=360:640:x=0:y='24*clip(t-0.5,0,4)'")


@pytest.mark.parametrize('graph,end', [
    (swipe(30, 0.2), 0.7),
    (swipe(60, 1), 1.5),
    (swipe(120, 0.5), 1.0),
    (swipe(60, 0.6) + ",select='lt(t,0.75)+not(mod(n,3))'", 1.1),
    (swipe(60, 0.4, back=True), 1.3),
    (SCROLL, 4.5),
    ("color=white:s=1440x1280:r=60:d=2,"
     "drawbox=x=640:y=600:w=48:h=48:c=black:t=fill,"
     "crop=720:1280:x='480*clip(t-0.5,0,1)':y=0", 1.5),
], ids=['fast30', 'slow60', '120fps', 'vfr', 'back-to-back', 'scroll', 'small-region'])
def test_smooth_motion_below_cut_threshold(tmp_path, graph, end):
    video = clip(tmp_path, graph)
    assert max(scores(video)) < 0.02
    rows = detect(video)
    assert 1 <= len(rows) <= 2
    assert 0.35 <= rows[0][0] <= 0.6
    assert end - 0.1 <= rows[-1][1] <= end + 0.15
    assert all(a < b for a, b in rows)
    assert sum(b - a for a, b in rows) >= end - 0.7
    assert detect(video, '1', empty=True) == []


def test_swipe_without_leading_or_trailing_still(tmp_path):
    video = clip(tmp_path, swipe(30, 0.2) + ',trim=start_frame=15:end_frame=21,setpts=PTS-STARTPTS')
    assert max(scores(video)) < 0.02
    [(start, end)] = detect(video)
    assert start == 0 and 0.13 <= end < 0.2


@pytest.mark.parametrize('graph', [
    STILL,
    STILL + ',noise=alls=5:allf=t',
    'color=gray:s=160x90:r=60:d=2,noise=alls=5:allf=t',
    STILL + ",drawbox=x=45:y=60:w=2:h=28:c=black:t=fill:enable='lt(mod(t,1),0.5)'",
    STILL + ",drawbox=x=318:y=12:w=12:h=18:c=black:t=fill:enable='gte(t,1)'",
    'testsrc2=s=360x640:r=30:d=2,loop=loop=59:size=1:start=0,trim=end_frame=60',
], ids=['still', 'noise', 'small-noise', 'cursor', 'clock', 'keyframes'])
def test_static_has_no_rows(tmp_path, graph):
    video = clip(tmp_path, graph, crf=34 if graph.startswith('testsrc') else 18)
    if graph.startswith('testsrc'):
        assert max(scores(video)) > 0  # the encoded still really does change
    assert detect(video, empty=True) == []


def draw_page(page, size, ink, paper):
    # Fine strokes and varying line lengths make keyframe quantization visible.
    graph = (f"color=white:s={size},format=gray,"
             "geq=lum='if(lt(mod(Y,36),12)*lt(mod(X*7+floor(Y/36)*131,97),70)"
             f"*lt(X,300+mod(floor(Y/36)*211,800)),{ink},{paper})'")
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', graph,
                    '-frames:v', '1', str(page)], check=True, env=CHILD_ENV)
    return page


@pytest.fixture(scope='module')
def text_page(tmp_path_factory):
    return draw_page(tmp_path_factory.mktemp('page') / 'text.png', '720x450', 90, 245)


@pytest.fixture(scope='module')
def phone_page(tmp_path_factory):
    return draw_page(tmp_path_factory.mktemp('phone') / 'text.png', '720x4300', 60, 250)


@pytest.mark.parametrize('effect,expected', [
    ("crop=720:1280:0:'15*clip(t-0.5,0,3)'", [(0.5, 3.5)]),
    ("crop=720:1280:0:'20*(clip(t-0.5,0,1.5)+clip(t-2.5,0,1.5))'", [(0.5, 2), (2.5, 4)]),
    ("split[a][b];[a]crop=720:1280:0:0[x];[b]crop=720:1280:0:3000[y];"
     "[x][y]xfade=transition=fade:duration=1.5:offset=1", [(1, 2.5)]),
    ("crop=720:1280:0:0,fade=out:st=1:d=1", [(1, 2)]),
], ids=['slow-scroll', 'half-second-pause', 'page-dissolve', 'dim-screen'])
def test_gradual_change(tmp_path, phone_page, effect, expected):
    video = tmp_path / 'phone.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-loop', '1', '-framerate', '30', '-i', str(phone_page),
                    '-t', '4.5', '-filter_complex', effect + ',format=yuv420p',
                    '-c:v', 'libx264', '-preset', 'veryfast', '-threads', '2', str(video)],
                   check=True, env=CHILD_ENV)
    rows = detect(video)
    assert len(rows) == len(expected)
    for row, bounds in zip(rows, expected):
        assert row == pytest.approx(bounds, abs=0.25)
    assert detect(video, '1', empty=True) == []


@pytest.mark.parametrize('page,rate,speed', [
    ('faint', 30, 20), ('sparse', 60, 25), ('caret', 30, 20),
])
def test_small_scroll_steps(tmp_path, page, rate, speed):
    image = tmp_path / 'page.png'
    if page == 'sparse':
        graph = ("color=white:s=1170x2700,format=gray,"
                 "geq=lum='if(lt(mod(Y,900),40)*between(X,60,500)*lt(mod(X,31),20),40,250)'")
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', graph,
                        '-frames:v', '1', str(image)], check=True, env=CHILD_ENV)
    else:
        draw_page(image, '1170x2700', 52, 30)
    effect = f"crop=1170:2532:0:'{speed}*clip(t-1,0,2)',format=yuv420p"
    if page == 'caret':
        effect += ",drawbox=x=60:y=120:w=3:h=32:c=white:t=fill:enable='lt(mod(t+0.2,1),0.4)'"
    video = tmp_path / 'phone.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-loop', '1', '-framerate', str(rate), '-i', str(image),
                    '-t', '4', '-vf', effect, '-c:v', 'libx264', '-preset', 'veryfast',
                    '-threads', '2', str(video)], check=True, env=CHILD_ENV)
    [row] = detect(video)
    assert row == pytest.approx((1, 3), abs=0.25)


@pytest.mark.parametrize('ink', [45, 52, 70])
def test_cut_between_similar_dark_pages(tmp_path, ink):
    page = draw_page(tmp_path / 'dark.png', '720x2250', ink, 30)
    video = tmp_path / 'dark-cut.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-loop', '1', '-framerate', '30', '-i', str(page),
                    '-t', '3', '-vf', "crop=720:450:0:'1800*gte(n,45)',format=yuv420p",
                    '-c:v', 'libx264', '-preset', 'veryfast', '-threads', '2', '-crf', '23',
                    str(video)], check=True, env=CHILD_ENV)
    assert scores(video)[45] > 0.02
    assert detect(video) == [(1.5, 1.5)]


@pytest.mark.parametrize('size,rate,bitrate,ink,paper', [
    ('720x450', 30, '60k', 52, 30),
    ('1080x2340', 60, '300k', 90, 245),
])
def test_low_bitrate_still(tmp_path, size, rate, bitrate, ink, paper):
    page = draw_page(tmp_path / 'still.png', size, ink, paper)
    video = tmp_path / 'still.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-loop', '1', '-framerate', str(rate), '-i', str(page),
                    '-t', '2', '-pix_fmt', 'yuv420p', '-c:v', 'libx264', '-preset', 'veryfast',
                    '-threads', '2', '-g', str(rate), '-b:v', bitrate, str(video)], check=True, env=CHILD_ENV)
    assert detect(video, empty=True) == []


def test_badge_on_a_busy_page(tmp_path, text_page):
    video = tmp_path / 'badge.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-loop', '1', '-framerate', '30', '-i', str(text_page),
                    '-t', '3', '-vf', "format=yuv420p,drawbox=x=640:y=20:w=30:h=30:c=red:t=fill:enable='gte(n,45)'",
                    '-c:v', 'libx264', '-preset', 'veryfast', '-threads', '2', str(video)],
                   check=True, env=CHILD_ENV)
    assert detect(video) == [(1.5, 1.5)]


@pytest.mark.parametrize('codec,crf,gop,preset', [
    ('libx264', 38, 15, 'veryfast'), ('libx264', 38, 60, 'veryfast'),
    ('libx264', 42, 15, 'veryfast'), ('libx264', 42, 60, 'veryfast'),
    ('libx264', 48, 15, 'veryfast'),
    ('libx265', 42, 60, 'veryfast'), ('libx264', 42, 15, 'medium'),
])
def test_compression_pulses_on_still_text(tmp_path, text_page, codec, crf, gop, preset):
    video = tmp_path / 'pulse.mp4'
    options = (['-keyint_min', '15', '-sc_threshold', '0'] if preset == 'medium'
               else ['-threads', '2'])
    if codec == 'libx265':
        options += ['-x265-params', 'pools=2:log-level=error']
    subprocess.run(['ffmpeg', '-v', 'error', '-loop', '1', '-framerate', '30', '-i', str(text_page),
                    '-t', '6' if preset == 'medium' else '4', '-pix_fmt', 'yuv420p', '-c:v', codec,
                    '-preset', preset, '-crf', str(crf), '-g', str(gop), *options, str(video)],
                   check=True, env=CHILD_ENV)
    assert max(scores(video)[gop::gop]) > 0
    assert detect(video, empty=True) == []


def test_small_real_cut_on_a_keyframe(tmp_path, text_page):
    video = tmp_path / 'popup.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-loop', '1', '-framerate', '30', '-i', str(text_page),
                    '-t', '2', '-vf', "drawbox=x=50:y=200:w=96:h=80:c=black:t=fill:enable='gte(n,30)'",
                    '-pix_fmt', 'yuv420p', '-c:v', 'libx264', '-g', '30', '-sc_threshold', '0',
                    '-crf', '28', str(video)], check=True, env=CHILD_ENV)
    assert scores(video)[30] > 0.02
    assert detect(video) == [(1.0, 1.0)]


@pytest.mark.parametrize('color', ['gray', '0xfbfbfb', '0xfcfcfc'])
def test_cut_keeps_native_pts_and_threshold(tmp_path, color):
    video = clip(tmp_path, STILL + f",drawbox=w=iw:h=ih:c={color}:t=fill:enable='gte(n,31)'")
    assert detect(video) == [(1.033, 1.033)]
    assert detect(video, '1', empty=True) == []
    assert subprocess.run([str(SCENE), str(video), 'bad'], env=CHILD_ENV).returncode == 2


@pytest.mark.parametrize('moving', [False, True])
def test_scene_log_appends_to_dense_cues(tmp_path, moving):
    video = clip(tmp_path, swipe(60, 0.4, back=True) if moving else STILL)
    run = tmp_path / 'run'
    env = {**CHILD_ENV, 'HOME': str(tmp_path), 'TOKENLAYER_BIN': os.environ['TOKENLAYER_BIN']}
    subprocess.run(['bash', str(SCRIPTS/'run-step.sh'), str(run), 'scene', '--', 'bash',
                    str(SCENE), str(video)], check=True, env={**env, 'RUN_STEP_FOREGROUND': '1'})
    assert (run/'logs/scene.exit').read_text().strip() == '0'
    log = (run/'logs/scene.log').read_text()
    cues = run/'cues.tsv'
    if moving:
        assert '\tscene\n' in log
    else:
        assert log.startswith('#') and 'no visual change was detected' in log.lower()
        cues.write_text('0.1\t0.2\tmanual\n')
    with cues.open('a') as out:
        out.write(log)
    for script in ('must-read.py', 'narration-evidence.py'):
        subprocess.run(['python3', str(SCRIPTS/script), 'plan', str(run)], check=True, env=env)
    dense = run / 'dense'
    subprocess.run(['bash', str(SCRIPTS/'dense-windows.sh'), str(video), str(cues), str(dense)],
                   check=True, env={**env, 'DENSE_LOCK_DIR': str(tmp_path/'slots')})
    windows = (dense/'.windows.tsv').read_text().splitlines()
    assert windows == ['0.000\t2.000\t' + ('scene' if moving else 'manual')]
    assert (dense/'frames.tsv').stat().st_size > 0
