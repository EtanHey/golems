"""T3-state receipts: only what the script fetches from T3 can earn a read.

The thread read copies the shape of real `t3 thread show --json` output
(qa-8m89, 2026-12-21). The rest of T3's state is a synthetic statev2.sqlite
built with the real T3 tables' columns (text columns included) plus the
stored attachment files; the production `StateT3` reads it read-only.
`FakeT3` replaces only the `t3 thread show` subprocess.
No provider session file exists anywhere in these tests.
"""
from image_fixture import PNG
from contextlib import closing
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]/'scripts'
spec = importlib.util.spec_from_file_location('receipt', SCRIPTS/'t3-read-receipt.py')
receipt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(receipt)
MODEL = 'claude-sonnet-5-5'
ENV = '11111111-2222-3333-4444-555555555555'
MESSAGE = 'message:mcp:attachments:' + 'ab'*32
SHA = hashlib.sha256(PNG).hexdigest()
DB_ONLY_TEXT = 'DB-ONLY-MESSAGE-TEXT'

# Real column lists of the five T3 tables the receipt reads (statev2, t3 v0.1.19 nightly 20270102).
TABLES = {
    'orchestration_v2_projection_messages': 'message_id TEXT PRIMARY KEY, thread_id TEXT, run_id TEXT, node_id TEXT,'
        ' role TEXT, streaming INTEGER, created_at TEXT, updated_at TEXT, payload_json TEXT, search_text TEXT,'
        ' cjk_bigrams TEXT',
    'orchestration_v2_projection_turn_items': 'turn_item_id TEXT PRIMARY KEY, thread_id TEXT, run_id TEXT,'
        ' node_id TEXT, provider_thread_id TEXT, provider_turn_id TEXT, parent_item_id TEXT, ordinal INTEGER,'
        ' type TEXT, status TEXT, updated_at TEXT, payload_json TEXT, inline_work_output INTEGER',
    'orchestration_v2_projection_thread_item_counts': 'thread_id TEXT PRIMARY KEY, item_count INTEGER',
    'orchestration_v2_projection_runs': 'run_id TEXT PRIMARY KEY, thread_id TEXT, ordinal INTEGER, provider TEXT,'
        ' provider_thread_id TEXT, status TEXT, requested_at TEXT, completed_at TEXT, payload_json TEXT,'
        ' provider_instance_id TEXT, model_anchor INTEGER',
    'orchestration_v2_projection_provider_turns': 'provider_turn_id TEXT PRIMARY KEY, thread_id TEXT,'
        ' provider_thread_id TEXT, node_id TEXT, run_attempt_id TEXT, ordinal INTEGER, status TEXT,'
        ' started_at TEXT, completed_at TEXT, payload_json TEXT',
}


@pytest.fixture(autouse=True)
def trusted_parent(tmp_path, monkeypatch):
    monkeypatch.setenv('T3CODE_THREAD_ID', 'parent')
    monkeypatch.delenv('T3CODE_HOME', raising=False)
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path/'home'))


def t3_home(tmp_path):
    return tmp_path/'t3home'


def state_db(tmp_path):
    return t3_home(tmp_path)/'userdata/statev2.sqlite'


def build_state(tmp_path, state, tables=TABLES):
    """Write T3's state database and attachment files from the test's description."""
    path = state_db(tmp_path)
    folder = path.parent/'attachments'
    folder.mkdir(parents=True, exist_ok=True)
    for stale in folder.iterdir():
        stale.unlink()
    path.unlink(missing_ok=True)
    with closing(sqlite3.connect(path)) as db:
        for table, columns in tables.items():
            db.execute(f'CREATE TABLE {table} ({columns})')
        for thread, data in state.items():
            for n, item in enumerate(data['items']):
                db.execute('INSERT INTO orchestration_v2_projection_turn_items (turn_item_id, thread_id, run_id, type,'
                           ' status, ordinal, payload_json) VALUES (?, ?, ?, ?, ?, ?, ?)',
                           (item['itemId'], thread, item['runId'], item['type'], item['status'],
                            item.get('position', n), json.dumps({'text': DB_ONLY_TEXT})))
            if data['item_count'] is not None:
                db.execute('INSERT INTO orchestration_v2_projection_thread_item_counts VALUES (?, ?)',
                           (thread, data['item_count']))
            for n, message in enumerate(data['messages']):
                attachments = [{k: a[k] for k in ('type', 'id', 'name', 'mimeType', 'sizeBytes')}
                               for a in message['attachments']]
                db.execute('INSERT INTO orchestration_v2_projection_messages (message_id, thread_id, run_id, role,'
                           ' streaming, created_at, payload_json, search_text, cjk_bigrams)'
                           ' VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                           (message['messageId'], thread, message['runId'], message['role'], message['streaming'],
                            f'2099-01-01T00:00:0{n}Z',
                            json.dumps({'text': DB_ONLY_TEXT, 'attachments': attachments}), DB_ONLY_TEXT,
                            DB_ONLY_TEXT))
                for a in message['attachments']:
                    extension = {'image/png': '.png', 'image/jpeg': '.jpg'}.get(a['mimeType'], '.bin')
                    data_bytes = a['content'].encode() if 'content' in a else Path(a['source']).read_bytes()
                    if a.get('stored', True):
                        (folder/f'{a["id"]}{extension}').write_bytes(data_bytes)
            for run in data['runs']:
                attempt = 'attempt:' + run['runId']
                db.execute('INSERT INTO orchestration_v2_projection_runs (run_id, thread_id, ordinal, provider,'
                           ' status, requested_at, completed_at, payload_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                           (run['runId'], thread, run['ordinal'], run['providerInstanceId'], run['status'],
                            run['requestedAt'], run['completedAt'],
                            json.dumps({'modelSelection': {'instanceId': run['providerInstanceId'],
                                                           'model': run['model']},
                                        'activeAttemptId': attempt})))
                if run['executedModel'] is not None:
                    db.execute('INSERT INTO orchestration_v2_projection_provider_turns (provider_turn_id, thread_id,'
                               ' run_attempt_id, ordinal, status, payload_json) VALUES (?, ?, ?, ?, ?, ?)',
                               ('turn:' + run['runId'], thread, attempt, 1, 'completed',
                                json.dumps({'model': run['executedModel']})))
        db.commit()


class FakeT3(receipt.CliT3):
    """Production T3 reads, except `t3 thread show` comes from <tmp>/t3.json."""

    def __init__(self, tmp_path):
        super().__init__(receipt.StateT3(t3_home(tmp_path)))
        self.path = tmp_path/'t3.json'

    def thread(self, thread_id):
        return copy.deepcopy(json.loads(self.path.read_text())['threads'][thread_id])


def write_t3(tmp_path, value):
    (tmp_path/'t3.json').write_text(json.dumps(value))
    build_state(tmp_path, value['state'])


def edit_t3(tmp_path, change):
    state = json.loads((tmp_path/'t3.json').read_text())
    change(state)
    write_t3(tmp_path, state)


def attachment_id(thread, n):
    return f'{thread}-00000000-0000-4000-8000-{n:012d}'


