"""Silent, lossless screen motion through the public scene-cues CLI."""
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess

import pytest


SCENE = Path(__file__).resolve().parents[1] / "scripts" / "scene-cues.sh"


def run(work, *args):
    return subprocess.run(args, cwd=work, capture_output=True, text=True, timeout=15,
                          env={"PATH": os.environ["PATH"], "HOME": str(work),
                               "TMPDIR": str(work)})


def clip(work, kind):
    # A viewport held still for half a second, moving two pixels per frame
    # for one second, then held again. No edit or fade at either end.
    travel = "2*clip(n-14,0,30)"
    if kind == "slow":
        # One pixel per frame for two seconds.
        travel = "clip(n-14,0,60)"
    x = travel if kind in ("swipe", "mixed") else "0"
    y = travel if kind in ("scroll", "slow") else "0"
    layout = "drawbox=x=92:y=32:w=104:h=96:c=0x999999:t=fill"
    if kind in ("scroll", "slow"):
        # Faint bars for the slow scroll: about 1.6% of change per half
        # second and 3.2% per second.
        shade = "0xefefef" if kind == "slow" else "0xdedede"
        layout = ",".join(f"drawbox=x=32:y={top}:w=76:h=8:c={shade}:t=fill"
                          for top in range(6, 220, 32))
    if kind == "cut":
        layout = "drawbox=c=black:t=fill:enable='gte(n,23)'"
    if kind == "partial":
        layout = "drawbox=x=0:y=0:w=60:h=40:c=0x808080:t=fill:enable='gte(n,23)'"
    if kind == "mixed":
        layout += ",drawbox=c=black:t=fill:enable='gte(n,28)'"
    seconds = 3 if kind == "slow" else 2
    source = f"color=white:s=320x240:r=30:d={seconds},{layout},crop=240:160:'{x}':'{y}'"
    path = work / f"silent {kind}.mkv"
    result = run(work, "ffmpeg", "-v", "error", "-f", "lavfi", "-i", source,
                 "-an", "-c:v", "ffv1", "-threads", "1", path)
    assert result.returncode == 0, result.stderr
    return path


@pytest.mark.parametrize("kind", ["swipe", "scroll"])
def test_gradual_motion_below_cut_threshold(tmp_path, kind):
    video = clip(tmp_path, kind)
    probe = run(tmp_path, "ffmpeg", "-v", "error", "-i", video, "-vf",
                "select='gte(scene,0)',metadata=print:key=lavfi.scene_score:file=-",
                "-an", "-f", "null", "-")
    assert probe.returncode == 0, probe.stderr
    scores = [float(s) for s in re.findall(r"lavfi.scene_score=(\S+)", probe.stdout)]
    assert len(scores) == 60 and 0 < max(scores) < 0.02
    result = run(tmp_path, SCENE, video)
    assert result.returncode == 0, result.stderr
    print(kind, "peak scene score", max(scores), "cues", repr(result.stdout))
    rows = result.stdout.splitlines()
    assert 1 <= len(rows) <= 2
    times = []
    for row in rows:
        start, end, label = row.split("\t")
        assert re.fullmatch(r"\d+\.\d{3}", start) and start == end and label == "scene"
        times.append(float(start))
    assert times == sorted(set(times))
    assert 0.5 <= times[0] <= 0.8 and times[-1] <= 1.467
    assert all(round(round(t * 30) / 30, 3) == t for t in times)
    assert run(tmp_path, SCENE, video, "0.02").stdout == result.stdout
    high = run(tmp_path, SCENE, video, "1")
    assert high.returncode == 0 and high.stdout == ""


def test_slow_scroll_adds_up_over_a_second(tmp_path):
    result = run(tmp_path, SCENE, clip(tmp_path, "slow"))
    assert result.returncode == 0, result.stderr
    times = [float(row.split("\t")[0]) for row in result.stdout.splitlines()]
    # Motion runs from 0.467 s to 2.467 s; cues are at least a second apart.
    assert times and all(0.5 <= t <= 2.467 for t in times)
    assert all(b - a >= 1 for a, b in zip(times, times[1:]))


def test_static_is_inconclusive(tmp_path):
    result = run(tmp_path, SCENE, clip(tmp_path, "static"))
    assert result.returncode == 0 and result.stdout == ""
    # run-step combines stderr and stdout into a log appended to cues.tsv.
    assert "inconclusive" in result.stderr.lower()
    assert all(line.startswith("#") for line in result.stderr.splitlines())


