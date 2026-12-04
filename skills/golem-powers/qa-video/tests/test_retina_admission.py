"""Exercise the real admission CLI with synthetic attachment images."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

POLICY = Path(__file__).resolve().parents[1] / 'scripts/reader-policy.py'


def policy(*args):
    return subprocess.run([sys.executable, POLICY, *map(str, args)], capture_output=True, text=True)


def dimensions(path):
    result = subprocess.check_output([
        'ffprobe', '-v', 'error', '-show_entries', 'stream=width,height',
        '-of', 'csv=p=0', path,
    ], text=True)
    return tuple(map(int, result.strip().split(',')))


@pytest.mark.parametrize('name,size', [
    ('frame.png', '3456x2234'),
    ('crop.png', '1220x2712'),
    ('sheet.jpg', '2400x1600'),
    ('detailed.png', '1920x1080'),
    ('fitting.jpg', '1200x800'),
])
def test_admission_bounds_attachment_and_preserves_source(tmp_path, name, size):
    source = tmp_path / name
    encoding = ['-vf', 'noise=alls=16:all_seed=42'] if name == 'detailed.png' else []
    subprocess.run([
        'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'testsrc2=size={size}',
        '-frames:v', '1', '-threads', '1', *encoding, source,
    ], check=True)
    original = source.read_bytes()
    source_edge = max(dimensions(source))
    fits = source_edge <= 2000 and len(original) <= 512000
    assert fits == (name == 'fitting.jpg')
    if name == 'sheet.jpg':
        index = tmp_path / 'index.tsv'
        index.write_text(f'{name}\t1.500\t10\t2\tfixture\n')
        args = ('--index', index)
    else:
        args = (source,)
    result = policy('admit', tmp_path, *args)
    assert result.returncode == 0, result.stderr
    admission = tmp_path / 'visual/cost-admission.json'
    row = json.loads(admission.read_text())
    upload = Path(row.get('upload_paths', {}).get(str(source), source))
    assert max(dimensions(upload)) == min(source_edge, 2000)
    assert upload.stat().st_size <= 512000
    assert (upload == source) == fits
    assert source.read_bytes() == original
    assert row['image_sha256'][str(source)] == hashlib.sha256(upload.read_bytes()).hexdigest()
    assert policy('upload-path', admission, source).stdout.strip() == str(upload)
    assert policy('validate', admission, source).returncode == 0
    assert policy('admit', tmp_path, *args).returncode == 0
    assert json.loads(admission.read_text()) == row
    if not fits:
        assert row['source_sha256'][str(source)] == hashlib.sha256(original).hexdigest()
    upload.write_bytes(b'tampered')
    assert policy('validate', admission, source).returncode == 3


def test_invalid_image_holds_admission(tmp_path):
    source = tmp_path / 'broken.png'
    source.write_bytes(b'not an image')
    result = policy('admit', tmp_path, source)
    assert result.returncode == 3
    assert 'IMAGE_ADMISSION_FAILED' in result.stderr
    assert json.loads((tmp_path / 'visual/cost-admission.json').read_text())['status'] == 'COST_HOLD'
