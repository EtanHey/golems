#!/usr/bin/env python3
"""Run-bound cost admission and successful gather evidence, never credentials."""
import argparse
import fcntl
from functools import wraps
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import sys
import subprocess
import tempfile
import time
import uuid

NO_READS = 'TOOLING FAILURE: no frames were read (no frames read); STOP, no QA verdict'
MAX_IMAGE_EDGE = 2000
DEFAULT_TOKENLAYER = Path.home() / 'Gits/tokenlayer/bin/tokenlayer'
FALLBACK_USD_PER_STILL = .10
MAX_WEEKLY_PCT = 2
MAX_STILLS = 200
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


def single_writer(operation):
    """Hold a stable per-workdir lock from the first read through publication."""
    @wraps(operation)
    def locked(work, *args, **kwargs):
        logs = Path(work)/'logs'
        logs.mkdir(parents=True, exist_ok=True)
        with (logs/'reader-policy.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError('Reader policy busy; retry after the current writer finishes') from None
            return operation(work, *args, **kwargs)
    return locked


@single_writer
def begin(work, auth=None):
    return _begin(work, auth)


def _begin(work, auth=None):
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


def admit_cost(sheets, price=FALLBACK_USD_PER_STILL, ceiling=5, basis=None):
    if not math.isfinite(price) or price <= 0:
        raise ValueError('positive finite price-per-sheet-usd required')
    estimate = round(sheets*price, 6)
    price_text = f'{price:.2f}' if round(price, 2) == price else str(price)
    basis = basis or 'planning allowance including one retry; actual billing may differ'
    print(f'Visual cost estimate: {sheets} sheets x ${price_text} = ${estimate:.2f} '
          f'(basis: {basis})', file=sys.stderr)
    if not math.isfinite(estimate) or estimate > ceiling:
        if ceiling == 5:
            raise ValueError('COST_HOLD: estimate exceeds $5; stop and state cost before reading')
        raise ValueError(f'COST_HOLD: estimate ${estimate:.2f} exceeds authorized ${ceiling:.2f}')
    return estimate


def nonnegative(value):
    try:
        return type(value) in (int, float) and math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def session_arguments(workdirs):
    sessions = {}
    for work in dict.fromkeys(Path(directory).resolve() for directory in workdirs):
        for path in sorted(work.rglob('helper-receipts/*.json')):
            try:
                row = json.loads(path.read_text())
                session = row.get('provider_session_id')
                if not isinstance(session, str) or not re.fullmatch(r'[0-9a-f-]{36}', session):
                    continue
                attachments = row.get('source_send', {}).get('attachments')
                count = len(attachments) if isinstance(attachments, list) else row.get('read_count')
                if type(count) is int and count > 0:
                    sessions[session] = max(count, sessions.get(session, 0))
            except (OSError, ValueError, AttributeError):
                continue
    return [arg for session, count in sessions.items() for arg in ('--session', f'{session}:{count}')]


def read_cost(work, history):
    try:
        model = subprocess.check_output([
            sys.executable, Path(__file__).with_name('model-role.py'), 'claude.subagent.cheap',
        ], stderr=subprocess.PIPE, text=True, timeout=5).strip()
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}, 'reader model lookup failed'
    if not model:
        return {}, 'reader model lookup returned no model'
    try:
        result = subprocess.run([
            os.environ.get('TOKENLAYER_BIN') or DEFAULT_TOKENLAYER, 'read-cost', '--model', model,
            *session_arguments([work, *history]),
        ], capture_output=True, text=True, timeout=20)
        if result.returncode:
            return {}, f'exit {result.returncode}'
        quote = json.loads(result.stdout)
        if (not isinstance(quote, dict) or quote.get('route') not in
                ('subscription', 'metered', 'mixed', 'unknown')
                or not isinstance(quote.get('route_basis'), dict)
                or any(key not in quote or (quote[key] is not None and not nonnegative(quote[key]))
                       for key in ('tokens_per_image', 'weekly_pct_per_mtok', 'usd_per_image'))):
            return {}, 'invalid response'
        basis = quote['route_basis']
        for key in ('oauth', 'api_key', 'other'):
            count = basis.get(key)
            if type(count) is not int or count < 0:
                return {}, f'invalid route_basis.{key} count'
        if basis['other'] > 0:
            return {'route_basis': basis}, 'route_basis.other > 0'
        return quote, 'route unknown' if quote['route'] == 'unknown' else None
    except subprocess.TimeoutExpired:
        return {}, 'timed out'
    except OSError:
        return {}, 'binary unavailable'
    except ValueError:
        return {}, 'invalid JSON'


