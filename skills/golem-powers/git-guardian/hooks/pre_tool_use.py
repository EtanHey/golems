#!/usr/bin/env python3
"""
PreToolUse hook: permission routing.

GREEN / YELLOW: allow. RED: block (dangerous rm, forced push, railway down,
destructive SQL, writes into secret files).

Historical retirement note (2026-09-25): GO-5 E2 removed the unrotated permissions_audit.jsonl (136.8 MB), the Telegram
`notify` call (never on PATH), the disabled P9 sleep gate, and the Task
tracker (E1: agent_states that nothing read).
"""

import os
import sys

# AIDEV-NOTE: no hook dir is ever FIRST on sys.path, even when this file runs
# without the launcher: the stdlib must win over anything planted beside it.
_HOOK_DIR = os.path.dirname(os.path.realpath(__file__))
sys.path[:] = [p for p in sys.path if p and os.path.realpath(p) != _HOOK_DIR] + [_HOOK_DIR]

import json
import sys
import os
import re
import stat
import subprocess
import shlex
from pathlib import Path
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO


_PAYLOAD = None  # the hook input, kept only to name the harness and tool family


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


def _record_refusal(rule):
    """After the refusal is out: one line in this guard's own ledger (_shared/refusal_ledger.py)."""
    try:
        sys.stdout.flush()
    except BaseException:  # noqa: BLE001 - exit flushes again, exactly as before
        pass
    try:
        helper = str(Path(__file__).resolve().parents[2] / "_shared" / "refusal_ledger.py")
    except BaseException:  # noqa: BLE001 - a record never changes the refusal
        return
    _record_in_child("git-guardian", rule, _PAYLOAD, helper, __file__)


def _deny_policy_import_failure():
    """Fail closed before git_safety's normal policy boundary exists (#411)."""
    json.dump(
        {
            "decision": "block",
            "reason": "Blocked: a golems safety check couldn't run. Ask the lead to reinstall the hooks.",
        },
        sys.stdout,
    )
    _record_refusal("gg.import-failure")
    sys.exit(2)

# GO-5 PR-2b: git_safety comes from THIS hook's tree (hooks-live when installed
# by scripts/hooks/install-hooks.sh), never the main checkout, so a pull or a
# branch switch there cannot change a live guard. realpath follows the
# ~/.claude/hooks/pre_tool_use.py symlink. GIT_GUARDIAN_LIB overrides (review sandboxes).
GIT_GUARDIAN_LIB = os.environ.get("GIT_GUARDIAN_LIB") or os.path.dirname(
    os.path.dirname(os.path.realpath(__file__))
)
if GIT_GUARDIAN_LIB not in sys.path:
    sys.path.append(GIT_GUARDIAN_LIB)  # after the stdlib: nothing in the tree may shadow it
try:
    # A corrupt module must not contaminate the one-JSON denial before raising.
    with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
        git_safety_path = os.path.realpath(
            os.path.join(GIT_GUARDIAN_LIB, "git_safety.py")
        )
        if not os.path.isfile(git_safety_path):
            raise ImportError("configured git_safety module is unavailable")
        import git_safety as _git_safety
        if os.path.realpath(_git_safety.__file__) != git_safety_path:
            raise ImportError("configured git_safety module was not loaded")
        dangerous_shell_reason = _git_safety.dangerous_shell_reason
        PolicyEvaluationDeadlineExceeded = (
            _git_safety.PolicyEvaluationDeadlineExceeded
        )
        cancel_policy_evaluation_deadline = (
            _git_safety.cancel_policy_evaluation_deadline
        )
        policy_evaluation_deadline = _git_safety.policy_evaluation_deadline
        policy_command_size_reason = _git_safety.policy_command_size_reason
        shell_text_without_heredoc_bodies = (
            _git_safety.shell_text_without_heredoc_bodies
        )
except BaseException:  # policy dependency uncertainty must never become allow
    _deny_policy_import_failure()


def archived_delete_shape(command):
    """Literal candidate shape, only for selecting the longer policy budget."""
    import shlex
    try:
        words = shlex.split(command)
        prefix = words[:3] + ['push'] if words[:2] == ['git', '-C'] else ['git', 'push']
        tail = words[len(prefix):]
        if words[:len(prefix)] != prefix or len(tail) != 3:
            return False
        match = re.fullmatch(r'--force-with-lease=(refs/heads/.+):[0-9a-f]{40}', tail[0])
        if not match or tail[2] != ':' + match[1]:
            return False
        return True
    except (ValueError, IndexError):
        return False


def archived_delete_allowed(command, cwd):
    """Validation only; the mandatory gate hook writes the allowed-attempt row."""
    import subprocess
    if not archived_delete_shape(command):
        return False
    try:
        gate = os.path.join(GIT_GUARDIAN_LIB, '..', 'human-confirm-gate', 'hooks', 'human-confirm-pretooluse.py')
        payload = dict(tool_name='Bash', cwd=cwd, session_id='guardian-archive-check',
                       tool_input=dict(command=command))
        result = subprocess.run([sys.executable, '-I', '-B', gate, '--archive-check-only'], input=json.dumps(payload),
                                capture_output=True, text=True, timeout=7)
        return result.returncode == 0 and json.loads(result.stdout) == {}
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


# --- Permission Classification ---

# GREEN: safe, read-only operations — no logging needed
GREEN_TOOLS = {"Read", "Grep", "Glob", "WebSearch", "WebFetch", "TaskList", "TaskGet"}

# Commands that are always GREEN
GREEN_COMMANDS = {
    "git status", "git log", "git diff", "git branch", "git show",
    "git fetch", "bun test", "bun --version", "node --version",
    "python3 --version", "ls", "pwd", "which", "notify",
}

# RED: destructive SQL DDL — matched as REAL SQL statements (word-boundaried +
# required object keyword), NOT bare substrings. This stops benign English like
# "truncated"/"dropped" from false-positiving, while still
# catching real `psql -c "TRUNCATE TABLE x"` / `sqlite3 db "DROP TABLE y"`.
RED_SQL_REGEXES = [
    (r"\bdrop\s+table\b", "DROP TABLE"),
    (r"\bdrop\s+database\b", "DROP DATABASE"),
    (r"\btruncate\s+table\b", "TRUNCATE TABLE"),
]


# Only bare search commands with known no-argument flags, one quoted pattern
# and plain paths. In particular, -E takes a value in rg but not in git grep.
_SEARCH_PATH = r"[ \t]+[a-zA-Z0-9_./][a-zA-Z0-9_./{},-]*"
_GREP = r"grep(?:[ \t]+-[niwFEIP]+)*"
_QUOTED_PATTERN = r"""(?P<pattern>'(?!-)[^'\r\n]+'|"(?!-)[^"$`\\\r\n]+")"""
_LITERAL_SEARCH = re.compile(
    rf"(?:(?:git[ \t]+)?{_GREP}|rg(?:[ \t]+-[niwFIP]+)*"
    r"|(?:ag|ack)(?:[ \t]+-[niw]+)*)"
    r"(?:[ \t]+-e)?[ \t]+"
    rf"{_QUOTED_PATTERN}"
    r"(?:[ \t]+--)?"
    rf"(?:{_SEARCH_PATH})*"
)
# A single Git history query. Only a literal revision can precede the path
# separator. No global options, pager, output file or downstream command.
_GIT_HISTORY_SEARCH = re.compile(
    rf"[ \t]*git[ \t]+(?:{_GREP}(?:[ \t]+-e)?[ \t]+"
    r"|log[ \t]+(?:-[SG][ \t]*|--grep(?:=|[ \t]+)))"
    rf"{_QUOTED_PATTERN}(?:[ \t]+(?:HEAD|[0-9a-fA-F]{{4,64}}))?"
    rf"(?:[ \t]+--(?:{_SEARCH_PATH})*)?[ \t\n]*"
)
# A batch of independent reads can interleave searches with line excerpts.
_PRINT_LINES = re.compile(
    r"sed[ \t]+-n[ \t]+'(?:[0-9]+(?:,[0-9]+)?p;)*[0-9]+(?:,[0-9]+)?p'"
    rf"(?:{_SEARCH_PATH})+"
)
_APPEND_NOTE = re.compile(
    r"[ \t]*printf[ \t]+'%s\\n'[ \t]+'[^'\r\n]*'[ \t]*>>[ \t]*[a-zA-Z0-9_./-]+[ \t]*[;\n]"
)
_READ_END = re.compile(r"[ \t]*(?:[;\n]|\Z)[ \t\n]*")


