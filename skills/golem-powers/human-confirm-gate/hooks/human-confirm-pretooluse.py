#!/usr/bin/env python3
"""Catch policy errors before fail-open.py; intentional denial exits 2."""
import os
import sys

# AIDEV-NOTE: import hardening. hooks-live is a same-UID tree, so nothing
# planted beside these sources may stand in for the stdlib or gate modules:
# the tree leaves sys.path while the stdlib loads and rejoins last, gate and
# _shared modules compile from source (cached bytecode is never read), and
# stray compiled modules or shadow packages deny every call.
HERE = os.path.dirname(os.path.realpath(__file__))
SHARED = os.path.join(os.path.dirname(os.path.dirname(HERE)), '_shared')
sys.dont_write_bytecode = True
sys.path[:] = [p for p in sys.path if p and os.path.realpath(p) not in (HERE, os.path.realpath(SHARED))]
import ast, base64, fnmatch, hashlib, importlib.machinery, json, re, shlex, signal, stat, subprocess, time  # noqa: E401,F401
import urllib.parse  # noqa: F401
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path

COMPILED = tuple(importlib.machinery.EXTENSION_SUFFIXES) + ('.so', '.pyd', '.pyc', '.pyo')


def stray_importables(here=HERE, shared=SHARED):
    """Entries that could load instead of the gate's tracked sources."""
    stray = []
    for directory in (here, shared, os.path.join(shared, 'shell_parse_impl')):
        for entry in os.scandir(directory):
            if entry.name == '__pycache__':
                continue  # never read: see sys.pycache_prefix below
            if entry.is_symlink() or entry.is_file() and entry.name.endswith(COMPILED):
                stray.append(entry.path)
            elif entry.is_dir() and (directory != shared or entry.name in ('shell_parse', 'shell_parse_impl.py')):
                stray.append(entry.path)
    return stray


sys.pycache_prefix = '/dev/null/golems-human-confirm'  # cannot exist: compile from source
sys.path += [HERE, SHARED]


class ConfirmationRequired(ValueError):
    def __init__(self, message, rule='hc.unchecked'):
        super().__init__(message)
        self.rule = rule  # the refusal's id in this gate's own ledger


def approval_rule(ops):
    """Never raises: a rule id must not change which refusal is given."""
    try:
        op = ops[0]
        verb = op.get('stack_command')
        if verb in ('push', 'sync', 'submit', 'rebase', 'modify', 'merge', 'feedback'):
            return 'hc.stack-' + verb
        if op.get('class') == 'delete':
            return 'hc.delete-local' if op.get('local') else 'hc.delete-remote'
        return 'hc.' + str(op.get('class'))
    except Exception:
        return 'other'


def _record_in_child(guard, rule, payload, helper, hook_file):
    """Record one refusal from a short-lived child (same text in all three guards).

    The guard never waits for it and sets no alarm, handler or signal mask for it. The
    parent puts it in its own process group, so a caller that kills the hook's group as
    soon as the hook answers (the Codex adapter) does not take the record with it.
    The child lets go of the caller's pipes first, ends itself after 5 s, and always
    leaves through os._exit, so it never returns into guard code or flushes a buffer.
    """
    try:
        child = os.fork()
        if child:
            try:
                os.setpgid(child, child)
            except OSError:
                pass
            return
    except BaseException:  # noqa: BLE001 - no child, no record; the refusal stands
        return
    try:
        null = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(null, fd)
        for name in os.listdir('/dev/fd'):
            if int(name) > 2:
                try:
                    os.close(int(name))
                except OSError:
                    pass
        import signal
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGALRM})
        signal.alarm(5)
        import importlib.util
        spec = importlib.util.spec_from_file_location('_refusal_ledger', helper)
        ledger = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ledger)
        ledger.record(guard, rule, payload, hook_file)
    finally:
        os._exit(0)


def record_refusal(rule, payload):
    """After the refusal is out: one line in this gate's own ledger (_shared/refusal_ledger.py)."""
    try:
        helper = os.path.join(SHARED, 'refusal_ledger.py')
    except BaseException:  # noqa: BLE001 - a record never changes the refusal
        return
    _record_in_child('human-confirm-gate', rule, payload, helper, __file__)


def approval_reason(ops):
    names = {'force': 'force-pushing', 'lease': 'force-pushing',
             'delete': 'deleting a remote branch', 'rewrite': 'rewriting git history'}
    op = ops[0]
    verb = op.get('stack_command')
    if verb in ('push', 'sync', 'submit', 'rebase', 'modify'):
        effect = 'force-pushes branches' if op['class'] == 'force' else 'rewrites branch history'
        return (f"Blocked: gh stack {verb} {effect}, so Etan has to approve it. "
                "Ask the lead to route it to him.")
    if verb == 'merge':
        return ("Blocked: gh stack merge merges several PRs outside the per-PR preflight. "
                "Merge each PR through the preflight instead; Etan has to approve a stack merge.")
    if verb == 'feedback':
        return ("Blocked: gh stack feedback opens an outward feedback form, so Etan has to approve it. "
                "Ask the lead to route it to him.")
    action = names.get(op['class'], 'changing repo settings')
    if op['class'] == 'delete' and op.get('local'): action = 'deleting a local branch'
    target = str(op.get('target', '')).casefold()
    if op['class'] == 'settings':
        if target == 'user' or target.startswith('user/'):
            if not re.match(r'user/(?:keys|codespaces/secrets)(?:/|$)', target):
                return ("Blocked: this changes Etan's own GitHub account, so Etan has to do it or approve it. "
                        "Ask the lead to route it to him.")
        if op.get('method') == 'PATCH' and re.fullmatch(
                r'(?:repos/[^/]+/[^/]+|repositories/[0-9]+)/code-scanning/alerts/[0-9]+', target):
            return ("Blocked: this alert change requires owner approval. Only the owner may dismiss a code-scanning alert. "
                    "Ask the lead to route the request to the owner.")
        if op.get('target') == ['workflow', 'disable'] or re.fullmatch(
                r'(?:repos/[^/]+/[^/]+|repositories/[0-9]+)/actions/workflows/[^/]+/disable', target):
            return ("Blocked: Etan has to disable the workflow or approve disabling it. "
                    "Ask the lead to route it to him. The workflow can be enabled again later.")
        if any(word in target for word in ('secret', 'ssh-key', 'gpg-key', '/keys')):
            action = 'changing GitHub secrets or keys'
        elif 'workflow' in target:
            action = 'disabling a workflow'
        elif 'variable' in target:
            action = 'changing GitHub variables'
    if op['class'] == 'delete' and not op.get('local'):
        from archived_delete import GUIDANCE
        return ("Blocked: deleting a remote branch can't be undone, so Etan has to approve it. "
                "Ask the lead to route it to him. " + GUIDANCE)
    return f"Blocked: {action} can't be undone, so Etan has to approve it. Ask the lead to route it to him."


