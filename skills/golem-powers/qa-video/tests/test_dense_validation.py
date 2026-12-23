"""Exercise real dense sheets with deterministic citations and no reader calls."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
spec = importlib.util.spec_from_file_location('dense_batch', SCRIPTS / 'visual-batch.py')
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='synthetic recording requires ffmpeg')
def test_dense_sheet_citations(tmp_path):
    video = tmp_path / 'motion.mp4'
    cues = tmp_path / 'cues.tsv'
    out = tmp_path / 'dense'
    env = {'PATH': os.environ.get('PATH', os.defpath),
           'HOME': str(tmp_path), 'TMPDIR': str(tmp_path),
           'QA_RUN_DIR': str(out), 'DENSE_LOCK_DIR': str(tmp_path / 'slots')}
    # testsrc includes a clock even on ffmpeg builds without drawtext.
    subprocess.run([
        'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
        'testsrc=size=160x90:rate=10:duration=39:decimals=1',
        '-f', 'lavfi', '-i', 'color=white:size=12x12:rate=10',
        '-filter_complex', 'overlay=x=mod(12*t\\,148):y=10:shortest=1',
        '-pix_fmt', 'yuv420p', str(video),
    ], env=env, check=True, timeout=30)
    cues.write_text('0\t39\tmotion\n')
    subprocess.run(['sh', str(SCRIPTS / 'dense-windows.sh'), str(video), str(cues),
                    str(out), '10', '0', '0'], env=env, check=True, timeout=60)

    sheets = sorted(out.glob('sheet_*.jpg'))
    counts = batch.tile_counts(out / 'index.tsv', sheets)
    assert [counts[str(s)] for s in sheets] == [20] * 19 + [10]
    ledger = {}
    for row in (out / 'frames.tsv').read_text().splitlines():
        name, tile, *_ = row.split('\t')
        ledger.setdefault(name, []).append(int(tile))
    rejected = {}
    for sheet in sheets:
        assert sheet.stat().st_size > 0
        tiles = ledger[sheet.name]
        count = counts[str(sheet)]
        assert tiles == list(range(count))
        finding = f'{sheet}: White box visible from tile {tiles[0]} to tile {tiles[-1]}.'
        result = batch.validate(dict(sheet=str(sheet), finding=finding, ok=True), count)
        if result['state'] != 'READ':
            rejected[sheet.name] = result['cause']
    assert not rejected, f'{len(rejected)} rejected: {next(iter(rejected.values()))}'


@pytest.mark.parametrize('finding,count,state,cause', [
    ('tile 0 to tile 10', 10, 'INVALID', 'out-of-bounds'),
    ('frame -1 to frame 2', 10, 'INVALID', 'out-of-bounds'),
    ('tile 9 to tile 2', 10, 'INVALID', 'unparseable'),
    ('tile 0 to tile', 10, 'INVALID', 'unparseable'),
    ('tile 0 to frame 9', 10, 'INVALID', 'unparseable'),
    ('tile 0 to tile 2.5', 10, 'INVALID', 'unparseable'),
    ('tile 0 to tile 9; tile 10', 10, 'INVALID', 'out-of-bounds'),
    ('CONFLICT: tile 0 to tile 9', 10, 'INVALID', 'conflicting read'),
    ('tile 0 to tile 9', None, 'FAILED', 'tile count unavailable'),
    ('tile 1000000000', 10, 'FAILED', 'malformed output'),
])
def test_bad_dense_findings(finding, count, state, cause):
    item = batch.validate(dict(ok=True, finding=finding), count)
    assert not item['ok'] and item['state'] == state
    assert item['cause'].startswith(cause)


@pytest.mark.parametrize('fatal', ['', 'reader unavailable'])
def test_valid_range_cannot_rescue_failed_read(fatal):
    item = batch.validate(dict(ok=False, fatal=fatal, cause='timeout',
                               finding='frame 0 to frame 9'), 10)
    assert not item['ok'] and item['state'] == 'FAILED'
    assert item['cause'] == (fatal or 'timeout')
