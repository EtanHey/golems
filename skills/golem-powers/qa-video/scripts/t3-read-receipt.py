#!/usr/bin/env python3
"""Verify native image reads against fresh T3 state and a parent-selected live session.

Receipt files and embedded exports are claims, never independent evidence. This is
same-user evidence custody, not an OS sandbox or authentication against the host UID.
"""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
from urllib.parse import quote
from urllib.request import Request, urlopen

spec = importlib.util.spec_from_file_location('policy', Path(__file__).with_name('reader-policy.py'))
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)

# Only these activity kinds supply read evidence. Unknown kinds fail closed.
EVIDENCE_FIELDS = {'user_message': ('runId', 'messageId', 'text'),
                   'assistant_message': ('runId', 'text')}
# Pure narration observed in real T3 exports; never a source of read evidence.
SKIPPABLE_ACTIVITY_TYPES = {'reasoning', 'system_notice'}
EXECUTION_TYPES = {'command_execution', 'file_change', 'dynamic_tool', 'subagent',
                   'mcp_tool_call', 'mcp_tool_result', 'web_search', 'web_fetch',
                   'tool_call', 'tool_use', 'tool_result'}
# These are the outer record types observed in the real Claude session. Unknown
# types fail closed, as do tool_use/tool_result or other unknown content blocks.
SESSION_TYPES = {'custom-title', 'queue-operation', 'attachment', 'user', 'assistant',
                 'atis-latch', 'api-request-shape', 'api-request-blob', 'api-request',
                 'last-prompt', 'cost-state', 'mode', 'system', 'api-request-route', 'agent-name', 'pr-link', 'tools-used'}

# The python.org build may have no bundle at its OpenSSL default path on macOS.
SYSTEM_CA_BUNDLE = '/etc/ssl/cert.pem' if sys.platform == 'darwin' else ssl.get_default_verify_paths().openssl_cafile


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
    """A read-only real client call at verification time; no saved-export fallback."""
    result = subprocess.run(['t3', 'thread', 'show', thread_id, '--json', '--messages', '100'],
                            check=True, capture_output=True, text=True, timeout=30)
    value = json.loads(result.stdout)
    if value.get('error'):
        raise ValueError('fresh T3 read failed')
    return value


def fresh_hub(session_id, windows):
    """Read-only traced-hub query; credentials/errors never enter receipts/output."""
    if not re.fullmatch(r'[0-9a-f-]{36}', session_id):
        raise ValueError('invalid hub session identity')
    try:
        # Same env-file syntax/defaults as tokenlayer; read only this external file.
        config = {}
        path = Path.home()/'.config/tokenlayer/clickhouse.env'
        if path.is_file():
            for line in path.read_text().splitlines():
                match = re.fullmatch(r'(?:export\s+)?(CLICKHOUSE_[A-Z_]+)=(.*)', line.strip())
                if match:
                    value = match[2].strip()
                    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                        value = value[1:-1]
                    config[match[1]] = value
        config.update({k: v for k, v in os.environ.items() if k.startswith('CLICKHOUSE_')})
        def sql_time(value):
            return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S.%f')[:23]
        start = min(windows, key=lambda w: stamp(w['requestedAt']))['requestedAt']
        end = max(windows, key=lambda w: stamp(w['completedAt']))['completedAt']
        query = ("SELECT ts, model, auth_type, session_id, request_id, status_code "
                 "FROM tokenlayer.proxy_usage FINAL WHERE session_id = '" + session_id + "' "
                 "AND ts >= toDateTime64('" + sql_time(start) + "',3,'UTC') "
                 "AND ts <= toDateTime64('" + sql_time(end) + "',3,'UTC') "
                 "ORDER BY ts FORMAT JSONEachRow")
        request = Request(config.get('CLICKHOUSE_URL', 'http://127.0.0.1:8123').rstrip('/')
                          + '/?wait_end_of_query=1&readonly=1', data=query.encode(), method='POST',
                          headers={'X-ClickHouse-User': config.get('CLICKHOUSE_USER', 'default'),
                                   'X-ClickHouse-Key': config.get('CLICKHOUSE_PASSWORD', '')})
        context = ssl.create_default_context(cafile=SYSTEM_CA_BUNDLE)
        with urlopen(request, timeout=10, context=context) as response:
            if response.status != 200 or response.headers.get('X-ClickHouse-Exception-Code'):
                raise ValueError('hub query failed')
            return [json.loads(line) for line in response.read().decode().splitlines() if line.strip()]
    except Exception:
        raise ValueError('HUB_EVIDENCE_UNAVAILABLE: read-only traced hub required') from None