def subscription_cost(row):
    count = len(row['sheets'])
    tokens = row['tokens_per_image']
    source = row['tokens_per_image_source']
    if tokens is None:
        # Apply Anthropic's approximate image-token formula to the actual upload dimensions.
        pixels = 0
        for image in row['sheets']:
            _, width, height = image_dimensions(row['upload_paths'].get(image, image))
            pixels += width * height
        tokens = pixels / 750 / count
        source = 'fallback estimate, no history'
    total = tokens * count
    rate = row['weekly_pct_per_mtok']
    weekly = total / 1_000_000 * rate if rate is not None else None
    row.update(tokens_per_image=tokens, tokens_per_image_source=source,
               estimated_tokens=total, estimated_weekly_pct=weekly)
    estimate = f'Visual cost estimate: {count} stills x {tokens:g} tokens = {total:,.0f} tokens'
    if weekly is None:
        print(f'{estimate} (basis: {source}); weekly share unmeasured; '
              f'fallback stills ceiling: {row["max_stills"]}', file=sys.stderr)
    else:
        print(f'{estimate} ~ {weekly:g}% of the weekly limit (basis: {source}; '
              f'tokenlayer weekly history; ceiling: {row["max_weekly_pct"]:g}%)', file=sys.stderr)
    validate_subscription(row)


def validate_subscription(row):
    count = len(row['sheets'])
    tokens = row['tokens_per_image']
    rate = row['weekly_pct_per_mtok']
    ceiling = row['max_weekly_pct']
    max_stills = row['max_stills']
    if (not count or not nonnegative(tokens) or tokens == 0
            or row['tokens_per_image_source'] not in ('proxy_usage sessions', 'fallback estimate, no history')
            or not nonnegative(ceiling) or not 0 < ceiling <= 100
            or type(max_stills) is not int or max_stills < 1
            or (rate is not None and not nonnegative(rate))):
        raise ValueError('COST_HOLD: invalid recorded subscription estimate or ceiling')
    total = tokens * count
    weekly = total / 1_000_000 * rate if rate is not None else None
    if (not nonnegative(row['estimated_tokens']) or row['estimated_tokens'] != total
            or (weekly is not None and not nonnegative(row['estimated_weekly_pct']))
            or row['estimated_weekly_pct'] != weekly):
        raise ValueError('COST_HOLD: recorded subscription estimate does not match admitted stills')
    if weekly is None and count > max_stills:
        raise ValueError(f'COST_HOLD: {count} stills exceed fallback stills ceiling {max_stills}')
    if weekly is not None and weekly > ceiling:
        raise ValueError(f'COST_HOLD: estimated weekly share exceeds ceiling of {ceiling:g}%')


@single_writer
def admit(work, images, price=None, authorized_usd=None, authorized_by=None, *,
          history=(), max_weekly_pct=MAX_WEEKLY_PCT, max_stills=MAX_STILLS):
    work = Path(work).resolve()
    run_path = work/'visual/run.json'
    run = json.loads(run_path.read_text()) if run_path.is_file() else _begin(work)
    images = list(dict.fromkeys(str(Path(p).resolve()) for p in images))
    old_path = work/'visual/cost-admission.json'
    previous = {}
    auth = {} if authorized_usd is None and authorized_by is None else {
        'authorized_usd': authorized_usd, 'authorized_by': authorized_by}
    if old_path.is_file():
        old = json.loads(old_path.read_text())
        if old.get('run_id') == run['run_id']:
            if old.get('status') == 'ADMITTED':
                validate_cost(old)
                if 'upload_paths' in old:
                    previous = old
            if not auth:
                auth = {k: old[k] for k in ('authorized_usd', 'authorized_by') if k in old}
            if price is not None:
                price = max(price, old.get('price_per_sheet_usd', price))
            images = list(dict.fromkeys(old.get('sheets', []) + images))
    row = {**run, **auth, 'sheets': images, 'status': 'PENDING'}
    try:
        ceiling = authorization(auth)
        if not images:
            raise ValueError('COST_PENDING: no sheets yet; extract then admit the whole index')
        # Explicit prices are only used by the legacy evaluation adapter.
        quote, fallback = read_cost(work, history) if price is None else ({}, None)
        route = quote.get('route', 'unknown')
        subscription = route == 'subscription'
        tokens = quote.get('tokens_per_image') or None
        row.update(route=route, route_basis=quote.get('route_basis'),
                   unit='stills+weekly_pct' if subscription else 'usd',
                   tokens_per_image=tokens, tokens_per_image_source='proxy_usage sessions' if tokens else None,
                   fallback_reason=fallback)
        if subscription:
            if (not nonnegative(max_weekly_pct) or not 0 < max_weekly_pct <= 100
                    or type(max_stills) is not int or max_stills < 1):
                raise ValueError('COST_HOLD: positive stills ceiling and weekly ceiling in (0, 100] required')
            row.update(weekly_pct_per_mtok=quote['weekly_pct_per_mtok'],
                       max_weekly_pct=max_weekly_pct, max_stills=max_stills)
            reasons = []
            if tokens is None:
                reasons.append('no token history')
            if row['weekly_pct_per_mtok'] is None:
                reasons.append('weekly share unmeasured')
            row['fallback_reason'] = ', '.join(reasons) or None
            if tokens is not None:
                subscription_cost(row)
        else:
            row.update(ceiling_usd=ceiling)
            if fallback:
                price = FALLBACK_USD_PER_STILL
                label = ('tokenlayer route unknown' if fallback == 'route unknown'
                         else f'tokenlayer unavailable ({fallback})')
                print(f'{label}: fallback ${price:.2f}/still '
                      'planning allowance, no-data fallback', file=sys.stderr)
            if price is None:
                price = quote['usd_per_image']
                if not price:
                    raise ValueError('COST_HOLD: tokenlayer has no USD per-still estimate for this route')
            row.update(price_per_sheet_usd=price, estimated_usd=round(len(images)*price, 6))
            admit_cost(len(images), price, ceiling, 'tokenlayer price' if quote and not fallback else None)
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
        if subscription and tokens is None:
            subscription_cost(row)
        row['status'] = 'ADMITTED'
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        row['status'] = 'COST_HOLD'
        save(work/'visual/cost-admission.json', row)
        raise ValueError(str(error)) from None
    save(work/'visual/cost-admission.json', row)
    return work/'visual/cost-admission.json'


