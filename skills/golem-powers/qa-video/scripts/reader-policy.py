#!/usr/bin/env python3
"""Run-bound cost admission and successful gather evidence, never credentials."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import sys
import subprocess
import tempfile
import time
import uuid

NO_READS = 'TOOLING FAILURE: no frames were read (no frames read); STOP, no QA verdict'
MAX_IMAGE_EDGE = 2000
# Claude Code 2.1.336's attachment input byte budget. A live read preserved
# a 498,537-byte JPEG but converted 587,620- and 886,758-byte PNGs.
MAX_IMAGE_BYTES = 512_000


def image_dimensions(path):
    output = subprocess.check_output([
        'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
        'stream=codec_name,width,height', '-of', 'csv=p=0', path,
    ], stderr=subprocess.PIPE, text=True, timeout=15)
    codec, width, height = output.strip().split(',')
    if codec not in ('png', 'mjpeg') or min(int(width), int(height)) < 1:
        raise ValueError('expected a still image with positive dimensions')
    return codec, int(width), int(height)


def encode_upload(source, codec, width, height):
    command = [
        'ffmpeg', '-v', 'error', '-xerror', '-nostdin', '-i', source,
        '-vf', f'scale={width}:{height}', '-frames:v', '1',
    ]
    output = ['-threads', '1', '-f', 'image2pipe', '-']
    if codec == 'png':
        data = subprocess.check_output(
            [*command, '-c:v', 'png', '-compression_level', '9', *output],
            stderr=subprocess.PIPE, timeout=30,
        )
        if 0 < len(data) <= MAX_IMAGE_BYTES:
            return 'png', data

    # Keep the target dimensions and use the highest quality that fits.
    pixel_format = ['-pix_fmt', 'yuvj444p'] if codec == 'png' else []
    for quality in (2, 4, 6, 8, 12, 18, 24):
        data = subprocess.check_output(
            [*command, '-c:v', 'mjpeg', *pixel_format, '-q:v', str(quality), *output],
            stderr=subprocess.PIPE, timeout=30,
        )
        if 0 < len(data) <= MAX_IMAGE_BYTES:
            return 'mjpeg', data
    raise ValueError(f'could not encode within {MAX_IMAGE_BYTES} bytes at {width}x{height}')


def prepare_upload(source, directory):
    """Return the upload path, its digest and the source digest."""
    try:
        original = source.read_bytes()
        source_sha = hashlib.sha256(original).hexdigest()
        codec, width, height = image_dimensions(source)
        edge = max(width, height)
        if edge <= MAX_IMAGE_EDGE and len(original) <= MAX_IMAGE_BYTES:
            return str(source), source_sha, source_sha

        target = min(MAX_IMAGE_EDGE, edge)
        width = max(1, width * target // edge)
        height = max(1, height * target // edge)
        codec, data = encode_upload(source, codec, width, height)

        digest = hashlib.sha256(data).hexdigest()
        suffix = '.png' if codec == 'png' else '.jpg'
        directory.mkdir(parents=True, exist_ok=True)
        upload = directory / f'{digest}{suffix}'
        with tempfile.NamedTemporaryFile(dir=directory, suffix=suffix, delete=False) as pending:
            temp = Path(pending.name)
            try:
                pending.write(data)
                pending.flush()
                if image_dimensions(temp) != (codec, width, height):
                    raise ValueError(f'could not encode within {MAX_IMAGE_EDGE} px')
                temp.replace(upload)
            finally:
                temp.unlink(missing_ok=True)
        return str(upload), digest, source_sha
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise ValueError(f'IMAGE_ADMISSION_FAILED: {source}: {error}') from None


def validate_image(row, image):
    upload = row.get('upload_paths', {}).get(image, image)
    source_sha = row.get('source_sha256', {}).get(image)
    if (image not in row['image_sha256']
            or row['image_sha256'][image] != hashlib.sha256(Path(upload).read_bytes()).hexdigest()
            or (source_sha is not None and source_sha != hashlib.sha256(Path(image).read_bytes()).hexdigest())):
        raise ValueError('COST_ADMISSION_REQUIRED: image outside admitted run or bytes changed')


def save(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix('.new')
    pending.write_text(json.dumps(row, indent=2)+'\n')
    pending.replace(path)


def begin(work, auth=None):
    row = {'run_id': str(uuid.uuid4()), 'started_ns': time.time_ns()}
    save(Path(work)/'visual/run.json', row)
    save(Path(work)/'visual/cost-admission.json', {**row, **(auth or {}), 'status': 'PENDING', 'sheets': []})
    return row


def index_images(index):
    index = Path(index)
    return list(dict.fromkeys(str((index.parent/line.split('\t')[0]).resolve())
        for line in index.read_text().splitlines() if line and not line.startswith('#')
        and line.split('\t')[0] not in ('sheet', 'sheet_file')))


def authorization(row):
    if 'authorized_usd' not in row and 'authorized_by' not in row:
        return 5
    amount, who = row.get('authorized_usd'), row.get('authorized_by')
    if (type(amount) not in (int, float) or not math.isfinite(amount) or amount <= 0
            or not isinstance(who, str) or not who.strip()):
        raise ValueError('COST_HOLD: positive finite authorized-usd and non-empty authorized-by required')
    return amount


def admit_cost(sheets, price=0.10, ceiling=5):
    if not math.isfinite(price) or price <= 0:
        raise ValueError('positive finite price-per-sheet-usd required')
    estimate = round(sheets*price, 6)
    print(f'Visual cost estimate: {sheets} sheets x ${price:.2f} = ${estimate:.2f} '
          '(planning allowance including one retry; actual billing may differ)', file=sys.stderr)
    if not math.isfinite(estimate) or estimate > ceiling:
        if ceiling == 5:
            raise ValueError('COST_HOLD: estimate exceeds $5; stop and state cost before reading')
        raise ValueError(f'COST_HOLD: estimate ${estimate:.2f} exceeds authorized ${ceiling:.2f}')
    return estimate


def admit(work, images, price=.10, authorized_usd=None, authorized_by=None):
    work = Path(work).resolve()
    run_path = work/'visual/run.json'
    run = json.loads(run_path.read_text()) if run_path.is_file() else begin(work)
    images = list(dict.fromkeys(str(Path(p).resolve()) for p in images))
    old_path = work/'visual/cost-admission.json'
    previous = {}
    auth = {} if authorized_usd is None and authorized_by is None else {
        'authorized_usd': authorized_usd, 'authorized_by': authorized_by}
    authorization(auth)
    if old_path.is_file():
        old = json.loads(old_path.read_text())
        if old.get('run_id') == run['run_id']:
            authorization(old)  # corrupt prior authorization must fail closed
            if not auth:
                if old.get('status') == 'ADMITTED' and not 0 <= old['estimated_usd'] <= authorization(old):
                    raise ValueError('COST_HOLD: recorded estimate exceeds authorization')
                auth = {k: old[k] for k in ('authorized_usd', 'authorized_by') if k in old}
            images = list(dict.fromkeys(old.get('sheets', []) + images))
            price = max(price, old.get('price_per_sheet_usd', price))
            if old.get('status') == 'ADMITTED' and 'upload_paths' in old:
                previous = old
    row = {**run, **auth, 'sheets': images, 'price_per_sheet_usd': price, 'status': 'PENDING'}
    try:
        row['estimated_usd'] = round(len(images)*price, 6)
        admit_cost(len(images), price, authorization(row))
        if not images:
            raise ValueError('COST_PENDING: no sheets yet; extract then admit the whole index')
        row.update(image_sha256={}, upload_paths={}, source_sha256={})
        directory = work/'visual/uploads'/run['run_id']
        for image in images:
            if image in previous.get('image_sha256', {}):
                validate_image(previous, image)
                digest = previous['image_sha256'][image]
                upload = previous['upload_paths'].get(image, image)
                source_sha = previous['source_sha256'].get(image, digest)
            else:
                upload, digest, source_sha = prepare_upload(Path(image), directory)
            row['image_sha256'][image] = digest
            if upload != image:
                row['upload_paths'][image] = upload
                row['source_sha256'][image] = source_sha
        row['status'] = 'ADMITTED'
    except (ValueError, OSError) as error:
        row['status'] = 'COST_HOLD'
        save(work/'visual/cost-admission.json', row)
        raise ValueError(str(error)) from None
    save(work/'visual/cost-admission.json', row)
    return work/'visual/cost-admission.json'


def validate(admission, images):
    if not admission:
        raise ValueError('COST_ADMISSION_REQUIRED: admit the whole run before reading')
    path = Path(admission).resolve()
    row = json.loads(path.read_text())
    run = json.loads((path.parent/'run.json').read_text())
    if row.get('status') != 'ADMITTED' or row.get('run_id') != run.get('run_id'):
        raise ValueError('COST_ADMISSION_REQUIRED: missing, held or stale run admission')
    ceiling = authorization(row)
    price = row['price_per_sheet_usd']
    if type(price) not in (int, float) or not math.isfinite(price) or price <= 0:
        raise ValueError('COST_HOLD: positive finite price-per-sheet-usd required')
    estimate = round(len(row['sheets']) * price, 6)
    if not math.isfinite(estimate) or row['estimated_usd'] != estimate:
        raise ValueError('COST_HOLD: recorded estimate does not match sheet count times price')
    if not 0 <= row['estimated_usd'] <= ceiling:
        if ceiling == 5:
            raise ValueError('COST_HOLD: run estimate exceeds $5')
        raise ValueError(f'COST_HOLD: run estimate ${row["estimated_usd"]:.2f} exceeds ${ceiling:.2f}')
    for image in images:
        image = str(Path(image).resolve())
        if image not in row['sheets']:
            raise ValueError('COST_ADMISSION_REQUIRED: image outside admitted run or bytes changed')
        validate_image(row, image)
    return row


def check(work, transcript, provider_sessions=(), *, read_thread=None, read_hub=None):
    """Only fresh native evidence can earn gathering; local summaries never do."""
    work = Path(work).resolve()
    try:
        admission = validate(work/'visual/cost-admission.json', [])
        import importlib.util
        spec = importlib.util.spec_from_file_location('t3_receipt', Path(__file__).with_name('t3-read-receipt.py'))
        reader = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reader)
        allowed = set(admission['sheets'])
        for path in work.rglob('helper-receipts/*.json'):
            try:
                row = json.loads(path.read_text())
                if (row.get('provider') != 't3-attachment' or row.get('run_id') != admission['run_id']
                        or row.get('exit_code') != 0 or row.get('failure')):
                    continue
                for session in provider_sessions:
                    if Path(session).stem != row.get('provider_session_id'):
                        continue
                    verified = reader.verify(work, row, session, **({'read_thread': read_thread} if read_thread else {}),
                                             **({'read_hub': read_hub} if read_hub else {}))
                    if any(row.get(k) != verified[k] for k in verified):
                        continue  # Hashes/counts/findings must match the fresh source, not the receipt.
                    for image in verified['image_sha256']:
                        image = Path(image).resolve()
                        if (str(image) in allowed and image.is_relative_to(work)
                                and 'must-read' not in image.relative_to(work).parts):
                            return
            except (OSError, ValueError, TypeError, AttributeError, KeyError, StopIteration,
                    subprocess.SubprocessError):
                continue
    except (OSError, ValueError, KeyError, TypeError):
        pass
    raise ValueError(NO_READS)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == 'validate':
        validate(sys.argv[2], sys.argv[3:])
    elif len(sys.argv) > 1 and sys.argv[1] == 'upload-path':
        path, image = sys.argv[2:]
        image = str(Path(image).resolve())
        row = validate(path, [image])
        print(row.get('upload_paths', {}).get(image, image))
    elif len(sys.argv) > 1 and sys.argv[1] in ('plan', 'admit'):
        p = argparse.ArgumentParser()
        p.add_argument('action'); p.add_argument('work', type=Path)
        p.add_argument('--index', type=Path)
        p.add_argument('--price-per-sheet-usd', type=float, default=.10)
        p.add_argument('--authorized-usd', type=float)
        p.add_argument('--authorized-by')
        p.add_argument('images', nargs='*')
        a = p.parse_args()
        auth = {} if a.authorized_usd is None and a.authorized_by is None else {
            'authorized_usd': a.authorized_usd, 'authorized_by': a.authorized_by}
        authorization(auth)
        if a.action == 'plan':
            begin(a.work, auth)
        index = a.index or a.work/'dense/index.tsv'
        if not a.images and not index.is_file() and a.action == 'plan':
            print('COST_PENDING: whole-run index not ready; admit after extraction, before ANY reader', file=sys.stderr)
            return
        admit(a.work, a.images or index_images(index), a.price_per_sheet_usd,
              a.authorized_usd, a.authorized_by)
    else:
        p = argparse.ArgumentParser()
        p.add_argument('work'); p.add_argument('transcript')
        p.add_argument('--provider-session', action='append', default=[])
        a = p.parse_args()
        check(a.work, a.transcript, a.provider_session)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(3)
