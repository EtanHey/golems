"""Would this Bash command print a secret? Policy over the shared shell parser.

The shared parser (_shared/shell_parse.py) answers "what does Bash execute";
this module only decides which of those commands would put a listed secret
file, a secret helper's stdout, a keychain password or a process environment
on screen.

AIDEV-NOTE: three tables carry the policy. SAFE commands never print a file
operand's content. PRINTERS do, unless a quiet flag (grep -l, jq 'keys') keeps
content off screen; a printer whose file operand cannot be resolved (a
variable, $(...), xargs input, cd into an unknown directory) is refused,
fail-closed. Any other command is refused only when an operand resolves to a
listed file. Keep new rules in those tables, not in ad-hoc branches.
"""
from __future__ import annotations

import fnmatch
import glob
import os
import re
import stat
import time
from collections import defaultdict, deque

from plain_python import plain_python
from python_division import division_offsets
from secret_paths import canon as _canon
from secret_write import Refusal, shown_text

DYNAMIC = object()  # an operand whose value only exists at run time

# Every template with a field is a Refusal: a credential inside a path or a word never shows.
REASON_FILE = Refusal("it would print a file that holds a secret ({path})")
REASON_DYNAMIC = Refusal("it prints a file whose name is only known when it runs ({word}), so it can't be checked; "
                         "run the lookup first, then name the file literally")
REASON_HELPER = Refusal("it runs {name}, whose output is a live secret")
REASON_TOKEN = Refusal("it runs {what}, which prints a stored {family} token. To use a key, load it for one "
                       "command in a subshell: ( set -a; . ~/.config/golems/<name>.env; set +a; <command> )")
REASON_KEYCHAIN = Refusal("it would print a keychain password (security {sub} {flag})")
REASON_ENV = Refusal("it would print environment variables, which can hold secrets ({what})")
REASON_CODE = Refusal("inline {lang} code here touches the environment or names a secret file ({what}); "
                      "code that needs a key belongs in a script file")
REASON_COPY = Refusal("it copies a secret file to a place the secret list does not cover ({path})")
REASON_SEARCH = Refusal("it searches a folder that holds secret files and prints matching lines ({path})")
REASON_SIZE = ("the command is over the 32 KiB policy limit, so it can't be checked and fails closed; "
               "split it, or write long content to a file and pass it by path")
REASON_LINK = Refusal("it links or moves a secret file, which would let a later read skip this check ({path})")
REASON_ALIAS = Refusal("it reads {path}, which this same command links or copies from a file it can't vouch for")
REASON_PRIVATE = Refusal("it reaches into {folder}, an agent session folder. Past sessions' logs are off limits to "
                         "agents, file names included ({what}). Your own transcript and your own saved "
                         "command output stay readable by their exact paths; "
                         "for past sessions, ask BrainLayer or a brain-worker sub-agent")
REASON_PRIVATE_SEARCH = Refusal("it searches {path}, which holds the agent session folder {folder}. Past sessions' "
                                "logs are off limits to agents; search a narrower folder, or ask BrainLayer or a "
                                "brain-worker sub-agent")
REASON_ARGS = Refusal("it would print whole process command lines, which carry any key passed as an argument "
                      "({what}). Safe forms: pgrep -x <name> or pgrep -f <pattern> (pids only), pgrep -l <name> "
                      "without -f/-a (pid and name), ps -axo pid,ppid,stat,etime,comm (no args column), or the "
                      "masked listing python3 {reader} --ps [filter] (command lines with credential shapes redacted)")

# ps keywords that print a process's arguments (BSD and procps spellings).
PS_ARG_COLUMNS = frozenset(("args", "command", "cmd"))
# Short options that take a value, per spelling. Dash form: macOS and procps;
# BSD form (`ps axo pid,comm`): procps. A letter not listed is a flag.
PS_DASH_VALUES = frozenset("oOpUuGgtMNCqs")
PS_BSD_VALUES = frozenset("oOpUtk")
# Flags that add a default format, which always includes the command column.
PS_DASH_FORMATS = frozenset("fFjlvX")
PS_BSD_FORMATS = frozenset("ujlsvX")
PS_LONG_VALUES = frozenset(("sort", "pid", "ppid", "user", "User", "group", "Group", "cols", "columns", "width",
                            "lines", "rows", "sid", "tty", "quick-pid", "format"))
# pgrep/pkill short options that take a value (macOS and procps).
PGREP_VALUES = frozenset("dFGgJMNPstUuOr")
PGREP_LONG_VALUES = frozenset(("delimiter", "pgroup", "group", "parent", "session", "terminal", "euid", "uid",
                               "pidfile", "older", "runstates", "ns", "nslist", "signal", "env", "cgroup"))

SAFE = frozenset("""
ls gls eza exa lsd tree stat gstat file wc du test [ [[ realpath grealpath readlink greadlink
basename dirname touch chmod chown chgrp chflags rm grm unlink mkdir rmdir cd pushd popd
source . echo printf print true false : shasum sha1sum sha224sum sha256sum sha384sum
sha512sum md5 md5sum cksum b2sum sum lsof fuser trash mdls xattr export unset local declare
typeset readonly alias unalias type which whence hash find fd locate mdfind tee sleep wait
kill pkill date mktemp jobs exit return break continue shift set getfacl setfacl
""".split())

# Commands that only count or hash what they read on stdin.
SAFE_STDIN = frozenset("wc shasum sha1sum sha224sum sha256sum sha384sum sha512sum md5 md5sum cksum b2sum sum true false : test".split())

GREP_QUIET = ("-c", "--count", "-l", "--files-with-matches", "-L", "--files-without-match", "-q", "--quiet", "--silent")
GREP_VALUES = ("-A", "-B", "-C", "-D", "-d", "-m", "--include", "--exclude", "--exclude-dir", "--label",
               "--max-count", "--context", "--after-context", "--before-context", "--devices",
               "--directories", "--binary-files", "--color", "--colour")
RG_VALUES = ("-A", "-B", "-C", "-M", "-d", "-g", "-j", "-m", "-r", "-t", "-T", "-E", "--glob", "--iglob",
             "--type", "--type-not", "--type-add", "--max-columns", "--max-depth", "--threads",
             "--max-count", "--replace", "--encoding", "--sort", "--sortr", "--pre", "--pre-glob",
             "--context", "--after-context", "--before-context", "--color", "--colors",
             "--context-separator", "--field-match-separator", "--max-filesize", "--path-separator")


def _spec(values=(), quiet=(), program=False, prog_opts=(), file_opts=(), recursive=(), always_recursive=False,
          values2=(), files2=(), prog_files=(), no_program=()):
    """`prog_files`: file options that supply the program (grep -f, jq --from-file),
    so the first free word is a file, not a pattern. `no_program`: modes that
    take no pattern at all (rg --files), where every free word is a file."""
    return {"values": frozenset(values), "quiet": frozenset(quiet), "program": program,
            "prog_opts": frozenset(prog_opts), "file_opts": frozenset(file_opts),
            "recursive": frozenset(recursive), "always_recursive": always_recursive,
            "values2": frozenset(values2), "files2": frozenset(files2),
            "prog_files": frozenset(prog_files), "no_program": frozenset(no_program)}


_GREP = _spec(GREP_VALUES, GREP_QUIET, True, ("-e", "--regexp"), ("-f", "--file", "--exclude-from"),
              ("-r", "-R", "--recursive", "--dereference-recursive"), prog_files=("-f", "--file"))
_RG = _spec(RG_VALUES, tuple(flag for flag in GREP_QUIET if flag != "-L") + (
            "--count-matches", "--files", "--type-list"), True,
            ("-e", "--regexp"), ("-f", "--file", "--ignore-file"), always_recursive=True,
            prog_files=("-f", "--file"), no_program=("--files", "--type-list"))
_AG = _spec(("-A", "-B", "-C", "-G", "-m", "--depth", "--file-search-regex", "--ignore"),
            ("-c", "--count", "-l", "-L", "--files-with-matches", "--files-without-matches", "-g"), True,
            always_recursive=True)
# No quiet form: `sed -i '' 'w /dev/stdout' f` prints from an in-place edit.
_SED = _spec(("-l",), (), True, ("-e", "--expression"), ("-f", "--file"), prog_files=("-f", "--file"))
_BSD_SED = {**_SED, "values": frozenset(("-i", "-I"))}
_AWK = _spec(("-F", "-v", "--assign", "--field-separator"), (), True, (), ("-f", "--file"),
             prog_files=("-f", "--file"))
_JQ = _spec(("--indent", "-L"), (), True, (), ("-f", "--from-file"),
            values2=("--arg", "--argjson"), files2=("--slurpfile", "--rawfile"),
            prog_files=("-f", "--from-file"))

PRINTERS = {
    **{name: _spec() for name in """cat gcat tac nl rev more less most pg bat batcat zcat gzcat bzcat xzcat
       zstdcat zless zmore lzcat fold fmt pr expand unexpand paste column look comm join iconv uniq
       vi vim nvim view vimdiff nano emacs ed ex micro pico mcedit envsubst sdiff""".split()},
    "head": _spec(("-n", "-c")), "ghead": _spec(("-n", "-c")),
    "tail": _spec(("-n", "-c", "-b", "-s", "--lines", "--bytes", "--sleep-interval", "--pid")),
    "gtail": _spec(("-n", "-c", "-b", "-s", "--lines", "--bytes")),
    "cut": _spec(("-b", "-c", "-d", "-f", "--delimiter", "--fields", "--bytes", "--characters")),
    "sort": _spec(("-k", "-t", "-o", "-S", "-T", "--key", "--field-separator", "--output",
                   "--buffer-size", "--temporary-directory", "--parallel")),
    "diff": _spec(("-U", "-C", "-L", "--label", "--unified", "--context", "-I", "-x", "-X"), ("-q", "--brief")),
    "cmp": _spec(("-i", "-n", "--ignore-initial", "--bytes"), ("-s", "--silent", "--quiet")),
    "grep": _GREP, "egrep": _GREP, "fgrep": _GREP, "ggrep": _GREP, "zgrep": _GREP, "rgrep": _GREP,
    "rg": _RG, "ag": _AG, "ack": _AG, "pt": _AG,
    "sed": _SED, "gsed": _SED,
    "awk": _AWK, "gawk": _AWK, "nawk": _AWK, "mawk": _AWK,
    "jq": _JQ, "gojq": _JQ, "jaq": _JQ, "yq": _JQ,
    "base64": _spec(("-o", "--output", "-b", "--break", "-w", "--wrap"), (), False, (), ("-i", "--input")),
    "gbase64": _spec(("-w", "--wrap")),
    "xxd": _spec(("-c", "-g", "-l", "-o", "-s", "-n", "-C", "--cols", "--len", "--seek")),
    "hexdump": _spec(("-e", "-n", "-s"), (), False, (), ("-f",)),
    "hd": _spec(("-e", "-n", "-s")),
    "od": _spec(("-A", "-j", "-N", "-t", "-w", "--address-radix", "--skip-bytes", "--read-bytes", "--format")),
    "strings": _spec(("-n", "-t", "--bytes", "--radix", "-e", "--encoding")),
    "plutil": _spec(("-o", "-e", "-r")),
}

INTERPRETER_RE = re.compile(
    r"(python(\d+(\.\d+)?)?|pypy3?|node|nodejs|bun|deno|ruby|irb|perl|php|lua|luajit|osascript|"
    r"Rscript|R|julia|swift|kotlin|kotlinc|scala|tclsh|wish|expect|jimsh|pwsh|powershell|ts-node|tsx)$")
SHELLS = frozenset("bash sh zsh dash ksh fish".split())

# Wrappers whose next free word is the real command. Values: options that take a value.
WRAPPERS = {
    "sudo": ("-u", "-g", "-C", "-D", "-h", "-p", "-U", "-r", "-t", "-T"), "doas": ("-u", "-C"),
    "env": ("-u", "-C", "-S", "-P", "--unset", "--chdir", "--split-string"),
    "nohup": (), "time": (), "nice": ("-n",), "command": (), "builtin": (), "exec": ("-a",),
    "stdbuf": ("-i", "-o", "-e"), "caffeinate": ("-t", "-w"), "chronic": (), "unbuffer": (),
    "timeout": ("-s", "-k", "--signal", "--kill-after"), "gtimeout": ("-s", "-k", "--signal", "--kill-after"),
    # Multi-call binaries: `busybox env` runs the env applet.
    "busybox": (), "toybox": (),
    "watch": ("-n", "-d", "--interval"), "arch": (), "ionice": ("-c", "-n"), "taskset": (),
    "xargs": ("-I", "-n", "-P", "-L", "-s", "-d", "-E", "-J", "-R", "-a", "--max-args",
              "--max-procs", "--delimiter", "--arg-file"),
    "gxargs": ("-I", "-n", "-P", "-L", "-s", "-d", "-E", "-a"), "parallel": ("-j", "--jobs", "-I"),
}
RUNTIME_ARGS = frozenset(("xargs", "gxargs", "parallel"))
DURATION_FIRST = frozenset(("timeout", "gtimeout"))
COPIERS = frozenset("cp gcp mv gmv ln gln install ginstall rsync ditto scp".split())
COPIER_VALUES = ("-t", "--target-directory", "-S", "--suffix", "-m", "--mode", "-o", "--owner", "-g",
                 "--group", "-e", "--rsh", "--exclude", "--include", "--filter", "--backup-dir")
GIT_PRINTERS = frozenset("show diff log blame annotate cat-file grep format-patch whatchanged".split())
STDOUT_TARGETS = re.compile(r"^(-|/dev/(stdout|stderr|tty|fd/\d+))$")
JQ_KEY_ONLY = re.compile(
    r"^\s*(\.[A-Za-z0-9_\"\[\]\.]*\s*\|\s*)?"
    r"(keys|keys_unsorted|length|type|paths|\[paths\]|has\(\"[^\"]*\"\)|to_entries\s*\|\s*map\(\s*\.key\s*\))"
    r"(\s*\[\])?\s*$")
# Any reference to the environment in inline code, across languages: Python,
# Node/Deno/Bun, Ruby/Perl (ENV, %ENV), awk (ENVIRON), AppleScript (system
# attribute, do shell script), Tcl ($env(K), env(K), array get env, parray env),
# Swift (ProcessInfo...environment), Scala (sys.env), R/Kotlin (getenv), Julia (ENV).
ENV_ANY = re.compile(
    r"\b(os\.environ|environ|getenv|process\.env|ENV|ENVIRON|Deno\.env|Bun\.env|ProcessInfo|sys\.env)\b"
    r"|%ENV\b|\.environment\b"
    r"|\bsystem\s+attribute\b|\bdo\s+shell\s+script\b"
    r"|\$env\(|\benv\(|\barray\s+(get|names)\s+env\b|\bparray\s+env\b")
AWK_FAMILY = frozenset(("awk", "gawk", "nawk", "mawk"))
JQ_FAMILY = frozenset(("jq", "gojq", "jaq", "yq"))
# jq/yq environment access: the `env` builtin, $ENV, yq's env()/strenv().
# `.env` (a field named env) is not a reference.
JQ_ENV = re.compile(r"(^|[^A-Za-z0-9_$.])(env|strenv)\b|\$ENV\b")
OPEN_CALL = re.compile(r"\b(open|read_text|read_bytes|readFileSync|readFile|fopen|file_get_contents|"
                       r"File\.read|IO\.read|Path|load|loads|slurp)\s*\(")
EXEC_CALL = re.compile(r"\b(subprocess|check_output|Popen|os\.system|popen|execSync|execFileSync|spawnSync|"
                       r"spawn|exec|system|run)\b")
# Calls in inline code that run a program: the last dotted name before `(`.
EXEC_NAMES = frozenset("""run call check_call check_output Popen getoutput getstatusoutput system popen popen2
popen3 execSync execFileSync spawnSync spawn exec execFile execv execve execvp execvpe execl execlp execle
spawnv spawnve spawnvp spawnvpe spawnl spawnlp posix_spawn posix_spawnp
shell_exec passthru proc_open readpipe capture2 capture2e capture3 popen2e pipeline_r pipeline_w
execa execaSync execaCommand execaCommandSync""".split())
# Modules whose members run programs. Importing one under another name, or
# importing its members (`from subprocess import run as r`, `const {execSync: e}
# = require('child_process')`), leaves calls we cannot name: every literal is then
# judged as a command.
EXEC_MODULE_ALIAS = re.compile(
    r"\bfrom\s+(?:subprocess|os|pty|commands|popen2|asyncio|sh|plumbum)\s+import\b"
    r"|\bimport\s+(?:subprocess|os|pty|commands|popen2|asyncio|sh|plumbum)\s+as\b"
    r"|\b(?:__import__|import_module)\b"
    r"|\{[^{}]*\}\s*=\s*(?:require\s*\(|await\s+import\s*\(|import\s*\()"
    r"|\bimport\b[^;\n]*\bfrom\s*['\"`](?:node:)?(?:child_process|execa|shelljs|zx|cross-spawn)['\"`]"
    r"|\brequire\s*\(\s*['\"`](?:node:)?(?:child_process|execa|shelljs|zx|cross-spawn)['\"`]\s*\)(?!\s*\.\s*\w+\s*\()")