def validate_cost(row):
    if row.get('route') == 'subscription' and row.get('unit') == 'stills+weekly_pct':
        validate_subscription(row)
        return
    # Pre-tokenlayer admissions have neither route nor unit.
    if ('route' in row or 'unit' in row) and (
            row.get('unit') != 'usd' or row.get('route') not in ('metered', 'mixed', 'unknown')):
        raise ValueError('COST_HOLD: route and admission unit do not match')
    ceiling = authorization(row)
    if 'unit' in row and row.get('ceiling_usd') != ceiling:
        raise ValueError('COST_HOLD: recorded ceiling does not match authorization')
    price = row['price_per_sheet_usd']
    if type(price) not in (int, float) or not math.isfinite(price) or price <= 0:
        raise ValueError('COST_HOLD: positive finite price-per-sheet-usd required')
    estimate = round(len(row['sheets']) * price, 6)
    if not nonnegative(estimate) or not nonnegative(row['estimated_usd']) or row['estimated_usd'] != estimate:
        raise ValueError('COST_HOLD: recorded estimate does not match sheet count times price')
    if not 0 <= row['estimated_usd'] <= ceiling:
        if ceiling == 5:
            raise ValueError('COST_HOLD: run estimate exceeds $5')
        raise ValueError(f'COST_HOLD: run estimate ${row["estimated_usd"]:.2f} exceeds ${ceiling:.2f}')


def validate(admission, images):
    if not admission:
        raise ValueError('COST_ADMISSION_REQUIRED: admit the whole run before reading')
    path = Path(admission).resolve()
    row = json.loads(path.read_text())
    run = json.loads((path.parent/'run.json').read_text())
    if row.get('status') != 'ADMITTED' or row.get('run_id') != run.get('run_id'):
        raise ValueError('COST_ADMISSION_REQUIRED: missing, held or stale run admission')
    validate_cost(row)
    for image in images:
        image = str(Path(image).resolve())
        if image not in row['sheets']:
            raise ValueError('COST_ADMISSION_REQUIRED: image outside admitted run or bytes changed')
        validate_image(row, image)
    return row


def mint_window(work, name, images):
    """Bind a reader window to this admitted run before dispatch.

    The window ID and opaque image IDs are random and minted only after
    admission, so a child dispatched earlier (or for another window) cannot
    carry them. The receipt maps ID -> image from this record, never from
    the judge's own send notes.
    """
    work = Path(work).resolve()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', name):
        raise ValueError('window name must be 1-40 letters, digits, _ or -')
    images = [str(Path(image).resolve()) for image in images]
    if not 1 <= len(images) <= 8 or len(set(images)) != len(images):
        raise ValueError('a window holds 1..8 distinct admitted images')
    admission = validate(work/'visual/cost-admission.json', images)
    path = work/'visual/windows'/f'{name}.json'
    if path.is_file() and json.loads(path.read_text()).get('run_id') == admission['run_id']:
        raise ValueError(f'window {name} is already minted for this run; mint a new window name')
    row = {'run_id': admission['run_id'], 'window': name, 'window_id': 'win_' + secrets.token_hex(8),
           'minted_ns': time.time_ns(),
           'images': [{'image': image, 'image_id': 'img_' + secrets.token_hex(8),
                       'upload': admission.get('upload_paths', {}).get(image, image),
                       'sha256': admission['image_sha256'][image]} for image in images]}
    save(path, row)
    return row


