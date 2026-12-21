#!/usr/bin/env python3
"""Prove a gatherer window's image read from T3 state only.

Sources: the admitted still bytes (re-hashed), the parent's saved
t3_thread_send_attachments result, and the child thread as T3 records it. The
script reads the child itself with `t3 thread show --json` and saves that read;
only when the t3 CLI cannot answer does it fall back to the saved
t3_thread_read activity pages. No provider session file is read: agent session
folders are guarded and no step here needs them.

Receipt files and embedded exports are claims, never independent evidence. This
is same-user evidence custody, not an OS sandbox or authentication against the
host UID.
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
                'Run t3-read-receipt.py <workdir> <send.json> <findings.json> '
                '(see references/t3-image-reader.md step 6).')
# T3 names a message sent through t3_thread_send_attachments with this prefix.
ATTACHMENT_MESSAGE = 'message:mcp:attachments:'
MIME = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg'}
# Only these activity kinds supply read evidence. Unknown kinds fail closed.
EVIDENCE_FIELDS = {'user_message': ('runId', 'messageId', 'text'),
                   'assistant_message': ('runId', 'text')}
# Pure narration observed in real T3 exports; never a source of read evidence.
SKIPPABLE_ACTIVITY_TYPES = {'reasoning', 'system_notice'}
EXECUTION_TYPES = {'command_execution', 'file_change', 'dynamic_tool', 'subagent',
                   'mcp_tool_call', 'mcp_tool_result', 'web_search', 'web_fetch',
                   'tool_call', 'tool_use', 'tool_result'}
ID_TOKEN = r'(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{12,80}(?![A-Za-z0-9_-])'


def activity_export(value):
    """Accept a legacy complete export or an ordered JSON array of MCP pages.

    Pages are saved verbatim as structuredContent (or its MCP wrapper), starting
    at afterPosition=-1. Never interpret a last page alone as a complete export.
    """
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


def fresh_thread(thread_id):
    """A read-only real client call at verification time."""
    result = subprocess.run(['t3', 'thread', 'show', thread_id, '--json', '--messages', '100'],
                            check=True, capture_output=True, text=True, timeout=30)
    value = json.loads(result.stdout)
    if value.get('error'):
        raise ValueError('fresh T3 read failed')
    return value


def expected_model(row):
    role_spec = importlib.util.spec_from_file_location('visual', Path(__file__).with_name('visual-gather.py'))
    visual = importlib.util.module_from_spec(role_spec)
    role_spec.loader.exec_module(visual)
    model = json.loads(visual.roles_file().read_text())['roles']['claude.subagent.cheap']['model']
    if row.get('named_model'):
        if not isinstance(row.get('override_reason'), str) or not row['override_reason'].strip():
            raise ValueError('named reader override requires requesting brief reason')
        model = row['named_model']
    # The item-count rule below is the observed claudeAgent shape. Other
    # providers need their own observed shape first; never infer it.
    if row.get('reader_provider') != 'claudeAgent':
        raise ValueError('T3 item shape for this provider is unobserved; no receipt')
    return model


def activity_messages(activity, row, send, model):
    """Messages from saved t3_thread_read pages, after the item allowlist."""
    if activity['thread']['threadId'] != send['threadId']:
        raise ValueError('activity thread differs from send')
    if activity.get('hasMore') or activity.get('earlierPosition') is not None:
        raise ValueError('complete activity export required')
    messages = []
    for item in activity['items']:
        if item.get('type') in SKIPPABLE_ACTIVITY_TYPES:
            continue
        # T3 emits this service-owned item when creating an isolated checkout.
        # It is not an agent command. Admit only its exact observed shape.
        preparation_id = ('turn-item:provider:' + row['reader_provider']
                          + ':native-item:workspace-preparation%3A' + quote(item.get('runId') or '', safe=''))
        if (item.get('type') == 'command_execution' and item.get('itemId') == preparation_id
                and item.get('title') == 'Workspace ready'
                and item.get('text') == '$ Preparing workspace\nWorkspace preparation completed.'
                and item.get('status') == 'completed' and item.get('messageId') is None
                and item.get('createdBy') is None and item.get('creationSource') is None
                and not item.get('textTruncated')):
            continue
        if (item.get('type') in EXECUTION_TYPES
                or item.get('type') not in EVIDENCE_FIELDS.keys() | {'checkpoint'}
                or item.get('textTruncated')
                or (item['type'] == 'checkpoint' and item.get('text') != '[]')):
            raise ValueError('unknown activity execution, truncation or changed checkpoint')
        if any(field not in item or not isinstance(item[field], str)
               for field in EVIDENCE_FIELDS.get(item['type'], ())):
            raise ValueError('required read evidence fields missing')
        if item['type'] in EVIDENCE_FIELDS:
            messages.append({'runId': item['runId'], 'role': item['type'].split('_')[0],
                             'text': item['text'], 'messageId': item.get('messageId')})
    sent = [m for m in messages if m['runId'] == send['runId'] and m['role'] == 'user']
    if [m['messageId'] for m in sent] != [send['messageId']]:
        raise ValueError('attachment message missing from saved activity')
    for run in activity['recentRuns']:
        if run.get('executedModel') != model or run.get('model') != model or run.get('status') != 'completed':
            raise ValueError('saved run model or status differs from the pinned reader')
    return messages


def check_thread(work, thread, messages, send, admission, model, row, *, item_count):
    """One T3 view of the child: envelope, turn order, items, prompt and reply."""
    parent = os.environ.get('T3CODE_THREAD_ID')
    if (not parent or thread.get('parentThreadId') != parent
            or thread.get('relationshipToParent') != 'subagent'
            or thread.get('threadId') != send['threadId'] or thread.get('latestRunId') != send['runId']
            or thread.get('status') != 'completed' or thread.get('activeRunId')
            or thread.get('model') != model or thread.get('providerInstanceId') != row['reader_provider']):
        raise ValueError('completed child of this parent required')
    if stamp(thread['createdAt']) < admission['started_ns']:
        raise ValueError('child thread predates this run admission')
    cwd = thread.get('worktreePath')
    if cwd and work.is_relative_to(Path(cwd).resolve()):
        raise ValueError('reader shares parent writable checkout')
    runs = list(dict.fromkeys(m['runId'] for m in messages))
    for run in runs:
        roles = [m['role'] for m in messages if m['runId'] == run]
        if roles != ['user', 'assistant']:
            raise ValueError('each child run must be one user message then one reply')
    if len(runs) != thread.get('runCount') or not runs or runs[-1] != send['runId']:
        raise ValueError('attachment run must be the last of all child runs')
    # Claude children record user, reply and checkpoint per run, plus one
    # workspace-preparation item in an isolated checkout. Anything else is
    # an unclassified item (a tool call, for example).
    if thread.get('itemCount') != item_count(len(runs), cwd):
        raise ValueError('unclassified T3 items in child thread')
    prompt, answer = [m['text'] for m in messages if m['runId'] == send['runId']]
    paths = [a['image'] for a in send['attachments']]
    if admission['run_id'] in prompt or any(p in prompt for p in paths):
        raise ValueError('reader must receive opaque IDs, not admission identity or paths')
    ids = [a['image_id'] for a in send['attachments']]
    if list(dict.fromkeys(t for t in re.findall(ID_TOKEN, prompt) if t in ids)) != ids:
        raise ValueError('exact ordered opaque image IDs required in child prompt')
    body = answer.strip()
    if body.startswith('```'):
        body = '\n'.join(body.splitlines()[1:-1])
    findings = json.loads(body)['images']
    if (not isinstance(findings, list) or [f['id'] for f in findings] != ids
            or any(not isinstance(f['finding'], str) or not f['finding'].strip() for f in findings)):
        raise ValueError('one ordered finding per proven opaque image required')
    found = {f['id']: f['finding'] for f in findings}
    if found != row['findings']:
        raise ValueError('receipt findings differ from T3 reply')
    return prompt, answer, found


def verify(work, row, *, read_thread=fresh_thread):
    """Re-derive every accepted field from T3 state and the admitted bytes."""
    work = Path(work).resolve()
    send = row['source_send']
    attachments = send['attachments']
    if not isinstance(attachments, list) or not 1 <= len(attachments) <= 8:
        raise ValueError('one send must prove 1..8 attachments')
    ids = [a['image_id'] for a in attachments]
    paths = [a['image'] for a in attachments]
    if (len(set(ids)) != len(ids) or len(set(paths)) != len(paths)
            or len({a['id'] for a in attachments}) != len(attachments)
            or any(not re.fullmatch(r'[A-Za-z0-9_-]{12,80}', i) for i in ids)):
        raise ValueError('unique opaque image and attachment IDs required')
    if not str(send.get('messageId', '')).startswith(ATTACHMENT_MESSAGE):
        raise ValueError('send is not a T3 attachment message')
    admission = policy.validate(work/'visual/cost-admission.json', paths)
    if row['run_id'] != admission['run_id']:
        raise ValueError('stale receipt')
    for attached in attachments:
        upload = Path(admission.get('upload_paths', {}).get(attached['image'], attached['image']))
        if (attached['sha256'] != admission['image_sha256'][attached['image']]
                or attached['sizeBytes'] != upload.stat().st_size
                or attached['mimeType'] != MIME.get(upload.suffix.lower())):
            raise ValueError('attachment bytes/size/MIME differ from admitted image')
    model = expected_model(row)
    views = []
    try:
        live = read_thread(send['threadId'])
        views.append((live['thread'], [{k: m[k] for k in ('runId', 'role', 'text')} for m in live['messages']]))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        live = None
    saved = row.get('source_activity')
    if saved is not None:
        activity = activity_export(saved)
        messages = activity_messages(activity, row, send, model)
        if any(stamp(r['requestedAt']) < admission['started_ns'] for r in activity['recentRuns']):
            raise ValueError('saved run predates this run admission')
        plain = [{k: m[k] for k in ('runId', 'role', 'text')} for m in messages]
        if live is not None:
            if plain != views[0][1]:
                raise ValueError('saved activity differs from fresh T3 messages')
            if live['thread'].get('itemCount') != len(activity['items']):
                raise ValueError('saved activity is not the complete child thread')
        views.append((activity['thread'], plain))
    if not views:
        raise ValueError('T3_STATE_UNAVAILABLE: t3 thread show failed and no saved t3_thread_read pages')
    if saved is not None:
        # The allowlisted saved items account for every item T3 counts.
        count = len(activity['items'])
        item_count = lambda runs, cwd: count
    else:
        item_count = lambda runs, cwd: 3*runs + (1 if cwd else 0)
    for thread, messages in views:
        prompt, answer, found = check_thread(work, thread, messages, send, admission, model, row,
                                             item_count=item_count)
    successful = {a['image']: a['sha256'] for a in attachments
                  if not found[a['image_id']].strip().upper().startswith('NOT DETERMINED')}
    evidence_hash = digest({'run': send['runId'], 'thread': send['threadId'], 'message': send['messageId'],
                            'images': {a['image']: a['sha256'] for a in attachments},
                            'findings': found, 'prompt': prompt, 'answer': answer})
    # Revalidate admission/bytes AFTER the T3 read.
    current = policy.validate(work/'visual/cost-admission.json', paths)
    if current['run_id'] != admission['run_id']:
        raise ValueError('run changed during verification')
    return {'image_sha256': successful, 'read_count': len(successful), 'evidence_sha256': evidence_hash,
            'model': model, 'child_thread_id': send['threadId']}


def record(work, send_path, findings_path, *, activity_path=None, named_model=None,
           provider='claudeAgent', override_reason=None, read_thread=fresh_thread):
    work = Path(work).resolve()
    admission = policy.validate(work/'visual/cost-admission.json', [])
    send = json.loads(Path(send_path).read_text())
    fetched = {}

    def saving_read(thread_id):
        fetched['value'] = read_thread(thread_id)
        return fetched['value']

    row = {'run_id': admission['run_id'], 'provider': 't3-attachment', 'exit_code': 0,
           'source_send': send, 'findings': json.loads(Path(findings_path).read_text()),
           'reader_provider': provider, 'named_model': named_model, 'override_reason': override_reason}
    if activity_path is not None:
        row['source_activity'] = json.loads(Path(activity_path).read_text())
    row.update(verify(work, row, read_thread=saving_read))
    if 'value' in fetched:
        # The script saves the T3 read it made; no agent retypes this JSON.
        row['source_thread'] = fetched['value']
        policy.save(Path(send_path).with_name('t3-state.json'), fetched['value'])
    # Keep the allowance at recording time. Verification checks the current admission separately.
    count = len(send['attachments'])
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
    key = digest(send['runId'])[:24]
    path = work/'helper-receipts'/f't3-{key}.json'
    policy.save(path, row)
    return path


if __name__ == '__main__':
    if any(a == '--provider-session' or a.startswith('--provider-session=') for a in sys.argv[1:]):
        print(f'NEEDS_READERS: {REMOVED_FLAG}', file=sys.stderr)
        sys.exit(2)
    try:
        parser = argparse.ArgumentParser(description=__doc__)
        for arg in ['work', 'send', 'findings']:
            parser.add_argument(arg)
        parser.add_argument('--activity', help='saved t3_thread_read activity pages; used when t3 cannot be called')
        parser.add_argument('--named-model')
        parser.add_argument('--provider', default='claudeAgent')
        parser.add_argument('--override-reason')
        args = parser.parse_args()
        print(record(args.work, args.send, args.findings, activity_path=args.activity,
                     named_model=args.named_model, provider=args.provider, override_reason=args.override_reason))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, StopIteration, subprocess.SubprocessError) as error:
        print(f'NEEDS_READERS: {error}', file=sys.stderr)
        sys.exit(3)