# Shell text Ruby, Perl and PHP run in place: %x{...}, qx{...} (backticks below).
_QX_OPEN = re.compile(r"(?:%x|\bqx)\s*([{(\[<]|[^\w\s{(\[<])")
_QX_CLOSE = {"{": "}", "(": ")", "[": "]", "<": ">"}
# A Perl exec name given a qw() word list: system qw(gh auth token).
_QW_EXEC = re.compile(r"\b(\w+)\s*\(?\s*qw\s*([{(\[<]|[^\w\s{(\[<])")
# A word only known at run time, written into shell text (xargs/find input,
# a non-literal element of an inline-code argv list).
RUNTIME_WORD = "__secret_guard_run_time_word__"
PATHLIKE = re.compile(r"[^\s'\"`()<>;|&,=:{}\[\]]+")
# Block-comment delimiters in JavaScript/TypeScript code (JSDoc `/** text */`).
# As a path each reads as a glob under `/` or the shell's folder. Only these
# four, only where a JS lexer finds a real block comment, and only for a JS
# runner: Ruby `%q{**/}` / `%w[ */ ]` and Perl `qw( */ )` hand the same
# characters to a real glob, and so does a JS string (`" */ ".trim()`).
COMMENT_MARKS = frozenset(("/*", "/**", "/**/", "*/"))
JS_RUNNERS = re.compile(r"node|nodejs|bun|deno")
_JS_VALUE_END = frozenset(")]}_$")  # with letters and digits: a `/` after these divides


def _js_block_comments(text):
    """(openers, closers): offsets of each block comment's `/*` and `*/` in JS
    code text, or None when the lexer can't tell (an unterminated string,
    template, regex or comment), so nothing is skipped. States: code, `//`
    comment, block comment, '...', "...", `...` (multiline; `${...}` stays
    inside), and a regex literal with its [...] classes and escapes. Quotes
    inside a comment start nothing."""
    def line_end(start):
        end = text.find("\n", start)
        return n if end < 0 else end

    openers, closers = set(), set()
    i, n, prev = 0, len(text), ""
    if text.startswith("#!"):  # a hashbang line
        i = line_end(0)
    while i < n:
        c, two = text[i], text[i:i + 2]
        if c.isspace():
            i += 1
        elif two == "//":
            i = line_end(i)
        elif two == "/*":
            end = text.find("*/", i + 2)
            if end < 0:
                return None
            openers.add(i)
            closers.add(end)
            i = end + 2
        elif c in "'\"`":
            j = i + 1
            while j < n and text[j] != c:
                if c != "`" and text[j] == "\n":
                    return None
                j += 2 if text[j] == "\\" else 1
            if j >= n:
                return None
            prev, i = c, j + 1
        elif c == "/" and not (prev.isalnum() or prev in _JS_VALUE_END):
            j, in_class = i + 1, False  # a regex literal
            while j < n and (in_class or text[j] != "/"):
                if text[j] == "\n":
                    return None
                if text[j] == "\\":
                    j += 1
                elif text[j] in "[]":
                    in_class = text[j] == "["
                j += 1
            if j >= n:
                return None
            prev, i = "/", j + 1
        else:
            prev, i = c, i + 1
    return openers, closers


def _comment_delimiter(comments, start, token):
    """Is `token`, found at `start`, a block comment's own opener or closer?"""
    if comments is None or token not in COMMENT_MARKS:
        return False
    openers, closers = comments
    if token == "*/":
        return start in closers
    return start in openers and (token != "/**/" or start + 2 in closers)


REDIRECT_RE = re.compile(r"^\d*(<<<|<<-|<<|<>|<&|<|>>|>&|>\||>|&>>|&>)$")
HEREDOC_OPS = frozenset(("<<", "<<-"))
_STDOUT_WRITES = frozenset((">", ">>", ">|", "1>", "1>>", "1>|", "&>", "&>>"))
_PRINTF_PART = re.compile(r"[^%\\]+|%[s%]|\\[ntr\\]")
_PLAIN_RG_SEARCH = re.compile(r"[ \t]*rg[ \t]+[\w][\w.-]*[ \t]+(?:~/|/)?[\w./-]+\s*")
_PLAIN_SEARCH_ENTRIES = 10000
_PLAIN_SEARCH_SECONDS = 1.5


class Context:
    def __init__(self, parser, secrets, home):
        self.parser = parser
        self.secrets = secrets
        self.home = home
        self.operator = parser._tokens._ShellOperator
        # Shell variables this command assigns itself: name -> raw words, or
        # None when the value only exists at run time ($(...), read, $@).
        self.vars = {}
        self.env = dict(os.environ)
        # Paths this command links or copies into place before a later read:
        # exact aliases, and directories whose listed-name files are unvouched.
        self.aliases = set()
        self.alias_dirs = set()
        self.generated_docs = defaultdict(list)
        self.heredocs = {}
        # The top-level command's Python, when it has the plain shape.
        self.plain_python = None
        # Patterns for words a wrapper fills in at run time (xargs -I %, find {}).
        self.runtime_marks = ()
        # The command names IFS, so variable word splitting is unknown.
        self.ifs_changed = False
        # Placeholder -> body text of each unquoted $(...) this command collapsed.
        self.sub_texts = {}


def _brace_expand(word, limit=64):
    match = re.search(r"\{([^{}]*,[^{}]*)\}", word)
    if not match:
        return [word]
    out = []
    for part in match.group(1).split(","):
        out.extend(_brace_expand(word[:match.start()] + part + word[match.end():], limit))
        if len(out) > limit:
            return None
    return out


_VAR_RE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")


def _expand_vars(ctx, word, cwds, depth=0):
    """Substitute variables whose values are known; None if any is not."""
    match = _VAR_RE.search(word)
    if match is None:
        return None if "$" in word else [word]
    if depth > 4:
        return None
    name = match.group(1) or match.group(2)
    if name in ctx.vars:
        values = ctx.vars[name]
    elif name == "HOME":
        values = [ctx.home]
    elif name == "PWD" and len(cwds) == 1 and cwds[0] is not None:
        values = [cwds[0]]
    elif name in ctx.env and name != "PWD":
        values = [ctx.env[name]]
    else:
        values = None
    if values is None:
        return None
    out = []
    for value in values:
        if not isinstance(value, str) or "`" in value:
            return None
        if value.startswith("~/") or value == "~":
            value = ctx.home + value[1:]
        expanded = _expand_vars(ctx, word[:match.start()] + value + word[match.end():], cwds, depth + 1)
        if expanded is None:
            return None
        out.extend(expanded)
        if len(out) > 64:
            return None
    return out


class _SedLiteral(str):
    """Single-quoted sed text that another dialect may treat as a file."""


def _word_patterns(ctx, word, cwds):
    """[(absolute path, has glob)] a word names before pathname expansion, or
    None when it only exists at run time."""
    if word is DYNAMIC:
        return None
    if not isinstance(word, str) or not word:
        return []
    if isinstance(word, _SedLiteral):
        bases = [""] if os.path.isabs(word) else cwds
        if None in bases:
            return None
        return [(os.path.normpath(os.path.join(base, word)), False) for base in bases]
    if word.startswith("~"):
        if word == "~" or word.startswith("~/"):
            word = ctx.home + word[1:]
        else:
            return None
    if "`" in word:
        return None
    words = _expand_vars(ctx, word, cwds)
    if words is None:
        return None
    words = [w for item in words for w in (_brace_expand(item) or [None])]
    if None in words or len(words) > 256:
        return None
    out = []
    for item in words:
        bases = [""] if item.startswith("/") else cwds
        for base in bases:
            if base is None:
                return None
            out.append((os.path.normpath(os.path.join(base, item)), bool(re.search(r"[*?\[]", item))))
    return out


def resolve(ctx, word, cwds):
    """Absolute paths a word names, or None when they only exist at run time."""
    patterns = _word_patterns(ctx, word, cwds)
    if patterns is None:
        return None
    out = []
    for path, globbed in patterns:
        if globbed:
            matches = glob.glob(path)
            if len(matches) > 256:
                return None
            out.extend(matches or [path])
        else:
            out.append(path)
    return out


def _printer_inputs(ctx, cmd, spec, words, targets=None):
    if spec is not _SED:
        return _option_parse(spec, words, targets)
    # GNU -i takes only an attached suffix. BSD -i/-I consume the next
    # word too, even when empty. Check every possible input on either host.
    files, _, _ = _option_parse(_SED, words)
    if cmd == "sed":
        files += _option_parse(_BSD_SED, words)[0]
    literal = ctx.parser._tokens._SingleQuotedWord
    return [(_SedLiteral(_unmark_braces(ctx, w)) if isinstance(w, literal) else w)
            for w in files], False, False


def _option_parse(spec, words, targets=None):
    """Split a printer's argv into (files, quiet, recursive).

    `targets`, when given, collects the free words only: what a search walks.
    A file an option names (a pattern file, `-f PATTERNS`) is read, not walked.
    """
    files, quiet, recursive, program_given = [], False, spec["always_recursive"], False
    targets = [] if targets is None else targets
    takes_value = spec["values"] | spec["prog_opts"] | spec["file_opts"]
    # rg --files, rg --type-list: no pattern, so the first free word is a file.
    for word in words:
        if word == "--" or not isinstance(word, str):
            break
        if word.partition("=")[0] in spec["no_program"]:
            program_given = True
    i, options = 0, True
    while i < len(words):
        word = words[i]
        if word is DYNAMIC:
            files.append(word)
            targets.append(word)
        elif options and word == "--":
            options = False
        elif options and isinstance(word, str) and word.startswith("--"):
            name, eq, value = word.partition("=")
            if name in spec["quiet"]:
                quiet = True
            if name in spec["recursive"]:
                recursive = True
            if name in spec["values2"] or name in spec["files2"]:
                if name in spec["files2"] and i + 2 < len(words):
                    files.append(words[i + 2])
                i += 3
                continue
            if name in takes_value:
                if not eq:
                    i += 1
                    value = words[i] if i < len(words) else ""
                if name in spec["file_opts"]:
                    files.append(value)
                if name in spec["prog_opts"] or name in spec["prog_files"]:
                    program_given = True
        elif options and isinstance(word, str) and re.fullmatch(r"[-+]\d+", word):
            pass  # head -3, tail +5: a count, not a file
        elif options and isinstance(word, str) and word.startswith("-") and len(word) > 1:
            if word in spec["quiet"]:
                quiet = True
            for j, char in enumerate(word[1:], 1):
                flag = "-" + char
                if spec is _SED and flag == "-i":
                    break  # The rest of the cluster is a GNU backup suffix.
                if flag in spec["quiet"] and "=" not in word:  # -color=never is no count flag
                    quiet = True
                if flag in spec["recursive"]:
                    recursive = True
                if flag in takes_value:
                    value = word[j + 1:]
                    if not value:
                        i += 1
                        value = words[i] if i < len(words) else ""
                    if flag in spec["file_opts"]:
                        files.append(value)
                    if flag in spec["prog_opts"] or flag in spec["prog_files"]:
                        program_given = True
                    break
        elif spec["program"] and not program_given:
            program_given = True
            if spec is _JQ and isinstance(word, str) and JQ_KEY_ONLY.match(word):
                quiet = True
        else:
            files.append(word)
            targets.append(word)
        i += 1
    return files, quiet, recursive


def _free_words(words, values):
    """Non-option words of argv, skipping option values."""
    out, i, options = [], 0, True
    while i < len(words):
        word = words[i]
        if options and word == "--":
            options = False
        elif options and isinstance(word, str) and word.startswith("-") and word != "-":
            name = word.partition("=")[0]
            if name in values and "=" not in word:
                i += 1
            elif len(word) == 2 and word in values:
                i += 1
        else:
            out.append(word)
        i += 1
    return out


def _clusters(words, values):
    """Short-option letters before any value-taking letter, per word."""
    letters = set()
    for word in words:
        if not isinstance(word, str) or not word.startswith("-") or word.startswith("--"):
            continue
        for char in word[1:]:
            if char in values:
                break
            letters.add(char)
    return letters


# Options with which xargs fills a word of the command at run time, and the
# default string for the ones whose value is optional (GNU -i, --replace).
XARGS_REPLACE = {"-I": None, "-J": None, "-i": "{}", "--replace": "{}"}
# GNU parallel: {}, {.}, {1}... and ::: / :::: input lists.
PARALLEL_MARK = re.compile(r"\{[^{}\s]*\}|^::::?\+?$")


def _wrapper_marks(name, word, nxt):
    """Run-time word patterns an xargs/parallel option adds."""
    if name == "parallel" and not word:
        return [PARALLEL_MARK]
    if name not in ("xargs", "gxargs", "parallel") or not isinstance(word, str):
        return []
    if word.startswith("--"):
        opt, eq, value = word.partition("=")
        if opt == "--replace":
            value = value if eq else "{}"
            return [re.compile(re.escape(value))] if value else []
        return []
    for k, char in enumerate(word[1:], 1):
        flag = "-" + char
        if flag in XARGS_REPLACE:
            value = word[k + 1:] or (XARGS_REPLACE[flag] if XARGS_REPLACE[flag] else nxt)
            return [re.compile(re.escape(value))] if isinstance(value, str) and value else []
        if flag in WRAPPERS.get(name, ()):
            return []
    return []