def evaluate(payload, home, *, archive_check_only=False):
    name, args = payload['tool_name'], payload['tool_input']
    protected = home / '.config/golems'
    if name in ('Write', 'Edit', 'MultiEdit', 'NotebookEdit'):
        from syntax import policy_path
        target = args.get('file_path', args.get('notebook_path', ''))
        if policy_path(target, payload.get('cwd', str(home)), home):
            raise ConfirmationRequired("Blocked: changing approval settings can't be undone, so Etan has to approve it. Ask the lead to route it to him.", 'hc.policy-file')
        from git_config import destructive_edit
        if destructive_edit(name, args, payload.get('cwd', str(home))):
            raise ConfirmationRequired("Blocked: changing destructive push settings can't be undone, so Etan has to approve it. Ask the lead to route it to him.", 'hc.push-config')
        return
    if not isinstance(args.get('command'), str):
        return
    from commands import PolicyWriteRefused, UnresolvedPushEnvironment, operations, shell
    from tokens import authorize, own_lease_scope
    with shell.policy_evaluation_deadline(8):
        from branch_cleanup import allowed as branch_cleanup_allowed
        if branch_cleanup_allowed(args['command'], payload['cwd']):
            return
        try:
            ops = operations(args['command'], payload['cwd'])
        except PolicyWriteRefused as exc:
            raise ConfirmationRequired(str(exc), 'hc.policy-write') from exc
        except UnresolvedPushEnvironment as exc:
            drop_prefix = ("Force, lease, mirror, and delete pushes take no PATH or Git environment prefix. "
                           "Drop the prefix for those pushes.")
            if exc.protected_push:
                raise ConfirmationRequired("Blocked: " + drop_prefix, 'hc.push-env-prefix') from exc
            raise ConfirmationRequired(
                "Blocked: an ordinary push's PATH or other Git environment value must be literal. "
                "Example: PATH=/opt/homebrew/bin:/usr/bin:/bin git push ... "
                + drop_prefix, 'hc.push-env-literal') from exc
        if ops and not authorize(payload, ops, home):
            allowed, reason = own_lease_scope(payload, ops)
            rule = 'hc.lease-scope'
            if not allowed and not reason:
                from archived_delete import scope
                allowed, reason = scope(payload, ops, home, write_receipt=not archive_check_only)
                rule = 'hc.delete-remote'  # archived_delete judges remote branch deletes only
            if not allowed:
                raise ConfirmationRequired(reason or approval_reason(ops),
                                           rule if reason else approval_rule(ops))


def main():
    denied = False
    reason = "Blocked: this command couldn't be checked safely. Rewrite it as a plain, literal command."
    rule, payload = 'hc.unchecked', None
    try:
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            if stray_importables():
                raise ValueError('stray importable files beside the gate sources')
            payload = json.load(sys.stdin)
            home = Path(os.path.expanduser('~')).resolve()
            if sys.argv[1:] == ['--write-batch']:
                targets = payload['tool_input']
                # Each of the adapter's 64 sections can touch both ends of a move.
                if payload['tool_name'] != 'Write' or not isinstance(targets, list) or not 1 <= len(targets) <= 128:
                    raise ValueError('invalid write batch')
                for target in targets:
                    payload = {**payload, 'tool_input': target}
                    if not isinstance(target['file_path'], str) or not isinstance(target['content'], str):
                        raise ValueError('invalid write')
                    evaluate(payload, home)
            else:
                evaluate(payload, home, archive_check_only=sys.argv[1:] == ['--archive-check-only'])
    except ConfirmationRequired as exc:
        denied = True
        reason = str(exc)
        rule = exc.rule
    except BaseException:
        denied = True
    if denied:
        json.dump(dict(hookSpecificOutput=dict(hookEventName='PreToolUse', permissionDecision='deny', permissionDecisionReason=reason)), sys.stdout)
        try:
            sys.stdout.flush()
        except BaseException:  # noqa: BLE001 - exit flushes again, exactly as before
            pass
        if sys.argv[1:] != ['--archive-check-only']:  # git-guardian's sub-check, not a refusal of its own
            record_refusal(rule, payload)
        return 2
    json.dump({}, sys.stdout)
    return 0


if __name__ == '__main__':
    sys.exit(main())
