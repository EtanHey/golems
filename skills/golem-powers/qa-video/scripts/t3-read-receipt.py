#!/usr/bin/env python3
"""Verify native image reads against fresh T3 state and a parent-selected live session.

Receipt files and embedded exports are claims, never independent evidence. This is
same-user evidence custody, not an OS sandbox or authentication against the host UID.
"""
import argparse
import base64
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

ACTIVITY_TYPES = {'user_message', 'assistant_message', 'system_notice', 'checkpoint'}
# These are the outer record types observed in the real Claude session. Unknown
# types fail closed, as do tool_use/tool_result or other unknown content blocks.
SESSION_TYPES = {'custom-title', 'queue-operation', 'attachment', 'user', 'assistant',
                 'atis-latch', 'api-request-shape', 'api-request-blob', 'api-request',
                 'last-prompt', 'cost-state', 'mode', 'system'}


def stamp(value):
    return int(datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()*1e9)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def fresh_thread(thread_id):
    """A read-only real client call at verification time; no saved-export fallback."""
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
    # Other providers need their own live-session parser; never infer attachment proof.
    if row.get('reader_provider') != 'claudeAgent':
        raise ValueError('live provider-session attachment proof unavailable for this provider')
    return model


def verify(work, row, provider_session, *, read_thread=fresh_thread):
    """Re-derive every accepted field; callers supply the live source, never the child."""
    work = Path(work).resolve()
    send, activity = row['source_send'], row['source_activity']
    attachments = send['attachments']
    if not isinstance(attachments, list) or not 1 <= len(attachments) <= 8:
        raise ValueError('one send must prove 1..8 attachments')
    ids = [a['image_id'] for a in attachments]
    paths = [a['image'] for a in attachments]
    if (len(set(ids)) != len(ids) or len(set(paths)) != len(paths)
            or len({a['id'] for a in attachments}) != len(attachments)
            or any(not re.fullmatch(r'[A-Za-z0-9_-]{12,80}', i) for i in ids)):
        raise ValueError('unique opaque image and attachment IDs required')
    admission = policy.validate(work/'visual/cost-admission.json', paths)
    if row['run_id'] != admission['run_id']:
        raise ValueError('stale receipt')
    preparations = []
    for item in activity['items']:
        # T3 emits this service-owned item when creating an isolated checkout.
        # It is not an agent command. Admit only its exact observed lifecycle;
        # every ordinary/unknown command_execution still fails the allowlist.
        preparation_id = ('turn-item:provider:' + row['reader_provider']
                          + ':native-item:workspace-preparation%3A' + quote(item['runId'], safe=''))
        if (item['type'] == 'command_execution' and item.get('itemId') == preparation_id
                and item['runId'] != send['runId'] and item.get('title') == 'Workspace ready'
                and item.get('text') == '$ Preparing workspace\nWorkspace preparation completed.'
                and item.get('status') == 'completed' and item.get('messageId') is None
                and item.get('createdBy') is None and item.get('creationSource') is None
                and not item.get('textTruncated')):
            preparations.append(item)
            continue
        if (item['type'] not in ACTIVITY_TYPES or item.get('textTruncated')
                or (item['type'] == 'checkpoint' and item.get('text') != '[]')):
            raise ValueError('unknown activity, truncation or changed checkpoint')
    if activity.get('hasMore') or activity.get('earlierPosition') is not None:
        raise ValueError('complete activity export required')
    run = next(r for r in activity['recentRuns'] if r['runId'] == send['runId'])
    model = expected_model(row)
    if (run['status'] != 'completed' or run['model'] != model or run.get('executedModel') != model
            or run['providerInstanceId'] != row['reader_provider']
            or stamp(run['requestedAt']) < admission['started_ns']):
        raise ValueError('completed current-run pinned child required')
    # Fresh T3 state is fetched independently of every receipt/export on EVERY check.
    live = read_thread(send['threadId'])
    thread = live['thread']
    parent = os.environ.get('T3CODE_THREAD_ID')
    if (not parent or thread['parentThreadId'] != parent or thread['relationshipToParent'] != 'subagent'
            or thread['threadId'] != send['threadId'] or thread['latestRunId'] != send['runId']
            or thread['status'] != 'completed' or thread.get('activeRunId')
            or thread['model'] != model or thread['providerInstanceId'] != row['reader_provider']):
        raise ValueError('fresh completed child of this parent required')
    messages = [m for m in live['messages'] if m['runId'] == send['runId']]
    users = [m['text'] for m in messages if m['role'] == 'user']
    answers = [m['text'] for m in messages if m['role'] == 'assistant']
    if len(users) != 1 or len(answers) != 1 or len(messages) != 2:
        raise ValueError('one complete attachment message and response required')
    selected = [i for i in activity['items'] if i['runId'] == send['runId']]
    if not any(i.get('messageId') == send['messageId'] and i['type'] == 'user_message'
               and i.get('text') == users[0] for i in selected):
        raise ValueError('fresh message differs from receipt')
    if [i.get('text') for i in selected if i['type'] == 'assistant_message'] != answers:
        raise ValueError('fresh response differs from receipt')
    if admission['run_id'] in users[0] or any(p in users[0] for p in paths):
        raise ValueError('reader must receive opaque IDs, not admission identity or paths')
    if any(i not in users[0] for i in ids):
        raise ValueError('opaque image IDs missing from child prompt')
    session = Path(provider_session).absolute()
    cwd = thread.get('worktreePath')
    if cwd and work.is_relative_to(Path(cwd).resolve()):
        raise ValueError('reader shares parent writable checkout')
    project = re.sub(r'[^A-Za-z0-9-]', '-', cwd or '')
    # The parent chooses the provider-owned log, never a copy under the workdir.
    if (not cwd or session.resolve() != session or session.parent != Path.home()/'.claude/projects'/project
            or not re.fullmatch(r'[0-9a-f-]{36}', session.stem) or session.suffix != '.jsonl'):
        raise ValueError('parent must supply canonical live provider session path')
    events = [json.loads(line) for line in session.read_text().splitlines() if line.strip()]
    for event in events:
        if event['type'] not in SESSION_TYPES:
            raise ValueError('unknown provider session type')
        if event.get('sessionId') != session.stem:
            raise ValueError('provider session identity mismatch')
        if event['type'] in ('user', 'assistant'):
            content = event['message']['content']
            if isinstance(content, str):
                content = [{'type': 'text', 'text': content}]
            permitted = {'text', 'image'} if event['type'] == 'user' else {'text', 'thinking', 'redacted_thinking'}
            if not isinstance(content, list) or any(c.get('type') not in permitted for c in content):
                raise ValueError('tool use or unknown provider content')
    first_user = min(stamp(e['timestamp']) for e in events if e['type'] == 'user')
    if any(stamp(i['updatedAt']) >= first_user for i in preparations):
        raise ValueError('workspace preparation must precede every provider user turn')
    candidates = []
    for event in events:
        content = event.get('message', {}).get('content', [])
        if event['type'] == 'user' and isinstance(content, list):
            text = '\n'.join(c.get('text', '') for c in content if c['type'] == 'text')
            images = [c for c in content if c['type'] == 'image']
            if images and users[0] in text:
                candidates.append((event, images))
    if len(candidates) != 1:
        raise ValueError('one matching provider image message required')
    event, images = candidates[0]
    if not stamp(run['requestedAt']) <= stamp(event['timestamp']) <= stamp(run['completedAt']):
        raise ValueError('provider image outside child run')
    if len(images) != len(attachments):
        raise ValueError('claimed image count differs from proven image blocks')
    proven = {}
    for attached, block in zip(attachments, images):
        source = block['source']
        data = base64.b64decode(source['data'], validate=True)
        sha = hashlib.sha256(data).hexdigest()
        if (source['type'] != 'base64' or source['media_type'] != attached['mimeType']
                or len(data) != attached['sizeBytes'] or sha != attached['sha256']
                or sha != admission['image_sha256'][attached['image']]):
            raise ValueError('attachment bytes/size/MIME differ from admitted image')
        proven[attached['image']] = sha
    provider_answers = [e for e in events if e['type'] == 'assistant'
                        and stamp(event['timestamp']) <= stamp(e['timestamp']) <= stamp(run['completedAt'])]
    text = ''.join(c.get('text', '') for e in provider_answers for c in e['message']['content'] if c['type'] == 'text')
    if text != answers[0] or any(e['message']['model'] != model for e in provider_answers):
        raise ValueError('provider response/model differs from fresh T3 response')
    body = text.strip()
    if body.startswith('```'):
        body = '\n'.join(body.splitlines()[1:-1])
    findings = json.loads(body)['images']
    if (not isinstance(findings, list) or len(findings) != len(ids)
            or [f['id'] for f in findings] != ids
            or any(not isinstance(f['finding'], str) or not f['finding'].strip() for f in findings)):
        raise ValueError('one ordered finding per proven opaque image required')
    found = {f['id']: f['finding'] for f in findings}
    if found != row['findings']:
        raise ValueError('receipt findings differ from live source')
    successful = {a['image']: proven[a['image']] for a in attachments
                  if not found[a['image_id']].strip().upper().startswith('NOT DETERMINED')}
    evidence_hash = digest({'run': send['runId'], 'session': session.stem, 'images': proven,
                            'findings': found, 'user_timestamp': event['timestamp'], 'answer': text})
    # Revalidate admission/bytes AFTER the fresh read and provider log parsing.
    policy.validate(work/'visual/cost-admission.json', paths)
    return {'image_sha256': successful, 'read_count': len(successful), 'evidence_sha256': evidence_hash,
            'provider_session_id': session.stem, 'model': model, 'child_link': thread['link'],
            'window_estimated_usd': round(len(paths)*admission['price_per_sheet_usd'], 6),
            'whole_run_estimated_usd': admission['estimated_usd'], 'authorized_ceiling_usd': policy.authorization(admission)}