def _unwrap(words, start, marks=None):
    """Index of the real command after wrappers (timeout 5, xargs -I{}, sudo -u x...).

    `marks` collects patterns for words xargs/parallel fill in at run time.
    """
    dynamic, i, last = False, start, None
    while i < len(words):
        name = os.path.basename(words[i]) if isinstance(words[i], str) else ""
        if isinstance(words[i], str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[i]):
            i += 1
            continue
        if name not in WRAPPERS:
            return i, dynamic
        dynamic = dynamic or name in RUNTIME_ARGS
        values = WRAPPERS[name]
        last = i
        i += 1
        if marks is not None:
            marks.extend(_wrapper_marks(name, "", None))
        skipped_duration = name not in DURATION_FIRST
        while i < len(words):
            word = words[i]
            if isinstance(word, str) and word.startswith("-") and word != "-":
                if marks is not None:
                    marks.extend(_wrapper_marks(name, word, words[i + 1] if i + 1 < len(words) else None))
                if word.startswith("--"):
                    if word.partition("=")[0] in values and "=" not in word:
                        i += 1
                else:
                    # A short cluster (-0I %, -Eu root): a value-taking letter
                    # takes the rest of the word, or the next word when last.
                    for k, char in enumerate(word[1:], 1):
                        if "-" + char in values:
                            if k == len(word) - 1:
                                i += 1
                            break
                i += 1
                continue
            if isinstance(word, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", word):
                i += 1
                continue
            if not skipped_duration:
                skipped_duration = True
                i += 1
                continue
            break
    # A wrapper with nothing after it is the command itself (bare `env`, `xargs`).
    return last, dynamic


def _protected_var_name(ctx, words):
    for word in words:
        if not isinstance(word, str):
            continue
        for name in re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", word):
            if ctx.secrets.secret_var_re.search(name):
                return "$" + name
    return None


def _first_protected_path(ctx, paths, assume_exists=False):
    """The first path that is a listed file (or an alias made earlier in this command)."""
    for path in paths:
        if ctx.secrets.is_secret(path, assume_exists):
            return path
        folded = _canon(os.path.normpath(path))
        if folded in ctx.aliases:
            return path
        base = os.path.basename(path)
        if any(folded.startswith(d + "/") for d in ctx.alias_dirs) and (
                ctx.secrets.name_mentioned(base) or ctx.secrets.json_env_name(base)):
            return path
    return None


def _covered(ctx, path):
    s = ctx.secrets
    return s.path_pattern_match(path) or s.name_mentioned(path) or s.json_env_name(os.path.basename(path))


def _private_paths_reason(ctx, word, cwds, what):
    """Refusal when a word resolves into a session folder.

    A glob is judged on its pattern first (its literal root, and whether its
    parts can match into a folder), so a folder with more matches than the
    expansion cap still refuses; then on its matches (a link that leads there).
    """
    if word is DYNAMIC or not isinstance(word, str) or not word:
        return None
    for pattern, globbed in _word_patterns(ctx, word, cwds) or []:
        folder = ctx.secrets.glob_private(pattern, itself=True, shell=True) if globbed else None
        if folder:
            return REASON_PRIVATE.format(folder=folder, what=what)
    for path in resolve(ctx, word, cwds) or []:
        folder = ctx.secrets.private_dir(path)
        if folder:
            return REASON_PRIVATE.format(folder=folder, what=what)
    return None


def _private_redirect_reason(ctx, redirects, cwds):
    """A redirect target in a session folder: read, write or truncate alike."""
    for op, target in redirects:
        bare = op.lstrip("0123456789")
        if bare in HEREDOC_OPS or bare == "<<<" or not isinstance(target, str) or target.lstrip("-").isdigit():
            continue
        reason = _private_paths_reason(ctx, target, cwds, f"{op} {target}")
        if reason:
            return reason
    return None


def _private_search_reason(ctx, paths):
    for path in paths:
        if path is None:
            continue
        folder = ctx.secrets.private_below(path)
        if folder and os.path.isdir(path):
            return REASON_PRIVATE_SEARCH.format(path=path, folder=folder)
    return None


_FIND_ACTIONS = frozenset(("-exec", "-execdir", "-ok", "-okdir", "-delete", "-x", "--exec", "-X", "--exec-batch"))


def _argv(words, values):
    """(flags seen, [(option, value)], free words) of argv; `values` take a value."""
    flags, opts, free, i, options = set(), [], [], 0, True
    while i < len(words):
        word = words[i]
        if not isinstance(word, str):
            i += 1
            continue
        if options and word == "--":
            options = False
        elif options and word.startswith("--"):
            name, eq, value = word.partition("=")
            flags.add(name)
            if name in values:
                if not eq:
                    i += 1
                    value = words[i] if i < len(words) and isinstance(words[i], str) else ""
                opts.append((name, value))
        elif options and word.startswith("-") and len(word) > 1:
            for j, char in enumerate(word[1:], 1):
                flag = "-" + char
                flags.add(flag)
                if flag in values:
                    value = word[j + 1:]
                    if not value:
                        i += 1
                        value = words[i] if i < len(words) and isinstance(words[i], str) else ""
                    opts.append((flag, value))
                    break
        else:
            free.append(word)
        i += 1
    return flags, opts, free


# Commands that walk a whole folder tree when handed a folder: archives,
# recursive copies, moves and links of a parent, recursive listings. From a
# folder above a session folder they take it along. Values: options that take
# a value; when: flags that make it walk (None: always); dest: the last free
# word is the destination, not a source (unless -t names the target).
_WALK_TARGET = frozenset(("-t", "--target-directory"))
_WALKERS = {
    "tar": {"values": ("-f", "-C", "-b", "-T", "-X", "-I", "-L", "-N", "--file", "--directory", "--files-from",
                       "--exclude-from", "--exclude", "--use-compress-program", "--blocking-factor", "--format",
                       "--newer", "--owner", "--group", "--mode", "--transform", "--strip-components",
                       "--options", "--include")},
    "zip": {"values": ("-b", "-n", "-t", "-x", "-i", "-P", "-O", "-Z", "--out", "--temp-path", "--password",
                       "--suffixes"), "when": ("-r", "-R", "--recurse-paths")},
    "rsync": {"values": ("-e", "-f", "-T", "-B", "-M", "-@", "--rsh", "--filter", "--exclude", "--include",
                         "--exclude-from", "--include-from", "--files-from", "--temp-dir", "--backup-dir",
                         "--chmod", "--log-file", "--block-size", "--rsync-path", "--remote-option",
                         "--compare-dest", "--copy-dest", "--link-dest", "--partial-dir", "--timeout", "--port",
                         "--password-file", "--out-format", "--max-size", "--min-size", "--bwlimit", "--suffix",
                         "--chown", "--usermap", "--groupmap"),
              "when": ("-r", "-a", "--recursive", "--archive"), "dest": True},
    "cp": {"values": ("-t", "-S", "--target-directory", "--suffix"),
           "when": ("-r", "-R", "-a", "--recursive", "--archive"), "dest": True},
    "scp": {"values": ("-i", "-F", "-o", "-P", "-c", "-l", "-S", "-J", "-D", "-X"), "when": ("-r",), "dest": True},
    "ditto": {"values": ("--arch", "--bom"), "dest": True},
    "mv": {"values": ("-t", "-S", "--target-directory", "--suffix"), "dest": True},
    "ln": {"values": ("-t", "-S", "--target-directory", "--suffix"), "dest": True},
    "pax": {"values": ("-f", "-s", "-x", "-b", "-o", "-p", "-G", "-U", "-T"), "when": ("-w",)},
    "ls": {"values": ("-I", "-T", "-w", "-D", "--ignore", "--tabsize", "--width", "--hide", "--color",
                      "--time-style", "--format", "--sort", "--time", "--block-size", "--quoting-style",
                      "--indicator-style"), "when": ("-R", "--recursive")},
    "tree": {"values": ("-L", "-P", "-I", "-o", "-H", "-T", "--charset", "--filelimit", "--timefmt", "--sort",
                        "--gitfile", "--infofile")},
    "du": {"values": ("-d", "-B", "-t", "-X", "-I", "--max-depth", "--block-size", "--threshold", "--exclude",
                      "--exclude-from", "--time-style"), "when": ("-a", "--all")},
}
for _alias, _name in (("gtar", "tar"), ("bsdtar", "tar"), ("gcp", "cp"), ("gmv", "mv"), ("gln", "ln"),
                      ("gls", "ls"), ("gdu", "du")):
    _WALKERS[_alias] = _WALKERS[_name]
REASON_PRIVATE_WALK = Refusal("it walks {path} ({cmd}), which holds the agent session folder {folder}. Past sessions' "
                              "logs are off limits to agents; name a narrower folder, or ask BrainLayer or a "
                              "brain-worker sub-agent")


def _private_walk_reason(ctx, cmd, args, cwds):
    """An archive, recursive copy, move, link or recursive listing of a folder
    above a session folder. `ls ~/.claude` lists one level and stays allowed."""
    words = [a for a in args if isinstance(a, str)]
    bases = list(cwds)
    if cmd in ("7z", "7za", "7zz"):
        free = [w for w in words if not w.startswith("-")]
        sources = free[2:] if free[:1] in (["a"], ["u"]) else []
    elif cmd in _WALKERS:
        rule = _WALKERS[cmd]
        if _WALKERS[cmd] is _WALKERS["tar"] and words and re.fullmatch(r"[A-Za-z]+", words[0]):
            words = ["-" + words[0]] + words[1:]  # old-style bundle: tar czf out.tgz dir
        flags, opts, free = _argv(words, frozenset(rule["values"]))
        if rule is _WALKERS["tar"]:
            if flags & {"-x", "-t", "--extract", "--get", "--list"}:
                return None  # extracts or lists an archive; walks no folder
            for name, value in opts:
                if name in ("-C", "--directory"):
                    bases += [p for p in (resolve(ctx, value, cwds) or []) if os.path.isdir(p)]
        if rule.get("when") is not None and not flags & set(rule["when"]):
            return None
        if rule is _WALKERS["zip"]:
            free = free[1:]  # the archive
        target = any(name in _WALK_TARGET for name, _ in opts)
        sources = free[:-1] if rule.get("dest") and not target and len(free) > 1 else free
        if not sources and rule is not _WALKERS["tar"] and not rule.get("dest"):
            sources = ["."]  # tree, ls -R, du -a: the current folder
    else:
        return None
    for word in sources:
        for path in resolve(ctx, word, bases) or []:
            # A source that is a session folder or lies in one (`tar -C ~/.claude
            # -cf x projects`: the word alone names no path there), or holds one.
            folder = ctx.secrets.private_dir(path)
            if folder:
                return REASON_PRIVATE.format(folder=folder, what=f"{cmd} {word}")
            folder = ctx.secrets.private_below(path)
            if folder and os.path.isdir(path):
                return REASON_PRIVATE_WALK.format(path=path, cmd=cmd, folder=folder)
    return None


def _private_reason(ctx, cmd, raw, args, redirects, cwds):
    """Session folders are off limits: any word that names a path in one.

    Printers are judged by their file operands, so `rg '~/.claude/projects' .`
    (a pattern) stays allowed; echo/printf by their globs only (a glob lists
    the folder, a literal path is just text). Every other command, known or
    not, by every word. A recursive search, or find/fd running a command, from
    a folder above one walks into it, so that is refused too.
    """
    s = ctx.secrets
    if s.private_exempt or not s.private_dirs:
        return None
    if isinstance(raw, str) and "/" in raw:
        reason = _private_paths_reason(ctx, raw, cwds, cmd)
        if reason:
            return reason
    reason = _private_redirect_reason(ctx, redirects, cwds)
    if reason:
        return reason
    spec = PRINTERS.get(cmd)
    if spec is not None:
        targets = []
        files, _quiet, recursive = _printer_inputs(ctx, cmd, spec, args, targets)
        for word in files:
            reason = _private_paths_reason(ctx, word, cwds, f"{cmd} {word}")
            if reason:
                return reason
        if recursive:
            # A pattern file (`-f PATTERNS`) is no search root: with no target
            # given, the search walks the current folder.
            roots = [p for w in targets if w is not DYNAMIC for p in (resolve(ctx, w, cwds) or [])]
            return _private_search_reason(ctx, roots if any(w is not DYNAMIC for w in targets) else cwds)
        return None
    for word in args:
        if word is DYNAMIC or not isinstance(word, str):
            continue
        if cmd in ("echo", "printf", "print") and not re.search(r"[*?\[]", word):
            continue
        candidates = [word]
        if word.startswith("-") and "=" in word:
            candidates.append(word.split("=", 1)[1])
        if "=@" in word:
            candidates.append(word.split("=@", 1)[1])
        if word.startswith("@"):
            candidates.append(word[1:])
        if word.startswith("file://"):
            candidates.append(word[len("file://"):])
        if cmd == "dd" and word.startswith(("if=", "of=")):
            candidates.append(word[3:])
        for candidate in candidates:
            reason = _private_paths_reason(ctx, candidate, cwds, f"{cmd} {word}")
            if reason:
                return reason
    reason = _private_walk_reason(ctx, cmd, args, cwds)
    if reason:
        return reason
    if cmd in ("find", "gfind"):
        return _private_find_reason(ctx, cmd, args, cwds)
    if cmd in ("fd", "fdfind"):
        return _private_fd_reason(ctx, cmd, args, cwds)
    return None


REASON_PRIVATE_FIND = Refusal("it lists names under {path} ({cmd}), which holds the agent session folder {folder}. Past "
                              "sessions' file names are off limits to agents; start in a narrower folder, keep "
                              "-maxdepth above it, or prune it first (-path '*/{name}' -prune -o ...)")
_FD_VALUES = frozenset(("-e", "--extension", "-E", "--exclude", "-t", "--type", "-d", "--max-depth", "--maxdepth",
                        "--min-depth", "--exact-depth", "-S", "--size", "--changed-within", "--changed-before",
                        "--change-newer-than", "--change-older-than", "-o", "--owner", "--max-results", "-j",
                        "--threads", "--base-directory", "--search-path", "--path-separator", "--format", "-c",
                        "--color", "--ignore-file", "--max-buffer-time", "--batch-size", "--and", "--hyperlink"))


def _private_fd_reason(ctx, cmd, args, cwds):
    """fd lists names like find: a start folder holding a session folder is
    refused unless --max-depth keeps it above every such folder. Its excludes
    and hidden-file default are not modelled, so they never allow."""
    words = [a for a in args if isinstance(a, str)]
    cut = next((k for k, w in enumerate(words) if w in _FIND_ACTIONS), len(words))
    _flags, opts, free = _argv(words[:cut], _FD_VALUES)
    roots = free[1:] + [v for name, v in opts if name in ("--search-path", "--base-directory")]
    depths = [int(v) for name, v in opts if name in ("-d", "--max-depth", "--maxdepth", "--exact-depth")
              and re.fullmatch(r"\d+", v)]
    maxdepth = max(depths) if depths else None
    starts = [p for w in roots for p in (resolve(ctx, w, cwds) or [])] if roots else [c for c in cwds if c]
    for path in starts:
        if not os.path.isdir(path):
            continue
        for folder, parts in ctx.secrets.private_under(path):
            if maxdepth is None or maxdepth > len(parts):
                return REASON_PRIVATE_FIND.format(path=path, cmd=cmd, folder=folder, name=parts[-1])
    return None


# find's options before its start folders, and the global options and tests in
# its expression that take a value.
_FIND_LEAD = frozenset(("-H", "-L", "-P", "-E", "-X", "-d", "-s", "-x"))
_FIND_LEAD_VALUES = frozenset(("-D", "-f"))
_FIND_GLOBALS = frozenset(("-follow", "-xdev", "-mount", "-noleaf", "-daystart", "-ignore_readdir_race",
                           "-noignore_readdir_race", "-nowarn", "-warn"))
_FIND_GLOBAL_VALUES = frozenset(("-maxdepth", "-mindepth", "-regextype"))
_FIND_NAME_TESTS = frozenset(("-name", "-iname"))
_FIND_PATH_TESTS = frozenset(("-path", "-ipath", "-wholename", "-iwholename"))


def _find_printed_roots(ctx, word, cwds):
    """The start folder as find prints it (the shell expands `~` and known
    variables; find does not absolutize), or None when that is unknown."""
    if word.startswith("~"):
        if word != "~" and not word.startswith("~/"):
            return None
        word = ctx.home + word[1:]
    if re.search(r"[*?\[{`]", word):
        return None
    words = _expand_vars(ctx, word, cwds)
    return words if words and len(words) == 1 else None


def _find_prunes(expr):
    """The (test, pattern) pairs the expression prunes before anything else
    runs: `-path P -prune -o ...`, `\\( -name A -o -name B \\) -prune -o ...`,
    each such clause in front, joined by -o. Anything else in front of a prune
    (another test, `!`, an `-a` group) could skip it, so it does not count."""
    i, pruned = 0, []
    while i < len(expr) and (expr[i] in _FIND_GLOBALS or expr[i] in _FIND_GLOBAL_VALUES):
        i += 2 if expr[i] in _FIND_GLOBAL_VALUES else 1
    while i < len(expr):
        tests = []
        if expr[i] == "(":
            j = i + 1
            while j + 1 < len(expr) and (expr[j] in _FIND_NAME_TESTS or expr[j] in _FIND_PATH_TESTS):
                tests.append((expr[j], expr[j + 1]))
                j += 2
                if j < len(expr) and expr[j] in ("-o", "-or"):
                    j += 1
                elif j < len(expr) and expr[j] == ")":
                    break
                else:
                    return pruned
            if not tests or j >= len(expr) or expr[j] != ")":
                return pruned
            j += 1
        elif expr[i] in _FIND_NAME_TESTS or expr[i] in _FIND_PATH_TESTS:
            if i + 1 >= len(expr):
                return pruned
            tests, j = [(expr[i], expr[i + 1])], i + 2
        else:
            return pruned
        if j >= len(expr) or expr[j] != "-prune":
            return pruned
        pruned.extend(tests)
        i = j + 1
        if i < len(expr) and expr[i] in ("-o", "-or"):
            i += 1
        else:
            return pruned
    return pruned


def _find_pruned(tests, printed, parts):
    """Does a prune stop find before it enters the folder `parts` below a start
    folder printed as `printed`? A test may match the folder or any folder
    between. Names match as spelled on disk (find compares strings; the disk's
    case-insensitivity does not apply), and a -path pattern must match every
    way find may print the path (`root/x`, and `root//x` for a trailing /)."""
    if any("~" in pattern or "$" in pattern or "`" in pattern for _, pattern in tests):
        return False  # quoting is unknown, so find may get the pattern unexpanded
    bases = {printed.rstrip("/") or "/"}
    if printed.endswith("/") and printed != "/":
        bases.add(printed + "/")
    for k in range(1, len(parts) + 1):
        below = "/".join(parts[:k])
        for test, pattern in tests:
            fold = test.startswith("-i")
            if test in _FIND_NAME_TESTS:
                name, pat = (parts[k - 1].lower(), pattern.lower()) if fold else (parts[k - 1], pattern)
                if fnmatch.fnmatchcase(name, pat):
                    return True
            else:
                spellings = [(b if b.endswith("/") else b + "/") + below for b in bases]
                if fold:
                    spellings, pattern = [s.lower() for s in spellings], pattern.lower()
                if all(fnmatch.fnmatchcase(s, pattern) for s in spellings):
                    return True
    return False


def _private_find_reason(ctx, cmd, args, cwds):
    """find prints names, and row (d) covers names: a find whose start folder
    holds a session folder is refused, unless -maxdepth keeps it above every
    such folder (it may print a folder's own name, as `ls ~/.claude` does) or
    the expression prunes each one before anything else runs."""
    words = [a for a in args if isinstance(a, str)]
    i, roots = 0, []
    while i < len(words) and (words[i] in _FIND_LEAD or words[i] in _FIND_LEAD_VALUES):
        if words[i] == "-f" and i + 1 < len(words):
            roots.append(words[i + 1])  # BSD find -f names a start folder
        i += 2 if words[i] in _FIND_LEAD_VALUES else 1
    while i < len(words) and not words[i].startswith(("-", "(", "!")):
        roots.append(words[i])
        i += 1
    expr = words[i:]
    depth_first = "-depth" in expr or "-d" in words[:i] or "-delete" in expr
    maxdepth = None
    for k, word in enumerate(expr[:-1]):
        if word == "-maxdepth" and re.fullmatch(r"\d+", expr[k + 1]):
            maxdepth = max(maxdepth or 0, int(expr[k + 1]))
    prunes = [] if depth_first else _find_prunes(expr)
    starts = [(w, p) for w in roots for p in (resolve(ctx, w, cwds) or [])] if roots else [
        (".", c) for c in cwds if c is not None]
    for word, path in starts:
        if not os.path.isdir(path):
            continue
        printed = _find_printed_roots(ctx, word, cwds)
        for folder, parts in ctx.secrets.private_under(path):
            if maxdepth is not None and maxdepth <= len(parts):
                continue
            if prunes and printed and len(printed) == 1 and _find_pruned(prunes, printed[0], parts):
                continue
            return REASON_PRIVATE_FIND.format(path=path, cmd=cmd, folder=folder, name=parts[-1])
    return None


_PATH_EDGE = "\\s'\"`()=,;\\[\\]{}"


def _is_allowed_path(ctx, token):
    """The own transcript or the own saved command output, by any spelling."""
    s = ctx.secrets
    path = ctx.home + token[1:] if token.startswith("~/") else token
    return os.path.isabs(path) and (s.is_own_transcript(path) or s.is_own_result(path))


def _allowed_spans(ctx, text):
    """(start, end) of each whole spelling of an allowed file in the text:
    the exact path, or an absolute or `~/` path that normalizes to it (a `..`
    segment, a link), as Read and cat resolve it. `OWN/../OTHER` or `OWN.bak`
    is no spelling of it."""
    s = ctx.secrets
    if not s.private_allow:
        return []
    spans = set()
    for spelling in s.private_allow_text:
        for m in re.finditer(f"(?<![^{_PATH_EDGE}])" + re.escape(spelling) + f"(?![^{_PATH_EDGE}])", text):
            spans.add((m.start(), m.end()))
    for m in re.finditer(f"[^{_PATH_EDGE}]+", text):
        if _is_allowed_path(ctx, m.group(0)):
            spans.add((m.start(), m.end()))
    return sorted(spans)


# Calls that open the file named by their first argument and read it. `Path`
# reads only when `.read_text()`, `.read_bytes()` or `.open()` follows.
_OPENER_BEFORE = re.compile(r"(?:\b(?:open|readFileSync|readFile|createReadStream|fopen|file_get_contents|slurp)"
                            r"|\bFile\.read|\bIO\.read)\s*\(\s*$")
_PATH_BEFORE = re.compile(r"\bPath\s*\(\s*$")
_PATH_AFTER = re.compile(r"\s*\)\s*\.\s*(?:read_text|read_bytes|open)\s*\(")
# `p = '...'` as a statement of its own (not a keyword argument); the code
# text may start with the interpreter's option (`-c p='...'`).
_ASSIGNED_BEFORE = re.compile(r"(?:^(?:-\w+\s+)*|[;\n{])\s*(?:(?:const|let|var)\s+)?([A-Za-z_$][\w$]*)\s*=\s*$")
_STATEMENT_END = re.compile(r"\s*(?:$|[;\n}])")  # `p = '...' + x` assigns more than the literal


def _opened_at(text, start, end):
    """Is text[start:end] the whole first argument of an opening call?"""
    before, after = text[:start], text[end:]
    if _OPENER_BEFORE.search(before):
        return re.match(r"\s*[),]", after) is not None
    return bool(_PATH_BEFORE.search(before) and _PATH_AFTER.match(after))


def _read_use(text, start, end):
    """Is the literal text[start:end] used only as the whole path of a read:
    straight in an opening call, or through a name it is assigned to as a
    statement, every other use of which is such a call (a second assignment
    is another use)? Anything else (a parent, a join, a replace, a slice, a
    format, a listing) is no read of that file."""
    quote = text[start - 1:start]
    if quote in ("'", '"', "`") and text[end:end + 1] == quote:
        head = re.sub(r"[rRbBuU]{1,2}$", "", text[:start - 1])  # r'...' / b'...' prefixes
        end += 1
    else:
        head = text[:start]
    if _opened_at(text, len(head), end):
        return True
    assigned = _ASSIGNED_BEFORE.search(head)
    if not assigned or not _STATEMENT_END.match(text[end:]):
        return False
    uses = re.finditer(r"(?<![\w$.])" + re.escape(assigned.group(1)) + r"(?![\w$])", text)
    return all(_opened_at(text, m.start(), m.end()) for m in uses if m.start() != assigned.start(1))


def _without_own_transcript(ctx, text):
    """(code text with each allowed file cut out where the code reads it,
    the first allowed spelling the code uses any other way or None).

    The allowance covers reading that exact file, never a path made from it."""
    out, last, left = [], 0, None
    for start, end in _allowed_spans(ctx, text):
        if start < last:
            continue
        if _read_use(text, start, end):
            out.append(text[last:start])
            last = end
        elif left is None:
            left = text[start:end]
    out.append(text[last:])
    return "".join(out), left


def _allowed_folder(ctx):
    """The session folder the allowed files lie in, as the list spells it."""
    s = ctx.secrets
    for spelling in s.private_allow:
        for folder in s.private_dirs:
            if spelling.startswith(folder + "/"):
                return s.private_names[folder]
    return next(iter(s.private_names.values()), "an agent session folder")


_VAR_REF = re.compile(r"\$\{?[#!]?([A-Za-z_][A-Za-z0-9_]*)")
_CHANGED_PARAM = re.compile(r"\$\{([#!]?)([A-Za-z_][A-Za-z0-9_]*)([^}]*)\}")
_SUB_MARK = re.compile(r"\(SUB\d+\)")
# Commands that print a file's content (or its own name), never a path made
# from its name. The first free word of these is a program or pattern.
_CONTENT_READERS = frozenset("cat head tail wc nl tac sort uniq cut less more strings base64 xxd od hexdump "
                             "grep egrep fgrep rg jq sed".split())
_PROGRAM_FIRST = frozenset(("grep", "egrep", "fgrep", "rg", "jq", "sed"))


def _names_allowed(ctx, text, depth=0):
    """Does shell text name an allowed file, itself or through a variable this
    command set to a value that does?"""
    if not isinstance(text, str) or not ctx.secrets.private_allow or depth > 4:
        return False
    if _allowed_spans(ctx, re.sub(r"\$\{?HOME\}?(?=/)", lambda _: ctx.home, text)):
        return True
    return any(_names_allowed(ctx, value, depth + 1)
               for name in _VAR_REF.findall(text) for value in ctx.vars.get(name) or [])


def _only_reads(ctx, body):
    """A substitution body that prints an allowed file's content: `cat OWN`,
    `tail -5 OWN | grep x`, `< OWN`. The file is named as the last word only."""
    body = body.strip()
    if re.fullmatch(r"<\s*\S+", body):
        return True
    if re.search(r"[;&\n`<>]|\$\(|\|\|", body):
        return False
    import shlex
    for part in body.split("|"):
        try:
            words = shlex.split(part)
        except ValueError:
            return False
        if not words:
            return False
        cmd = os.path.basename(words[0])
        if cmd not in _CONTENT_READERS and cmd[1:] in _CONTENT_READERS and cmd.startswith("g"):
            cmd = cmd[1:]
        if cmd not in _CONTENT_READERS:
            return False
        free = [w for w in words[1:] if not w.startswith("-")]
        for k, word in enumerate(words[1:], 1):
            if _names_allowed(ctx, word) and (k != len(words) - 1 or (
                    cmd in _PROGRAM_FIRST and free[:1] == [word])):
                return False
    return True


def _derived(ctx, word, depth=0):
    """Is a shell word a path built from an allowed file: a substitution that
    does more than read it (`$(dirname OWN)`), or a changing expansion of a
    variable that holds it (`${f%/*}`)? Unchanged `$f` and `${f}` are not."""
    if not isinstance(word, str) or "$" not in word and "`" not in word or depth > 4:
        return False
    bodies = [ctx.sub_texts.get(mark, "") for mark in _SUB_MARK.findall(word)]
    try:
        bodies += ctx.parser.dollar_paren_bodies(word) + ctx.parser._backtick_bodies(word)
    except ValueError:
        bodies.append(word)
    if any(_names_allowed(ctx, body) and not _only_reads(ctx, body) for body in bodies):
        return True
    for flag, name, change in _CHANGED_PARAM.findall(word):
        if (flag or change) and any(_names_allowed(ctx, value) for value in ctx.vars.get(name) or []):
            return True
    return any(_derived(ctx, value, depth + 1) for name in _VAR_REF.findall(word) for value in ctx.vars.get(name) or [])


def _derived_reason(ctx, cmd, raw, args, redirects):
    """A path built from an allowed file can't be read from the text: refused
    wherever a path is used. Printing it (echo, printf) or setting it is not."""
    s = ctx.secrets
    if s.private_exempt or not s.private_allow or cmd in ("echo", "printf", "print") or cmd in _DECLARERS:
        return None
    for word in [raw] + list(args) + [target for _, target in redirects]:
        if _derived(ctx, word):
            return REASON_PRIVATE.format(folder=_allowed_folder(ctx), what=f"{cmd} {word}")
    return None


def _private_code_reason(ctx, text, cwds):
    """Code that names a session-folder path: literally, joined from parts (on
    one line or several), or as a relative name after a cd (`cd ~/.claude &&
    python3 -c "os.listdir('projects')"`). The exact own transcript is allowed."""
    s = ctx.secrets
    if s.private_exempt or not s.private_dirs:
        return None
    js = bool(JS_RUNNERS.fullmatch(getattr(text, "lang", "")))
    code = text
    text, left = _without_own_transcript(ctx, str(text))
    if left is not None:
        return REASON_PRIVATE.format(folder=_allowed_folder(ctx), what="inline code: " + left)
    joined = s.private_joined.search(text) if s.private_joined else None
    if joined:
        return REASON_PRIVATE.format(folder="~/" + re.sub(r"[^\w.]+", "/", joined.group(0)).strip("/"),
                                     what="inline code: " + re.sub(r"\s+", " ", joined.group(0)))
    comments = _js_block_comments(text) if js else None
    for match in PATHLIKE.finditer(text):
        token = match.group(0).rstrip(".,")
        if _comment_delimiter(comments, match.start(), token):
            continue  # JSDoc `/** text */`; the comment's text and string literals are still judged
        if token and ("/" in token or token.startswith("~")):
            reason = _private_paths_reason(ctx, token, cwds, "inline code: " + token)
            # Offsets hold only while the text is the code as written.
            if reason and not (text == code and _divides_numbers(ctx, code, match.start(), token)):
                return reason
    # String literals resolve against the shell's folder, as the code would.
    for kind, value, _ in _code_tokens(text):
        if kind == "str" and value.strip() and len(value) < 4096 and "\n" not in value and RUNTIME_WORD not in value:
            reason = _private_paths_reason(ctx, value, cwds, "inline code: " + value)
            if reason:
                return reason
    return None


SCRIPT_CAP = 256 * 1024
SCRIPT_INTERPRETERS = re.compile(r"(python(\d+(\.\d+)?)?|node|nodejs|bun|deno|ruby|perl)$")


# What each interpreter's options look like, to find its entry point before
# any script argument: short letters that take a value (attached or the next
# word), letters whose value can only be attached, letters that start inline
# code, and long options that take a value or start inline code. An option the
# table misses can only make a value look like the script (read, never
# trusted) or hide the script (judged by its arguments, as before).
_ENTRY_RULES = {
    "python": {"values": "WX", "attached": "", "code": "c", "module": "m",
               "long_values": ("--check-hash-based-pycs",), "long_code": ()},
    "node": {"values": "rC", "attached": "", "code": "ep", "module": "",
             "long_values": ("--require", "--import", "--loader", "--experimental-loader", "--input-type",
                             "--env-file", "--conditions", "--title", "--inspect-port", "--redirect-warnings",
                             "--icu-data-dir", "--openssl-config", "--disable-warning", "--watch-path",
                             "--test-reporter", "--test-reporter-destination"),
             "long_code": ("--eval", "--print")},
    "bun": {"values": "r", "attached": "", "code": "ep", "module": "",
            "long_values": ("--preload", "--cwd", "--env-file", "--config", "--define", "--loader",
                            "--tsconfig-override", "--conditions", "--port"),
            "long_code": ("--eval", "--print")},
    "deno": {"values": "cL", "attached": "", "code": "", "module": "",
             "long_values": ("--config", "--import-map", "--lock", "--cert", "--location", "--seed", "--log-level"),
             "long_code": ()},
    "ruby": {"values": "ICrEF", "attached": "xTW0iK", "code": "e", "module": "",
             "long_values": ("--encoding",), "long_code": ()},
    "perl": {"values": "IMm", "attached": "0lixdDCVF", "code": "eE", "module": "",
             "long_values": (), "long_code": ()},
}


def _entry_family(cmd):
    if re.fullmatch(r"python(\d+(\.\d+)?)?|pypy3?", cmd):
        return "python"
    return {"nodejs": "node"}.get(cmd, cmd) if cmd in ("node", "nodejs", "bun", "deno", "ruby", "perl") else None


def _entry_point(cmd, args, *, default=None):
    """(kind, word) of what an interpreter runs, found before its script's own
    arguments: ("code", text), ("module", name), ("stdin", None),
    ("script", word), or (None, None) when it can't tell. `python3 -E x.py`,
    `python3 x.py -p demo`: -E is a flag and -p a script argument, not code."""
    family = _entry_family(cmd)
    rule = _ENTRY_RULES.get(family)
    if rule is None:
        return None, None
    words = list(args)
    if family in ("bun", "deno") and words[:1] == ["run"]:
        words = words[1:]
    if family == "deno" and words[:1] == ["eval"]:
        return "code", words[1] if len(words) > 1 and isinstance(words[1], str) else None
    i = 0
    while i < len(words):
        word = words[i]
        nxt = words[i + 1] if i + 1 < len(words) and isinstance(words[i + 1], str) else None
        if not isinstance(word, str):
            return None, None
        if word == "-":
            return "stdin", None
        if word == "--":
            return ("script", nxt) if nxt is not None else (None, None)
        if word.startswith("--"):
            name, eq, value = word.partition("=")
            if name in rule["long_code"]:
                return "code", value if eq else nxt
            if name in rule["long_values"] and not eq:
                i += 1
            i += 1
            continue
        if word.startswith("-") and len(word) > 1:
            for j, char in enumerate(word[1:], 1):
                rest = word[j + 1:]
                if char in rule["code"] or char in rule["module"]:
                    kind = "code" if char in rule["code"] else "module"
                    return kind, rest or nxt
                if char in rule["values"]:
                    if not rest:
                        i += 1
                    break
                if char in rule["attached"]:
                    break
            i += 1
            continue
        return "script", word
    return default, None


def _module_files(name):
    """A local module file `python -m name` would run: name.py or name/__main__.py."""
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][\w]*(\.[A-Za-z_][\w]*)*", name):
        return []
    base = name.replace(".", "/")
    return [base + ".py", base + "/__main__.py"]