def sql_scan_text(raw, command):
    """Mask only patterns in a complete batch of literal, independent reads."""
    history = _GIT_HISTORY_SEARCH.fullmatch(raw) if raw == command else None
    if history:
        start, stop = history.span("pattern")
        return raw[:start] + "''" + raw[stop:]
    # The data parser can blank printf's quoted arguments. Keep its verdict
    # on the note and require the entire following batch to be unchanged.
    note = _APPEND_NOTE.match(raw)
    batch = raw[note.end():] if note else raw
    if not batch or (raw != command and (not note or not command.endswith(batch))):
        return command
    parts = [command[:-len(batch)]]
    pos = len(batch) - len(batch.lstrip(" \t\n"))
    kept = 0
    while pos < len(batch):
        search = _LITERAL_SEARCH.match(batch, pos)
        read = search or _PRINT_LINES.match(batch, pos)
        # Consume a whole quoted pattern or sed program before looking for
        # a separator. Pipes, extra options and unknown commands cancel all masks.
        end = read and _READ_END.match(batch, read.end())
        if not end:
            return command
        if search:
            start, stop = search.span("pattern")
            parts.extend((batch[kept:start], "''"))
            kept = stop
        pos = end.end()
    return "".join(parts) + batch[kept:]


# RED: file access patterns — matched as file paths, not substrings.
# Uses regex to avoid false positives on inline code (e.g. process.env.API_KEY).
RED_FILE_REGEXES = [
    r'(?:^|\s|/|")\.env(?!\.example)',  # all dotenv prefixes, but NOT .env.example
    r'(?:^|\s|/)credentials\.\w+',              # credentials.json (not GOOGLE_CREDENTIALS)
    r'(?:^|\s|/)secrets?\.\w+',                 # secret.yaml, secrets.json
    r'\S+\.pem(?:\s|$|")',                       # *.pem files
    r'\S+\.key(?:\s|$|")',                       # *.key files
]

def sensitive_path(path):
    return any(re.search(p, os.path.basename(path)) for p in RED_FILE_REGEXES)


SCAN_FILES = (
    'skills/golem-powers/coderabbit/scripts/secrets.sh',
    'skills/golem-powers/coderabbit/workflows/secrets.md',
)


def tracked_scan_edit(file_path, relative):
    path = Path(file_path)
    if not path.is_absolute() or '..' in path.parts or not file_path.endswith('/' + relative):
        return False
    root = Path(file_path[:-len(relative)])
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or root.is_symlink():
            return False
        physical = root.resolve(strict=True)
        if path.resolve(strict=True) != physical / relative:
            return False
        # Discover from the file's directory so a nested checkout cannot use
        # an enclosing repository's index. The shared reader strips GIT_*.
        read = _git_safety._pkg.branch_aliases._git
        top = read('-C', path.parent, 'rev-parse', '--show-toplevel')
        if top.returncode or top.stdout != os.fsencode(physical) + b'\n':
            return False
        tracked = read('-C', physical, '--literal-pathspecs', 'ls-files', '--stage', '-z', '--', relative)
        entry, _, name = tracked.stdout.partition(b'\t')
        return (tracked.returncode == 0 and name == os.fsencode(relative) + b'\0'
                and re.fullmatch(rb'100(?:644|755) [0-9a-f]+ 0', entry) is not None)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return False


def schema_comment_safe(line):
    """Closed annotation grammar; comments never exempt credential shapes."""
    if (re.search(r'[A-Za-z0-9_+/-]{20,}={0,2}', line)
            or re.search(r'\b(?:sk[_-]|ghp_|github_pat_|sbp_|xox[baprs]-|AKIA)[A-Za-z0-9_./+-]+', line)
            or re.search(r'\beyJ[A-Za-z0-9_-]*\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', line)
            or re.search(r'(?<![\w@])[A-Za-z_][A-Za-z0-9_-]*\s*:\s*\S+', line)
            or re.search(r'-{5}BEGIN [A-Z ]*PRIVATE KEY-{5}', line)):
        return False
    values = {
        'type': {'string', 'number', 'boolean'},
        'sensitive': {'true', 'false'},
        'defaultSensitive': {'true', 'false'},
        'defaultRequired': {'true', 'false', 'infer'},
        'defaultDynamic': {'true', 'false'},
    }
    valued = set(values) | {'description', 'currentEnv'}
    for assignment in re.finditer(r'(?<!\w)([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?=\S)', line):
        if line[assignment.start() - 1:assignment.start()] != '@' or assignment[1] not in valued:
            return False
    for decorator in re.finditer(r'@([A-Za-z_][A-Za-z0-9_]*)(?:=([^@]*))?', line):
        name, value = decorator.groups()
        if value is None:
            if name not in {'public', 'required', 'optional', 'sensitive'}:
                return False
            continue
        value = value.split('#', 1)[0].strip()
        if name in values:
            if value not in values[name]:
                return False
        elif name == 'description':
            if not (1 <= len(value) <= 96 and re.fullmatch(r"[A-Za-z0-9 .,()'!?/_-]+", value)):
                return False
        elif name == 'currentEnv':
            if not re.fullmatch(r'\$[A-Za-z_][A-Za-z0-9_]{0,31}', value):
                return False
        else:
            return False
    return True


def schema_content_safe(text):
    """Conservative Varlock subset: empty entries and typed scalar defaults.

    Varlock permits secrets in schemas too; neither the suffix nor @public is
    evidence of safety. Arbitrary strings, expressions and multiline values
    stay guarded. See https://varlock.dev/guides/schema/.
    """
    kind = None
    default_public = False
    public = False
    seen_item = False
    for line in text.splitlines():
        line = line.strip()
        if not line:
            kind = None
            public = default_public
            continue
        if line.startswith('#'):
            if not schema_comment_safe(line):
                return False
            root = re.search(r'@defaultSensitive=(true|false)\b', line)
            if not seen_item and root:
                default_public = public = root[1] == 'false'
            if re.search(r'@sensitive=false\b|@public\b', line):
                public = True
            match = re.search(r'@type=(number|boolean)\b', line)
            if match and kind != 'sensitive':
                kind = match[1]
            if re.search(r'@sensitive(?:\s|$|=true)', line):
                kind = 'sensitive'
                public = False
            continue
        match = re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*=(.*)', line)
        if not match:
            return False
        value = match[1].strip()
        if value and not (public and (kind == 'number' and re.fullmatch(r'-?[0-9]+(?:\.[0-9]+)?', value)
                                     and sum(char.isdigit() for char in value) <= 6
                                     or kind == 'boolean' and value in ('true', 'false'))):
            return False
        seen_item = True
        kind = None
        public = default_public
    return True


def safe_schema_edit(tool, inputs):
    path = Path(inputs.get('file_path', ''))
    if path.name != '.env.schema' or path.is_symlink():
        return False
    try:
        tracked = subprocess.run(['git', '-C', str(path.resolve().parent), 'ls-files',
                                  '--error-unmatch', '--', path.name],
                                 capture_output=True, timeout=1)
        if tracked.returncode:
            return False
        before = path.read_text()
        if not schema_content_safe(before):
            return False
        if tool == 'Write':
            after = inputs['content']
        elif tool == 'Edit':
            old, new = inputs['old_string'], inputs['new_string']
            if not old or old not in before:
                return False
            after = before.replace(old, new, -1 if inputs.get('replace_all') else 1)
        else:
            return False
        return schema_content_safe(after)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return False