def record(work, activity_path, send_path, findings_path, *, provider_session, named_model=None,
           provider='claudeAgent', override_reason=None, read_thread=fresh_thread):
    work = Path(work).resolve()
    admission = policy.validate(work/'visual/cost-admission.json', [])
    row = {'run_id': admission['run_id'], 'provider': 't3-attachment', 'exit_code': 0,
           'source_activity': json.loads(Path(activity_path).read_text()),
           'source_send': json.loads(Path(send_path).read_text()),
           'findings': json.loads(Path(findings_path).read_text()), 'reader_provider': provider,
           'named_model': named_model, 'override_reason': override_reason}
    row.update(verify(work, row, provider_session, read_thread=read_thread))
    key = digest(row['source_send']['runId'])[:24]
    path = work/'helper-receipts'/f't3-{key}.json'
    policy.save(path, row)
    return path


if __name__ == '__main__':
    try:
        parser = argparse.ArgumentParser(description=__doc__)
        for arg in ['work', 'activity', 'send', 'findings']:
            parser.add_argument(arg)
        parser.add_argument('--provider-session', required=True)
        parser.add_argument('--named-model')
        parser.add_argument('--provider', default='claudeAgent')
        parser.add_argument('--override-reason')
        args = parser.parse_args()
        print(record(args.work, args.activity, args.send, args.findings, provider_session=args.provider_session,
                     named_model=args.named_model, provider=args.provider, override_reason=args.override_reason))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, StopIteration, subprocess.SubprocessError) as error:
        print(f'NEEDS_READERS: {error}', file=sys.stderr)
        sys.exit(3)