def _named_script_texts(ctx, cmd, args, cwds, plain=None):
    """The text of the script an interpreter runs by name (`python3 script.py`,
    `python3 -E script.py`, `python3 -m script` for a local module file,
    `bun run x.js`, `deno run --allow-read x.ts`): read once, read-only, at most
    SCRIPT_CAP bytes, imports not followed. Unreadable or over the cap: none,
    so only the arguments are judged."""
    if not SCRIPT_INTERPRETERS.fullmatch(cmd):
        return []
    kind, word = _entry_point(cmd, args)
    if kind == "script":
        candidates = [word] if word else []
    elif kind == "module":
        candidates = _module_files(word)
    else:
        return []
    texts = []
    for path in [p for w in candidates for p in (resolve(ctx, w, cwds) or [])]:
        try:
            if not os.path.isfile(path) or os.path.getsize(path) > SCRIPT_CAP:
                continue
            with open(path, "rb") as stream:
                data = stream.read(SCRIPT_CAP + 1)
        except OSError:
            continue
        if len(data) <= SCRIPT_CAP:
            text = data.decode("utf-8", errors="replace")
            texts.append(_inline(text, cmd, text if plain and plain.script else None))
    return texts


def _search_hits_root(ctx, path, *, literal_parents=True):
    if not os.path.isdir(path):
        return False
    for candidate in (os.path.normpath(path), os.path.realpath(path)):
        candidate = _canon(candidate)
        for root in ctx.secrets.roots(literal_parents=literal_parents):
            root = _canon(root)
            if (root == candidate or root.startswith(candidate.rstrip("/") + "/")
                    or candidate.startswith(root + "/")):
                return True
    return False


def _plain_search_is_clear(ctx, path):
    """Check a subtree beside a literal protected file (such as auth.json).

    Check all entries, including hidden and ignored files. Directory
    symlinks and traversal errors keep the original conservative refusal.
    Keep a local budget so most oversized scans return the search refusal
    before the hook-wide policy deadline.
    """
    if _search_hits_root(ctx, path, literal_parents=False):
        return False
    pending, count = [path], 0
    deadline = time.monotonic() + _PLAIN_SEARCH_SECONDS
    try:
        listed_ids = ctx.secrets.literal_file_ids()
        while pending:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    count += 1
                    if count > _PLAIN_SEARCH_ENTRIES or time.monotonic() >= deadline:
                        return False
                    if _first_protected_path(ctx, [entry.path], assume_exists=True):
                        return False
                    if ctx.secrets.private_dir(entry.path):
                        return False
                    if listed_ids and entry.is_file():
                        info = entry.stat()
                        if (info.st_dev, info.st_ino) in listed_ids:
                            return False
                    if entry.is_dir():
                        if entry.is_symlink():
                            return False
                        pending.append(entry.path)
    except OSError:
        return False
    return True


class _CodeToken(str):
    """A code_mentions hit that is already a whole refusal reason (a token printer)."""


def _code_reason(lang, found):
    return str(found) if isinstance(found, _CodeToken) else REASON_CODE.format(lang=lang, what=found)


# Inline code as tokens: string literals (with prefixes), brackets, words.
_CODE_TOKEN = re.compile(
    r"(?P<str>(?P<pre>[rRbBuUfF]{0,2})(?P<q>\"\"\"|'''|\"|'|`)(?P<body>(?:\\[\s\S]|(?!(?P=q))[^\\])*)(?P=q))"
    r"|(?P<punct>[\[\](){},;+])|(?P<ws>\s+)|(?P<word>[^\s\[\](){},;+'\"`]+)|(?P<bad>[\s\S])")
_CODE_OPEN = {"(": ")", "[": "]", "{": "}"}