# Unknown runners may execute any argument. Only proven report data and
# sed substitution scripts are exempt from the whole-word redirect scan.
RED_PROGRAM_REDIRECT_RE = re.compile(
    r'>{1,2}\s*["\']?(?:\S*/)?(?:\.env(?!\.example)[\w.-]*|credentials\.\w+|secrets?\.\w+|[\w.-]+\.pem|[\w.-]+\.key)(?:["\'\s;&|)]|$)'
)

# sed options that change neither the program nor where it writes. GNU
# abbreviations of long options (--exp=, --fi) are not listed, so they refuse.
SED_INERT_LONG_OPTIONS = {'--in-place', '--regexp-extended', '--quiet', '--silent', '--separate',
                          '--null-data', '--zero-terminated', '--posix', '--unbuffered', '--sandbox'}
SED_SAFE_S_FLAGS = set('gpIi0123456789')


def sed_regex_brackets_closed(regex):
    """Bracket expressions close inside the regex and hold no backslash.

    The substitution scan ends the regex at the first unescaped delimiter; sed
    does not end it inside [...]. When no bracket holds the delimiter or a
    backslash, the two readings agree, so the scan's split is sed's split.
    """
    index = 0
    while index < len(regex):
        char = regex[index]
        if char == '\\':
            index += 2
            continue
        if char != '[':
            index += 1
            continue
        index += 1
        if index < len(regex) and regex[index] == '^':
            index += 1
        if index < len(regex) and regex[index] == ']':
            index += 1
        while True:
            if index >= len(regex) or regex[index] == '\\':
                return False
            if regex[index] == ']':
                index += 1
                break
            if regex[index] == '[' and index + 1 < len(regex) and regex[index + 1] in ':=.':
                end = regex.find(regex[index + 1] + ']', index + 2)
                if end < 0 or '\\' in regex[index:end]:
                    return False
                index = end + 2
                continue
            index += 1
    return True


def sed_substitutions_only(script):
    """True only for one or more s/<re>/<replacement>/<flags> commands.

    Commands are separated by ';' or newlines; flags are limited to g, p, I/i
    and digits, so no w/W/e/r/R command or w/e flag can write, read or run
    anything beyond the in-place input. Addresses, blocks, comments and any
    shell expansion left in the word (the tokenizer drops quoting) refuse.
    """
    if '`' in script or re.search(r'\$[A-Za-z0-9_{(\[@*#?$!\'"-]', script):
        return False
    index, count = 0, 0
    while True:
        while index < len(script) and script[index] in ' \t;\n':
            index += 1
        if index == len(script):
            return count > 0
        if script[index] != 's' or index + 1 >= len(script) or script[index + 1] in '\\\n':
            return False
        delimiter = script[index + 1]
        index += 2
        parts = []
        for _ in range(2):
            start = index
            while index < len(script) and script[index] != delimiter:
                if script[index] == '\\':
                    index += 1
                elif script[index] == '\n' and not parts:
                    return False
                index += 1
            if index >= len(script):
                return False
            parts.append(script[start:index])
            index += 1
        if not sed_regex_brackets_closed(parts[0]):
            return False
        while index < len(script) and script[index] in SED_SAFE_S_FLAGS:
            index += 1
        while index < len(script) and script[index] in ' \t':
            index += 1
        if index < len(script) and script[index] not in ';\n':
            return False
        count += 1


def sed_substitution_indexes(args, *, command=None):
    """Return argv indexes of proven sed substitutions, or none on ambiguity.

    args keep empty words (`-i ''`). Every -e value, or the single positional
    script, must be substitutions only, alone and joined as sed joins them.
    A -f script file is never read, so it refuses; so does any option not
    known to be inert, and any option after the first operand (BSD stops
    option parsing there, GNU does not, so the program would be ambiguous).
    The glob check omits command to keep its backup-free grammar.
    """
    scripts, operands, index, options_done = {}, [], 0, False
    while index < len(args):
        arg = args[index]
        if type(arg) is not str:
            return set()  # Shell operators (a str subclass) keep the refusal.
        if options_done or arg == '-' or not arg.startswith('-'):
            operands.append(index)
        elif operands:
            return set()
        elif arg == '--':
            options_done = True
        elif arg in ('-e', '--expression'):
            if index + 1 >= len(args) or type(args[index + 1]) is not str:
                return set()
            index += 1
            scripts[index] = args[index]
        elif arg.startswith('--expression='):
            scripts[index] = arg.partition('=')[2]
        elif arg.startswith('-e'):
            scripts[index] = arg[2:]
        elif command and (inplace := re.fullmatch(r'-[Enrsuz]*([iI])(.*)', arg)):
            # BSD sed consumes the next word as a suffix, even if it looks
            # like a script. GNU gsed -i takes an attached suffix only.
            if command == 'gsed' and inplace[1] == 'I':
                return set()
            if command == 'sed' and not inplace[2]:
                if index + 1 >= len(args):
                    return set()
                index += 1
        elif command and arg.startswith('--in-place='):
            pass  # Attached backup name, never script text.
        elif arg == '-i':
            if index + 1 >= len(args) or args[index + 1] != '':
                return set()
            index += 1
        elif not (arg in SED_INERT_LONG_OPTIONS or re.fullmatch(r'-[Enrsuz]+', arg)):
            return set()
        index += 1
    if not scripts:
        if not operands:
            return set()
        scripts[operands[0]] = args[operands[0]]
    if (all(sed_substitutions_only(script) for script in scripts.values())
            and sed_substitutions_only('\n'.join(scripts.values()))):
        return set(scripts)
    return set()


def secret_assignment_statements(active):
    """Raw straight-line statements, preserving quotes and dropping comments.

    Used only after the shared parser has excluded compound control flow.
    Literal-assignment recognition needs raw spelling: quoted report argv is
    not a shell assignment even if its decoded token looks like one.
    """
    statement, separator = [], ''
    quote, ansi_quote, word_start = None, False, True
    index = 0
    while index < len(active):
        char = active[index]
        if char == '\\' and (quote != "'" or ansi_quote):
            statement.append(active[index:index + 2])
            word_start = False
            index += 2
            continue
        if quote:
            statement.append(char)
            if char == quote:
                quote, ansi_quote = None, False
        elif char in '\'"':
            quote = char
            ansi_quote = char == "'" and index > 0 and active[index - 1] == '$'
            statement.append(char)
            word_start = False
        elif char == '#' and word_start:
            while index < len(active) and active[index] != '\n':
                index += 1
            continue
        elif char in ';\n' or active.startswith('&&', index):
            yield separator, ''.join(statement)
            separator = '&&' if char == '&' else ';'
            statement, word_start = [], True
            index += len(separator) if char == '&' else 1
            continue
        else:
            statement.append(char)
            word_start = char.isspace() or char in '<>'
        index += 1
    yield separator, ''.join(statement)


# External programs run as child processes: nothing in their argv can declare
# or rebind a variable of the calling shell. A sed/awk/perl program or a commit
# message is data, so a name it happens to spell is not a declaration target.
EXTERNAL_DATA_PROGRAMS = frozenset({
    'sed', 'gsed', 'awk', 'gawk', 'mawk', 'nawk', 'perl', 'grep', 'egrep', 'fgrep', 'rg', 'git',
})


