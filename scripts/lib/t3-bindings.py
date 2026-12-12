"""Read-only T3 thread bindings for a worktree, shared by trim-builds and settle-worktree.

Reads T3's projection table `orchestration_v2_projection_threads` in `mode=ro`;
never writes it. Loaded by `scripts/trim-builds` through importlib.
"""
import json
import os
from pathlib import Path
import sqlite3


class Unreadable(Exception):
    """A non-deleted thread record that cannot be read, so its binding is unknown."""


def state():
    # WORKTREE_GC_T3_DB is the golems test adapter shared with worktree-gc-state.py.
    if os.environ.get('WORKTREE_GC_T3_DB'):
        return Path(os.environ['WORKTREE_GC_T3_DB'])
    home = Path(os.environ.get('T3CODE_HOME') or Path.home() / '.t3')
    return home / 'userdata' / 'statev2.sqlite'


def key(path):
    # T3's own worktree_path_key index: trim, backslashes to slashes, no trailing slash, lower.
    return path.strip().replace('\\', '/').rstrip('/').lower()


def settle_env():
    """T3 passes a settle script T3CODE_WORKTREE_PATH, but no thread id."""
    return os.environ.get('T3CODE_WORKTREE_PATH')


def _within(bound, root):
    return bound == root or bound.startswith(root + '/')


def _forms(path):
    # The path as written, and its realpath (symlinks in any existing prefix
    # resolved). A path that no longer exists still matches by its written form.
    return {key(path), key(os.path.realpath(path))}


def _canonical(path):
    # T3's owner key (storageCleanup.ts:1499-1507 at t3code b053e816): path.resolve, then
    # its realpath, or the resolved path when realpath fails; pathKey folds case only on
    # Windows (:357-360), so it is compared as is here.
    resolved = os.path.abspath(path)
    try:
        return os.path.realpath(resolved, strict=True)
    except (OSError, ValueError):
        return resolved


def _optional(record, name, kind):
    return name not in record or record[name] is None or isinstance(record[name], kind)


def _record(payload):
    """The fields used here from one payload, or None when it cannot be read.

    T3 nightly 6068 stores `OrchestrationV2AppThread`
    (`packages/contracts/src/orchestrationV2.ts:581`): `worktreePath` is a required,
    nullable string (:591), so a missing key means the payload changed shape and the
    binding is unknown. `settledOverride`/`settledAt` decode to null when absent
    (:620-625); `lineage` (:605, :243-248) is read when present. A present field of the
    wrong type is unreadable too. Absent optional fields only refuse more: no
    lineage means no parent, so the thread is never folded into the settler.
    """
    try:
        record = json.loads(payload) if isinstance(payload, (str, bytes)) else None
    except ValueError:
        return None
    if not isinstance(record, dict) or 'worktreePath' not in record:
        return None
    lineage = record.get('lineage')
    if lineage is None:
        lineage = {}
    if not (_optional(record, 'worktreePath', str) and _optional(record, 'settledOverride', str)
            and _optional(record, 'settledAt', str) and isinstance(lineage, dict)
            and _optional(lineage, 'parentThreadId', str) and _optional(lineage, 'rootThreadId', str)
            and _optional(lineage, 'relationshipToParent', str) and _optional(lineage, 'sideChat', bool)):
        return None
    return record, lineage


def threads(root):
    """Every non-deleted T3 thread bound at or inside root, as dicts; None without T3 state.

    A thread is bound when its `worktreePath`, as written or as its realpath, is
    root or inside root, as written or as root's realpath. Settled, archived and
    unsettled threads are all returned. Subagent children are included (the
    `t3 thread list` CLI hides them). Raises Unreadable, naming the thread ids, when
    any non-deleted record cannot be read: its binding is unknown, so callers refuse.

    `parent_path` is the parent's `worktreePath` read the way T3's `getThread` reads it:
    whatever the row's `deleted_at` (`ProjectionStore.ts:7251-7268` at t3code b053e816),
    None when there is no such row. A deleted parent of a bound thread whose record cannot
    be read raises Unreadable too: T3's settle check fails on it (`ThreadSettlementService.ts:811`).
    One database read per call.
    """
    db = state()
    if not db.exists():
        return None
    roots = _forms(str(root))
    connection = sqlite3.connect(f'file:{db}?mode=ro', uri=True, timeout=10)
    try:
        rows = connection.execute(
            'SELECT thread_id, deleted_at, payload_json FROM orchestration_v2_projection_threads').fetchall()
    finally:
        connection.close()
    live, deleted_rows, unreadable = {}, {}, []
    for thread, deleted, payload in rows:
        if deleted is not None:
            # Read only when a bound thread names it as its parent.
            deleted_rows[str(thread)] = payload
            continue
        parsed = _record(payload)
        if parsed is None:
            unreadable.append(str(thread))
        else:
            live[str(thread)] = parsed

    def parent_path(parent):
        if parent in live:
            return live[parent][0].get('worktreePath')
        if parent not in deleted_rows:
            return None
        parsed = _record(deleted_rows[parent])
        if parsed is None:
            unreadable.append(parent)
            return None
        return parsed[0].get('worktreePath')

    found = []
    for thread, (record, lineage) in live.items():
        path = record.get('worktreePath')
        if not isinstance(path, str) or not path.strip():
            continue
        if not any(_within(form, r) for form in _forms(path) for r in roots):
            continue
        parent = lineage.get('parentThreadId')
        found.append({'id': thread, 'path': path, 'real': _canonical(path),
                      'settled': record.get('settledOverride') == 'settled',
                      'settled_at': str(record.get('settledAt') or ''),
                      'parent': parent,
                      'parent_path': parent_path(parent),
                      'link': lineage.get('relationshipToParent') == 'subagent' or lineage.get('sideChat') is True,
                      'root_thread': lineage.get('rootThreadId')})
    if unreadable:
        unreadable = sorted(set(unreadable))
        raise Unreadable(f'unreadable T3 thread record ({",".join(unreadable[:5])}'
                         + ('...' if len(unreadable) > 5 else '') + ')')
    return found