def _code_tokens(text):
    """[(kind, value, start)] without whitespace; a string's value is its text."""
    out = []
    for m in _CODE_TOKEN.finditer(text):
        if m.group("str") is not None:
            body, pre, quote = m.group("body"), m.group("pre"), m.group("q")
            if "r" not in pre.lower():
                body = re.sub(r"\\([\s\S])", lambda e: " " if e.group(1) in "nrt" else e.group(1), body)
            # Interpolation is a run-time word: f'{x}', `${x}`, Ruby "#{x}".
            body = re.sub(r"#\{[^{}]*\}", RUNTIME_WORD, body)
            if quote == "`":
                body = re.sub(r"\$\{[^{}]*\}", RUNTIME_WORD, body)
            if "f" in pre.lower():
                body = re.sub(r"\{[^{}]*\}", RUNTIME_WORD, body)
            out.append(("str", body, m.start()))
        elif m.group("ws") is None:
            out.append(("punct" if m.group("punct") else "word", m.group(0), m.start()))
    return out


def _code_element(toks, i):
    """One argument: (text, index after it). Non-literal parts are run-time words."""
    parts, plus, literal = [], False, False
    while i < len(toks):
        kind, value, _ = toks[i]
        if kind == "punct" and value in (",", ")", "]", "}", ";"):
            break
        if kind == "str":
            parts.append(value)
            literal = True
            plus = False
            i += 1
            continue
        if kind == "punct" and value == "+":
            plus = True
            i += 1
            continue
        # Anything else: a name, a call, an index, a format operator.
        if kind == "punct" and value in _CODE_OPEN:
            depth, close = 0, _CODE_OPEN[value]
            while i < len(toks):
                if toks[i][0] == "punct" and toks[i][1] == value:
                    depth += 1
                elif toks[i][0] == "punct" and toks[i][1] == close:
                    depth -= 1
                    if depth == 0:
                        break
                i += 1
        if plus or not literal:
            parts.append(RUNTIME_WORD)
        elif parts:
            # 'gh auth %s' % x, 'gh auth {}'.format(x): placeholders are filled at run time.
            parts[-1] = re.sub(r"%[-#0 +]*\d*[sdrifx]|\{[^{}]*\}", RUNTIME_WORD, parts[-1])
        plus = False
        i += 1
    return "".join(parts) if parts else None, i


def _python_keyword(toks, i):
    """The tokenizer keeps '=' attached to adjacent words, but not strings."""
    kind, name, _ = toks[i]
    if kind != "word":
        return False
    if name.isidentifier() and i + 1 < len(toks) and toks[i + 1][0] == "word":
        return bool(re.match(r"=(?!=)", toks[i + 1][1]))
    return bool(re.match(r"\w+=(?!=)", name))


def _code_call(toks, i, *, python_process=False):
    """The command a call runs, its arguments starting at toks[i]: ("shell", text),
    ("argv", words), or None when the program is not a literal (a variable)."""
    if i < len(toks) and toks[i][0] == "word" and re.fullmatch(r"\w+=", toks[i][1]):
        i += 1  # args=[...]
    elif i + 1 < len(toks) and toks[i][0] == "word" and toks[i + 1][1] == "=":
        i += 2
    in_list = i < len(toks) and toks[i][:2] == ("punct", "[")
    if in_list:
        i += 1
    if i >= len(toks) or toks[i][0] != "str":
        return None
    program, i = _code_element(toks, i)
    if program is None or RUNTIME_WORD in program.split()[:1]:
        return None
    if not in_list and re.search(r"\s|[;&|<>$`]", program):
        return "shell", program
    # A method named run may take (program, *args). Preserve the full argv
    # unless every argument after the command is a Python keyword option.
    single_command = python_process and not in_list
    words, depth = [program], 1 if in_list else 0
    while i < len(toks):
        kind, value, _ = toks[i]
        if kind == "punct" and value == ",":
            i += 1
        elif kind == "punct" and value == "[" and not in_list and depth == 0:
            single_command = False
            depth, i = 1, i + 1
        elif kind == "punct" and value in (")", "]", "}", ";"):
            break
        else:
            single_command = single_command and _python_keyword(toks, i)
            word, i = _code_element(toks, i)
            if word is not None:
                words.append(word)
    if single_command:
        return "shell", program
    # os.execvp('gh', ['gh', 'auth', 'token']): the list repeats argv[0].
    if not in_list and len(words) > 1 and os.path.basename(words[1]) == os.path.basename(program):
        del words[1]
    return "argv", words


def _qx_bodies(text):
    """Bodies of %x{...} / qx{...} (any delimiter), as written.

    Also the word list a Perl exec name runs: system qw(gh auth token).
    """
    out = []
    for m in list(_QX_OPEN.finditer(text)) + [m for m in _QW_EXEC.finditer(text) if m.group(1) in EXEC_NAMES]:
        close = _QX_CLOSE.get(m.group(m.lastindex), m.group(m.lastindex))
        end = text.find(close, m.end())
        out.append(text[m.end():] if end < 0 else text[m.end():end])
    return out


class _InlineCode(str):
    """Inline code with the interpreter that runs it (for backtick meaning)."""
    lang = ""
    python = None  # (offset, program) of the program in this text, when Python gets it exactly so
    divisions = None  # offsets of the `/` that divide numbers in it, once asked


def _inline(code, cmd, program=None):
    """`program`: the part of `code` that Python gets exactly as it is here
    (plain_python.py decides), so it may be parsed. An option before it or an
    argument after it is not Python."""
    code = _InlineCode(code)
    code.lang = cmd
    if program and code.count(program) == 1:
        code.python = (code.find(program), str(program))
    return code


def _names_protected(ctx, program):
    """Does the program name a listed secret file, or a folder that holds a
    session folder (`.claude`)? Such a program keeps every refusal it had."""
    homes = {name.split("/")[1] for name in ctx.secrets.private_names.values() if name.startswith("~/")}
    folded = _canon(program)
    tokens = (token.rstrip(".,") for token in PATHLIKE.findall(program))
    return (any(_canon(home) in folded for home in homes)
            or any(token and ctx.secrets.name_mentioned(token) for token in tokens))


def _divides_numbers(ctx, code, start, token):
    """Is every `/` of the `token` at `start` a division between numbers?"""
    if getattr(code, "python", None) is None or "/" not in token:
        return False
    if code.divisions is None:
        offset, program = code.python
        found = () if _names_protected(ctx, program) else division_offsets(_unmark_braces(ctx, program))
        code.divisions = {offset + at for at in found}
    return all(start + k in code.divisions for k, char in enumerate(token) if char == "/")


def _import_context(text, start):
    """Is the name at `start` an import, not a call (import subprocess, const {exec} = ...)?"""
    before = text[:start]
    return bool(re.search(r"(?:^|[;\s])(?:import|from)[ \t][^;\n]*\Z", before)
                or re.search(r"\b(?:const|let|var|import)\s*\{[^}]*\Z", before))


def _code_exec_reason(ctx, text, cwds, depth):
    """Refusal for a command inline code runs, judged as the shell would run it.

    Each exec call's program and argv come from its literals, whatever the line
    breaks or distance: `run(['gh', 'auth', 'status',\\n '--show-token'])` is
    `gh auth status --show-token`, and `run(['grep', 'gh auth token', f])` is a
    grep. A non-literal argument is a run-time word. When code reaches an exec
    call without a literal program (a variable argv, getattr, an alias), every
    literal list or string in it is judged as a command it may run.
    """
    plain = _unmark_braces(ctx, text)
    toks = _code_tokens(plain)
    unparsed = bool(EXEC_MODULE_ALIAS.search(plain))
    lang = getattr(text, "lang", "")

    def run(call):
        kind, value = call
        if kind == "argv":
            import shlex
            value = shlex.join(value)
        return judge(ctx, value, cwds, depth + 1)

    # Ruby, Perl and PHP run backticks, %x{} and qx{} as shell; in JavaScript
    # a backtick is a template string. Unknown interpreter: judged as shell.
    # Python comments and strings can contain Markdown or examples of
    # other languages. Only actual process calls below supply shell text.
    python = _entry_family(lang) == "python"
    shell_texts = [] if python else _qx_bodies(plain)
    if not python and not re.match(r"(node|nodejs|bun|deno|ts-node|tsx)$", lang):
        shell_texts += [value for kind, value, start in toks
                        if kind == "str" and plain[start:start + 3].lstrip("rRbBuUfF")[:1] == "`"]
    for shell_text in shell_texts:
        reason = judge(ctx, shell_text, cwds, depth + 1)
        if reason:
            return reason

    for k, (kind, value, start) in enumerate(toks):
        if kind != "word":
            continue
        name = value.rsplit(".", 1)[-1]
        if name not in EXEC_NAMES and name != "subprocess":
            continue
        if _import_context(text, start):
            # from subprocess import run as r; const {execSync: e} = ...: the
            # name it is called by may differ, so judge every literal.
            unparsed = unparsed or name in EXEC_NAMES
            continue
        nxt = toks[k + 1] if k + 1 < len(toks) else None
        paren = nxt is not None and nxt[:2] == ("punct", "(")
        bare = nxt is not None and nxt[0] == "str"
        if name in EXEC_NAMES and (paren or bare):
            # system("gh", "auth"), and paren-less Ruby/Perl: system "gh", "auth", "token"
            process = python and name in ("run", "call", "check_call", "check_output", "Popen", "popen", "system")
            call = _code_call(toks, k + 2 if paren else k + 1, python_process=process)
            if call is None:
                unparsed = True
                continue
            reason = run(call)
            if reason:
                return reason
        else:
            unparsed = True
    if not unparsed:
        return None
    for k, (kind, value, start) in enumerate(toks):
        prev = toks[k - 1][1] if k else ""
        prev_exec = k and toks[k - 1][0] == "word" and prev.rsplit(".", 1)[-1] in EXEC_NAMES
        if kind == "str" and (k == 0 or prev in ("(", "[", "=", ";") or prev.endswith("=") or prev_exec):
            call = _code_call(toks, k - 1 if prev == "[" else k)
            reason = run(call) if call else None
            if reason:
                return reason
    return None


def code_mentions(ctx, text, cwds, depth=0):
    """Secret names, helpers or env dumps inside inline interpreter code."""
    s = ctx.secrets
    private = _private_code_reason(ctx, text, cwds)
    if private:
        return _CodeToken(private)
    # Whole program, never per line: `k=os.environ['KEY']; print(k)` splits the
    # read from the print. Passing os.environ on (env={**os.environ}) stays fine.
    found = ENV_ANY.search(text)
    if found:
        # Final rule (round 2): inline code may not touch the environment at
        # all. Aliases (`e=os.environ; print(e)`) and names built at run time
        # leave no name to match; a script file is the sanctioned place.
        return "an environment read (" + found.group(0) + ")"
    reason = _code_exec_reason(ctx, text, cwds, depth)
    if reason:
        return _CodeToken(reason)
    for match in PATHLIKE.finditer(text):
        token = match.group(0).rstrip(".,")
        if not token:
            continue
        if s.is_helper(token) and re.search(
                EXEC_CALL.pattern + r"[\s\S]*" + re.escape(token), text):
            return os.path.basename(token)
        paths = resolve(ctx, token, cwds) if ("/" in token or token.startswith("~")) else None
        if (paths and _first_protected_path(ctx, paths)
                and not _divides_numbers(ctx, text, match.start(), token)):
            return token
        if token.startswith("~/") and s.path_pattern_match(ctx.home + token[1:]):
            return token
        if s.name_mentioned(token) and re.search(OPEN_CALL.pattern + r"[^)]{0,160}" + re.escape(token), text):
            return token
    return None


def _heredoc_body(raw, delimiter, cmd=""):
    """The body of the heredoc `cmd` opens with `delimiter` in the raw command."""
    word = str(delimiter).strip("'\"\\")
    if not word:
        return ""
    lines = raw.split("\n")
    opener = re.compile(r"<<-?\s*['\"\\]?" + re.escape(word) + r"['\"]?")
    starts = [k for k, line in enumerate(lines) if opener.search(line)]
    own = [k for k in starts if cmd and re.search(r"(^|[\s/;&|(])" + re.escape(cmd) + r"\b", lines[k])]
    if not starts:
        return ""
    body = []
    for later in lines[(own or starts)[0] + 1:]:
        if later.strip() == word:
            break
        body.append(later)
    return "\n".join(body)


_CODE_LONG = frozenset(("--eval", "--print", "--command", "--exec", "--execute", "--expression"))


def _inline_mode(cmd, args):
    """Does argv carry inline code, in any spelling?

    `-c CODE`, clustered `-Ic`/`-sc`, attached `-cCODE`/`-e'CODE'`, `--eval=CODE`,
    perl `-ne`/`-E`, php `-r`, node `-p`, `-` (stdin), `deno eval`, `bun -e`.
    Over-detecting only means the argv text is scanned too; it never allows more.
    Python's options are few and known, so its entry point decides: `-E` is a
    flag and `python3 x.py -p demo` passes `-p` to the script, not code.
    """
    if _entry_family(cmd) == "python":
        return _entry_point(cmd, args)[0] in ("code", "stdin")
    for word in args:
        if not isinstance(word, str):
            continue
        if word == "-":
            return True
        if word.startswith("--"):
            if word.split("=", 1)[0] in _CODE_LONG:
                return True
            continue
        if re.match(r"-[A-Za-z]*[ceErp]", word):
            return True
    return cmd in ("deno", "bun") and "eval" in args


def _inline_code(ctx, args, redirects, cmd="", cwds=(), plain=None):
    """Code an interpreter runs from argv, a heredoc or a here-string.

    With inline mode on, the whole argv text is the code (attached and
    clustered spellings need no exact parse). A heredoc or here-string is code
    unless a positional argument names an existing script file.
    """
    codes = []
    if _inline_mode(cmd, args):
        codes.append(_inline(" ".join(a for a in args if isinstance(a, str)), cmd, plain and plain.program))
    positional = [a for a in args if isinstance(a, str) and not a.startswith("-")]
    script = any(os.path.isfile(p) for word in positional[:1] for p in (resolve(ctx, word, list(cwds)) or []))
    for op, target in redirects:
        op = op.lstrip("0123456789")
        if op in HEREDOC_OPS and not script:
            body = _heredoc_body(getattr(ctx, "raw", "") or "", target, cmd)
            codes.append(_inline(body, cmd, body if plain and plain.document == body + "\n" else None))
        elif op == "<<<" and not script:
            codes.append(_inline(str(target), cmd))
    return [code for code in codes if code]


_ASSIGN = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", re.S)
_DECLARERS = frozenset(("export", "local", "declare", "typeset", "readonly"))


def _bind(ctx, name, values):
    """Every value a variable may hold in this command; None = run time only."""
    if values is None or ctx.vars.get(name, []) is None:
        ctx.vars[name] = None
    else:
        ctx.vars[name] = list(dict.fromkeys(ctx.vars.get(name, []) + list(values)))


def _collect_vars(ctx, segments):
    for segment in segments:
        words = [t for t in segment if not isinstance(t, ctx.operator)]
        if not words or not all(isinstance(w, str) for w in words):
            continue
        if words[0] in ("for", "select") and len(words) >= 2:
            if len(words) >= 3 and words[2] == "in":
                _bind(ctx, words[1], words[3:])
            else:
                _bind(ctx, words[1], None)
            continue
        if words[0] in ("read", "mapfile", "readarray", "getopts"):
            for word in words[1:]:
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", word):
                    _bind(ctx, word, None)
            continue
        leading = True
        for k, word in enumerate(words):
            match = _ASSIGN.fullmatch(word)
            if match and (leading or words[0] in _DECLARERS):
                _bind(ctx, match.group(1), [match.group(2)])
            elif not (k == 0 and word in _DECLARERS) and not word.startswith("-"):
                leading = False


def _segments(ctx, tokens):
    """[(segment, operator that ends it)]; redirections stay inside."""
    out, current = [], []
    for token in tokens:
        if isinstance(token, ctx.operator) and not REDIRECT_RE.match(str(token)):
            out.append((current, str(token)))
            current = []
        else:
            current.append(token)
    out.append((current, ""))
    return [(segment, op) for segment, op in out if segment]


def judge(ctx, command, cwds, depth=0):
    """Refusal reason, or None when the command prints no secret."""
    if depth > 12:
        return REASON_DYNAMIC.format(word="nested shell")
    if depth == 0:
        ctx.vars = {}
        ctx.aliases, ctx.alias_dirs = set(), set()
        ctx.generated_docs.clear()
        ctx.sub_texts = {}
        # Word splitting follows IFS; once the command names it anywhere
        # (IFS=:, read IFS, export IFS), a split variable's words are unknown.
        ctx.ifs_changed = bool(re.search(r"\bIFS\b", command))
    outer_raw, ctx.raw = getattr(ctx, "raw", None), command
    outer_docs, ctx.heredocs = ctx.heredocs, defaultdict(deque)
    try:
        return _judge_command(ctx, command, cwds, depth)
    finally:
        ctx.raw = outer_raw
        ctx.heredocs = outer_docs


def _judge_command(ctx, command, cwds, depth):
    parser = ctx.parser
    docs = []
    active = parser._strip_heredoc_bodies(command, documents=docs)
    for delimiter, _, text in docs:
        ctx.heredocs[delimiter].append(text)
    tokens = parser._shell_tokens(active, _operator_origin=True, _quote_origin=True)
    if depth == 0:  # another program or shell may change the text of a nested command
        ctx.plain_python = plain_python(active, tokens, docs, ctx.operator, parser._tokens._SingleQuotedWord)
    reason, cwds = _judge_tokens(ctx, tokens, cwds, depth)
    if reason:
        return reason
    bodies = [body for body, *_ in parser._executable_subcommands(active)]
    try:
        # Extra views of the same substitutions (quoted ones stay one word in
        # the token stream); a scanner limit here loses no unquoted body.
        bodies += parser.dollar_paren_bodies(active)
        bodies += parser._backtick_bodies(parser.without_dollar_paren_bodies(active))
    except ValueError:
        pass
    for body in dict.fromkeys(bodies):
        reason = judge(ctx, body, cwds, depth + 1)
        if reason:
            return reason
    return None