def external_data_word_indexes(tokens, parser):
    """Token indexes that are argv data of a bare external program.

    Only the first non-assignment command word of a segment qualifies, so a
    wrapper (env, command, builtin, exec, sudo, xargs) keeps every mention.
    Words holding an expansion stay counted: ${X:=v} and $((X=1)) assign in
    this shell whatever program receives the result. A word directly before a
    redirection operator stays counted too ({fd}>file assigns fd).
    """
    operator = parser._tokens._ShellOperator
    data, start = set(), 0
    for end in range(len(tokens) + 1):
        if end < len(tokens) and not (isinstance(tokens[end], operator)
                                      and tokens[end] in (';', '|', '||', '&&', '&', '(', ')', '\n')):
            continue
        segment = tokens[start:end]
        positions = parser._command_position_flags(segment)
        command = next((i for i, flag in enumerate(positions)
                        if flag and not re.match(r'[A-Za-z_][A-Za-z0-9_]*(\[[^\]]*\])?\+?=', segment[i])), None)
        if (command is not None and not isinstance(segment[command], operator)
                and not re.search(r'[$`]', segment[command])
                and os.path.basename(segment[command]) in EXTERNAL_DATA_PROGRAMS):
            for index in range(command + 1, len(segment)):
                word, following = segment[index], segment[index + 1] if index + 1 < len(segment) else ''
                if (isinstance(word, operator) or re.search(r'[$`]', word)
                        or isinstance(following, operator) and following.startswith(('<', '>'))):
                    continue
                data.add(start + index)
        start = end + 1
    return data


SENSITIVE_FILE_OPERATION = "Sensitive file operation"
UNCHECKED_WRITE_TARGET = "Unchecked expanded write target"


def glob_target_reason(pattern, cwd):
    """Return the reason a glob can't be admitted, or None for a checked glob.

    Both halves use the guard's own sensitive_path rule:
    - the pattern: the text after its last wildcard must fix the name's
      extension (`*.png`, not `*`, `.env*` or `*key*`), and the pattern read
      with each wildcard run as '', 'x' or '.x' must not be a secret name
      (`*.pem`, `credentials*.json`, `*.env` stay refused);
    - the disk: every name it matches now (hidden names included, as with
      dotglob) must be a non-secret regular file. A matched directory, an
      unreadable listing or more than move_glob's bound keeps the refusal.
    The directory part must be literal and no component of it secret-named.
    Uncertain cwd (None) keeps the refusal for relative patterns.
    """
    directory, name = os.path.split(pattern)
    if not name or pattern.startswith('~') or re.search(r'[*?\[]', directory):
        return UNCHECKED_WRITE_TARGET
    if any(sensitive_path(part) for part in directory.split('/') if part):
        return SENSITIVE_FILE_OPERATION
    if cwd is None or not os.path.isabs(cwd):
        return UNCHECKED_WRITE_TARGET
    if not re.search(r'\.[^.*?]', re.split(r'[*?]', name)[-1]):
        return UNCHECKED_WRITE_TARGET
    if any(sensitive_path(re.sub(r'[*?]+', filler, name)) for filler in ('', 'x', '.x')):
        return UNCHECKED_WRITE_TARGET
    expansion = _git_safety._pkg.move_glob.expand_move_glob(pattern, cwd, {})
    if expansion is None:
        return UNCHECKED_WRITE_TARGET
    unchecked = False
    for match in expansion[0]:
        if sensitive_path(match):
            return SENSITIVE_FILE_OPERATION
        if os.path.islink(match) or not os.path.isfile(match):
            unchecked = True
    return UNCHECKED_WRITE_TARGET if unchecked else None


def secret_path_bindings(active, tokens, parser):
    """Only a single, standalone literal assignment in a straight-line list.

    An identifier mentioned outside a parameter expansion invalidates its
    inherited value, regardless of shell assignment/declaration syntax. This
    deliberately includes unfamiliar builtins rather than guessing their argv.
    Argv data of a bare external program (external_data_word_indexes) is the
    one exception: a child process cannot rebind this shell's variables.
    """
    # Token spelling also catches quoted/escaped declaration targets (HOM\E,
    # $'HOM\x45') without mistaking heredoc bodies for executable declarations.
    data_words = external_data_word_indexes(tokens, parser)
    outside_expansions = re.sub(
        r'\$(?:\{[A-Za-z_][A-Za-z0-9_]*|[A-Za-z_][A-Za-z0-9_]*)', '',
        ' '.join(token for index, token in enumerate(tokens) if index not in data_words))
    # Preserve parameter defaults/subscripts: ${V:-HOME} mentions HOME as a
    # possible declaration target, rather than expanding HOME itself.
    mentions = {}
    for name in re.findall(r'\b[A-Za-z_][A-Za-z0-9_]*\b', outside_expansions):
        mentions[name] = mentions.get(name, 0) + 1
    untrusted = set(mentions)
    operator = parser._tokens._ShellOperator
    # Do not infer control flow through branches, groups, pipelines, functions
    # or asynchronous lists. A conditional && assignment is only known inside
    # that same successful chain, never after its terminating semicolon.
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if isinstance(token, operator):
            if token == '&' and tokens[index:index + 2] == ['&', '&']:
                index += 2
                continue
            if token in {'|', '||', '&', '(', ')'}:
                return untrusted, {}
        elif token in {'if', 'then', 'elif', 'else', 'fi', 'for', 'select', 'while',
                       'until', 'do', 'done', 'case', 'esac', 'function', '{', '}',
                       '!', 'coproc', 'eval', 'source', '.'}:
            return untrusted, {}
        index += 1
    literal = r'[A-Za-z0-9_./:@%+,-]+'
    assignment = re.compile(
        r'[ \t]*(?P<name>[A-Za-z_][A-Za-z0-9_]*)='
        rf'(?P<value>{literal}|"{literal}"|\'{literal}\')[ \t]*')
    bindings = {}
    for separator, statement in secret_assignment_statements(active):
        match = assignment.fullmatch(statement)
        if not match:
            continue
        name = match['name']
        if mentions.get(name) != 1:
            continue
        value = match['value'].strip('\'"')
        # The raw match must also be an entire shell token. A lookalike in
        # quoted report data cannot establish a shell binding.
        word = f'{name}={value}'
        if word in tokens:
            position = tokens.index(word)
            chain_end = len(tokens)
            if separator == '&&':
                chain_end = next((i for i in range(position + 1, len(tokens))
                                  if isinstance(tokens[i], operator) and tokens[i] == ';'), len(tokens))
            bindings[name] = (value, position, chain_end)
    return untrusted, bindings


def secret_bindings_uncertain(tokens, parser):
    """Unknown assignment targets invalidate *all* destination knowledge.

    This bounded model does not interpret builtin option grammars or execute
    expanded command names. Even literal targets of assignment-capable builtins
    remain conservative; only standalone assignments establish known values.
    """
    if any(re.search(r'\$\{[^}]*:?=', word) for word in tokens):
        return True
    positions = parser._command_position_flags(tokens)
    for index, word in enumerate(tokens):
        if not positions[index]:
            continue
        if re.search(r'[$`]', word):
            return True
        name = os.path.basename(word)
        if name in {'read', 'mapfile', 'readarray', 'getopts', 'declare',
                    'typeset', 'export', 'readonly', 'local', 'unset',
                    'eval', 'source', '.', 'trap', 'builtin'}:
            return True
        # printf -vNAME joins the target name to the option.
        if name == 'printf' and any(str(t).startswith('-v') for t in tokens[index + 1:]):
            return True
    return False