def bind_hub(session_id, windows, messages, model, read_hub):
    """Exactly one immutable successful OAuth request per actual T3 user turn."""
    rows = read_hub(session_id, windows)
    if not isinstance(rows, list) or len(rows) != len(windows):
        raise ValueError('hub request count must equal child turn count')
    if len({r['request_id'] for r in rows}) != len(rows) or any(not r['request_id'] for r in rows):
        raise ValueError('unique hub request IDs required')
    for row in rows:
        if (row['session_id'] != session_id or row['model'] != model or row['auth_type'] != 'oauth'
                or row['status_code'] != 200):
            raise ValueError('hub session/model/OAuth/success mismatch')
    for window in windows:
        matched = [r for r in rows if stamp(window['requestedAt']) <= stamp(r['ts']+'Z') <= stamp(window['completedAt'])]
        if len(matched) != 1:
            raise ValueError('one hub request required inside each child run window')
        turn = [m for m in messages if m['runId'] == window['runId']]
        if sorted(m['role'] for m in turn) != ['assistant', 'user']:
            raise ValueError('one user/assistant pair required per hub-bound turn')
    return [{k: r[k] for k in ('ts', 'model', 'auth_type', 'session_id', 'request_id', 'status_code')}
            for r in sorted(rows, key=lambda r: (r['ts'], r['request_id']))]


def only_session(session):
    if list(session.parent.glob('*.jsonl')) != [session]:
        raise ValueError('only one session file is allowed in the child project directory')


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