def _collapse_substitutions(ctx, tokens):
    """One placeholder word per unquoted $(...) / `...`, plus each body's tokens.

    The tokenizer breaks `PATH=/a:$(dirname x) bun` at the parentheses; joined
    back, the outer command keeps its shape and the body is judged on its own.
    """
    out, bodies, i = [], [], 0
    while i < len(tokens):
        token = tokens[i]
        opens = (not isinstance(token, ctx.operator) and isinstance(token, str) and token.endswith(("$", "`"))
                 and i + 1 < len(tokens) and isinstance(tokens[i + 1], ctx.operator) and str(tokens[i + 1]) == "(")
        if not opens:
            out.append(token)
            i += 1
            continue
        depth, j = 0, i + 1
        while j < len(tokens):
            if isinstance(tokens[j], ctx.operator):
                text = str(tokens[j])
                if text == "(":
                    depth += 1
                elif text.startswith(")"):
                    depth -= 1
                if depth == 0:
                    break
            j += 1
        bodies.append(tokens[i + 2:j])
        # Each placeholder keeps its body's text, so a path built from an
        # allowed file is still known when the word is used.
        word = str(token) + f"(SUB{len(ctx.sub_texts)})"
        ctx.sub_texts[word[len(str(token)):]] = " ".join(str(t) for t in tokens[i + 2:j])
        close = str(tokens[j]) if j < len(tokens) else ")"
        if close.endswith("+") and j + 1 < len(tokens) and not isinstance(tokens[j + 1], ctx.operator):
            word += str(tokens[j + 1])
            j += 1
        out.append(word)
        i = j + 1
    return out, bodies


def _judge_tokens(ctx, tokens, cwds, depth):
    if depth > 12:
        return REASON_DYNAMIC.format(word="nested shell"), cwds
    tokens, bodies = _collapse_substitutions(ctx, tokens)
    pairs = _segments(ctx, tokens)
    _collect_vars(ctx, [segment for segment, _ in pairs])
    for body in bodies:
        reason, _ = _judge_tokens(ctx, body, cwds, depth + 1)
        if reason:
            return reason, cwds
    codes = []
    previous_documents = []
    for index, (segment, op) in enumerate(pairs):
        documents = []
        piped = op == "|" or (index > 0 and pairs[index - 1][1] == "|")
        reason, cwds, inline = _judge_segment(ctx, segment, cwds, depth,
                                              captured_documents=documents, piped=piped)
        if inline:
            codes.extend(inline)
        if reason:
            return reason, cwds
        if index and pairs[index - 1][1] == "|":
            reason = _judge_piped_code(ctx, pairs[index - 1][0], segment, cwds, depth, previous_documents)
            if reason:
                return reason, cwds
        previous_documents = documents
    for code in codes:
        # Inline code (-c, -e, heredoc and here-string bodies) is judged by what it names.
        found = code_mentions(ctx, code, cwds, depth)
        if found:
            return _code_reason("interpreter", found), cwds
    return None, cwds


def _judge_shell_code(ctx, cmd, args, redirects, cwds, depth):
    """Shell text a shell, `eval` or `source` runs is judged as shell.

    `bash <<'EOF' ... EOF`, `sh <<< printenv`, `eval printenv`, `zsh -c CODE`
    behind a wrapper the shared parser doesn't know (`busybox sh -c`), and
    `source /dev/stdin <<EOF`. `source <(...)`/`. <(...)` run a process
    substitution's output, which only exists at run time: refused.
    """
    raw = getattr(ctx, "raw", "") or ""
    if cmd == "ssh":
        for runner in _ssh_stdin_runners(ctx, args):
            for op, target in redirects:
                if op.lstrip("0123456789") in HEREDOC_OPS:
                    text = _heredoc_body(raw, target, cmd)
                    reason = _judge_program_text(ctx, text, runner, cwds, depth)
                    if reason:
                        return reason
        return None
    if cmd == "eval":
        text = " ".join(a for a in args if isinstance(a, str))
        return judge(ctx, text, cwds, depth + 1) if text else None
    if cmd not in SHELLS and cmd not in ("source", "."):
        return None
    if cmd in ("source", "."):
        if any(isinstance(t, ctx.operator) or t == "" for op, t in redirects if op.lstrip("0123456789") == "<") or (
                args and isinstance(args[0], str) and args[0].startswith("/dev/fd/")):
            return REASON_DYNAMIC.format(word=cmd + " <(...)")
    for k, word in enumerate(args):
        if (cmd in SHELLS and isinstance(word, str) and re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", word)
                and k + 1 < len(args) and isinstance(args[k + 1], str)):
            reason = judge(ctx, args[k + 1], cwds, depth + 1)
            if reason:
                return reason
    positional = [a for a in args if isinstance(a, str) and not a.startswith("-")]
    reads_stdin = (cmd in SHELLS and not positional) or (
        cmd in ("source", ".") and positional[:1] in (["/dev/stdin"], ["-"]))
    if not reads_stdin:
        return None
    for op, target in redirects:
        op = op.lstrip("0123456789")
        if op in HEREDOC_OPS:
            reason = judge(ctx, _heredoc_body(raw, target, cmd), cwds, depth + 1)
        elif op == "<<<":
            reason = judge(ctx, str(target), cwds, depth + 1)
        else:
            continue
        if reason:
            return reason
    return None


def _split_segment(ctx, segment):
    """(cmd, args, redirects) of a segment's real command, or None."""
    words, redirects, i = [], [], 0
    while i < len(segment):
        token = segment[i]
        if isinstance(token, ctx.operator):
            redirects.append((str(token), segment[i + 1] if i + 1 < len(segment) else ""))
            i += 2
            continue
        words.append(token)
        i += 1
    if not words or not all(isinstance(w, str) for w in words):
        return None
    positions = ctx.parser._command_position_flags(words)
    starts = [k for k, flag in enumerate(positions) if flag]
    ci, _ = _unwrap(words, starts[0] if starts else 0)
    if ci is None:
        return None
    return os.path.basename(words[ci]).lstrip("\\"), words[ci + 1:], redirects


def _judge_piped_code(ctx, producer, consumer, cwds, depth, documents):
    """Code piped on stdin into an interpreter or shell is inline code.

    `echo 'puts $env(K)' | tclsh`, `printf 'env' | sh`, `cat <<EOF ... EOF | node`.
    Literal echo/printf/heredoc text is judged; a variable or substitution in
    it means the code only exists at run time, so it is refused. Output of
    another command (`cat tool.py | python3`) is treated like a script file.
    """
    split = _split_segment(ctx, consumer)
    if split is None:
        return None
    cmd, args, redirects = split
    shell = cmd in SHELLS
    if not (cmd == "tee" or shell or INTERPRETER_RE.fullmatch(cmd)):
        return None
    made = _split_segment(ctx, producer)
    if made is None:
        return None
    pcmd, pargs, predirects = made
    if cmd == "tee":
        if documents and pcmd == "cat" and not pargs and not any(op.startswith(">") for op, _ in predirects):
            _record_tee(ctx, args, documents, cwds)
        elif pcmd in ("printf", "echo") and not any(op in _STDOUT_WRITES for op, _ in predirects):
            _record_tee(ctx, args, [_printer_output(ctx, pcmd, pargs)], cwds)
        return None
    if pcmd == "cat" and ctx.generated_docs and (pargs or _stdin_files(predirects)):
        if _program_entry(cmd, args)[0] != "stdin" or _stdin_files(redirects):
            return None
        inputs = [a for a in pargs if not a.startswith("-")] + _stdin_files(predirects)
        return _judge_generated(ctx, inputs, cmd, cwds, depth)
    if shell and any(a.startswith("-") and "c" in a[1:] and not a.startswith("--") for a in args):
        return None  # sh -c CODE: stdin is data
    if not shell and _inline_mode(cmd, args):
        return None  # inline code is scanned already
    positional = [a for a in args if not a.startswith("-")]
    if positional and positional[0] != "-":
        return None  # a script file reads stdin as data
    if pcmd in ("echo", "printf", "print"):
        words = [a for a in pargs if not (pcmd == "echo" and re.fullmatch(r"-[neE]+", a))]
        if any(_expand_vars(ctx, w, cwds) is None or "`" in w for w in words):
            return REASON_DYNAMIC.format(word="code piped into " + cmd)
        text = " ".join(words)
    elif pcmd == "cat" and not pargs and any(op.lstrip("0123456789") in HEREDOC_OPS for op, _ in predirects):
        target = next(t for op, t in predirects if op.lstrip("0123456789") in HEREDOC_OPS)
        text = _heredoc_body(getattr(ctx, "raw", "") or "", target, "cat")
    else:
        return None
    if shell:
        return judge(ctx, text, cwds, depth + 1)
    found = code_mentions(ctx, _inline(text, cmd), cwds, depth)
    return _code_reason(cmd, found) if found else None


def _program_entry(cmd, args):
    if _entry_family(cmd):
        return _entry_point(cmd, args, default="stdin")
    if cmd in SHELLS:
        options = iter(args)
        stdin = False
        for word in options:
            if word == "--":
                return ("stdin", None) if stdin else _first_program_word(options)
            if not isinstance(word, str) or not word.startswith(("-", "+")) or word == "-":
                return ("stdin", None) if stdin else _first_program_word([word])
            if re.fullmatch(r"-[A-Za-z]+", word):
                if "c" in word:
                    return "code", None
                stdin |= "s" in word
            if word in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file"):
                next(options, None)
        return "stdin", None
    elif cmd not in ("source", ".") and _inline_mode(cmd, args):
        return ("stdin", None) if args[:1] == ["-"] else ("code", None)
    return _first_program_word(w for w in args if not isinstance(w, str) or w == "-" or not w.startswith("-"))


def _first_program_word(words):
    word = next(iter(words), "-")
    return ("stdin", None) if word == "-" else ("script", word) if isinstance(word, str) else (None, None)


def _stdin_files(redirects):
    return [target for op, target in redirects if op in ("<", "0<", "<>", "0<>")]


def _ordinary_output_file(path):
    if STDOUT_TARGETS.fullmatch(path) or STDOUT_TARGETS.fullmatch(os.path.realpath(path)):
        return False
    try:
        return stat.S_ISREG(os.stat(path).st_mode)
    except FileNotFoundError:
        return True  # an ordinary redirection can create the file
    except OSError:
        return False


