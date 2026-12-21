#!/usr/bin/env python3
"""Prove a gatherer window's image read from what this script fetches from T3.

A receipt rests only on three things: the window this run minted after
admission (`reader-policy.py window`), the admitted still bytes re-hashed from
disk, and T3 state the script reads itself. Files the judge writes (send notes,
saved exports) only name the child thread and its run; they prove nothing.

A read counts only when T3 itself returns (a) the child's complete activity:
item types and runs, and (b) the attachments T3 delivered in the attachment
message, with their digests. Today's t3 CLI returns neither (`t3 thread show`
gives the thread envelope and message text only; `t3 thread send` sends text
only), so every window ends DELIVERY_UNVERIFIED and earns no read. The checks
below run anyway, so a window's other defects are named, and they are ready
for a T3 read that returns activity and attachments.

No provider session file is read. This is same-user evidence custody, not an
OS sandbox or authentication against the host UID.
"""
import argparse
from datetime import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote

spec = importlib.util.spec_from_file_location('policy', Path(__file__).with_name('reader-policy.py'))
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)

REMOVED_FLAG = ('REMOVED: --provider-session is gone; receipts come from T3 state only. '
                'Run t3-read-receipt.py <workdir> <window> <send.json> <findings.json> '
                '(see references/t3-image-reader.md step 6).')
# T3 names a message sent through t3_thread_send_attachments with this prefix.
ATTACHMENT_MESSAGE = 'message:mcp:attachments:'
READY = 'READY FOR ATTACHMENT'
MIME = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg'}
# Only these activity kinds supply read evidence. Unknown kinds fail closed.
EVIDENCE_TYPES = {'user_message': 'user', 'assistant_message': 'assistant'}
# Pure narration observed in real T3 exports; never a source of read evidence.
SKIPPABLE_ACTIVITY_TYPES = {'reasoning', 'system_notice'}
ID_TOKEN = r'(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{12,80}(?![A-Za-z0-9_-])'
ENVIRONMENT = re.compile(r'(?:/threads/|t3-thread://v2/)([0-9a-f-]{36})/')