def settling(bound, env_path):
    """Threads among `bound` that could be the one T3 is settling now.

    T3 nightly 6068 (`apps/server/src/orchestration-v2/ThreadSettlementService.ts`,
    `runSettleScript`, :775): the script runs only for a non-deleted thread whose
    `settledOverride` is "settled" (:781, :801), with `T3CODE_WORKTREE_PATH` set to
    that thread's projection `worktreePath` exactly (:802 `thread.worktreePath !==
    worktreePath`, :818 `runForThread({worktreePath})`;
    `project/ProjectSetupScriptRunner.ts:541-545`; `packages/shared/src/projectScripts.ts:46-47`),
    and is skipped for a child whose parent has the identical `worktreePath` (:810-816;
    the parent is read with `getThread`, deleted or not, so `parent_path` is too).
    No realpath and no other-thread check happen there. So a candidate is a settled
    thread whose written path equals the env path and whose parent does not share it.
    """
    return [t for t in bound
            if t['settled'] and t['path'] == env_path and t['parent_path'] != env_path]


def owned(bound, settler):
    """Ids of settled threads that T3's storage cleanup counts as the settler itself.

    Mirrors `worktreeOwner` in t3code b053e816 `apps/server/src/storageCleanup.ts:245-271`
    (used for removal at :1580-1582 and :1653): a parent and the threads below it whose
    every link up to it is a subagent (`relationshipToParent == "subagent"`) or a side
    chat (`sideChat == true`), with the parent's `rootThreadId` (:261), are ONE
    owner, and T3 can remove that worktree after the settle script returns whatever its
    exit status. T3 forms that group, and looks parents up in it (:249, :265), by REAL
    path: threads storing one checkout through different symlinked spellings are one
    group (:1496-1508, :1561-1565). So does this: a chain member bound through a symlinked
    alias of the settler's worktree is the settler too. Narrower than T3 on purpose: each
    thread in the chain must be settled. An unsettled child stays another thread: T3 keeps
    the worktree while it runs (:1656, `storageCleanupThreadIdle`). A thread inside a
    subdirectory is another group, for which T3 keeps the worktree (:1645-1654). Forks,
    unrelated threads, through an alias or not, never qualify; T3 keeps their worktree as
    "shared by N threads" (:1653-1654).
    """
    byid = {t['id']: t for t in bound if t['real'] == settler['real']}
    result, verdict = set(), {settler['id']: True}

    def walk(thread, seen):
        if thread['id'] in verdict:
            return verdict[thread['id']]
        parent = byid.get(thread['parent'])
        ok = (thread['id'] not in seen and thread['settled'] and thread['link']
              and thread['root_thread'] == settler['root_thread'] and parent is not None
              and walk(parent, seen | {thread['id']}))
        verdict[thread['id']] = ok
        return ok
    for thread in byid.values():
        if thread['id'] != settler['id'] and walk(thread, frozenset()):
            result.add(thread['id'])
    return result


def others(root, env_path, bound=None):
    """(settler id or None, other bound ids, ambiguity reason or None); None without T3 state.

    env_path is T3CODE_WORKTREE_PATH when it names root, else None (a manual run:
    every bound thread is "other"). `bound` is a `threads(root)` result already
    read in this run; without it this reads the database. The settler's own settled
    subagent and side-chat chain (`owned`) is not "other".
    """
    if bound is None:
        bound = threads(root)
    if bound is None:
        return None
    candidates = settling(bound, env_path) if env_path is not None else []
    if len(candidates) > 1:
        ids = sorted(t['id'] for t in candidates)
        return None, sorted(t['id'] for t in bound), (
            f'{len(ids)} settled threads bound by T3CODE_WORKTREE_PATH could be the settling one ('
            + ','.join(ids[:5]) + ('...' if len(ids) > 5 else '') + ')')
    if not candidates:
        return None, sorted(t['id'] for t in bound), None
    settler = candidates[0]
    mine = owned(bound, settler) | {settler['id']}
    return settler['id'], sorted(t['id'] for t in bound if t['id'] not in mine), None
