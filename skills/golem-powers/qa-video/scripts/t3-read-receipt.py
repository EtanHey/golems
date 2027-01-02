#!/usr/bin/env python3
"""Prove a gatherer window's image read from what this script fetches from T3.

A receipt rests only on three things: the window this run minted after
admission (`reader-policy.py window`), the admitted still bytes re-hashed from
disk, and T3 state the script reads itself. Files the judge writes (send notes,
saved exports) only name the child thread and its run; they prove nothing.

Two T3 sources, both read by this script:
- `t3 thread show --json`: the child's envelope and its messages' text.
- T3's own state database (statev2.sqlite), opened read-only: the child's
  activity item types, its runs and models, and the attachments of its
  attachment message (id, name, MIME, size). It is queried only for the
  window's child thread id, bound as a parameter, never for message text:
  SQLite's authorizer refuses any column outside STATE_READS.
  The attachment bytes are read from T3's attachments folder by the exact id
  the database names, and hashed here.
If either source is missing, errors, or its schema changed, the window fails
closed (T3_UNAVAILABLE / T3_SCHEMA_CHANGED / T3_READ_REFUSED) and earns no read.

No provider session file is read. This is same-user evidence custody, not an
OS sandbox or authentication against the host UID.
"""
import argparse
from contextlib import closing
from datetime import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from urllib.parse import quote

spec = importlib.util.spec_from_file_location('policy', Path(__file__).with_name('reader-policy.py'))
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)

REMOVED_FLAG = ('REMOVED: --provider-session is gone; receipts come from T3 state only. '
                'Run t3-read-receipt.py <workdir> <window> <send.json> <findings.json> '
                '(see references/t3-image-reader.md step 6).')
READY = 'READY FOR ATTACHMENT'
MIME = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg'}
# Only these activity kinds supply read evidence. Unknown kinds fail closed.
EVIDENCE_TYPES = {'user_message': 'user', 'assistant_message': 'assistant'}
# Pure narration observed in real T3 exports; never a source of read evidence.
SKIPPABLE_ACTIVITY_TYPES = {'reasoning', 'system_notice'}
ID_TOKEN = r'(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{12,80}(?![A-Za-z0-9_-])'
ENVIRONMENT = re.compile(r'(?:/threads/|t3-thread://v2/)([0-9a-f-]{36})/')


