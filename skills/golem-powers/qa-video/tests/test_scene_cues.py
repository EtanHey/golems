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
    x = travel if kind in ("swipe", "mixed") else "0"
    y = travel if kind == "scroll" else "0"
    layout = "drawbox=x=92:y=32:w=104:h=96:c=0x999999:t=fill"
    if kind == "scroll":
        layout = ",".join(f"drawbox=x=32:y={top}:w=76:h=8:c=0xdedede:t=fill"
                          for top in range(6, 220, 32))
    if kind == "cut":
        layout = "drawbox=c=black:t=fill:enable='gte(n,23)'"
    if kind == "mixed":
        layout += ",drawbox=c=black:t=fill:enable='gte(n,28)'"
    source = f"color=white:s=320x240:r=30:d=2,{layout},crop=240:160:'{x}':'{y}'"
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


@pytest.mark.parametrize("status", [0, 7])
def test_diagnostics_never_become_cues_or_signal_success(tmp_path, status):
    video = clip(tmp_path, "cut")
    # Decode normally, then inject diagnostics even on builds whose null
    # muxer stays quiet. A stderr line matching the completion marker must
    # not publish the real cut when ffmpeg fails after writing its metadata.
    wrapper = tmp_path / "ffmpeg"
    wrapper.write_text(
        "#!/bin/sh\n"
        f'{shlex.quote(shutil.which("ffmpeg"))} "$@" || exit 1\n'
        "printf 'complete\\n[null] timestamp diagnostic' >&2\n"
        f"exit {status}\n"
    )
    wrapper.chmod(0o755)
    result = subprocess.run(
        [SCENE, video], cwd=tmp_path, capture_output=True, text=True, timeout=15,
        env={"PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
             "HOME": str(tmp_path), "TMPDIR": str(tmp_path)},
    )
    if status:
        assert result.returncode == 1 and result.stdout == ""
        assert "timestamp diagnostic" in result.stderr and "ffmpeg failed" in result.stderr
    else:
        assert result.returncode == 0 and result.stdout == "0.767\t0.767\tscene\n"
        # run-step merges stderr into the TSV, even without a final newline.
        assert all(line.startswith("#") for line in result.stderr.splitlines())
        assert not result.stderr or result.stderr.endswith("\n")