class CliT3:
    """What a script can read from T3 with the t3 CLI (t3 v0.1.18 nightly).

    `t3 thread show --json` returns the thread envelope and each message's
    role, run and text. No t3 CLI call returns a thread's activity items and
    runs or a message's attachments, so activity() and delivered() return
    None and the receipt says DELIVERY_UNVERIFIED.
    """

    def thread(self, thread_id):
        try:
            result = subprocess.run(['t3', 'thread', 'show', thread_id, '--json', '--messages', '100'],
                                    capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError(f'T3_UNAVAILABLE: t3 thread show could not run ({type(error).__name__})') from None
        if result.returncode:
            raise ValueError(f'T3_UNAVAILABLE: t3 thread show exited {result.returncode}')
        try:
            value = json.loads(result.stdout)
        except ValueError:
            raise ValueError('T3_UNAVAILABLE: t3 thread show returned malformed JSON') from None
        if (not isinstance(value, dict) or value.get('error') or not isinstance(value.get('thread'), dict)
                or not isinstance(value.get('messages'), list)
                or any(not isinstance(m, dict) or not all(isinstance(m.get(k), str) for k in ('role', 'runId', 'text'))
                       for m in value['messages'])):
            raise ValueError('T3_UNAVAILABLE: t3 thread show returned an error or an unexpected shape')
        return value

    def activity(self, thread_id):
        return None

    def delivered(self, thread_id, message_id):
        return None


def activity_export(value):
    """A complete activity read: one export, or ordered pages from afterPosition=-1."""
    if not isinstance(value, list):
        value = value.get('structuredContent', value)
        if value.get('hasMore') or value.get('earlierPosition') is not None:
            raise ValueError('complete activity export required')
        return value
    if not value:
        raise ValueError('complete activity export required')
    pages = [p.get('structuredContent', p) for p in value]
    first = pages[0]
    if first.get('earlierPosition') is not None:
        raise ValueError('activity pages must start at afterPosition=-1')
    items = []
    cursor = -1
    for n, page in enumerate(pages):
        if (page['thread']['threadId'] != first['thread']['threadId']
                or page['recentRuns'] != first['recentRuns']):
            raise ValueError('activity thread or run metadata changed between pages')
        positions = [i['position'] for i in page['items']]
        if not positions or positions != list(range(cursor + 1, cursor + 1 + len(positions))):
            raise ValueError('activity pages missing, repeated or out of order')
        cursor = positions[-1]
        if page.get('nextPosition') != cursor or page.get('hasMore') is not (n < len(pages)-1):
            raise ValueError('complete activity pages and matching nextPosition required')
        items.extend(page['items'])
    return {**first, 'items': items, 'hasMore': False, 'earlierPosition': None,
            'nextPosition': cursor}


def stamp(value):
    return int(datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()*1e9)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def expected_model(row):
    role_spec = importlib.util.spec_from_file_location('visual', Path(__file__).with_name('visual-gather.py'))
    visual = importlib.util.module_from_spec(role_spec)
    role_spec.loader.exec_module(visual)
    model = json.loads(visual.roles_file().read_text())['roles']['claude.subagent.cheap']['model']
    if row.get('named_model'):
        if not isinstance(row.get('override_reason'), str) or not row['override_reason'].strip():
            raise ValueError('named reader override requires requesting brief reason')
        model = row['named_model']
    # Activity allowlists below are the observed claudeAgent shape.
    if row.get('reader_provider') != 'claudeAgent':
        raise ValueError('T3 item shape for this provider is unobserved; no receipt')
    return model


def load_window(work, name, admission):
    path = work/'visual/windows'/f'{name}.json'
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', str(name)) or not path.is_file():
        raise ValueError(f'WINDOW_UNBOUND: no minted window {name!r}; run reader-policy.py window before dispatch')
    window = json.loads(path.read_text())
    if (window.get('run_id') != admission['run_id'] or window.get('window') != name
            or not isinstance(window.get('minted_ns'), int) or window['minted_ns'] < admission['started_ns']
            or not re.fullmatch(r'win_[0-9a-f]{16}', str(window.get('window_id')))):
        raise ValueError('WINDOW_UNBOUND: window was not minted for this admitted run')
    images = window.get('images')
    if not isinstance(images, list) or not 1 <= len(images) <= 8:
        raise ValueError('one window must hold 1..8 images')
    ids = [i['image_id'] for i in images]
    if (len(set(ids)) != len(ids) or len({i['image'] for i in images}) != len(images)
            or any(not re.fullmatch(r'img_[0-9a-f]{16}', i) for i in ids)):
        raise ValueError('unique minted opaque image IDs required')
    for image in images:
        if image['sha256'] != admission['image_sha256'].get(image['image']):
            raise ValueError('window image differs from admitted image')
    return window


def environment(thread):
    match = ENVIRONMENT.search(str(thread.get('link', '')))
    if not match:
        raise ValueError('T3 environment identity missing from thread link')
    return match[1]


def check_envelope(work, child, parent, parent_id, send, window, model, row):
    thread = child['thread']
    if (thread.get('threadId') != send['threadId'] or thread.get('parentThreadId') != parent_id
            or thread.get('relationshipToParent') != 'subagent'
            or thread.get('latestRunId') != send['runId'] or thread.get('status') != 'completed'
            or thread.get('activeRunId') or thread.get('model') != model
            or thread.get('providerInstanceId') != row['reader_provider']):
        raise ValueError('completed child of this parent required')
    if (not thread.get('projectId') or thread['projectId'] != parent['thread'].get('projectId')
            or environment(thread) != environment(parent['thread'])):
        raise ValueError('child must be in the parent project and T3 environment')
    if stamp(thread['createdAt']) < window['minted_ns']:
        raise ValueError('child thread predates its minted window')
    cwd = thread.get('worktreePath')
    if not cwd:
        raise ValueError('reader needs its own worktree (delegate_task isolation: "worktree")')
    if work.is_relative_to(Path(cwd).resolve()):
        raise ValueError('reader shares parent writable checkout')
    if thread.get('runCount') != 2:
        raise ValueError('child must have exactly a readiness run and an attachment run')


def check_messages(messages, send, window, admission, row):
    """Contiguous ordered pairs: readiness exchange, then attachments and reply."""
    if [m['role'] for m in messages] != ['user', 'assistant', 'user', 'assistant']:
        raise ValueError('child messages must be two ordered request/reply pairs')
    task, ready, prompt, answer = messages
    if (task['runId'] != ready['runId'] or prompt['runId'] != answer['runId']
            or task['runId'] == prompt['runId'] or prompt['runId'] != send['runId']):
        raise ValueError('each request and its reply must share one run, attachments last')
    ids = [i['image_id'] for i in window['images']]
    paths = [p for i in window['images'] for p in (i['image'], i['upload'])]
    for text in (task['text'], prompt['text']):
        if window['window_id'] not in text:
            raise ValueError('child prompts must carry the minted window ID')
        if admission['run_id'] in text or any(p in text for p in paths):
            raise ValueError('reader must receive opaque IDs, not admission identity or paths')
    if any(i in task['text'] for i in ids) or ready['text'].strip() != READY:
        raise ValueError('pre-attachment exchange must be the readiness contract only')
    if list(dict.fromkeys(t for t in re.findall(ID_TOKEN, prompt['text']) if t in ids)) != ids:
        raise ValueError('exact ordered opaque image IDs required in child prompt')
    body = answer['text'].strip()
    if body.startswith('```'):
        body = '\n'.join(body.splitlines()[1:-1])
    findings = json.loads(body)['images']
    if (not isinstance(findings, list) or [f['id'] for f in findings] != ids
            or any(not isinstance(f['finding'], str) or not f['finding'].strip() for f in findings)):
        raise ValueError('one ordered finding per minted opaque image required')
    found = {f['id']: f['finding'] for f in findings}
    if found != row['findings']:
        raise ValueError('receipt findings differ from T3 reply')
    return found


def check_activity(activity, child, send, window, model, row):
    """T3's own activity read: complete, allowlisted, and the same runs and messages."""
    activity = activity_export(activity)
    thread = child['thread']
    if activity['thread']['threadId'] != send['threadId']:
        raise ValueError('activity thread differs from send')
    if activity['thread'].get('itemCount') != len(activity['items']) or thread.get('itemCount') != len(activity['items']):
        raise ValueError('activity is not the complete child thread')
    messages = []
    for item in activity['items']:
        kind = item.get('type')
        if kind in SKIPPABLE_ACTIVITY_TYPES:
            continue
        preparation_id = ('turn-item:provider:' + row['reader_provider']
                          + ':native-item:workspace-preparation%3A' + quote(item.get('runId') or '', safe=''))
        if (kind == 'command_execution' and item.get('itemId') == preparation_id
                and item.get('title') == 'Workspace ready'
                and item.get('text') == '$ Preparing workspace\nWorkspace preparation completed.'
                and item.get('status') == 'completed' and item.get('messageId') is None
                and item.get('createdBy') is None and item.get('creationSource') is None
                and not item.get('textTruncated')):
            continue
        if (kind not in EVIDENCE_TYPES and kind != 'checkpoint') or item.get('textTruncated') \
                or (kind == 'checkpoint' and item.get('text') != '[]'):
            raise ValueError('unknown activity execution, truncation or changed checkpoint')
        if kind in EVIDENCE_TYPES:
            if not isinstance(item.get('text'), str) or not isinstance(item.get('runId'), str):
                raise ValueError('required read evidence fields missing')
            messages.append({'role': EVIDENCE_TYPES[kind], 'runId': item['runId'], 'text': item['text'],
                             'messageId': item.get('messageId')})
    if [{k: m[k] for k in ('role', 'runId', 'text')} for m in messages] != \
            [{k: m[k] for k in ('role', 'runId', 'text')} for m in child['messages']]:
        raise ValueError('activity messages differ from the thread read')
    if messages[2]['messageId'] != send['messageId'] or not str(send['messageId']).startswith(ATTACHMENT_MESSAGE):
        raise ValueError('attachment message is not the T3 attachment send')
    runs = activity.get('recentRuns')
    if not isinstance(runs, list) or not runs:
        raise ValueError('child run windows required')
    pair_runs = [messages[0]['runId'], messages[2]['runId']]
    ordered = sorted(runs, key=lambda r: stamp(r['requestedAt']))
    if [r['runId'] for r in ordered] != pair_runs or len(runs) != thread.get('runCount'):
        raise ValueError('run windows must cover exactly the child turns, in order')
    for i, run in enumerate(ordered):
        if (run.get('status') != 'completed' or run.get('providerInstanceId') != row['reader_provider']
                or run.get('model') != model or run.get('executedModel') != model
                or not window['minted_ns'] <= stamp(run['requestedAt']) < stamp(run['completedAt'])
                <= stamp(thread['updatedAt'])
                or (i and stamp(ordered[i-1]['completedAt']) > stamp(run['requestedAt']))):
            raise ValueError('run window outside this window, overlapping, or on another model')


def check_delivery(delivered, window, admission):
    """The attachments T3 delivered, in message order, are this window's admitted bytes."""
    if not isinstance(delivered, list) or len(delivered) != len(window['images']):
        raise ValueError('T3 delivered a different number of attachments')
    for sent, image in zip(delivered, window['images']):
        upload = Path(image['upload'])
        if (sent.get('sha256') != image['sha256'] or sent.get('sha256') != admission['image_sha256'][image['image']]
                or sent.get('sizeBytes') != upload.stat().st_size
                or sent.get('mimeType') != MIME.get(upload.suffix.lower())):
            raise ValueError('delivered attachment differs from the admitted image at its position')


def verify(work, row, *, t3=None):
    """Re-derive every accepted field from T3 reads and the admitted bytes."""
    t3 = t3 or CliT3()
    work = Path(work).resolve()
    send = row['source_send']
    if not all(isinstance(send.get(k), str) for k in ('threadId', 'runId', 'messageId')):
        raise ValueError('send must name the child thread, run and message')
    admission = policy.validate(work/'visual/cost-admission.json', [])
    if row['run_id'] != admission['run_id']:
        raise ValueError('stale receipt')
    window = load_window(work, row['window'], admission)
    admission = policy.validate(work/'visual/cost-admission.json', [i['image'] for i in window['images']])
    model = expected_model(row)
    parent_id = os.environ.get('T3CODE_THREAD_ID')
    if not parent_id:
        raise ValueError('T3CODE_THREAD_ID required: run from the parent thread')
    child = t3.thread(send['threadId'])
    parent = t3.thread(parent_id)
    check_envelope(work, child, parent, parent_id, send, window, model, row)
    found = check_messages(child['messages'], send, window, admission, row)
    activity = t3.activity(send['threadId'])
    delivered = t3.delivered(send['threadId'], send['messageId'])
    missing = [name for name, value in (('thread activity (item types and runs)', activity),
                                        ("the attachment message's attachments", delivered)) if value is None]
    if missing:
        raise ValueError('DELIVERY_UNVERIFIED: no script-callable T3 read returns '
                         + ' or '.join(missing) + '; this window earns no read')
    check_activity(activity, child, send, window, model, row)
    check_delivery(delivered, window, admission)
    successful = {i['image']: i['sha256'] for i in window['images']
                  if not found[i['image_id']].strip().upper().startswith('NOT DETERMINED')}
    evidence_hash = digest({'window': window['window_id'], 'thread': send['threadId'], 'run': send['runId'],
                            'message': send['messageId'],
                            'images': [[i['image_id'], i['image'], i['sha256']] for i in window['images']],
                            'findings': found, 'prompt': child['messages'][2]['text'],
                            'answer': child['messages'][3]['text']})
    # Revalidate admission/bytes AFTER the T3 reads.
    current = policy.validate(work/'visual/cost-admission.json', [i['image'] for i in window['images']])
    if current['run_id'] != admission['run_id']:
        raise ValueError('run changed during verification')
    return {'window': window['window'], 'image_sha256': successful, 'read_count': len(successful),
            'evidence_sha256': evidence_hash, 'model': model, 'child_thread_id': send['threadId']}


class SavingT3:
    """Keeps the script's own read of the child so it can be saved; no agent retypes it."""

    def __init__(self, t3, child_id):
        self.t3, self.child_id, self.saved = t3, child_id, None

    def thread(self, thread_id):
        value = self.t3.thread(thread_id)
        if thread_id == self.child_id:
            self.saved = value
        return value

    def activity(self, thread_id):
        return self.t3.activity(thread_id)

    def delivered(self, thread_id, message_id):
        return self.t3.delivered(thread_id, message_id)


def record(work, window, send_path, findings_path, *, named_model=None, provider='claudeAgent',
           override_reason=None, t3=None):
    work = Path(work).resolve()
    admission = policy.validate(work/'visual/cost-admission.json', [])
    send = json.loads(Path(send_path).read_text())
    row = {'run_id': admission['run_id'], 'provider': 't3-attachment', 'exit_code': 0, 'window': window,
           'source_send': {k: send.get(k) for k in ('threadId', 'runId', 'messageId')},
           'findings': json.loads(Path(findings_path).read_text()),
           'reader_provider': provider, 'named_model': named_model, 'override_reason': override_reason}
    source = SavingT3(t3 or CliT3(), row['source_send']['threadId'])
    try:
        row.update(verify(work, row, t3=source))
    finally:
        if source.saved is not None:
            policy.save(Path(send_path).with_name('t3-state.json'), source.saved)
    row['source_thread'] = source.saved
    count = len(row['image_sha256'])
    if admission.get('unit') == 'stills+weekly_pct':
        row['cost_at_recording'] = {
            'unit': admission['unit'], 'window_stills': count,
            'whole_run_stills': len(admission['sheets']),
            'estimated_weekly_pct': admission['estimated_weekly_pct'],
            'max_weekly_pct': admission['max_weekly_pct'], 'max_stills': admission['max_stills'],
        }
    else:
        row.update(window_estimated_usd=round(count*admission['price_per_sheet_usd'], 6),
                   whole_run_estimated_usd=admission['estimated_usd'],
                   authorized_ceiling_usd=policy.authorization(admission))
    path = work/'helper-receipts'/f't3-{digest(row["source_send"]["runId"])[:24]}.json'
    policy.save(path, row)
    return path


if __name__ == '__main__':
    if any(a == '--provider-session' or a.startswith('--provider-session=') for a in sys.argv[1:]):
        print(f'NEEDS_READERS: {REMOVED_FLAG}', file=sys.stderr)
        sys.exit(2)
    try:
        parser = argparse.ArgumentParser(description=__doc__)
        for arg in ['work', 'window', 'send', 'findings']:
            parser.add_argument(arg)
        parser.add_argument('--named-model')
        parser.add_argument('--provider', default='claudeAgent')
        parser.add_argument('--override-reason')
        args = parser.parse_args()
        print(record(args.work, args.window, args.send, args.findings,
                     named_model=args.named_model, provider=args.provider, override_reason=args.override_reason))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, StopIteration, subprocess.SubprocessError) as error:
        print(f'NEEDS_READERS: {error}', file=sys.stderr)
        sys.exit(3)