# The complete schema of the five T3 statev2 objects the receipt reads (t3 nightly,
# 2027-01-02; its migration 194 dropped the separate item-positions table, and an
# item's position is the ordinal in its own row). Each must be a table, not a view,
# with exactly these columns and declared types. Any difference (missing, added,
# renamed or retyped column, a view in place of a table) is T3_SCHEMA_CHANGED,
# before any row is queried.
# An older T3 kept item order in that separate table, which can disagree with the
# ordinal in the rows, so a database that still has it is T3_SCHEMA_CHANGED too.
DROPPED_TABLE = 'orchestration_v2_turn_item_positions'
STATE_SCHEMA = {
    'orchestration_v2_projection_messages': {
        'message_id': 'TEXT', 'thread_id': 'TEXT', 'run_id': 'TEXT', 'node_id': 'TEXT', 'role': 'TEXT',
        'streaming': 'INTEGER', 'created_at': 'TEXT', 'updated_at': 'TEXT', 'payload_json': 'TEXT',
        'search_text': 'TEXT', 'cjk_bigrams': 'TEXT'},
    'orchestration_v2_projection_turn_items': {
        'turn_item_id': 'TEXT', 'thread_id': 'TEXT', 'run_id': 'TEXT', 'node_id': 'TEXT',
        'provider_thread_id': 'TEXT', 'provider_turn_id': 'TEXT', 'parent_item_id': 'TEXT', 'ordinal': 'INTEGER',
        'type': 'TEXT', 'status': 'TEXT', 'updated_at': 'TEXT', 'payload_json': 'TEXT',
        'inline_work_output': 'INTEGER'},
    'orchestration_v2_projection_thread_item_counts': {'thread_id': 'TEXT', 'item_count': 'INTEGER'},
    'orchestration_v2_projection_runs': {
        'run_id': 'TEXT', 'thread_id': 'TEXT', 'ordinal': 'INTEGER', 'provider': 'TEXT',
        'provider_thread_id': 'TEXT', 'status': 'TEXT', 'requested_at': 'TEXT', 'completed_at': 'TEXT',
        'payload_json': 'TEXT', 'provider_instance_id': 'TEXT', 'model_anchor': 'INTEGER'},
    'orchestration_v2_projection_provider_turns': {
        'provider_turn_id': 'TEXT', 'thread_id': 'TEXT', 'provider_thread_id': 'TEXT', 'node_id': 'TEXT',
        'run_attempt_id': 'TEXT', 'ordinal': 'INTEGER', 'status': 'TEXT', 'started_at': 'TEXT',
        'completed_at': 'TEXT', 'payload_json': 'TEXT'},
}
# The only columns a row query may read: non-text metadata of the child's own rows
# (orc's ruling, 2026-12-21 12:19 IST, item 2). SQLite's authorizer denies every
# other column, so a query that names message text fails before it returns a row.
# payload_json is read only through the JSON paths in STATE_QUERIES, never whole.
STATE_READS = {
    'orchestration_v2_projection_turn_items': {'turn_item_id', 'thread_id', 'run_id', 'type', 'status', 'ordinal'},
    'orchestration_v2_projection_thread_item_counts': {'thread_id', 'item_count'},
    'orchestration_v2_projection_messages': {
        'message_id', 'thread_id', 'run_id', 'role', 'streaming', 'created_at', 'payload_json'},
    'orchestration_v2_projection_runs': {
        'run_id', 'thread_id', 'ordinal', 'status', 'requested_at', 'completed_at', 'payload_json'},
    'orchestration_v2_projection_provider_turns': {'thread_id', 'run_attempt_id', 'ordinal', 'payload_json'},
    'json_each': {'key', 'value'},
}
# Every row query is filtered by one child thread id, bound as a parameter. None
# selects message text: payload_json is read only through the JSON paths named here.
STATE_QUERIES = {
    'items': (
        'SELECT turn_item_id, run_id, type, status, ordinal'
        ' FROM orchestration_v2_projection_turn_items WHERE thread_id = ? ORDER BY ordinal'),
    'item_count': 'SELECT item_count FROM orchestration_v2_projection_thread_item_counts WHERE thread_id = ?',
    'messages': (
        "SELECT message_id, run_id, role, streaming, json_array_length(payload_json, '$.attachments')"
        ' FROM orchestration_v2_projection_messages WHERE thread_id = ? ORDER BY created_at, message_id'),
    'runs': (
        "SELECT r.run_id, r.ordinal, r.status, r.requested_at, r.completed_at,"
        " json_extract(r.payload_json, '$.modelSelection.instanceId'),"
        " json_extract(r.payload_json, '$.modelSelection.model'),"
        " (SELECT json_extract(t.payload_json, '$.model') FROM orchestration_v2_projection_provider_turns AS t"
        "  WHERE t.thread_id = r.thread_id AND t.run_attempt_id = json_extract(r.payload_json, '$.activeAttemptId')"
        "  ORDER BY t.ordinal DESC LIMIT 1)"
        ' FROM orchestration_v2_projection_runs AS r WHERE r.thread_id = ? ORDER BY r.ordinal'),
    'attachments': (
        "SELECT json_extract(a.value, '$.type'), json_extract(a.value, '$.id'), json_extract(a.value, '$.name'),"
        " json_extract(a.value, '$.mimeType'), json_extract(a.value, '$.sizeBytes')"
        " FROM orchestration_v2_projection_messages AS m, json_each(m.payload_json, '$.attachments') AS a"
        ' WHERE m.thread_id = ? AND m.message_id = ? ORDER BY CAST(a.key AS INTEGER)'),
}
# T3's attachment id (apps/server attachmentStore.ts) and its stored file extension by MIME.
ATTACHMENT_ID = re.compile(r'[a-z0-9_]+(?:-[a-z0-9_]+)*-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
                           r'(?:-[a-z0-9]{1,10})?', re.I)
STORED_EXTENSION = {'image/png': '.png', 'image/jpeg': '.jpg'}