def weave_redaction_log_reason(command):
    """Return the reason the pilot's redirects cannot be admitted, or None."""
    # AIDEV-NOTE: 16 Dec owner ruling: only these weave tools may redact
    # docs.local copies. Keep the raw quotes: "$m"safe is not "$msafe".
    setup, _, body = command.partition('\n')
    secrets = 'gtimeout 600 python3 -I "$t/redact-secrets.py" redact "$m"safe/*.txt > "$m".secret.log 2>&1'
    gaps = 'gtimeout 600 python3 -I "$t/redact-gaps.py" redact "$m".gaps.json "$m"safe/*.txt > "$m".gaps.log 2>&1'
    if body not in (secrets, secrets + ' && ' + gaps + '; echo redact=$?'):
        return UNCHECKED_WRITE_TARGET
    # The only parent steps retrace phase3 and phase2. Neither may be
    # a symlink, even if the final script would appear to be in the pilot.
    match = re.fullmatch(
        r'umask 077; b=(?P<run>/[a-zA-Z0-9_./-]+/docs\.local/weave/[a-zA-Z0-9_.-]+)/phase3/B5; '
        r'p=(?P=run)/phase3/\.\./phase2; s=(?P<plan>/[a-zA-Z0-9_./-]+); '
        r'g=(?P<gate>/[a-zA-Z0-9_./-]+); w=(?P<skill>/[a-zA-Z0-9_./-]+); '
        r'cd "\$b/work"; t="\$p/\.\./pilot/tool"; '
        r'c="\$p/claude-stages/tool"; m=(?P<stem>[a-zA-Z0-9_-]+)', setup)
    if not match:
        return UNCHECKED_WRITE_TARGET
    run, stem = Path(match['run']), match['stem']
    if (run.parts[-3:-1] != ('docs.local', 'weave')
            or sensitive_path(stem.lower() + '.secret.log') or 'keychain' in stem.lower()):
        return UNCHECKED_WRITE_TARGET
    docs = run.parents[1]
    plan, gate, skill = Path(match['plan']), Path(match['gate']), Path(match['skill'])
    # Only the recorded gate repeats p's parent step. The physical work
    # directory check below verifies phase3 before this spelling is admitted.
    if gate == run / 'phase3/../phase2/synthesis/_work/det/gates.sh':
        gate = run / 'phase2/synthesis/_work/det/gates.sh'
    if (docs not in plan.parents or docs not in gate.parents
            or skill.parts[-3:] != ('skills', 'golem-powers', 'weave')):
        return UNCHECKED_WRITE_TARGET
    tool = run / 'pilot/tool'
    work = run / 'phase3/B5/work'
    copies = work / (stem + 'safe')
    paired = body != secrets

    def regular(path, output=False):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return output
        return stat.S_ISREG(info.st_mode) and info.st_nlink == 1

    try:
        home = Path.home()
        for path in (run, plan, gate, skill):
            if not path.is_relative_to(home):
                return UNCHECKED_WRITE_TARGET
            for part in path.relative_to(home).parts:
                if part.startswith('.') or sensitive_path(part.lower()) or 'keychain' in part.lower():
                    return UNCHECKED_WRITE_TARGET
        # Both ordinary clones and linked worktrees have a physical .git entry.
        for repo in (docs.parent, skill.parents[2]):
            marker = repo / '.git'
            if marker.is_symlink() or not (marker.is_dir() or regular(marker)):
                return UNCHECKED_WRITE_TARGET
        if gate.resolve(strict=True) != gate or not regular(gate):
            return UNCHECKED_WRITE_TARGET
        for directory in (plan, skill, run / 'phase2', tool, work, copies):
            if (directory.resolve(strict=True) != directory or not directory.is_dir()
                    or not os.access(directory, os.X_OK)):
                return UNCHECKED_WRITE_TARGET
        outputs = ['.secret.log']
        temps = ['.redact-tmp']
        if not regular(tool / 'redact-secrets.py'):
            return UNCHECKED_WRITE_TARGET
        if paired:
            if not regular(tool / 'redact-gaps.py'):
                return UNCHECKED_WRITE_TARGET
            outputs += ['.gaps.log', '.gaps.json', '.gaps.json.tmp']
            temps.append('.gapredact.tmp')
        if not all(regular(work / (stem + suffix), output=True) for suffix in outputs):
            return UNCHECKED_WRITE_TARGET
        found = False
        for path in copies.iterdir():
            name = path.name.lower()
            if not name.endswith('.txt'):
                continue
            if sensitive_path(name) or 'keychain' in name or 'credentials' in name:
                return SENSITIVE_FILE_OPERATION
            if not regular(path) or not all(regular(copies / (path.name + suffix), output=True)
                                            for suffix in temps):
                return UNCHECKED_WRITE_TARGET
            found |= path.name.endswith('.txt') and not path.name.startswith('.')
        return None if found else UNCHECKED_WRITE_TARGET
    except (OSError, RuntimeError):
        return UNCHECKED_WRITE_TARGET