def verify(work, row, provider_session, *, read_thread=fresh_thread, read_hub=fresh_hub):
    """Re-derive every accepted field; callers supply the live source, never the child."""
    work = Path(work).resolve()
    send, activity = row['source_send'], activity_export(row['source_activity'])
    if activity['thread']['threadId'] != send['threadId']:
        raise ValueError('activity thread differs from send')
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
        if item.get('type') in SKIPPABLE_ACTIVITY_TYPES:
            continue
        preparation_id = ('turn-item:provider:' + row['reader_provider']
                          + ':native-item:workspace-preparation%3A' + quote(item.get('runId') or '', safe=''))
        if (item['type'] == 'command_execution' and item.get('itemId') == preparation_id
                and item['runId'] != send['runId'] and item.get('title') == 'Workspace ready'
                and item.get('text') == '$ Preparing workspace\nWorkspace preparation completed.'
                and item.get('status') == 'completed' and item.get('messageId') is None
                and item.get('createdBy') is None and item.get('creationSource') is None
                and not item.get('textTruncated')):
            preparations.append(item)
            continue
        if (item.get('type') in EXECUTION_TYPES
                or item.get('type') not in EVIDENCE_FIELDS.keys() | {'checkpoint'}
                or item.get('textTruncated')
                or (item['type'] == 'checkpoint' and item.get('text') != '[]')):
            raise ValueError('unknown activity execution, truncation or changed checkpoint')
        if any(field not in item or not isinstance(item[field], str)
               for field in EVIDENCE_FIELDS.get(item['type'], ())):
            raise ValueError('required read evidence fields missing')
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
    # Run times/override authority are parent-saved claims. Bound them to the
    # fresh thread envelope, and bind every actual turn to immutable hub rows.
    run_ids = {m['runId'] for m in live['messages']}
    windows = activity['recentRuns']
    if (len(windows) != len(run_ids) or {w['runId'] for w in windows} != run_ids
            or thread['runCount'] != len(run_ids)):
        raise ValueError('complete child run windows required')
    ordered = sorted(windows, key=lambda w: stamp(w['requestedAt']))
    for i, window in enumerate(ordered):
        if (not admission['started_ns'] <= stamp(window['requestedAt']) < stamp(window['completedAt']) <= stamp(thread['updatedAt'])
                or window['model'] != model or window.get('executedModel') != model
                or window['providerInstanceId'] != row['reader_provider'] or window['status'] != 'completed'
                or (i and stamp(ordered[i-1]['completedAt']) > stamp(window['requestedAt']))):
            raise ValueError('saved run window outside fresh thread envelope')
    messages = [m for m in live['messages'] if m['runId'] == send['runId']]
    users = [m['text'] for m in messages if m['role'] == 'user']
    answers = [m['text'] for m in messages if m['role'] == 'assistant']
    if len(users) != 1 or len(answers) != 1 or len(messages) != 2:
        raise ValueError('one complete attachment message and response required')
    selected = [i for i in activity['items'] if i.get('runId') == send['runId']]
    if not any(i.get('messageId') == send['messageId'] and i['type'] == 'user_message'
               and i.get('text') == users[0] for i in selected):
        raise ValueError('fresh message differs from receipt')
    if [i.get('text') for i in selected if i['type'] == 'assistant_message'] != answers:
        raise ValueError('fresh response differs from receipt')
    if admission['run_id'] in users[0] or any(p in users[0] for p in paths):
        raise ValueError('reader must receive opaque IDs, not admission identity or paths')
    tokens = re.findall(r'(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{12,80}(?![A-Za-z0-9_-])', users[0])
    exact_ids = list(dict.fromkeys(token for token in tokens if token in ids))
    if exact_ids != ids:
        raise ValueError('exact ordered opaque image IDs required in child prompt')
    session = Path(provider_session).absolute()
    cwd = thread.get('worktreePath')
    if cwd and work.is_relative_to(Path(cwd).resolve()):
        raise ValueError('reader shares parent writable checkout')
    project = re.sub(r'[^A-Za-z0-9-]', '-', cwd or '')
    # The parent chooses the provider-owned log, never a copy under the workdir.
    if (not cwd or session.resolve() != session or session.parent != Path.home()/'.claude/projects'/project
            or not re.fullmatch(r'[0-9a-f-]{36}', session.stem) or session.suffix != '.jsonl'):
        raise ValueError('parent must supply canonical live provider session path')
    only_session(session)
    session_bytes = session.read_bytes()
    events = [json.loads(line) for line in session_bytes.splitlines() if line.strip()]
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
    hub_rows = bind_hub(session.stem, ordered, live['messages'], model, read_hub)
    # Recheck sole-source identity/bytes after the hub await as well.
    only_session(session)
    if session.read_bytes() != session_bytes:
        raise ValueError('live provider session changed during hub verification')
    # Revalidate admission/bytes AFTER the fresh read and provider log parsing.
    current = policy.validate(work/'visual/cost-admission.json', paths)
    if current['run_id'] != admission['run_id']:
        raise ValueError('run changed during hub verification')
    return {'image_sha256': successful, 'read_count': len(successful), 'evidence_sha256': evidence_hash,
            'hub_rows': hub_rows, 'provider_session_id': session.stem, 'model': model, 'child_link': thread['link']}


def record(work, activity_path, send_path, findings_path, *, provider_session, named_model=None,
           provider='claudeAgent', override_reason=None, read_thread=fresh_thread, read_hub=fresh_hub):
    work = Path(work).resolve()
    admission = policy.validate(work/'visual/cost-admission.json', [])
    row = {'run_id': admission['run_id'], 'provider': 't3-attachment', 'exit_code': 0,
           'source_activity': json.loads(Path(activity_path).read_text()),
           'source_send': json.loads(Path(send_path).read_text()),
           'findings': json.loads(Path(findings_path).read_text()), 'reader_provider': provider,
           'named_model': named_model, 'override_reason': override_reason}
    row.update(verify(work, row, provider_session, read_thread=read_thread, read_hub=read_hub))
    # Keep the allowance at recording time. Verification checks the current admission separately.
    count = len(row['source_send']['attachments'])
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