@single_writer
def check(work, transcript, *, t3=None):
    """Verify EVERY receipt against T3 state; only verified windows count.

    Writes visual/verified-reads.json: each receipt as verified (with its read
    count) or unread (with the reason). The report's gathered count comes from
    that ledger, never from the receipts themselves.
    """
    work = Path(work).resolve()
    ledger = {'verified_reads': 0, 'windows': []}
    try:
        admission = validate(work/'visual/cost-admission.json', [])
        import importlib.util
        spec = importlib.util.spec_from_file_location('t3_receipt', Path(__file__).with_name('t3-read-receipt.py'))
        reader = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reader)
        allowed = set(admission['sheets'])
        seen_evidence = set()
        for path in sorted(work.rglob('helper-receipts/*.json')):
            entry = {'receipt': str(path.relative_to(work)), 'status': 'unread', 'reads': 0}
            ledger['windows'].append(entry)
            try:
                row = json.loads(path.read_text())
                if (row.get('provider') != 't3-attachment' or row.get('run_id') != admission['run_id']
                        or row.get('exit_code') != 0 or row.get('failure')):
                    entry['reason'] = 'not a current-run T3 receipt'
                    continue
                verified = reader.verify(work, row, **({'t3': t3} if t3 else {}))
                if any(row.get(k) != verified[k] for k in verified):
                    entry['reason'] = 'receipt differs from its T3 derivation'
                    continue
                evidence = verified['evidence_sha256']
                if evidence in seen_evidence:
                    entry['reason'] = 'duplicate verified evidence'
                    continue
                seen_evidence.add(evidence)
                images = [image for image in verified['image_sha256']
                          if image in allowed and Path(image).is_relative_to(work)
                          and 'must-read' not in Path(image).relative_to(work).parts]
                entry.update(status='verified', window=verified['window'], reads=len(images), images=images)
                ledger['verified_reads'] += len(images)
            except (OSError, ValueError, TypeError, AttributeError, KeyError, StopIteration,
                    subprocess.SubprocessError) as error:
                entry['reason'] = str(error)[:300]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    save(work/'visual/verified-reads.json', ledger)
    if not ledger['verified_reads']:
        raise ValueError(NO_READS)
    return ledger


def main():
    if len(sys.argv) > 1 and sys.argv[1] == 'validate':
        validate(sys.argv[2], sys.argv[3:])
    elif len(sys.argv) > 1 and sys.argv[1] == 'upload-path':
        path, image = sys.argv[2:]
        image = str(Path(image).resolve())
        row = validate(path, [image])
        print(row.get('upload_paths', {}).get(image, image))
    elif len(sys.argv) > 1 and sys.argv[1] == 'window':
        if len(sys.argv) < 5:
            raise ValueError('usage: reader-policy.py window <workdir> <window name> <image>...')
        print(json.dumps(mint_window(sys.argv[2], sys.argv[3], sys.argv[4:]), indent=1))
    elif len(sys.argv) > 1 and sys.argv[1] in ('plan', 'admit'):
        p = argparse.ArgumentParser()
        p.add_argument('action'); p.add_argument('work', type=Path)
        p.add_argument('--index', type=Path)
        p.add_argument('--history-workdir', type=Path, action='append', default=[])
        p.add_argument('--max-weekly-pct', type=float, default=MAX_WEEKLY_PCT)
        p.add_argument('--max-stills', type=int, default=MAX_STILLS)
        p.add_argument('--authorized-usd', type=float)
        p.add_argument('--authorized-by')
        p.add_argument('images', nargs='*')
        a = p.parse_intermixed_args()
        auth = {} if a.authorized_usd is None and a.authorized_by is None else {
            'authorized_usd': a.authorized_usd, 'authorized_by': a.authorized_by}
        if a.action == 'plan':
            begin(a.work, auth)
        index = a.index or a.work/'dense/index.tsv'
        if not a.images and not index.is_file() and a.action == 'plan':
            authorization(auth)
            print('COST_PENDING: whole-run index not ready; admit after extraction, before ANY reader', file=sys.stderr)
            return
        admit(a.work, a.images or index_images(index), authorized_usd=a.authorized_usd,
              authorized_by=a.authorized_by, history=a.history_workdir,
              max_weekly_pct=a.max_weekly_pct, max_stills=a.max_stills)
    else:
        p = argparse.ArgumentParser()
        if any(arg == '--provider-session' or arg.startswith('--provider-session=') for arg in sys.argv[1:]):
            raise ValueError('REMOVED: --provider-session is gone; finalize re-derives receipts from T3 state '
                             'only (see references/t3-image-reader.md step 7)')
        p.add_argument('work'); p.add_argument('transcript')
        a = p.parse_args()
        check(a.work, a.transcript)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(3)