def _printer_output(ctx, cmd, args):
    """Render known printer text, keeping shell expansions for the program judge.

    Like unquoted heredocs, this is a source view rather than a shell run.
    The outer command judge independently checks executable substitutions.
    """
    if any(not isinstance(a, str) for a in args):
        return None
    args = [_unmark_braces(ctx, a) for a in args]
    if cmd == "echo":
        if (args and args[0].startswith("-")) or any("\\" in a for a in args):
            return None
        return " ".join(args) + "\n"
    if args[:1] == ["--"]:
        args = args[1:]
    if not args or args[0].startswith("-"):
        return None
    fmt, *values = args
    parts = _PRINTF_PART.findall(fmt)
    if "".join(parts) != fmt:
        return None
    count = parts.count("%s")
    repeats = max(1, (len(values) + count - 1) // count) if count else 1
    if len(fmt) * repeats + sum(map(len, values)) > 32768:
        return None
    words = iter(values)
    escapes = {"%%": "%", r"\n": "\n", r"\t": "\t", r"\r": "\r", r"\\": "\\"}
    return "".join(next(words, "") if part == "%s" else escapes.get(part, part)
                   for _ in range(repeats) for part in parts)


def _record_tee(ctx, args, documents, cwds):
    flags, _, targets = _argv(args, frozenset())
    append = bool(flags & {"-a", "--append"})
    for target in targets:
        for path in resolve(ctx, target, cwds) or []:
            ctx.generated_docs[os.path.realpath(path)].extend((append, text) for text in documents)


def _generated_programs(cmd, raw, args, redirects):
    if cmd not in SHELLS and cmd not in ("source", ".") and not INTERPRETER_RE.fullmatch(cmd):
        return ([raw], None) if "/" in raw else ([], None)
    kind, word = _program_entry(cmd, args)
    if kind == "stdin" or (kind == "script" and word in ("/dev/stdin", "/dev/fd/0")):
        return _stdin_files(redirects), cmd
    if kind == "script":
        return [word], cmd
    if kind == "module":
        return _module_files(word), cmd
    return [], cmd


_SSH_OPTION_VALUES = frozenset("BbcDEeFIiJLlmOoPpQRSWw")


def _ssh_stdin_runners(ctx, args):
    """Identify the remote programs that can execute the incoming stdin."""
    options, host, i = True, False, 0
    while i < len(args):
        word = args[i]
        if not isinstance(word, str):
            return
        i += 1
        if options and word == "--":
            options = False
        elif options and word.startswith("-"):
            for j, flag in enumerate(word[1:], 1):
                if flag in _SSH_OPTION_VALUES:
                    if j == len(word) - 1:
                        i += 1
                    break
        elif not host:
            host = True
        else:
            remote = " ".join(a for a in args[i - 1:] if isinstance(a, str))
            if not remote:
                yield "sh"
                return
            tokens = ctx.parser._shell_tokens(remote, _operator_origin=True)
            for segment, _ in _segments(ctx, tokens):
                split = _split_segment(ctx, segment)
                if split is None:
                    continue
                runner, argv, redirects = split
                if runner not in SHELLS and not INTERPRETER_RE.fullmatch(runner):
                    continue
                if any(op.startswith("<") or op.startswith("0<") for op, _ in redirects):
                    continue
                entry = _program_entry(runner, argv)
                if entry[0] == "stdin" or entry in (("script", "/dev/stdin"), ("script", "/dev/fd/0")):
                    yield runner
            return
    if host:
        yield "sh"


_SHEBANG = re.compile(r"^#![ \t]*(?:\S*/env[ \t]+(?:-S[ \t]+)?)?([^\s]+)")


def _judge_program_text(ctx, text, runner, cwds, depth):
    if runner in SHELLS or runner in ("source", "."):
        return judge(ctx, text, cwds, depth + 1)
    found = code_mentions(ctx, _inline(text, runner), cwds, depth)
    return _code_reason(runner, found) if found else None


def _judge_generated(ctx, words, cmd, cwds, depth):
    for word in words:
        for path in resolve(ctx, word, cwds) or []:
            docs = ctx.generated_docs.get(os.path.realpath(path), ())
            texts, combined = [], ""
            for append, text in docs:
                if text is None:
                    # An unmodeled write breaks adjacency between known writes.
                    combined = ""
                    continue
                combined = combined + text if append else text
                texts.extend((text, combined))
            # Judge each write and the resulting contents after each append.
            # A later overwrite does not erase the earlier checks.
            for text in dict.fromkeys(texts):
                shebang = _SHEBANG.match(text)
                runner = cmd or (os.path.basename(shebang[1]) if shebang else "sh")
                reason = _judge_program_text(ctx, text, runner, cwds, depth)
                if reason:
                    return reason
    return None


def _judge_segment(ctx, segment, cwds, depth, runtime_operand=False, captured_documents=None, piped=False):
    parser = ctx.parser
    words, redirects = [], []
    i = 0
    while i < len(segment):
        token = segment[i]
        if isinstance(token, ctx.operator):
            target = segment[i + 1] if i + 1 < len(segment) else ""
            redirects.append((str(token), target))
            i += 2
            continue
        words.append(token)
        i += 1
    documents = []
    for op, target in redirects:
        if op.lstrip("0123456789") in HEREDOC_OPS and ctx.heredocs.get(target):
            documents.append(ctx.heredocs[target].popleft())
    if captured_documents is not None:
        captured_documents.extend(documents)
    if not words:
        # Commandless input: `$(< file)` substitutes the file's content, and
        # zsh runs a bare `< file` through its pager. Output-only redirects
        # (`> file`) read nothing and stay allowed, except in a session folder,
        # where a write or truncation is off limits too.
        reason = _private_redirect_reason(ctx, redirects, cwds)
        if reason:
            return reason, cwds, False
        for op, target in redirects:
            if op.lstrip("0123456789") in ("<", "<>") and not target.lstrip("-").isdigit():
                paths = resolve(ctx, target, cwds)
                if paths is None:
                    return REASON_DYNAMIC.format(word="< " + target), cwds, False
                hit = _first_protected_path(ctx, paths, assume_exists=True)
                if hit:
                    return REASON_FILE.format(path=hit), cwds, False
        return None, cwds, False
    positions = parser._command_position_flags(words)
    # The shared parser flags the first command word; walk wrappers it does
    # not know (timeout 5, watch -n 1) ourselves.
    starts = [k for k, flag in enumerate(positions) if flag]
    marks = []
    ci, dynamic = _unwrap(words, starts[0] if starts else 0, marks)
    outer_marks = getattr(ctx, "runtime_marks", ())
    ctx.runtime_marks = tuple(outer_marks) + tuple(marks)
    try:
        return _judge_command_words(ctx, words, redirects, positions, ci, dynamic or runtime_operand,
                                    cwds, depth, documents, piped)
    finally:
        ctx.runtime_marks = outer_marks


def _judge_command_words(ctx, words, redirects, positions, ci, dynamic, cwds, depth, documents, piped):
    parser = ctx.parser
    for body, *_ in parser._shell_command_payloads(words, positions, [0] * len(words)):
        reason = judge(ctx, body, cwds, depth + 1)
        if reason:
            return reason, cwds, False
    if ci is None:
        return None, cwds, False
    raw = words[ci]
    cmd = os.path.basename(raw).lstrip("\\") if isinstance(raw, str) else ""
    args = words[ci + 1:]
    if dynamic:
        args = args + [DYNAMIC]
    is_interp = bool(INTERPRETER_RE.fullmatch(cmd))
    # The same token object, so an equal word elsewhere in the command never counts.
    plain = ctx.plain_python if ctx.plain_python and ctx.plain_python.word is raw else None
    interpreter = _inline_code(ctx, args, redirects, cmd, cwds, plain) if is_interp else []

    reason = _derived_reason(ctx, cmd, raw, args, redirects) or _private_reason(ctx, cmd, raw, args, redirects, cwds)
    if reason:
        return reason, cwds, interpreter
    if ctx.generated_docs:
        operands, runner = _generated_programs(cmd, raw, args, redirects)
        reason = _judge_generated(ctx, operands, runner, cwds, depth)
        if reason:
            return reason, cwds, interpreter
    if cmd == "cat" and not args and documents:
        for op, target in redirects:
            if op in _STDOUT_WRITES:
                for path in resolve(ctx, target, cwds) or []:
                    ctx.generated_docs[os.path.realpath(path)].extend(
                        (op.endswith(">>"), text) for text in documents)
    if cmd == "tee" and documents:
        _record_tee(ctx, args, documents, cwds)
    if not ctx.secrets.private_exempt and ctx.secrets.private_dirs:
        for script in _named_script_texts(ctx, cmd, args, cwds, plain):
            reason = _private_code_reason(ctx, script, cwds)
            if reason:
                return reason, cwds, interpreter

    for op, target in redirects:
        if op.lstrip("0123456789") in ("<", "<>", "<&") and not target.lstrip("-").isdigit():
            paths = resolve(ctx, target, cwds)
            if cmd in SAFE_STDIN:
                continue
            if paths is None:
                return REASON_DYNAMIC.format(word="< " + target), cwds, interpreter
            hit = _first_protected_path(ctx, paths, assume_exists=True)
            if hit:
                return REASON_FILE.format(path=hit), cwds, interpreter
        if op.lstrip("0123456789") == "<<<":
            var = _protected_var_name(ctx, [target])
            if var:
                return REASON_ENV.format(what=var), cwds, interpreter

    # The sanctioned masked reader: exactly `python3 <its real path> <files>`.
    # Any interpreter option (-X, -c, -m, -W, -I...) or other argv shape is not
    # exempt: `python3 -X <reader> -c CODE` never runs the reader.
    if (is_interp and cmd.startswith("python") and args and isinstance(args[0], str)
            and not args[0].startswith("-") and _is_masked_reader(ctx, args[0], cwds)):
        return None, cwds, False

    reason = _refused_command_reason(ctx, cmd, raw, args, cwds, is_interp)
    if reason:
        return reason, cwds, interpreter

    reason = _judge_shell_code(ctx, cmd, args, redirects, cwds, depth)
    if reason:
        return reason, cwds, interpreter

    if cmd in ("cd", "pushd", "popd"):
        free = _free_words(args, ())
        target = free[0] if free and cmd != "popd" else (None if cmd == "popd" else ctx.home)
        paths = resolve(ctx, target, cwds) if target is not None else None
        added = paths if paths else [None]
        return None, list(dict.fromkeys(cwds + added)), False

    if cmd in ("echo", "printf", "print"):
        outputs = [
            (op, resolve(ctx, target, cwds)
             if op in _STDOUT_WRITES and target and not isinstance(target, ctx.operator) else None)
            for op, target in redirects
        ]
        text = _printer_output(ctx, cmd, args) if cmd in ("printf", "echo") and outputs else None
        recorded = not outputs or (text is not None and all(
            paths and all(_ordinary_output_file(path) for path in paths) for _, paths in outputs))
        literal = parser._tokens._SingleQuotedWord
        plain = (depth == 0 and ci == 0 and raw in ("printf", "echo") and not dynamic and not piped
                 and not (cmd == "printf" and args[:1] == ["-v"]) and recorded)
        var = _protected_var_name(ctx, [a for a in args if not (plain and isinstance(a, literal))])
        if var:
            return REASON_ENV.format(what=var), cwds, False
        if cmd in ("printf", "echo") and outputs:
            for op, paths in outputs:
                for path in paths or []:
                    ctx.generated_docs[os.path.realpath(path)].append((op.endswith(">>"), text))
        return None, cwds, False
    if cmd == "find" or cmd == "fd":
        return _judge_find(ctx, cmd, args, cwds, depth), cwds, False
    if cmd in SAFE:
        return None, cwds, False
    if cmd in COPIERS:
        return _judge_copy(ctx, cmd, args, cwds), cwds, False
    if cmd == "dd":
        source = next((a[3:] for a in args if isinstance(a, str) and a.startswith("if=")), None)
        dest = next((a[3:] for a in args if isinstance(a, str) and a.startswith("of=")), None)
        paths = resolve(ctx, source, cwds) if source else []
        if paths is None and (dest is None or STDOUT_TARGETS.match(dest)):
            return REASON_DYNAMIC.format(word="if=" + source), cwds, False
        hit = _first_protected_path(ctx, paths or [])
        if hit and (dest is None or STDOUT_TARGETS.match(dest) or not _covered(ctx, (resolve(ctx, dest, cwds) or [dest])[0])):
            return REASON_COPY.format(path=hit), cwds, False
        return None, cwds, False
    if cmd == "git":
        return _judge_git(ctx, args, cwds), cwds, False
    spec = PRINTERS.get(cmd)
    if cmd in AWK_FAMILY or cmd in JQ_FAMILY:
        pattern = ENV_ANY if cmd in AWK_FAMILY else JQ_ENV
        for word in args:
            found = pattern.search(word) if isinstance(word, str) else None
            if found:
                return REASON_CODE.format(lang=cmd, what="an environment read (" + found.group(0).strip() + ")"), cwds, False
    if spec is not None:
        var = _protected_var_name(ctx, args)
        if var:
            return REASON_ENV.format(what=var), cwds, False
        files, quiet, recursive = _printer_inputs(ctx, cmd, spec, args)
        if quiet:
            return None, cwds, False
        if recursive and not [f for f in files if f is not DYNAMIC]:
            for cwd in cwds:
                if cwd is None:
                    return REASON_DYNAMIC.format(word="current folder"), cwds, False
                if _search_hits_root(ctx, cwd):
                    return REASON_SEARCH.format(path=cwd), cwds, False
        for word in files:
            paths = resolve(ctx, word, cwds)
            if paths is None:
                return REASON_DYNAMIC.format(word="xargs/find input" if word is DYNAMIC else word), cwds, False
            hit = _first_protected_path(ctx, paths, assume_exists=True)
            if hit:
                return REASON_FILE.format(path=hit), cwds, False
            if recursive:
                for path in paths:
                    if _search_hits_root(ctx, path) and not (
                            depth == 0 and cmd == "rg" and _PLAIN_RG_SEARCH.fullmatch(ctx.raw)
                            and _plain_search_is_clear(ctx, path)):
                        return REASON_SEARCH.format(path=path), cwds, False
        return None, cwds, False
    # Unknown command or interpreter: refuse only a resolved secret operand.
    for word in args:
        if word is DYNAMIC or not isinstance(word, str):
            continue
        candidates = [word]
        if word.startswith("-") and "=" in word:
            candidates.append(word.split("=", 1)[1])
        if "=@" in word:
            candidates.append(word.split("=@", 1)[1])
        if word.startswith("@"):
            candidates.append(word[1:])
        if word.startswith("file://"):
            candidates.append(word[len("file://"):])
        for candidate in candidates:
            hit = _first_protected_path(ctx, resolve(ctx, candidate, cwds) or [])
            if hit:
                return REASON_FILE.format(path=hit), cwds, interpreter
    return None, cwds, interpreter


def _is_masked_reader(ctx, word, cwds):
    if not isinstance(word, str):
        return False
    from secret_paths import MASKED_READER
    paths = resolve(ctx, word, cwds)
    try:
        target = os.path.realpath(MASKED_READER)
        return bool(paths) and all(os.path.realpath(p) == target for p in paths)
    except OSError:
        return False


# Token printers: CLI subcommands whose stdout is a stored credential. Options
# that take a value, per CLI, so the subcommand words are found.
GH_VALUES = frozenset(("-h", "--hostname", "-u", "--user", "--jq", "--json", "--template", "-q"))
AWS_VALUES = frozenset(("--profile", "--region", "--output", "--endpoint-url", "--query", "--color", "--ca-bundle",
                        "--cli-read-timeout", "--cli-connect-timeout", "--cli-binary-format", "--sso-session",
                        "--services", "--format"))
VERCEL_VALUES = frozenset(("--environment", "--git-branch", "--cwd", "-Q", "--global-config", "-A",
                           "--local-config", "-S", "--scope", "-t", "--token"))
# Package runners: `npx vercel ...`, `pnpm dlx vercel ...`, `bun x vercel ...`.
RUNNERS = frozenset(("npx", "bunx", "pnpx"))
RUNNER_SUBS = {"pnpm": ("dlx", "exec"), "yarn": ("dlx", "exec"), "bun": ("x",), "npm": ("exec", "x")}
RUNNER_VALUES = frozenset(("-p", "--package", "--registry", "--cache"))
DEVICE_STDOUT = re.compile(r"^/dev/(stdout|stderr|tty|fd/\d+)$|^/proc/(self|\d+)/fd/\d+$")


def _glob_word(word, cwds):
    """A word after pathname expansion: its matches, itself when none, DYNAMIC when unknowable."""
    if not re.search(r"[*?\[]", word):
        return [word]
    found = None
    for base in ([""] if word.startswith("/") else cwds):
        if base is None:
            return [DYNAMIC]
        # No glob(root_dir=): the hook also runs on Python 3.9 (macOS /usr/bin/python3).
        prefix = os.path.join(base, "") if base else ""
        matches = sorted(m[len(prefix):] for m in glob.glob(glob.escape(prefix) + word))
        if len(matches) > 64 or (found is not None and matches != found):
            return [DYNAMIC]
        found = matches
    return found or [word]


def _literal_words(ctx, args, cwds):
    """argv as the shell would pass it, where knowable; DYNAMIC where it only exists at run time.

    The parser drops quotes, so quoting is assumed absent (fail-closed): a
    variable's value is split on whitespace (DYNAMIC once the command sets IFS) and globbed, a literal word is
    brace-expanded and globbed. A word xargs/find fill in, a backtick, an
    unset or many-valued variable, or a {a..z} sequence is DYNAMIC.
    """
    marks = getattr(ctx, "runtime_marks", ())
    out = []
    for word in args:
        plain = _unmark_braces(ctx, word) if isinstance(word, str) else word
        if (word is DYNAMIC or not isinstance(word, str) or "`" in word or RUNTIME_WORD in word
                or any(mark.search(plain) for mark in marks)
                or re.search(r"\{[^{}]*\.\.[^{}]*\}", word)):
            out.append(DYNAMIC)
            continue
        if "$" in word:
            values = _expand_vars(ctx, plain, cwds)
            if values is None or len(values) != 1 or getattr(ctx, "ifs_changed", False):
                out.append(DYNAMIC)
                continue
            pieces = values[0].split()
        else:
            # The parser marks quoted braces, so only real (unquoted) ones expand.
            pieces = _brace_expand(word)
            if pieces is None:
                out.append(DYNAMIC)
                continue
            pieces = [_unmark_braces(ctx, piece) for piece in pieces if piece or len(pieces) == 1]
        for piece in pieces:
            out.extend(_glob_word(piece, cwds))
    return out


def _unmark_braces(ctx, word):
    """A token with the parser's quoted-brace markers turned back into braces."""
    left = getattr(ctx.parser, "_QUOTED_LBRACE", "\ue000")
    right = getattr(ctx.parser, "_QUOTED_RBRACE", "\ue001")
    return word.replace(left, "{").replace(right, "}")


def _cli_readings(words, values, slots=3, first=None, limit=4096):
    """Every reading of a CLI argv's first `slots` positionals, as indexes into words (-1: run time).

    An option we don't know might take the next word as its value (AWS CLI
    takes unambiguous prefixes, so `--prof dev` is `--profile dev`), so both
    readings are kept. A run-time word may stand for any number of words, so
    every slot from it on is a run-time word. A reading whose first positional
    is a literal outside `first` (canonical words) stops there: no later word
    can make it a printer. Over `limit` states it fails closed (all run time).
    """
    readings, seen, stack = set(), set(), [(0, (), True)]
    while stack:
        state = stack.pop()
        if state in seen:
            continue
        seen.add(state)
        if len(seen) > limit:
            return {(-1,) * slots}
        i, got, options = state
        if len(got) >= slots or i >= len(words):
            readings.add(got)
            continue
        word = words[i]
        if word is DYNAMIC:
            readings.add((got + (-1,) * slots)[:slots])
        elif options and word == "--":
            stack.append((i + 1, got, False))
        elif options and word.startswith("-") and word != "-":
            nxt = words[i + 1] if i + 1 < len(words) else None
            if "=" not in word and word in values:
                stack.append((i + 2, got, True))
            else:
                stack.append((i + 1, got, True))
                if "=" not in word and (nxt is DYNAMIC or (isinstance(nxt, str) and not nxt.startswith("-"))):
                    stack.append((i + 2, got, True))
        elif not got and first is not None and _canon(word) not in first:
            readings.add((i,))
        else:
            stack.append((i + 1, got + (i,), options))
    return readings


def _cli_positionals(words, values, first=None):
    """Each reading's positional words (DYNAMIC for run-time slots)."""
    return [[DYNAMIC if k < 0 else words[k] for k in reading]
            for reading in _cli_readings(words, values, first=first)]


def _runner_targets(name, words):
    """[(command, its argv)] a package runner may run; [] when it is no runner."""
    if name in RUNNER_SUBS:
        slots, first = 2, 1
    elif name in RUNNERS:
        slots, first = 1, 0
    else:
        return []
    out = []
    for reading in _cli_readings(words, RUNNER_VALUES, slots, RUNNER_SUBS.get(name)):
        if len(reading) <= first:
            continue
        if first and reading[0] >= 0 and _canon(words[reading[0]]) not in RUNNER_SUBS[name]:
            continue  # pnpm install, not pnpm dlx
        k = reading[first]
        if k < 0:
            out.append((DYNAMIC, [DYNAMIC]))
            continue
        package = re.sub(r"(?<=.)@[^/]*$", "", words[k])
        out.append((os.path.basename(package), words[k + 1:]))
    return out


TOKEN_CLIS = frozenset(("gh", "aws", "vercel", "vc"))
GH_SHORT_VALUES = frozenset(v[1] for v in GH_VALUES if len(v) == 2)
FALSE_WORDS = frozenset(("false", "f", "0"))


def _token_printer_reason(ctx, cmd, args, cwds, literal=False):
    """Refusal reason when argv runs a CLI subcommand that prints a stored token.

    Fail-closed where the decisive word (subcommand, flag, key, output file)
    only exists at run time: xargs input, $(...), an unset variable.
    """
    name = _canon(cmd)
    if name not in TOKEN_CLIS and name not in RUNNERS and name not in RUNNER_SUBS:
        return None
    words = list(args) if literal else _literal_words(ctx, args, cwds)
    for run_cmd, run_args in _runner_targets(name, words):
        if run_cmd is not DYNAMIC and _canon(run_cmd) in TOKEN_CLIS:
            reason = _token_printer_reason(ctx, run_cmd, run_args, cwds, literal=True)
            if reason:
                return reason
    if name not in TOKEN_CLIS:
        return None

    def fold(word):
        return DYNAMIC if word is DYNAMIC else _canon(word)

    def shown(free, n):
        return " ".join("<run-time word>" if w is DYNAMIC else w for w in [cmd] + free[:n])

    if name == "gh":
        for free in _cli_positionals(words, GH_VALUES, {"auth"}):
            folded = [fold(w) for w in free]
            if len(folded) < 2 or folded[0] not in ("auth", DYNAMIC):
                continue
            if folded[1] in ("token", DYNAMIC):
                return REASON_TOKEN.format(what=shown(free, 2), family="GitHub CLI")
            if folded[1] == "status":
                flag = _gh_show_token(words)
                if flag:
                    return REASON_TOKEN.format(what=shown(free, 2) + " " + flag, family="GitHub CLI")
        return None
    if name == "aws":
        for free in _cli_positionals(words, AWS_VALUES, {"configure"}):
            folded = [fold(w) for w in free]
            if len(folded) < 2 or folded[0] not in ("configure", DYNAMIC):
                continue
            if folded[1] in ("export-credentials", DYNAMIC):
                return REASON_TOKEN.format(what=shown(free, 2), family="AWS CLI")
            if folded[1] == "get":
                for key in free[2:]:
                    if key is DYNAMIC or ctx.secrets.secret_var_re.search(key):
                        shown_key = "<run-time word>" if key is DYNAMIC else key
                        return REASON_TOKEN.format(what=shown(free, 2) + " " + shown_key, family="AWS CLI")
        return None
    for free in _cli_positionals(words, VERCEL_VALUES, {"env"}):
        folded = [fold(w) for w in free]
        if len(folded) < 2 or folded[0] not in ("env", DYNAMIC) or folded[1] not in ("pull", DYNAMIC):
            continue
        targets = free[2:3] if folded[1] == "pull" else [DYNAMIC]
        for target in targets:
            paths = [] if target is DYNAMIC else (resolve(ctx, target, cwds) or [])
            if (target is DYNAMIC or STDOUT_TARGETS.match(target)
                    or any(DEVICE_STDOUT.match(p) for p in paths)):
                return REASON_TOKEN.format(what=shown(free, 3), family="Vercel CLI")
    return None


def _gh_show_token(words):
    """The flag that makes `gh auth status` print the token, or None.

    -t / --show-token, in a cluster (-at), unless set false (--show-token=false,
    -t=false). -h takes a value (`-ht` is host "t"). A run-time word that is
    not an option's value could be -t.
    """
    i = 0
    while i < len(words):
        word = words[i]
        if word is DYNAMIC:
            return "<run-time option>"
        if word == "--":
            return None
        if word.startswith("--"):
            opt, eq, value = word.partition("=")
            if opt in GH_VALUES and not eq:
                i += 1
            elif opt == "--show-token" and not (eq and value.lower() in FALSE_WORDS):
                return word
        elif word.startswith("-") and word != "-":
            for k, char in enumerate(word[1:], 1):
                if char in GH_SHORT_VALUES:
                    if k == len(word) - 1:
                        i += 1
                    break
                if char == "t":
                    rest = word[k + 1:]
                    if not (rest.startswith("=") and rest[1:].lower() in FALSE_WORDS):
                        return word
                    break
        i += 1
    return None


def _refused_command_reason(ctx, cmd, raw, args, cwds, interpreter):
    s = ctx.secrets
    if s.is_helper(cmd):
        return REASON_HELPER.format(name=cmd)
    reason = _token_printer_reason(ctx, cmd, args, cwds)
    if reason:
        return reason
    if isinstance(raw, str) and re.search(r"[$`{*?\[]", raw):
        # The command word itself expands: `$S` with S="gh auth token",
        # `{claude-proxy-token,}`. Judge the words the shell would run.
        expanded = _literal_words(ctx, [raw] + list(args), cwds)
        if expanded and isinstance(expanded[0], str) and expanded[0] != raw:
            run_cmd = os.path.basename(expanded[0]).lstrip("\\")
            if s.is_helper(run_cmd):
                return REASON_HELPER.format(name=run_cmd)
            reason = _token_printer_reason(ctx, run_cmd, expanded[1:], cwds, literal=True)
            if reason:
                return reason
    if interpreter or cmd in SHELLS or cmd in ("source", ".", "exec"):
        for word in args:
            if s.is_helper(word):
                return REASON_HELPER.format(name=os.path.basename(word))
    if cmd == "security":
        free = _free_words(args, ())
        sub = free[0] if free else ""
        if sub == "dump-keychain":
            return REASON_KEYCHAIN.format(sub=sub, flag="")
        if sub in ("find-generic-password", "find-internet-password"):
            letters = _clusters(args, set("acCDGjlsrtdpPk"))
            for flag in ("w", "g"):
                if flag in letters:
                    return REASON_KEYCHAIN.format(sub=sub, flag="-" + flag)
    if cmd == "ps":
        for word in args:
            if not isinstance(word, str):
                continue
            if word.startswith("-") and not word.startswith("--"):
                for char in word[1:]:
                    if char in "oOptUuGgMN":
                        break
                    if char == "E":
                        return REASON_ENV.format(what="ps -E")
            elif re.fullmatch(r"[A-Za-z]+", word) and "e" in word and word == word.lower():
                return REASON_ENV.format(what="ps " + word)
        if _ps_prints_args(args):
            return _args_reason("ps", args)
    if cmd in ("pgrep", "pkill") and _pgrep_prints_args(args):
        return _args_reason(cmd, args)
    if cmd == "launchctl":
        free = _free_words(args, ())
        if free and free[0] in ("print", "export", "dumpstate", "procinfo", "print-cache"):
            return REASON_ENV.format(what="launchctl " + free[0])
        if free and free[0] == "getenv" and any(isinstance(n, str) and s.secret_var_re.search(n) for n in free[1:]):
            return REASON_ENV.format(what="launchctl getenv " + " ".join(map(str, free[1:])))
    if cmd == "env":
        if not [w for w in _free_words(args, WRAPPERS["env"])
                if not (isinstance(w, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", w))]:
            return REASON_ENV.format(what="env")
    # Final rule (round 2): environment-dumping builtins in any form or pipeline.
    letters = "".join(a[1:] for a in args if isinstance(a, str) and a.startswith("-") and not a.startswith("--"))
    what = (cmd + " " + " ".join(map(str, args))).strip()
    if cmd == "printenv":
        return REASON_ENV.format(what=what)
    if cmd in ("declare", "typeset") and (not args or "p" in letters or "x" in letters):
        return REASON_ENV.format(what=what)
    if cmd == "export" and (not args or "p" in letters):
        return REASON_ENV.format(what=what)
    if cmd == "set" and not args:
        return REASON_ENV.format(what=what)
    if cmd == "compgen" and ("e" in letters or any(a == "export" for a in args)):
        return REASON_ENV.format(what=what)
    return None


def _args_reason(cmd, args):
    from secret_paths import MASKED_READER
    what = " ".join([cmd] + [w if isinstance(w, str) else "<run-time input>" for w in args])
    # Hidden before the cut: half a credential no longer looks like one.
    return REASON_ARGS.format(what=shown_text(what)[:120], reader=MASKED_READER)


def _ps_prints_args(args):
    """Would this ps print an argument column? Fail-closed: yes unless every
    format is an explicit -o list with no args/command/cmd keyword and no flag
    adds a default format (every default format ends in the command column,
    which is the full command line on macOS)."""
    if list(args) == ["-L"]:
        return False  # macOS: the keyword list; procps: threads with the comm-only default
    formats, adds, i = [], False, 0
    while i < len(args):
        word = args[i]
        nxt = args[i + 1] if i + 1 < len(args) else None
        if not isinstance(word, str):
            return True  # xargs or other run-time input could add any option
        if word.startswith("--") and len(word) > 2:
            name, eq, value = word[2:].partition("=")
            if name in PS_LONG_VALUES and not eq:
                value, i = nxt, i + 1
            if name == "format":
                formats.append(value)
        elif word.startswith("-") and len(word) > 1:
            letters, j = word[1:], 0
            while j < len(letters):
                char = letters[j]
                if char in PS_DASH_VALUES:
                    value = letters[j + 1:]
                    if not value and isinstance(nxt, str) and not nxt.startswith("-"):
                        value, i = nxt, i + 1
                    elif not value and char in "oO":
                        value, i = nxt, i + 1  # `-o -x` takes -x as the format
                    if char in "oO":
                        formats.append(value)
                        adds = adds or char == "O"  # -O adds to the default format
                    elif char == "u" and not value:
                        adds = True  # macOS -u: user-oriented format, no value
                    break
                if char in PS_DASH_FORMATS:
                    adds = True
                j += 1
        elif re.fullmatch(r"[A-Za-z]+", word):
            for j, char in enumerate(word):  # BSD-style options: ps aux, ps axo pid,comm
                if char in PS_BSD_VALUES:
                    value = word[j + 1:]
                    if not value:
                        value, i = nxt, i + 1
                    if char in "oO":
                        formats.append(value)  # `ps axo pid,comm` and attached `oargs`
                        adds = adds or char == "O"
                    break
                if char in PS_BSD_FORMATS:
                    adds = True
        i += 1
    if adds or not formats:
        return True
    for spec in formats:
        if not isinstance(spec, str) or not spec.strip() or re.search(r"[$`]", spec):
            return True
        for piece in re.split(r"[\s,]+", spec.strip()):
            # `args=HEADER` and procps' `args:WIDTH` both name the args column.
            if re.split(r"[=:]", piece, maxsplit=1)[0].lower() in PS_ARG_COLUMNS:
                return True
    return False


def _pgrep_prints_args(args):
    """pgrep -a / --list-full, or -l with -f, prints each match's command line."""
    flags, i = set(), 0
    while i < len(args):
        word = args[i]
        if not isinstance(word, str):
            return True
        if word == "--":
            break
        if word.startswith("--") and len(word) > 2:
            name, eq, _ = word[2:].partition("=")
            # getopt_long takes any unambiguous prefix: --list-f is --list-full.
            for full, flag, shortest in (("list-full", "a", 6), ("list-name", "l", 6), ("full", "f", 2)):
                if len(name) >= shortest and full.startswith(name):
                    flags.add(flag)
            flags.add(name)
            if name in PGREP_LONG_VALUES and not eq:
                i += 1
        elif word.startswith("-") and len(word) > 1:
            for j, char in enumerate(word[1:]):
                if char in PGREP_VALUES:
                    if not word[j + 2:]:
                        i += 1
                    break
                flags.add(char)
        i += 1
    return "a" in flags or ("l" in flags and "f" in flags)


def _judge_find(ctx, cmd, args, cwds, depth):
    """find -exec / fd -x run a command over names known only at run time."""
    exec_opts = ("-exec", "-execdir", "-ok", "-okdir") if cmd == "find" else ("-x", "--exec", "-X", "--exec-batch")
    bounded = cmd == "find" and _find_cannot_reach_secrets(ctx, args, cwds)
    i = 0
    while i < len(args):
        if args[i] in exec_opts:
            j = i + 1
            sub = []
            while j < len(args) and args[j] not in (";", "+", "\\;"):
                sub.append(args[j])
                j += 1
            if sub:
                sub = [w for w in sub if w != "{}"]
                outer = getattr(ctx, "runtime_marks", ())
                ctx.runtime_marks = tuple(outer) + (re.compile(r"\{\}" if cmd == "find" else r"\{[^{}\s]*\}"),)
                try:
                    reason, _, _ = _judge_segment(ctx, sub, cwds, depth + 1, runtime_operand=not bounded)
                finally:
                    ctx.runtime_marks = outer
                if reason:
                    return reason
            i = j
        i += 1
    return None


# Hand-picked basenames: a pattern matching one is refused without walking.
# Everything else is decided by walking the real tree (_find_tree_is_clean).
_SECRET_SAMPLES = (".env", "x.env", ".env.local", "auth.json", "settings.json", "settings.local.json",
                   "auth.json.bak-1", "x.env.bak-rotate-1", "cliproxyapi.conf", "environ", "config.yaml",
                   "claude-proxy-token")


def _find_cannot_reach_secrets(ctx, args, cwds):
    starts, patterns, k = [], [], 0
    while k < len(args) and isinstance(args[k], str) and not args[k].startswith(("-", "(", "!")):
        starts.append(args[k])
        k += 1
    for j, word in enumerate(args):
        if word in ("-name", "-iname") and j + 1 < len(args) and isinstance(args[j + 1], str):
            patterns.append(args[j + 1])
        elif word in ("-path", "-ipath", "-regex", "-iregex", "-o", "-or", "-not", "!"):
            return False  # alternatives or path filters: not worth proving
    if not patterns:
        return False
    for pattern in patterns:
        if ("$" in pattern or "[" in pattern or "\\" in pattern
                or any(fnmatch.fnmatch(sample, pattern) for sample in _SECRET_SAMPLES)):
            return False
        # A literal listed name (`-name .mcp.json`) is refused whether or not one exists yet.
        if not re.search(r"[*?]", pattern) and ctx.secrets.is_secret(
                os.path.join(os.sep, "find-name-probe", pattern), assume_exists=True):
            return False
    roots = []
    for start in starts or ["."]:
        paths = resolve(ctx, start, cwds)
        if paths is None or any(_search_hits_root(ctx, p) for p in paths):
            return False
        roots.extend(paths)
    return _find_tree_is_clean(ctx, roots, patterns)


# Bounds for walking a find's start folders, like content Grep's enumeration;
# inside the hook's 3 s policy deadline.
_FIND_SECONDS = 1.5
_FIND_ENTRIES = 200000


def _find_tree_is_clean(ctx, roots, patterns):
    """Does no file under the start folders both match a -name/-iname pattern
    and hold a secret? A pattern can't be proved disjoint from the list in
    the abstract (`.env.*` and the `.bak-*` backup suffix absorb any
    extension, so `*.py` meets `.env.py`), so the real tree is checked:
    case-folded matching, every depth, VCS folders included, symlinks judged
    by their target and never descended. Over the time or entry bound, or on
    an error, it fails closed. The tree can change between this check and
    the run (the same race content Grep accepts)."""
    import time
    folded = [_canon(p) for p in patterns]
    deadline = time.monotonic() + _FIND_SECONDS
    count, pending = 0, []

    def hit(path, name):
        canon_name = _canon(name)
        return (any(fnmatch.fnmatchcase(canon_name, p) for p in folded)
                and ctx.secrets.is_secret(path, assume_exists=True))

    for root in roots:
        if os.path.isdir(root) and not os.path.islink(root):
            pending.append(root)
        elif hit(root, os.path.basename(os.path.normpath(root))):
            return False
    try:
        while pending:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    count += 1
                    if count > _FIND_ENTRIES or time.monotonic() >= deadline:
                        return False
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
                    if hit(entry.path, entry.name):
                        return False
    except OSError:
        return False
    return True


def _judge_copy(ctx, cmd, args, cwds):
    """cp/mv/ln/install/rsync/ditto/scp: no secret leaves the list's protection.

    Every check runs before any segment executes, so a link or copy made here
    is invisible to a later read in the same command unless it is recorded:
    links and moves of listed files are refused, every link destination is an
    alias that later reads refuse, and allowed copies taint their destination.
    """
    name = cmd[1:] if cmd in ("gcp", "gmv", "gln", "ginstall") else cmd
    free = _free_words(args, COPIER_VALUES)
    target_dir = None
    for k, word in enumerate(args):
        if word in ("-t", "--target-directory") and k + 1 < len(args):
            target_dir = args[k + 1]
        elif isinstance(word, str) and word.startswith("--target-directory="):
            target_dir = word.split("=", 1)[1]
    sources = free if target_dir is not None else free[:-1]
    dest = target_dir if target_dir is not None else (free[-1] if free else None)
    links = name == "ln" or (name == "cp" and any(
        isinstance(a, str) and (a in ("--link", "--symbolic-link")
                                or re.fullmatch(r"-[A-Za-z]*[ls][A-Za-z]*", a)) for a in args))
    dest_paths = resolve(ctx, dest, cwds) if dest is not None else []
    finals = []
    for source in sources:
        src_paths = resolve(ctx, source, cwds)
        base = os.path.basename(str(source).rstrip("/"))
        source_finals = [os.path.join(path, base) if os.path.isdir(path) or target_dir is not None else path
                         for path in dest_paths or []]
        finals.extend(source_finals)
        hit = _first_protected_path(ctx, src_paths or [])
        if hit and (links or name == "mv"):
            return REASON_LINK.format(path=hit)
        if hit:
            if isinstance(dest, str) and STDOUT_TARGETS.match(dest):
                return REASON_FILE.format(path=hit)
            if not dest_paths:
                return REASON_COPY.format(path=dest)
            for final in source_finals:
                if not _covered(ctx, final):
                    return REASON_COPY.format(path=final)
                ctx.aliases.add(_canon(os.path.normpath(final)))
        for path in src_paths or []:
            docs = ctx.generated_docs.get(os.path.realpath(path))
            if docs and name in ("cp", "mv", "install", "ln"):
                for final in source_finals:
                    generated = ctx.generated_docs[os.path.realpath(final)]
                    if generated is not docs:
                        generated.extend(docs)
            if os.path.isdir(path):
                if _search_hits_root(ctx, path):
                    return REASON_LINK.format(path=path) if (links or name == "mv") else REASON_COPY.format(path=path)
                for final in source_finals:
                    ctx.alias_dirs.add(_canon(os.path.normpath(final)))
    if name == "mv":
        for final in finals or dest_paths or []:
            if _covered(ctx, final):
                return REASON_LINK.format(path=final)  # onto a listed path
    if links:
        # Whatever the source, a read of the new name later in this command is
        # unchecked: the link doesn't exist yet when the command is judged.
        for final in finals or dest_paths or []:
            ctx.aliases.add(_canon(os.path.normpath(final)))
        if dest_paths is None or (dest is not None and not dest_paths):
            ctx.alias_dirs.add("")  # unknown link name: every listed basename is suspect
    return None


def _judge_git(ctx, args, cwds):
    i, local = 0, list(cwds)
    while i < len(args):
        word = args[i]
        if word == "-C" and i + 1 < len(args):
            local = [p for p in (resolve(ctx, args[i + 1], cwds) or [None])]
            i += 2
            continue
        if word in ("-c", "--git-dir", "--work-tree", "--namespace") and i + 1 < len(args):
            i += 2
            continue
        if isinstance(word, str) and word.startswith("-"):
            i += 1
            continue
        break
    if i >= len(args) or args[i] not in GIT_PRINTERS:
        return None
    for word in args[i + 1:]:
        if not isinstance(word, str) or word.startswith("-"):
            continue
        path = word.split(":", 1)[1] if ":" in word and not word.startswith("/") else word
        if not path:
            continue
        hit = _first_protected_path(ctx, resolve(ctx, path, local) or [])
        if hit:
            return REASON_FILE.format(path=hit)
    return None