class StateT3:
    """Read-only reads of T3's state database for one child thread at a time.

    Opened as #1662's thread-group gate does: mode=ro on the unix VFS with
    read-only shared memory (immutable=1 would miss changes still in the WAL),
    a 250 ms busy timeout and query_only. One short read transaction per call;
    the connection is closed before any attachment bytes are read.
    """

    def __init__(self, home=None):
        self.home = Path(home or os.environ.get('T3CODE_HOME') or Path.home()/'.t3')

    def _read(self, queries):
        path = self.home/'userdata/statev2.sqlite'
        if not path.is_file():
            raise ValueError('T3_UNAVAILABLE: T3 state database not found')
        # A WAL database (file-format header byte 18 is 2) is readable only while T3
        # holds its -wal and -shm files; opening it without them, even read-only,
        # leaves a -wal file behind in T3's folder. Refuse before opening.
        with path.open('rb') as file:
            header = file.read(100)
        if len(header) == 100 and header[18] == 2 and not all(
                path.with_name(path.name + suffix).is_file() for suffix in ('-wal', '-shm')):
            raise ValueError('T3_UNAVAILABLE: T3 is not running (its WAL state database has no -wal and -shm files)')
        try:
            uri = path.as_uri() + '?mode=ro&vfs=unix&readonly_shm=1'
            with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as db:
                db.execute('PRAGMA query_only=ON')
                db.execute('BEGIN')
                # SQLite finds a table whatever the case of its name, so this check does too.
                if db.execute('SELECT type FROM sqlite_master WHERE name = ? COLLATE NOCASE',
                              (DROPPED_TABLE,)).fetchall():
                    raise ValueError(f'T3_SCHEMA_CHANGED: {DROPPED_TABLE} is present, expected absent '
                                     '(an older T3 wrote this database)')
                for table, columns in STATE_SCHEMA.items():
                    kinds = [k for (k,) in db.execute('SELECT type FROM sqlite_master WHERE name = ?', (table,))]
                    if kinds != ['table']:
                        raise ValueError(f'T3_SCHEMA_CHANGED: {table} is {" ".join(kinds) or "missing"}, '
                                         'expected a table')
                    found = {}
                    for name, kind, hidden in db.execute('SELECT name, type, hidden FROM pragma_table_xinfo(?)',
                                                         (table,)):
                        if hidden:
                            raise ValueError(f'T3_SCHEMA_CHANGED: {table}.{name} is hidden or generated')
                        found[name] = kind
                    if found != columns:
                        diff = ', '.join(f'{c} is {found.get(c, "missing")}, expected {columns.get(c, "absent")}'
                                         for c in sorted(found.keys() | columns.keys())
                                         if found.get(c) != columns.get(c))
                        raise ValueError(f'T3_SCHEMA_CHANGED: {table} columns differ ({diff})')
                refused = []
                def authorize(action, table, column, *_):
                    if action == sqlite3.SQLITE_READ and column not in STATE_READS.get(table, ()):
                        refused.append(f'{table}.{column}')
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK
                db.set_authorizer(authorize)
                try:
                    result = {name: db.execute(STATE_QUERIES[name], params).fetchall() for name, params in queries}
                except sqlite3.DatabaseError:
                    if refused:
                        raise ValueError('T3_READ_REFUSED: a state query reads a column outside the allowlist '
                                         f'({", ".join(refused)})') from None
                    raise
                db.rollback()
                return result
        except sqlite3.Error as error:
            raise ValueError(f'T3_UNAVAILABLE: T3 state database read failed ({type(error).__name__})') from None

    def activity(self, thread_id):
        rows = self._read([(name, (thread_id,)) for name in ('items', 'item_count', 'messages', 'runs')])
        return {
            'threadId': thread_id,
            'itemCount': rows['item_count'][0][0] if len(rows['item_count']) == 1 else None,
            'items': [dict(zip(('itemId', 'runId', 'type', 'status', 'position'), r)) for r in rows['items']],
            'messages': [dict(zip(('messageId', 'runId', 'role', 'streaming', 'attachments'), r))
                         for r in rows['messages']],
            'runs': [dict(zip(('runId', 'ordinal', 'status', 'requestedAt', 'completedAt', 'providerInstanceId',
                               'model', 'executedModel'), r)) for r in rows['runs']],
        }

    def delivered(self, thread_id, message_id):
        rows = self._read([('attachments', (thread_id, message_id))])['attachments']
        folder = (self.home/'userdata/attachments').resolve()
        delivered = []
        for kind, attachment_id, name, mime, size in rows:
            extension = STORED_EXTENSION.get(str(mime).lower())
            if kind != 'image' or not extension or not isinstance(attachment_id, str) \
                    or not ATTACHMENT_ID.fullmatch(attachment_id):
                raise ValueError('delivered attachment is not a stored T3 image')
            path = (folder/f'{attachment_id}{extension}').resolve()
            if path.parent != folder or not path.is_file():
                raise ValueError('T3_UNAVAILABLE: the stored file for a delivered attachment is missing')
            data = path.read_bytes()
            delivered.append({'type': kind, 'id': attachment_id, 'name': name, 'mimeType': mime, 'sizeBytes': size,
                              'fileBytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
        return delivered


class CliT3:
    """T3 as a script reads it: the t3 CLI for the thread, the state database for the rest.

    `t3 thread show --json` returns the thread envelope and each message's
    role, run and text. Activity, runs and attachments come from StateT3.
    """

    def __init__(self, state=None):
        self.state = state or StateT3()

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
        return self.state.activity(thread_id)

    def delivered(self, thread_id, message_id):
        return self.state.delivered(thread_id, message_id)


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
    """T3's state for the child: every item allowlisted, the same messages and exact runs.

    Item types, message roles and runs come from the state database; message
    text comes only from the thread read. A checkpoint's file list is not read
    (it is outside the columns the receipt may read); a file change needs a
    tool item, and every tool item type is refused.
    """
    thread = child['thread']
    items = activity['items']
    if activity['threadId'] != send['threadId']:
        raise ValueError('activity thread differs from send')
    positions = [i['position'] for i in items]
    if (not items or activity['itemCount'] != len(items) or thread.get('itemCount') != len(items)
            or any(not isinstance(p, int) for p in positions) or positions != sorted(set(positions))):
        raise ValueError('activity is not the complete child thread')
    evidence = []
    for item in items:
        kind = item['type']
        if item['status'] != 'completed':
            raise ValueError('unfinished activity item in the child thread')
        if kind in SKIPPABLE_ACTIVITY_TYPES or kind == 'checkpoint':
            continue
        preparation_id = ('turn-item:provider:' + row['reader_provider']
                          + ':native-item:workspace-preparation%3A' + quote(item['runId'] or '', safe=''))
        if kind == 'command_execution' and item['itemId'] == preparation_id:
            continue
        if kind not in EVIDENCE_TYPES:
            raise ValueError(f'unknown activity execution in the child thread ({kind})')
        evidence.append((EVIDENCE_TYPES[kind], item['runId']))
    read = [(m['role'], m['runId']) for m in child['messages']]
    if evidence != read:
        raise ValueError('activity messages differ from the thread read')
    messages = activity['messages']
    if [(m['role'], m['runId']) for m in messages] != read or any(m['streaming'] for m in messages):
        raise ValueError('T3 messages differ from the thread read')
    if any(not isinstance(m['attachments'], int) for m in messages):
        raise ValueError('T3_SCHEMA_CHANGED: message attachments are not a list')
    if [m['attachments'] for m in messages] != [0, 0, len(window['images']), 0]:
        raise ValueError('attachments must arrive only in the attachment message')
    # Equality is the proof, never the id's form: T3 uses several and gives them to other messages too.
    # The refusal prints neither id: send.json is hand-made and can hold any text.
    if not messages[2]['messageId'] or messages[2]['messageId'] != send['messageId']:
        raise ValueError("attachment message is not the T3 attachment send: compare messageId in the window's "
                         "send.json with the id of the child's attachment message in T3's state")
    runs = activity['runs']
    if not runs:
        raise ValueError('child run windows required')
    pair_runs = [read[0][1], read[2][1]]
    ordered = sorted(runs, key=lambda r: stamp(r['requestedAt']))
    if ([r['runId'] for r in ordered] != pair_runs or [r['runId'] for r in runs] != pair_runs
            or len(runs) != thread.get('runCount')):
        raise ValueError('run windows must cover exactly the child turns, in order')
    for i, run in enumerate(ordered):
        if (run['status'] != 'completed' or run['providerInstanceId'] != row['reader_provider']
                or run['model'] != model or run['executedModel'] != model or not run['completedAt']
                or not window['minted_ns'] <= stamp(run['requestedAt']) < stamp(run['completedAt'])
                <= stamp(thread['updatedAt'])
                or (i and stamp(ordered[i-1]['completedAt']) > stamp(run['requestedAt']))):
            raise ValueError('run window outside this window, overlapping, or on another model')


def check_delivery(delivered, window, admission):
    """The attachments T3 stored for the attachment message, in order, are this window's admitted bytes."""
    if not isinstance(delivered, list) or len(delivered) != len(window['images']):
        raise ValueError('T3 delivered a different number of attachments')
    for sent, image in zip(delivered, window['images']):
        upload = Path(image['upload'])
        if (sent['sha256'] != image['sha256'] or sent['sha256'] != admission['image_sha256'][image['image']]
                or sent['sizeBytes'] != upload.stat().st_size or sent['fileBytes'] != sent['sizeBytes']
                or sent['mimeType'] != MIME.get(upload.suffix.lower())):
            raise ValueError('delivered attachment differs from the admitted image at its position')


def verify(work, row, *, t3=None):
    """Re-derive every accepted field from T3 reads and the admitted bytes."""
    t3 = t3 or CliT3()
    work = Path(work).resolve()
    send = row['source_send']
    if not all(isinstance(send.get(k), str) and send[k].strip() for k in ('threadId', 'runId', 'messageId')):
        raise ValueError('send must name the child thread, run and message, none of them blank')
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
    # The state database is queried only now, for a child already bound to this window.
    check_activity(t3.activity(send['threadId']), child, send, window, model, row)
    check_delivery(t3.delivered(send['threadId'], send['messageId']), window, admission)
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
