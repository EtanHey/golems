"""Round-trip dense sheet bounds through the real batch CLI, offline."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'


@pytest.fixture(scope='module')
def dense(tmp_path_factory):
    if not all(shutil.which(tool) for tool in ('ffmpeg', 'ffprobe')):
        pytest.skip('dense extraction requires ffmpeg and ffprobe')
    work = tmp_path_factory.mktemp('dense')
    video, cues, out = work/'silent.mp4', work/'cues.tsv', work/'sheets'
    media_env = {'PATH': os.environ['PATH'], 'HOME': str(work)}
    subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-filter_threads', '1',
                    '-f', 'lavfi', '-i', 'testsrc2=size=160x90:rate=10:duration=4',
                    '-an', '-c:v', 'mpeg4', '-threads', '1', video],
                   env=media_env, check=True, timeout=10)
    cues.write_text('0\t2.5\tspill\n3\t3.1\tsingle\n')
    subprocess.run(['sh', SCRIPTS/'dense-windows.sh', video, cues, out, '10', '0', '0'],
                   env={**media_env, 'QA_RUN_DIR': str(work)}, check=True, timeout=30)
    counts = {}
    for line in (out/'index.tsv').read_text().splitlines():
        name, _, _, count, _ = line.split('\t')
        counts[name] = int(count)
    assert list(counts.values()) == [20, 5, 1]
    frames = [line.split('\t') for line in (out/'frames.tsv').read_text().splitlines()]
    for name, count in counts.items():
        assert [int(row[1]) for row in frames if row[0] == name] == list(range(count))
    return out, counts


@pytest.mark.parametrize('invalid', [False, True])
def test_dense_reader_repeats_supplied_bounds(dense, tmp_path, invalid):
    out, counts = dense
    # Echo the actual question, then cite the last tile or one past the end.
    # Derive that position independently from the decoded frame ledger.
    helper = tmp_path/'reader.py'
    helper.write_text("""import sys
from pathlib import Path
sheet = Path(sys.argv[-1])
question = sys.argv[sys.argv.index('--question') + 1]
rows = (sheet.parent/'frames.tsv').read_text().splitlines()
last = max(int(tile) for name, tile, *_ in (r.split('\\t') for r in rows) if name == sheet.name)
tile = last + 1 if question.startswith('Past end.') else last
print('Coverage: 1/1; complete;')
print(f'{sheet}: {question} Tile {tile}: test pattern visible.')
""")
    result = subprocess.run([sys.executable, SCRIPTS/'visual-batch.py', '--index', out/'index.tsv',
                             '--helper', helper, '--workdir', tmp_path, '--concurrency', '1',
                             '--question', 'Past end.' if invalid else 'Last index.'],
                            env={'PATH': os.environ['PATH'], 'HOME': str(tmp_path)},
                            capture_output=True, text=True, timeout=30)
    summary = json.loads(result.stdout)
    rows = [json.loads(line) for line in (tmp_path/'visual/findings.jsonl').read_text().splitlines()]
    assert {Path(row['sheet']).name for row in rows} == set(counts)
    expected = 'INVALID' if invalid else 'READ'
    for name in counts:
        attempts = [row for row in rows if Path(row['sheet']).name == name]
        assert [row['state'] for row in attempts] == [expected] * (2 if invalid else 1), [
            (row['finding'], row['cause']) for row in attempts]
    for row in rows:
        count = counts[Path(row['sheet']).name]
        assert f'0..{count - 1}.' in row['finding']
        assert row['offending_indexes'] == ([count] if invalid else [])
        if invalid:
            assert row['cause'].startswith('out-of-bounds tiles:')
    assert result.returncode == (2 if invalid else 0)
    assert summary['counts'][expected] == len(counts)
