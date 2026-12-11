"""Read-only T3 thread bindings for a worktree, shared by trim-builds and settle-worktree.

Reads T3's projection table `orchestration_v2_projection_threads` in `mode=ro`;
never writes it. Loaded by `scripts/trim-builds` through importlib.
"""
import os
from pathlib import Path
import sqlite3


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


def threads(root):
    """Every non-deleted T3 thread bound at or inside root, as dicts; None without T3 state.

    A thread is bound when its `worktreePath`, as written or as its realpath, is
    root or inside root, as written or as root's realpath. Settled, archived and
    unsettled threads are all returned. Subagent children are included (the
    `t3 thread list` CLI hides them).
    """
    db = state()
    if not db.exists():
        return None
    roots = _forms(str(root))
    connection = sqlite3.connect(f'file:{db}?mode=ro', uri=True, timeout=10)
    try:
        rows = connection.execute(
            "SELECT thread_id, deleted_at, json_extract(payload_json, '$.worktreePath'),"
            " json_extract(payload_json, '$.settledOverride'), json_extract(payload_json, '$.settledAt'),"
            " json_extract(payload_json, '$.lineage.parentThreadId')"
            " FROM orchestration_v2_projection_threads WHERE json_valid(payload_json)").fetchall()
    finally:
        connection.close()
    paths = {str(row[0]): row[2] for row in rows if row[1] is None}
    found = []
    for thread, deleted, path, override, settled_at, parent in rows:
        if deleted is not None or not isinstance(path, str) or not path.strip():
            continue
        if not any(_within(form, r) for form in _forms(path) for r in roots):
            continue
        found.append({'id': str(thread), 'path': path, 'settled': override == 'settled',
                      'settled_at': str(settled_at or ''),
                      'parent_path': paths.get(str(parent)) if parent is not None else None})
    return found


def settling(bound, env_path):
    """Threads among `bound` that could be the one T3 is settling now.

    T3 nightly 6068 (`apps/server/src/orchestration-v2/ThreadSettlementService.ts`,
    `runSettleScript`, :775): the script runs only for a non-deleted thread whose
    `settledOverride` is "settled" (:781, :801), with `T3CODE_WORKTREE_PATH` set to
    that thread's projection `worktreePath` exactly (:802 `thread.worktreePath !==
    worktreePath`, :818 `runForThread({worktreePath})`;
    `project/ProjectSetupScriptRunner.ts:541-545`; `packages/shared/src/projectScripts.ts:46-47`),
    and is skipped for a child whose parent has the identical `worktreePath` (:810-816).
    No realpath and no other-thread check happen there. So a candidate is a settled
    thread whose written path equals the env path and whose parent does not share it.
    """
    return [t for t in bound
            if t['settled'] and t['path'] == env_path and t['parent_path'] != env_path]


def others(root, env_path):
    """(settler id or None, other bound ids, ambiguity reason or None); None without T3 state.

    env_path is T3CODE_WORKTREE_PATH when it names root, else None (a manual run:
    every bound thread is "other").
    """
    bound = threads(root)
    if bound is None:
        return None
    candidates = settling(bound, env_path) if env_path is not None else []
    if len(candidates) > 1:
        ids = sorted(t['id'] for t in candidates)
        return None, sorted(t['id'] for t in bound), (
            f'{len(ids)} settled threads bound by T3CODE_WORKTREE_PATH could be the settling one ('
            + ','.join(ids[:5]) + ('...' if len(ids) > 5 else '') + ')')
    settler = candidates[0]['id'] if candidates else None
    return settler, sorted(t['id'] for t in bound if t['id'] != settler), None