def child_state(window, child='child', run='r', ready_run='r0', message=MESSAGE, worktree='/isolated-reader',
                answer=None, findings=None):
    """The CLI thread read, and the child's rows in T3's state database."""
    ids = [i['image_id'] for i in window['images']]
    task = f'You are a visual gatherer for {window["window_id"]}. Use no tools. Reply READY FOR ATTACHMENT.'
    prompt = f'Window {window["window_id"]}. {len(ids)} images attached, in this order:\n' + '\n'.join(
        f'{n}. {i} pts_s={n}.000' for n, i in enumerate(ids, 1))
    if answer is None:
        answer = json.dumps({'images': [{'id': i, 'finding': (findings or {}).get(i, 'blue rectangle')} for i in ids]})
    thread = {'threadId': child, 'projectId': 'project', 'parentThreadId': 'parent',
              'relationshipToParent': 'subagent', 'latestRunId': run, 'status': 'completed', 'activeRunId': None,
              'model': MODEL, 'providerInstanceId': 'claudeAgent', 'worktreePath': worktree,
              'link': f'https://app.t3.codes/threads/{ENV}/{child}', 'runCount': 2, 'itemCount': 7,
              'createdAt': '2099-01-01T00:00:00Z', 'updatedAt': '2099-01-01T00:00:09Z'}
    messages = [{'runId': ready_run, 'role': 'user', 'text': task},
                {'runId': ready_run, 'role': 'assistant', 'text': 'READY FOR ATTACHMENT'},
                {'runId': run, 'role': 'user', 'text': prompt},
                {'runId': run, 'role': 'assistant', 'text': answer}]
    prep = 'turn-item:provider:claudeAgent:native-item:workspace-preparation%3A' + ready_run
    items = [{'itemId': f'{child}-task', 'runId': ready_run, 'type': 'user_message', 'status': 'completed'},
             {'itemId': prep, 'runId': ready_run, 'type': 'command_execution', 'status': 'completed'},
             {'itemId': f'{child}-ready', 'runId': ready_run, 'type': 'assistant_message', 'status': 'completed'},
             {'itemId': f'{child}-cp0', 'runId': ready_run, 'type': 'checkpoint', 'status': 'completed'},
             {'itemId': f'{child}-prompt', 'runId': run, 'type': 'user_message', 'status': 'completed'},
             {'itemId': f'{child}-answer', 'runId': run, 'type': 'assistant_message', 'status': 'completed'},
             {'itemId': f'{child}-cp1', 'runId': run, 'type': 'checkpoint', 'status': 'completed'}]
    attachments = [{'type': 'image', 'id': attachment_id(child, n), 'name': Path(i['upload']).name,
                    'mimeType': 'image/png', 'sizeBytes': Path(i['upload']).stat().st_size, 'source': i['upload']}
                   for n, i in enumerate(window['images'])]
    rows = [{'messageId': f'{child}-m0', 'runId': ready_run, 'role': 'user', 'streaming': 0, 'attachments': []},
            {'messageId': f'{child}-m1', 'runId': ready_run, 'role': 'assistant', 'streaming': 0, 'attachments': []},
            {'messageId': message, 'runId': run, 'role': 'user', 'streaming': 0, 'attachments': attachments},
            {'messageId': f'{child}-m3', 'runId': run, 'role': 'assistant', 'streaming': 0, 'attachments': []}]
    common = {'status': 'completed', 'model': MODEL, 'executedModel': MODEL, 'providerInstanceId': 'claudeAgent'}
    runs = [{**common, 'runId': ready_run, 'ordinal': 1, 'requestedAt': '2099-01-01T00:00:01Z',
             'completedAt': '2099-01-01T00:00:02Z'},
            {**common, 'runId': run, 'ordinal': 2, 'requestedAt': '2099-01-01T00:00:05Z',
             'completedAt': '2099-01-01T00:00:08Z'}]
    cli = {'thread': thread, 'messages': messages, 'error': None}
    return cli, {'items': items, 'item_count': len(items), 'messages': rows, 'runs': runs}


def intruder_state(window):
    """Another thread in the same database, sharing the child's run ids: it must never be read."""
    _, state = child_state(window, child='intruder', message=MESSAGE + 'x')
    state['items'][1]['itemId'] = 'intruder-prep'
    state['items'].insert(5, {'itemId': 'intruder-tool', 'runId': 'r', 'type': 'command_execution',
                              'status': 'completed'})
    state['item_count'] += 1
    for run in state['runs']:  # run_id is the runs table's primary key
        run['runId'] = 'intruder-' + run['runId']
    return state


def fixture(tmp_path, images=1, name='w01'):
    paths = []
    for n in range(images):
        path = tmp_path/f'frame{n}.png'
        path.write_bytes(PNG + bytes([n]) if n else PNG)
        paths.append(path)
    receipt.policy.begin(tmp_path)
    receipt.policy.admit(tmp_path, paths)
    window = receipt.policy.mint_window(tmp_path, name, paths)
    child, state = child_state(window)
    intruder, _ = child_state(window, child='intruder', message=MESSAGE + 'x')
    intruder['thread']['parentThreadId'] = 'another-parent'
    parent = {'thread': {'threadId': 'parent', 'projectId': 'project',
                         'link': f'https://app.t3.codes/threads/{ENV}/parent'}, 'messages': [], 'error': None}
    write_t3(tmp_path, {'threads': {'child': child, 'parent': parent, 'intruder': intruder},
                        'state': {'child': state, 'intruder': intruder_state(window)}})
    return window


def send_notes(tmp_path, window, findings=None, child='child', run='r', message=MESSAGE, folder=None):
    """The judge's own notes: they only name the child, run and message."""
    folder = folder or tmp_path
    folder.mkdir(parents=True, exist_ok=True)
    send = {'threadId': child, 'runId': run, 'messageId': message,
            'attachments': [{'image_id': i['image_id'], 'image': i['image'], 'sha256': i['sha256']}
                            for i in window['images']]}
    (folder/'send.json').write_text(json.dumps(send))
    (folder/'findings.json').write_text(json.dumps(
        findings or {i['image_id']: 'blue rectangle' for i in window['images']}))
    return folder/'send.json', folder/'findings.json'


def record(tmp_path, window, *, t3=None, **notes):
    send, findings = send_notes(tmp_path, window, **notes)
    return receipt.record(tmp_path, window['window'], send, findings, t3=t3 or FakeT3(tmp_path))


def check(tmp_path, t3=None):
    return receipt.policy.check(tmp_path, '/absent', t3=t3 or FakeT3(tmp_path))


def fake_cli(monkeypatch, outputs):
    """Drive the production CliT3 with canned `t3 thread show` results."""
    def run(argv, **kwargs):
        value = outputs[argv[3]]
        if isinstance(value, BaseException):
            raise value
        if isinstance(value, tuple):
            return SimpleNamespace(returncode=value[0], stdout=value[1], stderr='')
        return SimpleNamespace(returncode=0, stdout=json.dumps(value), stderr='')
    monkeypatch.setattr(receipt.subprocess, 'run', run)


def traced(monkeypatch):
    """Record every SQL statement the receipt sends to T3's state database, values expanded."""
    statements = []
    connect = sqlite3.connect
    def tracing(*args, **kwargs):
        db = connect(*args, **kwargs)
        db.set_trace_callback(statements.append)
        return db
    monkeypatch.setattr(receipt.sqlite3, 'connect', tracing)
    return statements


# ---------------------------------------------------------------------------
# Interface: the command shape and an accepted read.

def test_gatherer_contract_example_passes_receipt_parser(tmp_path):
    contract = (SCRIPTS.parent/'agents/visual-gatherer.md').read_text()
    example = re.search(r'`(\{"images":.*?\})`', contract)
    assert example and 'JSON only' in contract, 'gatherer must specify a JSON-only reply'
    assert 'no footer' in contract and 'read N/M' not in contract
    window = fixture(tmp_path)
    image_id = window['images'][0]['image_id']
    answer = example[1].replace('<opaque image id>', image_id).replace('visible facts or NOT DETERMINED', 'blue rectangle')
    child, _ = child_state(window, answer=answer)
    edit_t3(tmp_path, lambda s: s['threads'].update(child=child))
    assert json.loads(record(tmp_path, window).read_text())['read_count'] == 1


def test_t3_state_earns_a_receipt_and_saves_the_scripts_own_read(tmp_path):
    window = fixture(tmp_path)
    path = record(tmp_path, window)
    row = json.loads(path.read_text())
    image = window['images'][0]['image']
    assert row['read_count'] == 1 and row['image_sha256'] == {image: SHA} and row['window'] == 'w01'
    saved = json.loads((tmp_path/'t3-state.json').read_text())
    assert saved == FakeT3(tmp_path).thread('child') == row['source_thread']
    assert not (tmp_path/'home').exists()
    ledger = check(tmp_path)
    assert ledger['verified_reads'] == 1 and ledger['windows'][0]['status'] == 'verified'