def test_cut_and_threshold(tmp_path):
    video = clip(tmp_path, "cut")
    result = run(tmp_path, SCENE, video)
    assert result.returncode == 0 and result.stdout == "0.767\t0.767\tscene\n"
    high = run(tmp_path, SCENE, video, "1")
    assert high.returncode == 0 and high.stdout == ""
    assert run(tmp_path, SCENE, video, "invalid").returncode == 2


def test_threshold_matches_ffmpeg_scene_score(tmp_path):
    # A partial cut: the threshold still compares against ffmpeg's own
    # scene score, so a value just under it lists the cut and one just over
    # it does not.
    video = clip(tmp_path, "partial")
    probe = run(tmp_path, "ffmpeg", "-v", "error", "-i", video, "-vf",
                "select='gte(scene,0)',metadata=print:key=lavfi.scene_score:file=-",
                "-an", "-f", "null", "-")
    assert probe.returncode == 0, probe.stderr
    score = max(float(s) for s in re.findall(r"lavfi.scene_score=(\S+)", probe.stdout))
    assert 0.05 < score < 0.5
    below = run(tmp_path, SCENE, video, f"{score - 0.001:.6f}")
    assert below.returncode == 0 and below.stdout == "0.767\t0.767\tscene\n"
    above = run(tmp_path, SCENE, video, f"{score + 0.001:.6f}")
    assert above.returncode == 0 and above.stdout == ""


def test_cut_during_motion_cooldown(tmp_path):
    result = run(tmp_path, SCENE, clip(tmp_path, "mixed"))
    assert result.returncode == 0, result.stderr
    rows = result.stdout.splitlines()
    assert len(rows) == 2
    assert 0.5 <= float(rows[0].split("\t")[0]) <= 0.8
    assert rows[1] == "0.933\t0.933\tscene"


def test_decode_failure_is_not_an_empty_success(tmp_path):
    video = tmp_path / "broken.mkv"
    video.write_bytes(b"invalid video")
    result = run(tmp_path, SCENE, video)
    assert result.returncode == 1 and not result.stdout
    assert "ffmpeg failed" in result.stderr and "inconclusive" not in result.stderr.lower()


def test_truncated_file_is_an_error_not_a_short_list(tmp_path):
    # The demuxer stops half way with exit 0; the cut lies in the lost half.
    whole = clip(tmp_path, "cut").read_bytes()
    video = tmp_path / "truncated.mkv"
    video.write_bytes(whole[: len(whole) * 2 // 3])
    result = run(tmp_path, SCENE, video)
    assert result.returncode == 1 and result.stdout == ""
    assert "ffmpeg failed" in result.stderr and "inconclusive" not in result.stderr.lower()


@pytest.mark.parametrize("status,diagnostic", [
    (0, "[null] timestamp diagnostic"),
    (7, "complete\\n[null] timestamp diagnostic"),
    (0, "complete\\n[in#0/matroska,webm @ 0x1] File ended prematurely"),
])
def test_diagnostics_never_become_cues_or_signal_success(tmp_path, status, diagnostic):
    video = clip(tmp_path, "cut")
    # Decode normally, then inject diagnostics even on builds whose null
    # muxer stays quiet. A stderr line matching the completion marker must
    # not publish the real cut when ffmpeg fails after writing its metadata,
    # and an input error fails the scan even when ffmpeg exits 0.
    wrapper = tmp_path / "ffmpeg"
    wrapper.write_text(
        "#!/bin/sh\n"
        f'{shlex.quote(shutil.which("ffmpeg"))} "$@" || exit 1\n'
        f"printf '{diagnostic}' >&2\n"
        f"exit {status}\n"
    )
    wrapper.chmod(0o755)
    result = subprocess.run(
        [SCENE, video], cwd=tmp_path, capture_output=True, text=True, timeout=15,
        env={"PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
             "HOME": str(tmp_path), "TMPDIR": str(tmp_path)},
    )
    if status or "[in#" in diagnostic:
        assert result.returncode == 1 and result.stdout == ""
        assert diagnostic.rsplit("\\n", 1)[-1] in result.stderr
        assert "ffmpeg failed" in result.stderr
    else:
        assert result.returncode == 0 and result.stdout == "0.767\t0.767\tscene\n"
        # run-step merges stderr into the TSV, even without a final newline.
        assert all(line.startswith("#") for line in result.stderr.splitlines())
        assert not result.stderr or result.stderr.endswith("\n")