def secret_shell_write(command, depth=0, cwd=None, guarded_context=False, admitted_move_globs=frozenset(), untrusted_variables=frozenset(), uncertain_bindings=False):
    """Return the block reason for a write, preferring known sensitive targets."""
    # Globs are expanded only for the top-level command in a known cwd. Nested
    # payloads may run elsewhere (ssh, docker, cd inside sh -c), and any cd,
    # pushd, popd or chdir spelling makes the expansion directory uncertain.
    glob_cwd = (cwd if depth == 0 and cwd and os.path.isabs(cwd)
                and not re.search(r'(?<![\w.-])(?:cd|pushd|popd|chdir)(?![\w.-])', command) else None)
    # The glob is judged on a disk snapshot taken now. The move path asks
    # move_history.snapshot_is_current; its history exists only inside the rm
    # scanner's with_history pass, which has returned before this scan runs
    # (calling it here always answers False). Admit only the case where it
    # answers True with no earlier history: syntax it trusts, and the glob in
    # the first command of the line (glob_first_segment below), so nothing
    # earlier on the line can create or rename a match.
    if glob_cwd and _git_safety._pkg.move_history.command_syntax_uncertain(command):
        glob_cwd = None
    candidate = command.translate(str.maketrans('', '', "'\"\\"))
    guarded_context = guarded_context or bool(re.search(
        r'\.env|credentials\.|secrets?\.|\.pem\b|\.key\b', candidate))
    if depth > 16:
        if guarded_context or any(char in candidate for char in '*?['):
            return UNCHECKED_WRITE_TARGET
        return None
    parser = _git_safety._pkg.shell_parse
    active = parser._strip_heredoc_bodies(command)
    tokens = parser._shell_tokens(active, _operator_origin=True)
    operator = parser._tokens._ShellOperator
    uncertain_bindings = uncertain_bindings or secret_bindings_uncertain(tokens, parser)
    mentioned, bindings = secret_path_bindings(active, tokens, parser)
    untrusted = untrusted_variables | mentioned
    write_position = 0

    def inherited_path(path):
        def resolve(match):
            if uncertain_bindings:
                return match[0]
            name = match[1] or match[2]
            binding = bindings.get(name)
            if (name not in untrusted_variables and binding
                    and binding[1] < write_position < binding[2]):
                return binding[0]
            if name in untrusted:
                return match[0]
            return os.environ.get(name, match[0])
        # Substitution is one pass: an inherited value containing expansion
        # syntax remains unknown instead of executing or recursively resolving.
        return re.sub(r'\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))', resolve, path)

    def guarded_target(path, glob_ok=False):
        # Resolve inherited simple variables when possible. Unknown variables
        # retain the existing conservative hold in a guarded-file context.
        resolved = inherited_path(path)
        if re.search(r'[$`]', resolved):
            if sensitive_path(path):
                return SENSITIVE_FILE_OPERATION
            if guarded_context or re.search(r'[*?\[]', path):
                return UNCHECKED_WRITE_TARGET
            return None
        if sensitive_path(resolved):
            return SENSITIVE_FILE_OPERATION
        if re.search(r'[*?\[]', resolved):
            return glob_target_reason(resolved, glob_cwd) if glob_ok else UNCHECKED_WRITE_TARGET
        return None

    unchecked_target = False

    def confirmed_sensitive(reason):
        nonlocal unchecked_target
        if reason == UNCHECKED_WRITE_TARGET:
            unchecked_target = True
        return reason == SENSITIVE_FILE_OPERATION

    def payload_is_sensitive(body):
        reason = secret_shell_write(body, depth + 1, cwd, guarded_context,
                                    admitted_move_globs, untrusted, uncertain_bindings)
        return confirmed_sensitive(reason)
    # Uncertain writes retain master's unresolved-target verdict. The flag is
    # inherited by nested payloads, so they cannot revive stale environment data.

    def operands_for(name, args):
        """Known option values are not operands; -- ends option processing."""
        options = {
            'cp': {'-t', '--target-directory', '-S', '--suffix'},
            'mv': {'-t', '--target-directory', '-S', '--suffix'},
            'install': {'-t', '--target-directory', '-S', '--suffix', '-m', '--mode', '-o', '--owner', '-g', '--group'},
            'ln': {'-t', '--target-directory', '-S', '--suffix'},
            'truncate': {'-s', '--size', '-r', '--reference'},
            'rsync': {'-e', '--rsh', '--exclude', '--include', '--filter', '--files-from', '--exclude-from', '--include-from', '--suffix', '--backup-dir'},
        }.get(name, set())
        operands, directory = [], None
        index, parsing_options = 0, True
        while index < len(args):
            arg = args[index]
            if isinstance(arg, operator) and arg.startswith(('<', '>')):
                if operands and operands[-1].isdigit():
                    operands.pop()
                index += 2
                continue
            if parsing_options and arg == '--':
                parsing_options = False
            elif parsing_options and arg.startswith('-') and arg != '-':
                option, separator, value = arg.partition('=')
                if option in options and not separator:
                    if index + 1 >= len(args):
                        return operands, directory
                    index += 1
                    value = args[index]
                if option in {'-t', '--target-directory'}:
                    directory = value
                elif '-t' in options and arg.startswith('-t') and not arg.startswith('--'):
                    directory = arg[2:]
            else:
                operands.append(arg)
            index += 1
        return operands, directory

    def inplace_files(name, args):
        """Separate sed/perl program arguments from the files they rewrite."""
        files, program_seen = [], False
        index, parsing_options = 0, True
        program_options = {'-e', '--expression'} | ({'-f', '--file'} if name == 'sed' else set())
        while index < len(args):
            arg = args[index]
            if isinstance(arg, operator) and arg.startswith(('<', '>')):
                index += 2
                continue
            if parsing_options and arg == '--':
                parsing_options = False
            elif parsing_options and arg in program_options:
                program_seen = True
                index += 2
                continue
            elif parsing_options and (arg.startswith('--expression=') or arg.startswith('-e') and len(arg) > 2
                                     or name == 'sed' and (arg.startswith('--file=') or arg.startswith('-f') and len(arg) > 2)):
                program_seen = True
            elif parsing_options and arg.startswith('-') and arg != '-':
                if (name == 'sed' and re.fullmatch(r'-[^-]*[iI]', arg) and index + 1 < len(args)
                        and (not args[index + 1] or args[index + 1].startswith('.'))):
                    index += 1  # BSD's separate backup suffix, including ''.
            elif not program_seen:
                program_seen = True
            else:
                files.append(arg)
            index += 1
        return files or args  # Uncertain/missing file argv remains fail-closed.

    def tokens_with_empty_words():
        lexer = parser._impl_module('tokens')
        keep_empty = lexer._preserve_empty_words.set(True)
        try:
            return parser._shell_tokens(active, _operator_origin=True)
        finally:
            lexer._preserve_empty_words.reset(keep_empty)

    def first_command_args():
        """Glob admission is limited to the first command, keeping empty words."""
        first = tokens_with_empty_words()
        end = next((index for index, word in enumerate(first) if isinstance(word, operator)
                    and word in (';', '|', '||', '&&', '&', '(', ')', '\n')), len(first))
        return first[1:end]

    def sed_script_words():
        """Map proven scripts to the scanner's token indexes, never by value."""
        if 'sed' not in tokens and 'gsed' not in tokens:
            return set()
        full = tokens_with_empty_words()
        nonempty = [i for i, word in enumerate(full) if word]
        # The two lexer modes also differ on some file descriptors. Never
        # transfer an exemption if dropping empty words cannot align them.
        if len(nonempty) != len(tokens) or any(
            type(full[i]) is not type(word) or full[i] != word
            for i, word in zip(nonempty, tokens)
        ):
            return set()
        scripts = set()
        for i, position in enumerate(parser._command_position_flags(full)):
            if not position or full[i] not in ('sed', 'gsed'):
                continue
            end = i + 1
            while end < len(full) and not isinstance(full[end], operator):
                end += 1
            indexes = sed_substitution_indexes(full[i + 1:end], command=full[i])
            scripts.update(i + 1 + index for index in indexes)
        return {index for index, i in enumerate(nonempty) if i in scripts}

    def inplace_backup(args):
        """False only when the in-place sed edit certainly writes no backup file.

        A backup (BSD sed -i/-I SUFFIX, attached or separate; GNU sed -iSUFFIX
        or --in-place=SUFFIX) is another write destination the input glob
        check never saw. Suffix-less under both sed flavours: exact `-i ''`
        and `--in-place`. A bare `-i` before anything else is BSD's suffix.
        """
        for index, arg in enumerate(args):
            if arg == '-i' and index + 1 < len(args) and args[index + 1] == '':
                continue
            if arg.startswith('--in-place=') or re.match(r'-[^-]*[iI]', arg):
                return True
        return False

    pilot_logs = False
    for i, token in enumerate(tokens[:-1]):
        write_position = i
        if isinstance(token, operator) and token.startswith('>'):
            reason = guarded_target(tokens[i + 1])
            if not reason:
                continue
            if not pilot_logs and depth == 0:
                pilot_reason = weave_redaction_log_reason(command)
                if pilot_reason == SENSITIVE_FILE_OPERATION:
                    return SENSITIVE_FILE_OPERATION
                pilot_logs = pilot_reason is None
            if not pilot_logs and confirmed_sensitive(reason):
                return SENSITIVE_FILE_OPERATION
    segments, segment, start = [], [], 0
    for index, token in enumerate(tokens):
        if isinstance(token, operator) and token in (';', '|', '||', '&&', '&', '(', ')', '\n'):
            segments.append((start, segment))
            segment = []
            start = index + 1
        else:
            segment.append(token)
    segments.append((start, segment))
    script_words = None
    for start, words in segments:
        write_position = start
        positions = parser._command_position_flags(words)
        if any(payload_is_sensitive(body) for body, _, _ in
               parser._shell_command_payloads(words, positions, [0] * len(words))):
            return SENSITIVE_FILE_OPERATION
        # Exempt only a bare pure-data writer with explicit ordinary stdout.
        # Pipes, descriptor duplication and wrappers retain the whole-word scan.
        commands = [i for i, position in enumerate(positions) if position]
        piped = (start > 0 and tokens[start - 1] == '|'
                 or start + len(words) < len(tokens) and tokens[start + len(words)] == '|')
        report_data = (len(commands) == 1 and words[commands[0]] in {'echo', 'printf'}
                       and not piped)
        stdout = False
        for index, word in enumerate(words):
            if isinstance(word, operator) and word.startswith('>'):
                descriptor = words[index - 1] if index and words[index - 1].isdigit() else '1'
                if word not in {'>', '>>'} or index + 1 >= len(words):
                    report_data = False
                elif descriptor == '1':
                    stdout = True
                    if guarded_target(words[index + 1]):
                        report_data = False
        if not (report_data and stdout):
            # An s/// replacement is data. `>` inside it is not a redirect.
            # awk/perl programs stay scanned: their `>` can open a file.
            for index, word in enumerate(words):
                if isinstance(word, operator) or '>' not in word:
                    continue
                # A final slash in a substitution-shaped argument can hide
                # the end of the name when passed to an unknown runner.
                if (RED_PROGRAM_REDIRECT_RE.search(word)
                        or word.endswith('/') and sed_substitutions_only(word)
                        and RED_PROGRAM_REDIRECT_RE.search(word[:-1])):
                    if script_words is None:
                        script_words = sed_script_words()
                    if start + index not in script_words:
                        return SENSITIVE_FILE_OPERATION
        for i, word in enumerate(words):
            name = os.path.basename(word)
            if positions[i] and _git_safety.git_family(word) is not None:
                invocation = shlex.join(words[i:])
                split = _git_safety.split_git(invocation)
                targets = _git_safety.restore_targets(invocation) or []
                if split and split[0] == 'rm':
                    targets = operands_for('rm', split[1])[0]
                if any(confirmed_sensitive(guarded_target(target)) for target in targets):
                    return SENSITIVE_FILE_OPERATION
            if re.fullmatch(r'g?(cp|mv|sed|tee|install|dd|ln|truncate|rsync|sponge)', name):
                name = name.removeprefix('g')
            if not positions[i] or name not in ('sed', 'perl', 'tee', 'cp', 'mv', 'rm', 'install', 'dd', 'ln', 'truncate', 'rsync', 'sponge'):
                continue
            args = words[i + 1:]
            # BSD sed spells in-place -I too, and inside clusters (-Ei, -nI).
            inplace = (name == 'sed' and any(a == '--in-place' or a.startswith('--in-place=') or re.match(r'-[^-]*[iI]', a) for a in args)
                       or name == 'perl' and any(a.startswith('-') and not a.startswith('--') and 'i' in a[1:] for a in args))
            operands, directory = operands_for(name, args)
            if name in ('cp', 'mv', 'install', 'ln', 'rsync'):
                targets = operands[-1:]
                if directory is not None:
                    if confirmed_sensitive(guarded_target(directory)):
                        return SENSITIVE_FILE_OPERATION
                    targets = [os.path.join(directory, os.path.basename(a)) for a in operands]
                elif operands:
                    destination = os.path.expanduser(inherited_path(operands[-1]))
                    if os.path.isdir(os.path.join(cwd or os.getcwd(), destination)):
                        targets = [os.path.join(destination, os.path.basename(a)) for a in operands[:-1]]
                if name == 'mv':
                    sources = operands if directory is not None else operands[:-1]
                    admitted = [source for source in sources if source in admitted_move_globs]
                    if admitted:
                        # Only source globs checked at every actual scanner cwd
                        # qualify. An uncertain destination retains the hold.
                        destination = directory if directory is not None else operands[-1]
                        if re.search(r'[$`*?\[]', destination):
                            unchecked_target = True
                        if confirmed_sensitive(guarded_target(destination)):
                            return SENSITIVE_FILE_OPERATION
                        targets = [destination] + [source for source in sources if source not in admitted_move_globs]
                    else:
                        targets += operands[:-1]
            elif name == 'dd':
                targets = [arg[3:] for arg in args if arg.startswith('of=')]
            elif name in ('tee', 'rm', 'truncate', 'sponge'):
                targets = operands
            elif inplace:
                targets = inplace_files(name, args)
            else:
                targets = []
            # Glob admission: only rm and backup-free in-place sed whose program
            # is substitutions only (review r2: any other program may write or
            # delete paths it names; perl programs are unbounded, never
            # admitted), as the first word of the line's first command (no
            # wrapper such as env -C, sudo or xargs, nor a prefix assignment,
            # that could move or defer the expansion), with real file operands.
            following = tokens[start + len(words)] if start + len(words) < len(tokens) else None
            glob_first_segment = start == 0 and i == 0 and following in (None, ';', '&&')
            glob_ok = glob_first_segment and (
                name == 'rm' or name == 'sed' and inplace and targets is not args
                and not inplace_backup(first_command_args())
                and bool(sed_substitution_indexes(first_command_args())))
            if any(confirmed_sensitive(guarded_target(a, glob_ok)) for a in targets):
                return SENSITIVE_FILE_OPERATION
            break
    outer = parser.without_dollar_paren_bodies(active)
    bodies = parser._backtick_bodies(outer) + _git_safety._executed_payloads(command, active)
    if any(payload_is_sensitive(body) for body in bodies):
        return SENSITIVE_FILE_OPERATION
    return UNCHECKED_WRITE_TARGET if unchecked_target else None