def test_finalize_publishes_own_ledger(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, current_thread

    monkeypatch.setattr(receipt.policy, 'image_dimensions', lambda source: ('png', 1, 1))
    monkeypatch.setattr(receipt.policy, 'read_cost', lambda *_: ({}, 'route unknown'))
    record(tmp_path, fixture(tmp_path))
    ledger = tmp_path/'visual/verified-reads.json'
    replace = Path.replace
    successful = current_thread()
    competing, published = Event(), Event()

    class Unavailable(FakeT3):
        def thread(self, thread_id):
            raise ValueError('transient fixture failure')

    def compete():
        try:
            check(tmp_path, Unavailable(tmp_path))
        except (ValueError, FileNotFoundError) as error:
            return str(error)
        finally:
            competing.set()

    def interleave(path, target):
        if target != ledger:
            return replace(path, target)
        if current_thread() is successful:
            # A staged one read. Let B stage zero or refuse the busy run.
            attempts.append(pool.submit(compete))
            try:
                assert competing.wait(5)
                return replace(path, target)
            finally:
                published.set()
        competing.set()
        assert published.wait(5)
        return replace(path, target)

    attempts = []
    monkeypatch.setattr(Path, 'replace', interleave)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = check(tmp_path)
    assert result['verified_reads'] == 1
    assert json.loads(ledger.read_text()) == result, 'successful finalize published another ledger'
    assert 'retry' in attempts[0].result()


@pytest.mark.parametrize('stale', [False, True])
def test_finalize_requires_ledger_replacement(tmp_path, monkeypatch, stale):
    record(tmp_path, fixture(tmp_path))
    ledger = tmp_path/'visual/verified-reads.json'
    if stale:
        ledger.write_text('{"verified_reads": 99}')
    replace = Path.replace

    def fail_ledger(path, target):
        if target == ledger:
            raise OSError('cannot replace verified-reads.json')
        return replace(path, target)

    monkeypatch.setattr(Path, 'replace', fail_ledger)
    with pytest.raises(OSError, match='cannot replace verified-reads.json'):
        check(tmp_path)
    assert json.loads(ledger.with_suffix('.new').read_text())['verified_reads'] == 1
    if stale:
        assert json.loads(ledger.read_text()) == {'verified_reads': 99}
    else:
        assert not ledger.exists()


def test_production_reader_reads_the_cli_and_the_state_database(tmp_path, monkeypatch):
    window = fixture(tmp_path)
    fake = FakeT3(tmp_path)
    fake_cli(monkeypatch, {'child': fake.thread('child'), 'parent': fake.thread('parent')})
    monkeypatch.setenv('T3CODE_HOME', str(t3_home(tmp_path)))
    assert json.loads(record(tmp_path, window, t3=receipt.CliT3()).read_text())['read_count'] == 1
    assert check(tmp_path, receipt.CliT3())['verified_reads'] == 1


# ---------------------------------------------------------------------------
# Route (b): T3's state database, read-only, child thread id only, no text.

ALLOWED_JSON = ("'$.attachments'", "'$.type'", "'$.id'", "'$.name'", "'$.mimeType'", "'$.sizeBytes'",
                "'$.modelSelection.instanceId'", "'$.modelSelection.model'", "'$.activeAttemptId'", "'$.model'")
TEXT_COLUMNS = ('search_text', 'cjk_bigrams', 'title', '$.text', 'text')


def text_free(sql):
    """True when SQL reads payload_json only through an allowed JSON path and names no text column."""
    rest = re.sub(r"json_(?:extract|array_length|each)\(\s*(?:\w+\.)?(?:payload_json|value),\s*('[^']*')\)",
                  lambda m: '' if m[1] in ALLOWED_JSON else m[0], sql)
    words = set(re.findall(r'[\w$.]+', rest.lower()))
    return 'payload_json' not in rest and not words & set(TEXT_COLUMNS)


def row_queries(statements):
    skip = ('PRAGMA query_only', 'BEGIN', 'ROLLBACK', 'SELECT name, type, hidden FROM pragma_table_xinfo(',
            '-- PRAGMA table_xinfo=', 'SELECT type FROM sqlite_master WHERE name = ')
    return [s for s in statements if not s.startswith(skip)]


# orc's ruling (2026-12-21 12:19 IST, item 2), written out here independently of the
# script: the non-text metadata of the child's own rows the receipt may read.
RULED_READS = {
    'orchestration_v2_projection_turn_items': {'turn_item_id', 'thread_id', 'run_id', 'type', 'status', 'ordinal'},
    'orchestration_v2_projection_thread_item_counts': {'thread_id', 'item_count'},
    'orchestration_v2_projection_messages': {
        'message_id', 'thread_id', 'run_id', 'role', 'streaming', 'created_at', 'payload_json'},
    'orchestration_v2_projection_runs': {
        'run_id', 'thread_id', 'ordinal', 'status', 'requested_at', 'completed_at', 'payload_json'},
    'orchestration_v2_projection_provider_turns': {'thread_id', 'run_attempt_id', 'ordinal', 'payload_json'},
    'json_each': {'key', 'value'},
}
CONTENT_COLUMNS = {'search_text', 'cjk_bigrams'}


def columns_read(tmp_path, sql):
    """Every (table, column) SQLite itself reads to run this exact statement."""
    reads = set()
    def record_read(action, table, column, *_):
        if action == sqlite3.SQLITE_READ:
            reads.add((table, column))
        return sqlite3.SQLITE_OK
    with closing(sqlite3.connect(state_db(tmp_path))) as db:
        db.set_authorizer(record_read)
        db.execute(sql).fetchall()
    return reads


def test_every_state_query_is_text_free_and_filtered_by_one_bound_thread_id():
    for name, sql in receipt.STATE_QUERIES.items():
        assert text_free(sql), name
        assert re.search(r'\bthread_id = \?', sql) and '{' not in sql and '%' not in sql, name


def test_the_allowlist_is_the_ruling_and_names_no_content_column():
    assert receipt.STATE_READS == RULED_READS
    for table, columns in RULED_READS.items():
        assert not columns & CONTENT_COLUMNS, table
        assert table == 'json_each' or columns <= receipt.STATE_SCHEMA[table].keys(), table


def test_every_column_the_reader_actually_reads_is_on_the_ruled_allowlist(tmp_path, monkeypatch):
    """SQLite reports each column the executed statements read; none is outside the ruling."""
    window = fixture(tmp_path)
    statements = traced(monkeypatch)
    record(tmp_path, window)
    queries = row_queries(statements)
    assert len(queries) == 5, queries
    reads = set().union(*(columns_read(tmp_path, sql) for sql in queries))
    assert reads and all(column in RULED_READS.get(table, ()) for table, column in reads), reads
    assert not {column for _, column in reads} & CONTENT_COLUMNS
    assert all(text_free(sql) for sql in queries)


@pytest.mark.parametrize('column', sorted(CONTENT_COLUMNS))
def test_a_content_column_added_to_a_projection_is_refused_before_any_row(tmp_path, monkeypatch, column):
    window = fixture(tmp_path)
    monkeypatch.setitem(receipt.STATE_QUERIES, 'messages', receipt.STATE_QUERIES['messages'].replace(
        'SELECT message_id,', f'SELECT {column}, message_id,'))
    with pytest.raises(ValueError, match=f'T3_READ_REFUSED: .*orchestration_v2_projection_messages.{column}'):
        record(tmp_path, window)
    assert not (tmp_path/'helper-receipts').exists()


def test_state_reads_touch_only_the_child_thread_and_no_text_column(tmp_path, monkeypatch):
    window = fixture(tmp_path)
    statements = traced(monkeypatch)
    record(tmp_path, window)
    queries = row_queries(statements)
    assert len(queries) == 5, queries
    for sql in queries:
        assert text_free(sql), sql
        assert set(re.findall(r"thread_id = '([^']*)'", sql)) == {'child'}, sql
    assert all('intruder' not in s for s in statements)
    # No DB-only text reached anything the receipt returned or saved.
    activity = FakeT3(tmp_path).activity('child')
    assert DB_ONLY_TEXT not in json.dumps(activity)
    assert not [p for p in tmp_path.rglob('*.json') if DB_ONLY_TEXT in p.read_text()]


def test_a_text_column_query_would_be_caught(tmp_path, monkeypatch):
    """The guard itself fails closed: a query selecting message text is flagged."""
    assert not text_free('SELECT payload_json FROM orchestration_v2_projection_messages WHERE thread_id = ?')
    assert not text_free("SELECT json_extract(payload_json, '$.text') FROM m WHERE thread_id = ?")
    assert not text_free('SELECT search_text FROM orchestration_v2_projection_messages WHERE thread_id = ?')
    window = fixture(tmp_path)
    bad = receipt.STATE_QUERIES['messages'].replace(
        "json_array_length(payload_json, '$.attachments')", "length(search_text)")
    monkeypatch.setitem(receipt.STATE_QUERIES, 'messages', bad)
    assert not text_free(bad)
    assert ('orchestration_v2_projection_messages', 'search_text') in columns_read(
        tmp_path, bad.replace('?', "'child'"))
    statements = traced(monkeypatch)
    with pytest.raises(ValueError, match='T3_READ_REFUSED: .*search_text'):
        record(tmp_path, window)
    # Refused while SQLite prepares it: the statement never ran.
    assert not any('search_text' in sql for sql in statements)


def test_a_query_without_the_thread_filter_reads_another_thread_and_fails(tmp_path, monkeypatch):
    window = fixture(tmp_path)
    monkeypatch.setitem(receipt.STATE_QUERIES, 'items', receipt.STATE_QUERIES['items'].replace(
        'WHERE thread_id = ?', 'WHERE ? IS NOT NULL'))
    with pytest.raises(ValueError, match='not the complete child thread|unknown activity'):
        record(tmp_path, window)


def test_an_unbound_foreign_thread_is_never_queried(tmp_path, monkeypatch):
    window = fixture(tmp_path)
    statements = traced(monkeypatch)
    with pytest.raises(ValueError, match='completed child of this parent'):
        record(tmp_path, window, child='intruder')
    assert row_queries(statements) == []


def test_a_foreign_threads_attachment_message_is_refused(tmp_path):
    window = fixture(tmp_path)
    with pytest.raises(ValueError, match='not the T3 attachment send'):
        record(tmp_path, window, message=MESSAGE + 'x')


# T3 names an attachment send `message:mcp:attachments:<sha256>` when the call carried a
# clientRequestId and `mcp:<uuid>` when it did not (the nine windows of 2026-12-24).
UNKEYED = 'mcp:00000000-0000-4000-8000-000000000001'


def unkeyed_window(tmp_path, message=UNKEYED):
    """A window shaped like that run: eight images on a send without a clientRequestId."""
    window = fixture(tmp_path, images=8)
    edit_t3(tmp_path, lambda s: s['state']['child']['messages'][2].update(messageId=message))
    return window


@pytest.mark.parametrize('message', [UNKEYED, MESSAGE, 'a-form-t3-has-not-used-yet:1'])
def test_an_attachment_send_is_proved_by_id_equality_whatever_t3_names_it(tmp_path, message):
    window = unkeyed_window(tmp_path, message)
    assert json.loads(record(tmp_path, window, message=message).read_text())['read_count'] == 8
    assert check(tmp_path)['verified_reads'] == 8


@pytest.mark.parametrize('sent', [UNKEYED[:-1] + '2', MESSAGE, 'child-m0', 'any text a hand-made note holds'])
def test_a_send_id_that_is_not_the_state_id_is_refused_without_printing_either(tmp_path, sent):
    window = unkeyed_window(tmp_path)
    with pytest.raises(ValueError, match='not the T3 attachment send') as refusal:
        record(tmp_path, window, message=sent)
    assert "messageId in the window's send.json" in str(refusal.value) and "T3's state" in str(refusal.value)
    assert sent not in str(refusal.value) and UNKEYED not in str(refusal.value)
    assert not (tmp_path/'helper-receipts').exists()


@pytest.mark.parametrize('blank', ['', ' '])
@pytest.mark.parametrize('field', ['child', 'run', 'message'])
def test_a_blank_id_is_refused_even_when_t3_holds_the_same_blank(tmp_path, field, blank):
    window = fixture(tmp_path)
    ids = {'child': 'child', 'run': 'r', 'message': UNKEYED, field: blank}
    child, state = child_state(window, **ids)
    for n, stored in enumerate(state['messages'][2]['attachments']):
        stored['id'] = attachment_id('child', n)  # a stored file name T3 could have made
    def change(value):
        for part, own in (('threads', child), ('state', state)):
            del value[part]['child']
            value[part][ids['child']] = own
    edit_t3(tmp_path, change)
    with pytest.raises(ValueError, match='send must name the child thread, run and message'):
        record(tmp_path, window, **ids)
    assert not (tmp_path/'helper-receipts').exists()


def test_the_id_comparison_itself_refuses_two_empty_ids(tmp_path):
    window = unkeyed_window(tmp_path, message='')
    t3 = FakeT3(tmp_path)
    send = {'threadId': 'child', 'runId': 'r', 'messageId': ''}
    with pytest.raises(ValueError, match='not the T3 attachment send'):
        receipt.check_activity(t3.activity('child'), t3.thread('child'), send, window, MODEL,
                               {'reader_provider': 'claudeAgent'})


@pytest.mark.parametrize('holder', [0, 1, 3], ids=['task', 'ready', 'answer'])
@pytest.mark.parametrize('moved', [True, False], ids=['moved', 'copied'])
def test_an_unkeyed_send_must_alone_carry_the_attachments(tmp_path, holder, moved):
    window = unkeyed_window(tmp_path)
    def change(state):
        messages = state['state']['child']['messages']
        messages[holder]['attachments'] = list(messages[2]['attachments'])
        if moved:
            messages[2]['attachments'] = []
    edit_t3(tmp_path, change)
    with pytest.raises(ValueError, match='only in the attachment message'):
        record(tmp_path, window, message=UNKEYED)


def test_an_unkeyed_send_with_changed_bytes_is_refused(tmp_path):
    window = unkeyed_window(tmp_path)
    def change(state):
        last = state['state']['child']['messages'][2]['attachments'][-1]
        last['content'] = 'x' * last['sizeBytes']
    edit_t3(tmp_path, change)
    with pytest.raises(ValueError, match='differs from the admitted image at its position'):
        record(tmp_path, window, message=UNKEYED)


SCHEMA_DRIFT = {
    'missing_table': ['DROP TABLE orchestration_v2_projection_provider_turns'],
    'missing_column': ['ALTER TABLE orchestration_v2_projection_runs DROP COLUMN completed_at'],
    'renamed_column': ['ALTER TABLE orchestration_v2_projection_messages RENAME COLUMN role TO author'],
    'changed_type': ['DROP TABLE orchestration_v2_projection_thread_item_counts',
                     'CREATE TABLE orchestration_v2_projection_thread_item_counts'
                     ' (thread_id TEXT PRIMARY KEY, item_count TEXT)',
                     "INSERT INTO orchestration_v2_projection_thread_item_counts VALUES ('child', '7')"],
    'added_column': ['ALTER TABLE orchestration_v2_projection_turn_items ADD COLUMN text TEXT'],
    'generated_extra': ['ALTER TABLE orchestration_v2_projection_turn_items ADD COLUMN extra INTEGER AS (1)'],
    'generated_replacement': ['ALTER TABLE orchestration_v2_projection_runs DROP COLUMN model_anchor',
                              'ALTER TABLE orchestration_v2_projection_runs ADD COLUMN model_anchor INTEGER AS (1)'],
    'table_to_view': ['ALTER TABLE orchestration_v2_projection_runs RENAME TO runs_data',
                      'CREATE VIEW orchestration_v2_projection_runs AS SELECT * FROM runs_data'],
}


@pytest.mark.parametrize('drift', sorted(SCHEMA_DRIFT))
def test_a_schema_change_fails_closed_before_any_row_query(tmp_path, monkeypatch, drift):
    window = fixture(tmp_path)
    with closing(sqlite3.connect(state_db(tmp_path))) as db:
        for sql in SCHEMA_DRIFT[drift]:
            db.execute(sql)
        db.commit()
    statements = traced(monkeypatch)
    with pytest.raises(ValueError, match='T3_SCHEMA_CHANGED'):
        record(tmp_path, window)
    assert any('sqlite_master' in s for s in statements) and row_queries(statements) == []
    assert not (tmp_path/'helper-receipts').exists()


def test_the_pinned_schema_is_the_whole_real_table_and_the_fixture_matches_it(tmp_path):
    window = fixture(tmp_path)
    with closing(sqlite3.connect(state_db(tmp_path))) as db:
        for table, columns in receipt.STATE_SCHEMA.items():
            assert db.execute('SELECT type FROM sqlite_master WHERE name = ?', (table,)).fetchall() == [('table',)]
            assert dict(db.execute('SELECT name, type FROM pragma_table_info(?)', (table,))) == columns
    assert set(receipt.STATE_SCHEMA) == set(TABLES)
    assert json.loads(record(tmp_path, window).read_text())['read_count'] == 1


def test_item_order_comes_from_the_items_own_rows(tmp_path):
    window = fixture(tmp_path)
    def change(state):
        items = state['state']['child']['items']
        for n, item in enumerate(items):
            item['position'] = 1_000_000 + n  # T3 numbers items in ranges of a million per run
        items.reverse()  # the rows' own order must not matter
    edit_t3(tmp_path, change)
    items = FakeT3(tmp_path).activity('child')['items']
    assert [i['position'] for i in items] == [1_000_000 + n for n in range(len(items))]
    assert json.loads(record(tmp_path, window).read_text())['read_count'] == 1


LEFTOVER_POSITIONS = {
    'same_order': ('orchestration_v2_turn_item_positions', 'TABLE', 'ordinal'),
    'other_order': ('orchestration_v2_turn_item_positions', 'TABLE', '-ordinal'),
    'other_case': ('Orchestration_V2_Turn_Item_Positions', 'TABLE', '-ordinal'),
    'view': ('orchestration_v2_turn_item_positions', 'VIEW', '-ordinal'),
    'view_other_case': ('ORCHESTRATION_V2_TURN_ITEM_POSITIONS', 'VIEW', '-ordinal'),
}


@pytest.mark.parametrize('left', sorted(LEFTOVER_POSITIONS))
def test_a_leftover_positions_table_is_refused_before_any_row_query(tmp_path, monkeypatch, left):
    """An older T3 ordered items by this table, so a database that still has it is not read at all."""
    window = fixture(tmp_path)
    name, kind, order = LEFTOVER_POSITIONS[left]
    with closing(sqlite3.connect(state_db(tmp_path))) as db:
        db.execute(f'CREATE {kind} {name} AS SELECT thread_id, turn_item_id, {order} AS ordinal'
                   ' FROM orchestration_v2_projection_turn_items')
        db.commit()
    statements = traced(monkeypatch)
    with pytest.raises(ValueError, match='T3_SCHEMA_CHANGED: orchestration_v2_turn_item_positions is present'):
        record(tmp_path, window)
    assert any('sqlite_master' in s for s in statements) and row_queries(statements) == []
    assert not (tmp_path/'helper-receipts').exists()


def test_a_missing_or_locked_database_fails_closed(tmp_path):
    window = fixture(tmp_path)
    with closing(sqlite3.connect(state_db(tmp_path), isolation_level=None)) as writer:
        writer.execute('BEGIN EXCLUSIVE')
        with pytest.raises(ValueError, match='T3_UNAVAILABLE: T3 state database read failed'):
            record(tmp_path, window)
        writer.execute('ROLLBACK')
    state_db(tmp_path).unlink()
    with pytest.raises(ValueError, match='T3_UNAVAILABLE: T3 state database not found'):
        record(tmp_path, window)
    with pytest.raises(ValueError, match='no frames were read'):
        check(tmp_path)


def opened(monkeypatch):
    """Record the exact arguments the receipt opens T3's state database with."""
    calls = []
    connect = sqlite3.connect
    def recording(*args, **kwargs):
        calls.append((args, kwargs))
        return connect(*args, **kwargs)
    monkeypatch.setattr(receipt.sqlite3, 'connect', recording)
    return calls, connect


def test_the_state_database_is_opened_read_only_while_t3_runs(tmp_path, monkeypatch):
    """T3 keeps statev2 open in WAL mode; the receipt reads it and cannot write it."""
    window = fixture(tmp_path)
    with closing(sqlite3.connect(state_db(tmp_path), isolation_level=None)) as t3_server:
        assert t3_server.execute('PRAGMA journal_mode=WAL').fetchone() == ('wal',)
        t3_server.execute('SELECT count(*) FROM orchestration_v2_projection_runs').fetchone()
        before = state_db(tmp_path).read_bytes()
        calls, connect = opened(monkeypatch)
        assert json.loads(record(tmp_path, window).read_text())['read_count'] == 1
        assert state_db(tmp_path).read_bytes() == before
        assert calls and all(args == calls[0][0] and kwargs == calls[0][1] for args, kwargs in calls)
        args, kwargs = calls[0]
        with closing(connect(*args, **kwargs)) as same_open:
            with pytest.raises(sqlite3.OperationalError, match='readonly'):
                same_open.execute('CREATE TABLE written_by_receipt (x)')
        t3_server.execute('BEGIN IMMEDIATE')  # T3 can still write at once
        t3_server.execute('ROLLBACK')


def test_no_lock_is_left_behind(tmp_path):
    window = fixture(tmp_path)
    record(tmp_path, window)
    # A leftover reader would block this exclusive lock in rollback-journal mode.
    with closing(sqlite3.connect(state_db(tmp_path), timeout=0, isolation_level=None)) as writer:
        writer.execute('BEGIN EXCLUSIVE')
        writer.execute('ROLLBACK')


@pytest.mark.parametrize('left', [(), ('-shm',)], ids=['no_sidecars', 'stale_shm_only'])
def test_a_wal_database_without_t3_running_fails_closed(tmp_path, monkeypatch, left):
    """Without T3's -wal and -shm files the database is not opened at all, so nothing is left behind."""
    window = fixture(tmp_path)
    with closing(sqlite3.connect(state_db(tmp_path))) as db:
        db.execute('PRAGMA journal_mode=WAL')
    sidecars = {s: state_db(tmp_path).with_name('statev2.sqlite' + s) for s in ('-wal', '-shm')}
    assert not any(p.exists() for p in sidecars.values())
    for suffix in left:
        sidecars[suffix].write_bytes(b'stale')
    calls, _ = opened(monkeypatch)
    with pytest.raises(ValueError, match='T3_UNAVAILABLE: T3 is not running'):
        record(tmp_path, window)
    assert calls == []
    assert [s for s, p in sidecars.items() if p.exists()] == list(left), 'the refused read left a sidecar'
    assert all(sidecars[s].read_bytes() == b'stale' for s in left)


# ---------------------------------------------------------------------------
# Behaviour 1: delivery comes from T3's stored attachments, never the judge's notes.

def test_swapped_notes_cannot_move_a_read_to_other_stills(tmp_path):
    """Codex r1 #1: the judge swaps two paths with their hashes in its own notes."""
    window = fixture(tmp_path, images=2)
    send, findings = send_notes(tmp_path, window)
    notes = json.loads(send.read_text())
    a, b = notes['attachments']
    a['image'], b['image'], a['sha256'], b['sha256'] = b['image'], a['image'], b['sha256'], a['sha256']
    send.write_text(json.dumps(notes))
    row = json.loads(receipt.record(tmp_path, 'w01', send, findings, t3=FakeT3(tmp_path)).read_text())
    # The mapping comes from the minted window and T3's stored attachments, never the notes.
    assert row['image_sha256'] == {i['image']: i['sha256'] for i in window['images']}


def test_t3_delivering_the_stills_in_another_order_is_refused(tmp_path):
    window = fixture(tmp_path, images=2)
    edit_t3(tmp_path, lambda s: s['state']['child']['messages'][2]['attachments'].reverse())
    with pytest.raises(ValueError, match='differs from the admitted image at its position'):
        record(tmp_path, window)


def test_two_same_size_stills_swapped_in_t3_storage_are_refused(tmp_path):
    """Only the hash of the stored bytes tells these apart: same size, same MIME."""
    window = fixture(tmp_path, images=3)
    assert len({Path(i['upload']).stat().st_size for i in window['images'][1:]}) == 1
    def swap(state):
        stored = state['state']['child']['messages'][2]['attachments']
        stored[1]['source'], stored[2]['source'] = stored[2]['source'], stored[1]['source']
    edit_t3(tmp_path, swap)
    with pytest.raises(ValueError, match='differs from the admitted image at its position'):
        record(tmp_path, window)


DELIVERY = {
    'count': (lambda a: a.append({**a[0], 'id': attachment_id('child', 9)}), 'attachments must arrive only'),
    'bytes': (lambda a: a[0].update(content='changed bytes'), 'differs from the admitted image'),
    'bytes_same_size': (lambda a: a[0].update(content='x' * a[0]['sizeBytes']), 'differs from the admitted image'),
    'size': (lambda a: a[0].update(sizeBytes=a[0]['sizeBytes'] + 1), 'differs from the admitted image'),
    'mime': (lambda a: a[0].update(mimeType='image/jpeg'), 'differs from the admitted image'),
    'not_image': (lambda a: a[0].update(type='file'), 'not a stored T3 image'),
    'id_escapes_folder': (lambda a: a[0].update(id='../' + a[0]['id']), 'not a stored T3 image'),
    'file_missing': (lambda a: a[0].update(stored=False), 'T3_UNAVAILABLE: the stored file'),
}


@pytest.mark.parametrize('mutation', sorted(DELIVERY))
def test_delivered_attachments_must_be_the_admitted_bytes(tmp_path, mutation):
    window = fixture(tmp_path)
    change, message = DELIVERY[mutation]
    edit_t3(tmp_path, lambda s: change(s['state']['child']['messages'][2]['attachments']))
    with pytest.raises(ValueError, match=message): record(tmp_path, window)


# Behaviour 2: no local fallback; every T3 failure fails closed.

@pytest.mark.parametrize('failure', ['missing_cli', 'timeout', 'exit_code', 'exit_code_with_json', 'bad_json',
                                     'error_response', 'missing_keys'])
def test_t3_cli_failures_fail_closed_as_unavailable(tmp_path, monkeypatch, failure):
    window = fixture(tmp_path)
    child = FakeT3(tmp_path).thread('child')
    value = {'missing_cli': FileNotFoundError('t3'), 'timeout': subprocess.TimeoutExpired(['t3'], 30),
             'exit_code': (1, ''), 'exit_code_with_json': (1, json.dumps(child)), 'bad_json': (0, '{not json'),
             'error_response': {**child, 'error': 'run failed'},
             'missing_keys': {**child, 'messages': [{'role': 'user'}]}}[failure]
    fake_cli(monkeypatch, {'child': value, 'parent': FakeT3(tmp_path).thread('parent')})
    with pytest.raises(ValueError, match='T3_UNAVAILABLE'):
        record(tmp_path, window, t3=receipt.CliT3(receipt.StateT3(t3_home(tmp_path))))


def child_env(tmp_path):
    """A minimal allow-listed environment; never the parent's (CONTRIBUTING: Python tests)."""
    return {'PATH': '/usr/bin:/bin', 'HOME': str(tmp_path/'home'), 'LANG': 'C.UTF-8', 'TMPDIR': str(tmp_path)}


def test_no_saved_activity_input_exists(tmp_path):
    result = subprocess.run([sys.executable, SCRIPTS/'t3-read-receipt.py', str(tmp_path), 'w01', 's.json', 'f.json',
                             '--activity', 'a.json'], capture_output=True, text=True, env=child_env(tmp_path))
    assert result.returncode != 0 and 'unrecognized arguments: --activity' in result.stderr


def insert_item(kind, item_id='extra', status='completed'):
    def change(state):
        child = state['state']['child']
        child['items'].insert(5, {'itemId': item_id, 'runId': 'r', 'type': kind, 'status': status})
        child['item_count'] += 1
        state['threads']['child']['thread']['itemCount'] += 1
    return change


@pytest.mark.parametrize('kind', ['tool_call', 'command_execution', 'file_change', 'unknown_future_type'])
def test_an_unclassified_item_in_t3_activity_is_refused(tmp_path, kind):
    window = fixture(tmp_path)
    edit_t3(tmp_path, insert_item(kind))
    with pytest.raises(ValueError, match='unknown activity'): record(tmp_path, window)


@pytest.mark.parametrize('item_id', [
    'turn-item:provider:claudeAgent:native-item:workspace-preparation%3Ar0',  # another run's preparation id
    'turn-item:provider:codex:native-item:workspace-preparation%3Ar',  # another provider's
    'turn-item:provider:claudeAgent:native-item:workspace-preparation%3Ar-tool'])  # a near miss
def test_workspace_preparation_must_be_the_runs_own_record(tmp_path, item_id):
    """Only a run's exact preparation item is skipped; any other command is a tool."""
    window = fixture(tmp_path)
    def change(state):
        if item_id.endswith('%3Ar0'):  # free the id: the readiness run then has no preparation
            state['state']['child']['items'][1]['itemId'] = 'moved'
        insert_item('command_execution', item_id)(state)
    edit_t3(tmp_path, change)
    with pytest.raises(ValueError, match='unknown activity'): record(tmp_path, window)


@pytest.mark.parametrize('kind', ['reasoning', 'system_notice'])
def test_narration_items_are_allowed_only_when_t3_reports_them(tmp_path, kind):
    window = fixture(tmp_path)
    edit_t3(tmp_path, lambda s: s['threads']['child']['thread'].update(itemCount=8))
    with pytest.raises(ValueError, match='not the complete child thread'): record(tmp_path, window)
    def change(state):
        insert_item(kind)(state)
        state['threads']['child']['thread']['itemCount'] = 8
    edit_t3(tmp_path, change)
    assert json.loads(record(tmp_path, window).read_text())['read_count'] == 1


@pytest.mark.parametrize('position', [4, 5], ids=['user_message', 'assistant_message'])
def test_reasoning_cannot_replace_required_evidence(tmp_path, position):
    """Restored from the deleted activity-export suite: narration never stands in for the exchange."""
    window = fixture(tmp_path)
    edit_t3(tmp_path, lambda s: s['state']['child']['items'][position].update(type='reasoning'))
    with pytest.raises(ValueError, match='activity messages differ from the thread read'):
        record(tmp_path, window)
    assert not (tmp_path/'helper-receipts').exists()


STATE = {
    'wrong_message_id': (lambda c: c['messages'][2].update(messageId='message:typed-by-agent'),
                         'not the T3 attachment send'),
    'role_differs': (lambda c: c['messages'][3].update(role='user'), 'T3 messages differ'),
    'message_run_differs': (lambda c: c['messages'][1].update(runId='r'), 'T3 messages differ'),
    'streaming': (lambda c: c['messages'][3].update(streaming=1), 'T3 messages differ'),
    'attachment_in_task': (lambda c: c['messages'][0].update(attachments=list(c['messages'][2]['attachments'])),
                           'only in the attachment message'),
    'item_run_differs': (lambda c: c['items'][5].update(runId='r0'), 'activity messages differ'),
    'unfinished_item': (lambda c: c['items'][5].update(status='running'), 'unfinished activity item'),
    'position_missing': (lambda c: c['items'][1].update(position=None), 'not the complete child thread'),
    'item_count_missing': (lambda c: c.update(item_count=None), 'not the complete child thread'),
    'item_count_differs': (lambda c: c.update(item_count=8), 'not the complete child thread'),
}


@pytest.mark.parametrize('mutation', sorted(STATE))
def test_t3_state_must_match_the_thread_read(tmp_path, mutation):
    window = fixture(tmp_path)
    change, message = STATE[mutation]
    edit_t3(tmp_path, lambda s: change(s['state']['child']))
    with pytest.raises(ValueError, match=message): record(tmp_path, window)


# Behaviour 3: the child is bound to this admitted, minted window.

def test_unminted_or_replanned_window_is_unbound(tmp_path):
    window = fixture(tmp_path)
    send, findings = send_notes(tmp_path, window)
    with pytest.raises(ValueError, match='WINDOW_UNBOUND'):
        receipt.record(tmp_path, 'w99', send, findings, t3=FakeT3(tmp_path))
    receipt.policy.begin(tmp_path)
    receipt.policy.admit(tmp_path, [window['images'][0]['image']])
    with pytest.raises(ValueError, match='WINDOW_UNBOUND: window was not minted for this admitted run'):
        receipt.record(tmp_path, 'w01', send, findings, t3=FakeT3(tmp_path))


def test_window_mint_requires_admission_and_a_fresh_name(tmp_path):
    image = tmp_path/'frame.png'; image.write_bytes(PNG)
    receipt.policy.begin(tmp_path)
    with pytest.raises(ValueError, match='COST_ADMISSION_REQUIRED'):
        receipt.policy.mint_window(tmp_path, 'w01', [image])
    receipt.policy.admit(tmp_path, [image])
    receipt.policy.mint_window(tmp_path, 'w01', [image])
    with pytest.raises(ValueError, match='already minted'):
        receipt.policy.mint_window(tmp_path, 'w01', [image])
    with pytest.raises(ValueError, match='1..8 distinct'):
        receipt.policy.mint_window(tmp_path, 'w02', [image]*2)


ENVELOPE = {
    'other_project': (lambda t: t.update(projectId='other'), 'parent project'),
    'other_environment': (lambda t: t.update(link='https://app.t3.codes/threads/99999999-2222-3333-4444-555555555555/child'),
                          'T3 environment'),
    'predates_window': (lambda t: t.update(createdAt='2000-01-01T00:00:00Z'), 'predates its minted window'),
    'wrong_parent': (lambda t: t.update(parentThreadId='other'), 'completed child of this parent'),
    'not_subagent': (lambda t: t.update(relationshipToParent='none'), 'completed child of this parent'),
    'later_run': (lambda t: t.update(latestRunId='other'), 'completed child of this parent'),
    'still_running': (lambda t: t.update(activeRunId='r'), 'completed child of this parent'),
    'wrong_model': (lambda t: t.update(model='wrong'), 'completed child of this parent'),
    'shared_checkout': (lambda t: t.update(worktreePath=None), 'its own worktree'),
    'extra_run': (lambda t: t.update(runCount=3), 'exactly a readiness run'),
}


@pytest.mark.parametrize('mutation', sorted(ENVELOPE))
def test_child_envelope_binds_parent_project_environment_and_window(tmp_path, mutation):
    window = fixture(tmp_path)
    change, message = ENVELOPE[mutation]
    edit_t3(tmp_path, lambda s: change(s['threads']['child']['thread']))
    with pytest.raises(ValueError, match=message): record(tmp_path, window)


def test_isolated_child_must_not_hold_the_parent_workdir(tmp_path):
    window = fixture(tmp_path)
    edit_t3(tmp_path, lambda s: s['threads']['child']['thread'].update(worktreePath=str(tmp_path)))
    with pytest.raises(ValueError, match='shares parent writable checkout'): record(tmp_path, window)


def test_a_sibling_child_for_another_window_cannot_be_reused(tmp_path):
    window = fixture(tmp_path)
    other = tmp_path/'other.png'; other.write_bytes(PNG)
    receipt.policy.admit(tmp_path, [other])
    sibling = receipt.policy.mint_window(tmp_path, 'w02', [other])
    child, _ = child_state(sibling)
    # Same stills' bytes, copied answer, but the sibling child carries w02's IDs.
    edit_t3(tmp_path, lambda s: s['threads'].update(child=child))
    with pytest.raises(ValueError, match='minted window ID|opaque image IDs'): record(tmp_path, window)


MESSAGES = {
    'task_lacks_window': (lambda m, w: m[0].update(text='Reply READY FOR ATTACHMENT.'), 'minted window ID'),
    'task_supplies_ids': (lambda m, w: m[0].update(text=m[0]['text'] + ' ' + w['images'][0]['image_id']),
                          'readiness contract only'),
    'task_has_path': (lambda m, w: m[0].update(text=m[0]['text'] + ' ' + w['images'][0]['image']),
                      'not admission identity or paths'),
    'not_ready': (lambda m, w: m[1].update(text='Here is what I expect to see.'), 'readiness contract only'),
    'prompt_lacks_id': (lambda m, w: m[2].update(text='Window ' + w['window_id']), 'exact ordered opaque'),
    # Restored from the deleted hub-binding suite: a valid id inside a longer identifier is not the id.
    'prompt_id_inside_longer_prefix': (lambda m, w: m[2].update(text=m[2]['text'].replace(
        w['images'][0]['image_id'], 'frame-' + w['images'][0]['image_id'])), 'exact ordered opaque'),
    'prompt_id_inside_longer_suffix': (lambda m, w: m[2].update(text=m[2]['text'].replace(
        w['images'][0]['image_id'], w['images'][0]['image_id'] + '_v2')), 'exact ordered opaque'),
    'prompt_id_truncated': (lambda m, w: m[2].update(text=m[2]['text'].replace(
        w['images'][0]['image_id'], w['images'][0]['image_id'][:-1])), 'exact ordered opaque'),
    'interleaved_pairs': (lambda m, w: m.__setitem__(slice(1, 3), [m[2], m[1]]), 'two ordered request/reply pairs'),
    'reply_in_other_run': (lambda m, w: m[3].update(runId='r0'), 'share one run'),
    'answer_not_json': (lambda m, w: m[3].update(text='{"images": [oops'), 'Expecting value'),
    'missing_reply': (lambda m, w: m.pop(), 'two ordered request/reply pairs'),
}


@pytest.mark.parametrize('mutation', sorted(MESSAGES))
def test_child_messages_must_be_the_readiness_contract_then_one_reply(tmp_path, mutation):
    window = fixture(tmp_path)
    change, message = MESSAGES[mutation]
    edit_t3(tmp_path, lambda s: change(s['threads']['child']['messages'], window))
    with pytest.raises(ValueError, match=message): record(tmp_path, window)


# Behaviour 4: run windows from T3's state, exact and ordered.

RUNS = {
    'empty': lambda runs: runs.clear(),
    'missing_run': lambda runs: runs.pop(),
    'extra_run': lambda runs: runs.append({**runs[0], 'runId': 'r9', 'ordinal': 3}),
    'wrong_provider': lambda runs: runs[0].update(providerInstanceId='codex'),
    'wrong_model': lambda runs: runs[1].update(model='wrong'),
    'wrong_executed_model': lambda runs: runs[0].update(executedModel='wrong'),
    'no_executed_model': lambda runs: runs[1].update(executedModel=None),
    'not_completed': lambda runs: runs[0].update(status='failed'),
    'no_completion_time': lambda runs: runs[1].update(completedAt=None),
    'overlapping': lambda runs: runs[0].update(completedAt='2099-01-01T00:00:06Z'),
    'before_window': lambda runs: runs[0].update(requestedAt='2000-01-01T00:00:00Z'),
    'after_thread_update': lambda runs: runs[1].update(completedAt='2100-01-01T00:00:00Z'),
    'reversed_order': lambda runs: runs[1].update(requestedAt='2099-01-01T00:00:00.5Z',
                                                  completedAt='2099-01-01T00:00:00.9Z'),
}


@pytest.mark.parametrize('mutation', sorted(RUNS))
def test_t3_run_windows_must_cover_the_turns_exactly(tmp_path, mutation):
    window = fixture(tmp_path)
    edit_t3(tmp_path, lambda s: RUNS[mutation](s['state']['child']['runs']))
    with pytest.raises(ValueError, match='run window'): record(tmp_path, window)


# Behaviour 5: finalize verifies every receipt and counts only verified ones.

def test_finalize_counts_copied_receipt_once(tmp_path):
    path = record(tmp_path, fixture(tmp_path))
    path.with_name('z-copy.json').write_bytes(path.read_bytes())
    corrupt = dict(json.loads(path.read_text()), read_count=99)
    path.with_name('a-invalid.json').write_text(json.dumps(corrupt))
    ledger = check(tmp_path)
    assert ledger['verified_reads'] == 1
    invalid, original, duplicate = ledger['windows']
    assert invalid['status'] == 'unread' and 'differs' in invalid['reason']
    assert original['status'] == 'verified' and original['reads'] == 1
    assert duplicate['status'] == 'unread' and duplicate['reads'] == 0
    assert 'duplicate' in duplicate['reason']
    assert json.loads((tmp_path/'visual/verified-reads.json').read_text()) == ledger


def test_finalize_counts_distinct_reads_of_same_image(tmp_path):
    two_windows(tmp_path, same_image=True)
    ledger = check(tmp_path)
    assert ledger['verified_reads'] == 2
    assert [w['reads'] for w in ledger['windows']] == [1, 1]


def two_windows(tmp_path, *, same_image=False):
    first = fixture(tmp_path)
    other = Path(first['images'][0]['image'])
    if not same_image:
        other = tmp_path/'other.png'; other.write_bytes(PNG + b'2')
        receipt.policy.admit(tmp_path, [other])
    second = receipt.policy.mint_window(tmp_path, 'w02', [other])
    child, state = child_state(second, child='child2', run='s', ready_run='s0', message=MESSAGE + '2')
    def add(value):
        value['threads']['child2'] = child
        value['state']['child2'] = state
    edit_t3(tmp_path, add)
    a = record(tmp_path, first)
    b = record(tmp_path, second, child='child2', run='s', message=MESSAGE + '2', folder=tmp_path/'w02')
    return a, b


@pytest.mark.parametrize('invalid_first', [True, False])
def test_finalize_counts_only_verified_windows_in_either_order(tmp_path, invalid_first):
    a, b = two_windows(tmp_path)
    good, bad = (b, a) if invalid_first else (a, b)
    good = good.rename(good.with_name(('z-' if invalid_first else 'a-') + good.name))
    bad = bad.rename(bad.with_name(('a-' if invalid_first else 'z-') + bad.name))
    row = json.loads(bad.read_text())
    row['read_count'] = 99
    bad.write_text(json.dumps(row))
    ledger = check(tmp_path)
    statuses = {Path(w['receipt']).name: (w['status'], w['reads']) for w in ledger['windows']}
    assert ledger['verified_reads'] == 1
    assert statuses[good.name] == ('verified', 1) and statuses[bad.name] == ('unread', 0)
    saved = json.loads((tmp_path/'visual/verified-reads.json').read_text())
    assert saved == ledger


def test_finalize_marks_a_window_unread_when_its_t3_state_changes(tmp_path):
    a, b = two_windows(tmp_path)
    edit_t3(tmp_path, lambda s: s['threads']['child2']['thread'].update(parentThreadId='other'))
    ledger = check(tmp_path)
    assert ledger['verified_reads'] == 1
    assert [w['status'] for w in ledger['windows']].count('unread') == 1


def test_finalize_marks_a_window_unread_when_its_stored_attachment_changes(tmp_path):
    a, b = two_windows(tmp_path)
    edit_t3(tmp_path, lambda s: s['state']['child2']['messages'][2]['attachments'][0].update(content='swapped'))
    ledger = check(tmp_path)
    assert ledger['verified_reads'] == 1
    assert [w['status'] for w in ledger['windows']].count('unread') == 1


@pytest.mark.parametrize('mutation', ['receipt_hash', 'receipt_count', 'receipt_evidence', 'changed_bytes', 't3_answer'])
def test_mutations_revoke_a_previously_valid_receipt(tmp_path, mutation):
    window = fixture(tmp_path)
    path = record(tmp_path, window)
    check(tmp_path)
    row = json.loads(path.read_text())
    image = window['images'][0]
    if mutation == 'receipt_hash': row['image_sha256'][image['image']] = 'forged'
    if mutation == 'receipt_count': row['read_count'] = 99
    if mutation == 'receipt_evidence': row['evidence_sha256'] = '0'*64
    path.write_text(json.dumps(row))
    if mutation == 'changed_bytes': Path(image['image']).write_bytes(b'changed')
    if mutation == 't3_answer':
        forged = json.dumps({'images': [{'id': image['image_id'], 'finding': 'forged'}]})
        edit_t3(tmp_path, lambda s: s['threads']['child']['messages'][3].update(text=forged))
    with pytest.raises(ValueError, match='no frames were read'): check(tmp_path)


def test_not_determined_finding_earns_no_read(tmp_path):
    window = fixture(tmp_path)
    image_id = window['images'][0]['image_id']
    child, _ = child_state(window, findings={image_id: 'NOT DETERMINED: blurred'})
    edit_t3(tmp_path, lambda s: s['threads'].update(child=child))
    path = record(tmp_path, window, findings={image_id: 'NOT DETERMINED: blurred'})
    assert json.loads(path.read_text())['read_count'] == 0
    with pytest.raises(ValueError, match='no frames were read'): check(tmp_path)


def test_findings_must_equal_the_t3_reply(tmp_path):
    window = fixture(tmp_path)
    image_id = window['images'][0]['image_id']
    with pytest.raises(ValueError, match='findings differ'):
        record(tmp_path, window, findings={image_id: 'blue rectangle', 'img_0000000000000000': 'unproven'})


def test_named_reader_override_requires_reason_and_matching_t3_model(tmp_path):
    window = fixture(tmp_path)
    send, findings = send_notes(tmp_path, window)
    with pytest.raises(ValueError, match='requires requesting brief reason'):
        receipt.record(tmp_path, 'w01', send, findings, named_model='named-fixture', t3=FakeT3(tmp_path))
    with pytest.raises(ValueError, match='completed child'):
        receipt.record(tmp_path, 'w01', send, findings, named_model='named-fixture',
                       override_reason='brief names it', t3=FakeT3(tmp_path))


def test_replan_during_t3_read_cannot_earn_the_new_run(tmp_path):
    window = fixture(tmp_path)
    row = json.loads(record(tmp_path, window).read_text())
    class Replanning(FakeT3):
        def delivered(self, thread_id, message_id):
            receipt.policy.begin(tmp_path)
            receipt.policy.admit(tmp_path, [window['images'][0]['image']])
            return super().delivered(thread_id, message_id)
    with pytest.raises(ValueError, match='run changed'):
        receipt.verify(tmp_path, row, t3=Replanning(tmp_path))


# The old command line fails loudly; the skill text names no session folder.

def test_old_provider_session_command_is_refused_loudly(tmp_path):
    for argv in (['w', 'a.json', 's.json', 'f.json', '--provider-session', 'x.jsonl'],
                 ['w', 's.json', 'f.json', '--provider-session=x.jsonl']):
        result = subprocess.run([sys.executable, SCRIPTS/'t3-read-receipt.py', *argv],
                                capture_output=True, text=True, cwd=tmp_path, env=child_env(tmp_path))
        assert result.returncode == 2 and 'REMOVED: --provider-session' in result.stderr
    result = subprocess.run([sys.executable, SCRIPTS/'reader-policy.py', 'w', 'judge.jsonl',
                             '--provider-session', 'x.jsonl'], capture_output=True, text=True, cwd=tmp_path,
                            env=child_env(tmp_path))
    assert result.returncode == 3 and 'REMOVED: --provider-session' in result.stderr


def test_skill_text_names_no_session_folder_or_provider_session():
    root = SCRIPTS.parent
    texts = [p for p in root.rglob('*') if p.suffix in ('.md', '.py', '.sh', '.json')
             and 'tests' not in p.relative_to(root).parts and 'results' not in p.relative_to(root).parts]
    # The two scripts name the old flag only to refuse it (tested above).
    refusers = ('t3-read-receipt.py', 'reader-policy.py')
    for path in texts:
        text = path.read_text(errors='replace')
        assert path.name in refusers or '--provider-session' not in text, path
        assert '.claude/projects' not in text and '.codex/sessions' not in text, path