def classify_tool(tool_name, tool_input):
    """Classify tool call as GREEN, YELLOW, or RED."""

    # GREEN tools
    if tool_name in GREEN_TOOLS:
        return "GREEN", None

    # Bash commands need deeper inspection
    if tool_name == "Bash":
        raw_command = tool_input.get("command", "")
        try:
            size_reason = policy_command_size_reason(raw_command)
            if size_reason:
                return "RED", size_reason
            cwd = tool_input.get("cwd", os.getcwd())
            branch = _git_safety._pkg.branch_move
            command = shell_text_without_heredoc_bodies(raw_command)
            with _git_safety._pkg.move_glob.inspect_secret_matches(sensitive_path) as admitted_move_globs:
                guardian_reason = dangerous_shell_reason(raw_command, cwd=cwd)
                # A variable deletion target can also produce the generic move
                # warning before the Git scanner sees the explicit operation.
                if guardian_reason == branch.LISTING_REASON or (guardian_reason or '').startswith(branch.MOVE_PREFIX):
                    operation = _git_safety._dangerous_git_reason(command)
                    if operation:
                        return "RED", operation
                if guardian_reason == branch.LISTING_REASON:
                    diagnostic = _git_safety._rm.listing_diagnostic(dangerous_shell_reason, raw_command, cwd)
                    if diagnostic != branch.LISTING_REASON:
                        return "RED", diagnostic
        except PolicyEvaluationDeadlineExceeded:
            raise
        except Exception:  # policy uncertainty must never become fail-open allow
            return "RED", "security policy could not evaluate command safely"
        if (guardian_reason and 'remote reference deletion' in guardian_reason
                and archived_delete_allowed(raw_command, tool_input.get("cwd", os.getcwd()))):
            guardian_reason = None
        if guardian_reason and guardian_reason != branch.LISTING_REASON:
            reason = (
                guardian_reason
                if guardian_reason.startswith("Dangerous command:")
                else f"Dangerous command: {guardian_reason}"
            )
            return "RED", reason
        sql_text = sql_scan_text(raw_command, command)
        for sql_re, label in RED_SQL_REGEXES:
            if re.search(sql_re, sql_text, re.IGNORECASE):
                return "RED", f"Dangerous command: {label}"

        # Redirects remain writes even on inline-code commands.
        try:
            reason = secret_shell_write(raw_command, cwd=tool_input.get('cwd', os.getcwd()), admitted_move_globs=admitted_move_globs)
            if reason:
                return "RED", reason
        except Exception:
            return "RED", "security policy could not evaluate command safely"

        # A listing refusal remains final even if no other check found a cause.
        if guardian_reason == branch.LISTING_REASON:
            return "RED", guardian_reason

        # GREEN commands
        for green_cmd in GREEN_COMMANDS:
            if command.strip().startswith(green_cmd):
                return "GREEN", None

        # YELLOW: everything else in Bash
        return "YELLOW", None

    # Edit/Write are YELLOW
    if tool_name in ("Edit", "Write", "NotebookEdit"):
        file_path = tool_input.get("file_path", "")
        # Case variants stay blocked even on case-insensitive filesystems.
        candidate = '/' + file_path.casefold()
        scan = next((name for name in SCAN_FILES if candidate.endswith('/' + name)), None)
        if sensitive_path(file_path) or scan:
            if (scan and tool_name in ('Edit', 'Write') and tool_input.get('patch_update', True)
                    and tracked_scan_edit(file_path, scan)):
                return "YELLOW", None
            if safe_schema_edit(tool_name, tool_input):
                return "YELLOW", None
            return "RED", f"Editing sensitive file: {file_path}"
        return "YELLOW", None

    # Default: YELLOW for unknown tools
    return "YELLOW", None


OPERATION_RULES = {
    'a destructive operation': 'gg.destructive', 'deleting a local branch': 'gg.local-branch-delete',
    'force-push': 'gg.force-push', 'reset --hard': 'gg.reset-hard',
    'deleting a remote branch': 'gg.remote-branch-delete', 'clean': 'gg.clean',
    'deleting a branch': 'gg.branch-delete', 'discarding changes': 'gg.discard-changes',
    'deleting files': 'gg.delete-files', 'deleting database data': 'gg.sql-destructive',
    'stopping a service': 'gg.service-stop', 'changing secret files': 'gg.secret-file-write',
    'stopping processes': 'gg.kill',
}


# Only fixed diagnostics may select these messages. Never echo an operand.
OPERATION_GUIDANCE = {
    "Dangerous command: Git verification hooks must run. Remove the verification skip flag.":
        "Blocked: skipping Git verification disables required checks. Remove the verification skip flag and retry.",
    "Dangerous command: Trash move cannot be verified as a fresh reversible entry":
        "Blocked: the guard cannot verify that this move to Trash is reversible. "
        "Use one existing source and an unused name in Trash, or ask the lead.",
    "Dangerous command: path creation option cannot be resolved safely":
        "Blocked: a copy, move or link option is incomplete. Supply the missing option value and retry.",
    "Dangerous command: deletion target affected by earlier path creation cannot be evaluated safely":
        "Blocked: an earlier step changes the deletion target. Inspect the new path before requesting deletion separately.",
}


def block(reason, rule=None):
    cancel_policy_evaluation_deadline()
    operation = 'a destructive operation'
    for needle, name in [('local branch', 'deleting a local branch'), ('push --force', 'force-push'), ('reset --hard', 'reset --hard'),
                         ('reference deletion', 'deleting a remote branch'),
                         ('clean', 'clean'), ('branch', 'deleting a branch'),
                         ('restore', 'discarding changes'), ('checkout', 'discarding changes'),
                         ('rm', 'deleting files'), ('find', 'deleting files'),
                         ('rsync', 'deleting files'), ('SQL', 'deleting database data'),
                         ('TABLE', 'deleting database data'), ('DATABASE', 'deleting database data'),
                         ('railway', 'stopping a service'), ('Sensitive', 'changing secret files'),
                         ('sensitive', 'changing secret files'), ('kill', 'stopping processes')]:
        if needle in (reason or ''):
            operation = name
            break
    given, rule = rule, OPERATION_RULES.get(operation, 'gg.destructive')
    if (reason or '').startswith('command too large for the policy parser'):
        rule = 'gg.size-limit'
    # Parser refusals (git_safety_impl: "... cannot be parsed safely", the encoding check).
    if 'cannot be parsed safely' in (reason or '') or (reason or '').startswith('command cannot be encoded safely'):
        rule = 'gg.unparseable'
    subject = 'git command' if 'git ' in (reason or '') or 'reference deletion' in (reason or '') or 'local branch' in (reason or '') else 'operation'
    result_reason = f"Blocked: this {subject} can destroy work ({operation}). Use a safe alternative, or ask the lead."
    branch = _git_safety._pkg.branch_move
    if reason == branch.LISTING_REASON:
        rule = 'gg.unparseable'
        result_reason = ("Blocked: git branch may move a checked-out branch if the listing value expands "
                         "to options. Run the lookup first, then write out the commit ID in a second call.")
    if (reason or '').startswith(branch.MOVE_PREFIX):
        rule = 'gg.destructive'
        result_reason = 'Blocked: ' + reason.removeprefix(branch.MOVE_PREFIX)
    if 'git worktree remove --force' in (reason or ''):
        rule = 'gg.worktree-remove-force'
        result_reason = (
            'Blocked: forced worktree removal can destroy uncommitted work. '
            'Preserve the work and use git worktree remove without --force, or ask the lead.'
        )
    if (reason or '').startswith('Dangerous command: git symbolic-ref can repoint HEAD'):
        rule = 'gg.symbolic-ref'
        result_reason = (
            'Blocked: git symbolic-ref can repoint HEAD or alias a checked-out branch without '
            'updating the index or working tree, so a later commit can record an unintended tree. '
            'Use git checkout -b <name> / git switch -c <name> for a new branch from HEAD, '
            'git init -b <name> for a new repo, or git branch -M <name> to rename the current branch.'
        )
    if 'temp root' in (reason or ''):
        result_reason += (' That path is a temporary root ($TMPDIR, /tmp or /var/folders/…/T); '
                          'deleting it breaks every process using it. '
                          'Name the child path instead, e.g. rm -r "$TMPDIR/<dir>".')
    if 'cannot be resolved safely' in (reason or ''):
        result_reason += ' Name the path literally, e.g. rm -r "$TMPDIR/<dir>".'
    if 'update-ref --stdin input is not in the command' in (reason or ''):
        result_reason = ('Blocked: git update-ref --stdin may move a checked-out branch because the input '
                         'is not visible. Put the lines in a heredoc or printf.')
    if 'protected root' in (reason or ''):
        rule = 'gg.protected-root-move'
        result_reason = f"Blocked: protected root move rule ({reason}). Use a safe alternative, or ask the lead."
    if 'remote reference deletion' in (reason or ''):
        result_reason += (' To delete a fleet branch: run scripts/fleet/archive-and-delete-branch.sh, '
                          'then the command it prints.')
    if reason == "security policy could not evaluate command safely":
        rule = 'gg.unparseable'
        result_reason = (
            "Blocked: the golems safety check couldn't parse this command, so it can't confirm it's safe. "
            "Simplify it (for example, put the script in a file), or ask the lead."
        )
    if reason == UNCHECKED_WRITE_TARGET:
        rule = 'gg.unchecked-write-target'
        result_reason = (
            "Blocked: the guard can't check a wildcard or other expanded path for secret files. "
            "Name the paths explicitly, or ask the lead."
        )
    if reason == branch.UNCLEAR_REMOVAL or (reason or '').startswith(('Dangerous command: nested worktrees:',
                                  'Dangerous command: cannot list worktrees')):
        rule = 'gg.worktree-remove-nested'
        result_reason = 'Blocked: ' + reason.removeprefix('Dangerous command: ')
    if (reason or '').startswith(branch.READ_TIMEOUT):
        rule = 'gg.git-read-timeout'
        result_reason = 'Blocked: ' + reason.removeprefix('Dangerous command: ') + ' Run the command again, or ask the lead.'
    elif (reason or '').startswith(branch.ALIAS_REASON):
        rule = 'gg.unparseable'
        result_reason = 'Blocked: ' + reason.removeprefix('Dangerous command: ') + ' Ask the lead.'
    result_reason = OPERATION_GUIDANCE.get(reason, result_reason)
    json.dump({"decision": "block", "reason": result_reason}, sys.stdout)
    _record_refusal(given or rule)
    sys.exit(2)


def allow():
    cancel_policy_evaluation_deadline()
    json.dump({}, sys.stdout)
    sys.exit(0)


def _main_under_deadline():
    global _PAYLOAD
    try:
        hook_input = json.load(sys.stdin)
    except json.JSONDecodeError:
        allow()
    _PAYLOAD = hook_input

    tool_name = hook_input.get("tool_name", "")
    tool_input = hook_input.get("tool_input", {})
    if tool_name == "Bash" and isinstance(tool_input, dict):
        tool_input = {**tool_input, "cwd": hook_input.get("cwd", tool_input.get("cwd", os.getcwd()))}
        # Literal cleanup may perform bounded network reads. Leave ordinary
        # parsing at 3 s; the installed watchdog/host budgets are 9/10 s.
        try:
            candidate = _git_safety._pkg.branch_cleanup._plan(tool_input.get("command", ""), tool_input["cwd"])
        except (ValueError, TypeError, AttributeError):
            candidate = None
        if candidate or archived_delete_shape(tool_input.get("command", "")):
            import signal
            signal.setitimer(signal.ITIMER_REAL, 8)


    # Workers retain their historical policy exemption, but oversized input
    # must never skip the parser budget boundary that prevents hook timeout.
    if os.environ.get("CLAUDE_WORKER"):
        if tool_name == "Bash" and isinstance(tool_input, dict):
            try:
                size_reason = policy_command_size_reason(tool_input.get("command", ""))
            except (TypeError, UnicodeError):
                size_reason = None
            if size_reason:
                block(size_reason)
        allow()

    # Classify the tool call
    classification, reason = classify_tool(tool_name, tool_input)

    if classification != "RED":
        allow()
    block(reason)


def main():
    try:
        with policy_evaluation_deadline():
            _main_under_deadline()
    except PolicyEvaluationDeadlineExceeded as exc:
        block(str(exc), "gg.deadline")


if __name__ == "__main__":
    main()
