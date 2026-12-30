---
name: secret-read-guard
description: Refuse secret values in tool input, and reads that print secret files, helper output, keychain or env; masked reader.
---

# Secret read guard

Every other golems gate guards writes. This one guards reads: on 2026-11-17 a
Codex worker printed the Claude-proxy key with a plain `cat` of a settings
file, and nothing stopped it.

## What it refuses

**Provider-format secret values in any tool input.** Every string in
`tool_input` is scanned, recursively through object keys, values and arrays,
for every Claude tool: Write/Edit/MultiEdit content, Bash/Monitor commands,
Read/Grep arguments and `mcp__*` arguments included. Other tools get this
value scan only; the path checks below stay on Bash/Monitor/Read/Grep
(plus Glob, for the session-folder rule).
Codex's Bash policy adapter runs the same shared scanner on the command.

The single format list is `_shared/secret_values.py`: AWS access key IDs
(`AKIA` or `ASIA` plus exactly 16 uppercase letters/digits); Anthropic `sk-ant-`,
OpenAI `sk-proj-`, `sk-svcacct-` and `sk-admin-` with at least 40 body characters;
classic OpenAI `sk-` with exactly 48 alphanumeric body characters; GitHub
`ghp_`/`gho_`/`ghu_`/`ghs_`/`ghr_` plus exactly 36 alphanumerics and
`github_pat_` plus at least 60 body characters; Slack `xox[abprs]-`, `xapp-` and `xoxe-` plus at
least 24 body characters; and JWTs with three base64url segments, the first
two starting `eyJ` and at least 12 characters each, the signature at least
16 characters, optional `=` padding, and optional underscore-delimited prefixes
(such as GitHub stateless installation tokens). Bare prefixes in prose do not match.

**Placeholder carve-out:** the whole body must consist only of uppercase
`EXAMPLE`, `FAKE`, `DUMMY`, `PLACEHOLDER` or `REDACTED` words, `-`/`_`
separators, and at most one distinct filler character repeated as needed.
The check is case-sensitive; appending a marker to a varied body never
exempts it. JWT checks exclude fixed `eyJ` prefixes, dots and padding. This
is an intentional heuristic exception. Synthetic denial fixtures build
values at runtime; ordinary edits need no literal credentials.

A denial names only the format and field path (`tool_input.content`, for
example), never the value or its body. Unknown object names use positional
`<field:N>` labels and keys use `<key:N>` so the diagnostic itself cannot
repeat a secret stored in a field name. The fix is to load keys per command
in a subshell from `~/.config/golems/*.env`:
`( set -a; . <file>; set +a; <cmd> )`. A key only the user can give goes
through the secret card (`request_secret`) **without its `value` field**,
never chat or a command line.
Every deny reason, including path refusals, passes through the value masker.
No provider call validates a key. JSON inspection is bounded by 4 MiB of
UTF-8 bytes, 64 levels of nesting and 100,000 nodes (including object keys).
Bounds fail closed before recursive decoding or unbounded path allocation;
Write/Edit refusals advise splitting the content. This scan covers literal values, not encoded or
runtime-assembled values or unrecognized providers. PreToolUse covers tool
inputs; tool outputs are covered only by the warning-only result hook below.

A Bash, Monitor, Read or Grep call that would put a secret on screen:

- **A listed file.** The list is data: `secret-files.json` (paths, basenames,
  Claude settings whose `env` block holds a secret-named key, and every
  `*.bak-*`, `~`, `.orig`, `.old` and `.swp` backup), matched the way APFS
  names files: case-insensitive and
  Unicode-normalization-insensitive (`.ENV` is `.env`; composed `é` is
  `e` + U+0301).
  `cat`, `head`/`tail`, `less`, `bat`, any `sed` (in-place included: its
  `w` command can print), `awk`, `grep` (not `-c`/`-l`/`-L`/`-q`),
  `jq` (except a key-only filter such as `keys`), `base64`, `xxd`, `strings`,
  `diff`, editors, `git show HEAD:<file>`, interpreters given the file,
  `curl -d @file`, `< file` into anything but a counter or hash, and a copy or
  move of the file to a path the list does not cover (`cp .env /dev/stdout`,
  `cp auth.json notes.txt`). Any command not known to be safe is refused when
  an operand resolves to a listed file.
- **MCP configs.** `.mcp.json` in any folder, `~/.claude.json` and Claude's
  `.claude.json.backup*` copies are listed names, so every shape above
  applies to them: `cat`/`head`/`sed`/`grep`/`jq .` over them, `python3 -c`
  code that opens them, `python3 -m json.tool`, the Read tool and content
  Grep. Absolute paths, `$HOME/.claude.json`, other folders and symlinks to
  them are covered (the link's real path is checked). Servers keep tokens
  inline under `mcpServers.<name>.env` or `headers`, which is how a live
  token reached transcripts 49 times in the 30 Nov 2026 leak review. Safe:
  `jq '.mcpServers | keys' .mcp.json`, `ls`, `wc -c`, `.mcp.json.example`,
  and the masked reader, which keeps server names, `command`, `args`, `type`
  and `url` readable. A content Grep over a folder that holds a `.mcp.json`
  is refused like one that holds a `.env`: pass a `glob` or a narrower path.
- **Process command lines.** `ps` forms that print an argument column print
  every key passed on a command line: `ps aux`, `ps -ef`, bare `ps`, `ps -A`,
  `ps -p <pid>` (macOS's default format ends in the full command line),
  `-o`/`--format` lists with `args`, `command` or `cmd`, `-O`, and any
  default-format flag (`-f`, `-l`, `-j`, `-v`, `-u`, BSD `u`/`v`/`j`/`l`/`s`)
  next to `-o`. Also `pgrep`/`pkill` with `-a`/`--list-full`, or `-l` with
  `-f`, and `/proc/<pid>/cmdline`. Safe forms, which the refusal names:
  `pgrep -x <name>` or `pgrep -f <pattern>` (pids only), `pgrep -l <name>`
  without `-f`/`-a` (pid and name), `ps -axo pid,ppid,stat,etime,comm` (any
  `-o` list without an argument column), and the masked listing
  `python3 <reader> --ps [filter]`.
- **Links and moves.** `ln`, `ln -s`, `cp -l`/`-s` of a listed file, and `mv`
  from or onto a listed path. The whole command is judged before any of it
  runs, so a link made in it is invisible to a later read: every name this
  command links (or copies a listed file to) is an alias, and reading it later
  in the same command is refused.
  One exception lets you run `mv -n /repo/a.env ~/.config/tool/` alone. Use literal paths
  to singly linked, listed files in a repo. The existing destination must be your own
  700 folder outside Git on the same volume, with no symlinks or name collisions.
  The check sees only ordinary repositories, so if you keep your home folder in a bare
  repository, check the destination yourself first.
- **A file it can't name.** A printing command whose file is only known at
  run time (`f=$(grep -l ...); cat "$f"`, xargs input, `while read f`) is
  refused: fail-closed. The refusal says to run the lookup first and name the
  file literally. Globs, `~`, `$HOME`, inherited environment variables,
  variables the command assigns itself (`F=x.md; cat "$F"`), `for f in a b`
  lists, `cd` targets, and `find -name '*.ts' -exec head {} +` (a name pattern
  that can't match a listed file, outside secret folders) are resolved. For
  `find ... -exec <printer>`, a literal listed name (`-name .mcp.json`) is
  refused outright; a wildcard filter is checked against the real tree: the
  start folders are walked (every depth, case-folded matching, symlinks
  judged by their target) and the command is refused if any matching file is
  listed, so `-name '*.bak-review'` meets `.mcp.json.bak-review`. A pattern
  can't be proved disjoint from the list in the abstract (`.env.*` and the
  `.bak-*` backup suffix absorb any extension), which is why the tree is
  walked. Over 1.5 s or 200,000 entries, character classes and escapes fail
  closed.
- **Commandless reads.** `$(< file)` substitutes the file's content and zsh
  pages a bare `< file`, so `echo $(< .env)`, `cat <<< $(< .mcp.json)` and
  `< ~/.claude.json` are judged like `cat`. Output-only redirects
  (`> out.txt`) stay allowed.
- **Anything over 32 KiB.** A command too large for the policy parser is
  refused whatever it names (split it, or pass long content by file path);
  git-guardian refuses those too.
- **A recursive search into a secret folder** (`grep -r`, `rg`, content-mode
  Grep) that prints lines, including a symlink into that folder. Content-mode
  Grep over a directory enumerates with `rg --files --hidden --no-follow`,
  excludes `.git`, `.svn`, `.hg`, `.bzr`, `.jj` and `.sl`, and uses Claude's
  whitespace/comma glob splitting (brace alternations stay together) and type.
  Any listed candidate refuses the search regardless of the content pattern.
  Resolution tries PATH, Claude's embedded rg (`CLAUDE_CODE_EXECPATH` with
  argv0 `rg`), Homebrew locations, then vendored rg under Claude's install.
  Without rg, a bounded Python superset walk includes hidden and gitignored
  files, ignores glob/type filters, prunes those six VCS dirs and skips links.
  Clean trees allow on either path. Enumeration fails closed after 2 seconds,
  40,000 entries or 2 MiB of names, or on a tool error. Brace/class and
  specimen pre-checks apply only when the path is not a directory.
- **A secret helper or token printer**, whose stdout is a stored credential:
  - `claude-proxy-token` (the `apiKeyHelper`);
  - GitHub CLI: `gh auth token` (any flags), `gh auth status -t` /
    `--show-token`;
  - AWS CLI: `aws configure get <key>` where the key names a secret
    (`aws_secret_access_key`, `aws_session_token`, anything matching
    `secret_var_re`: token, secret, password, api key, credential...), and
    `aws configure export-credentials` (any format);
  - Vercel CLI: `vercel env pull` / `vc env pull` written to stdout
    (`/dev/stdout`, `/dev/stderr`, `/dev/fd/N`, `-`).

  Refused through every wrapper and shape the helper rule covers: `env`,
  `sudo`, `timeout`, `command`, `exec`, `VAR=x` prefixes, `$(...)`,
  backticks, `<(...)`, pipes, `bash -c`, heredocs and here-strings fed to a
  shell, `eval`, `find -exec`, package runners (`npx`, `bunx`, `pnpm dlx`,
  `bun x`), and inline interpreter code that runs one
  (`subprocess.run(['gh', 'auth', 'token'])`). A deciding word known only at
  run time fails closed: xargs/find/parallel input (`xargs -I % gh auth %`,
  `{}`, `::: token`), an unset or many-valued variable, `{a..z}`. The shell's
  own expansions are applied first: brace expansion (`gh {auth,token}`),
  word splitting of a variable (`S="auth token"; gh $S`, and `$S` as the
  command itself; once the command names `IFS` anywhere, a variable's words
  are run-time words), globs (`/dev/std?ut`). An option the guard doesn't know is
  read both ways, as a flag and as taking the next word, so an AWS CLI prefix
  (`aws --prof dev configure get ...`) or a future option can't shift the
  subcommand. Inline code is read by its exec calls: the program and argv
  come from the call's literals across line breaks and at any distance, a
  non-literal element is a run-time word, and the call is judged as the
  shell would run it, so `run(['grep', 'gh auth token', 'README.md'])` is a
  grep and allowed. Calls without parentheses count (Ruby/Perl
  `system "gh", "auth", "token"`), and Ruby/Perl/PHP backticks, `%x{}` and
  `qx{}` run their text as shell (in node, deno and bun a backtick is a
  template string), as does a Perl `qw()` list given to an exec name. Code that reaches an exec call without a literal program
  (`run(cmd)`, `getattr(subprocess, 'run')`), or imports exec names under
  other names (`from subprocess import run as r`, `import subprocess as sp`,
  `const {execSync: e} = require('child_process')`, `__import__`), has every
  literal list and string judged as a command it may run. `gh auth status --show-token=false`
  (or `-t=false`) shows no token and is allowed. The refusal names
  the CLI and points at the per-command load:
  `( set -a; . ~/.config/golems/<name>.env; set +a; <command> )`.
  Still allowed: `gh auth status` without `-t`, `gh auth login`/`refresh`/
  `switch`, `aws configure get region`/`output`/`aws_access_key_id`,
  `aws configure list` (the AWS CLI reference shows it masking keys to
  `****************ABCD`), `aws configure set`, and `vercel env pull
  [file]`, which writes a file. An existing `.env.local` named as that file
  is a listed operand, so the generic operand rule refuses it.
- **The keychain:** `security find-generic-password` / `find-internet-password`
  with `-w` or `-g`, and `security dump-keychain`.
- **Environment dumps, in any form or pipeline, no exceptions:** `env` with no
  command (`env -0` too), `printenv` (any argument), `export` bare or `-p`,
  bare `set`, `declare`/`typeset` bare or with `-p`/`-x`, `compgen -e`;
  `echo`/`printf`/`launchctl getenv` of a secret-named variable; `ps -E`,
  `ps e`, `ps eww`; `launchctl print|export|procinfo`; `/proc/*/environ`.
  `env NAME=value cmd` (env as a wrapper) still runs. Variable names only?
  Use a script file.
- **Inline interpreter code that touches the environment at all.** For
  python, node, ruby, perl, php, deno, bun, osascript and the rest: inline
  code in any spelling (`-c`/`-e`, clustered `-Ic`/`-sc`, attached `-cCODE`,
  `--eval=CODE`, `-p`, `-r`, `deno eval`, `-`, a heredoc or here-string with
  no script file) is refused if it references `os.environ`, `environ`,
  `getenv`, `process.env`, `ENV`, `%ENV`, `Deno.env`, `Bun.env`, AppleScript
  `system attribute` / `do shell script`, Swift `ProcessInfo`/`.environment`,
  Scala `sys.env`, or Tcl `$env(`, `env(`,
  `array get env`, `parray env`. The same goes for awk-family `ENVIRON` and
  jq/yq `env`, `$ENV`, `strenv` (a `.env` field is fine). Code piped on stdin
  into any interpreter or shell (`echo 'puts $env(K)' | tclsh`,
  `echo printenv | sh`, `cat <<EOF | node`) is inline code too; a variable in
  it means the code only exists at run time, so it is refused. Output of
  another command piped in (`cat tool.py | python3`) counts as a script file.
  A heredoc or here-string fed to any shell, `eval`'s arguments and
  `source /dev/stdin <<EOF` are judged as shell text; `source <(...)` is
  refused. `busybox`/`toybox <applet>` is judged as the applet.
  No name matching: aliases (`e=os.environ; print(e)`) leave nothing to match. It is
  also refused if it names a listed path, opens a listed name
  (`open('.env')`) or runs the helper. Code that needs a key belongs in a
  script file; `( set -a; . x.env; set +a; python3 tool.py )` keeps working.

## No secret is written inside a repo folder

Owner ruling, 23 Dec 2026: a secret lives outside every repo folder, under
`~/.config/<tool>/`, never in one, git-ignored or not. `hooks/secret_write.py`
refuses a write whose target lies in a Git working tree (linked worktrees and
ignored folders included) when the target is a listed secret name (except
`.mcp.json`, judged by content, and any name ending in `.example`, `.sample`
or `.template`, such as `.env.dev.example`, whose content is still judged), or
the new text holds a real-looking credential: a provider format, a
Stripe/GitLab/Supabase/Google key, a private key, a URL password, or a
credential-named key with a mixed letters-and-digits value. Covered: Write,
Edit/MultiEdit (new text), NotebookEdit, Codex `apply_patch` (added lines),
and shell redirects, heredocs, `tee`, `cp`/`mv`/`ln`/`install`, `sed -i`.
The refusal never repeats the path or file name; for a patch it gives the
file's position ("file 2 of 3 in this patch").
A Codex patch reaches the guard through tmp-block's existing Codex
registration, checked inside the adapter once per patch (no extra process),
and it also gets the provider-value scan from "What it refuses" over its whole
input, context and removed lines included, wherever it writes.

The credential-named rule (only that rule) skips a value that is a number
(floats and exponents too), a hostname (all lower or all upper case, digit-only
labels and a root dot allowed, the last label letters only), or a scheme name
after `Authorization` (`AWS4-HMAC-SHA256`), and a key whose credential word is
followed by `_id`, `_name`, `_domain`, `_url`, `_uri`, `_type`, `_hint`,
`_count`, `_address`, `_contract`, `_cache` or a `_per_` (`clientId`,
`CookieName`, `tokenAddress`, `authCacheKey` too). `token` counts only as a
whole word of the key name, so `tokenizer` does not. A value with a JWT shape
(three parts, an `eyJ` header), after `Bearer` too, is left to the JWT rule. A
provider format, a private key or a URL password is refused under every key
name.

Not credentials: `$VAR`, `<your-key>`, `process.env.X`, empty names, hex
hashes, commit ids and `0x` hex addresses, and invented keys: the placeholder form above, a body
holding one of the words example, fake, dummy, placeholder, redacted, your,
here, changeme, replace, sample, mock, invalid, xxxx or test (any case), a
`...` cut, few distinct characters (a short unit repeated), a run of six
ascending characters, or a key assembled at run time. Read rules run first;
deleting or emptying a secret file already there stays allowed. Measure with
`python3 scripts/measure-repo-writes.py [repo]` (paths and rules only).

## Session folders are off limits

`~/.claude/projects`, `~/.codex/sessions` and `~/.codex/archived_sessions`
hold every session's transcript, so they get a stricter rule than the file
list: **any** access below them is refused, file names included. On 19 Dec a
worker ran `ls`, `find` and a `python3 -c` read under
`~/.claude/projects/<slug>/` and nothing refused them. The folders are data,
`private_dirs` in `secret-files.json`.

- **Bash/Monitor (Claude) and Bash (Codex):** every word of every command is
  resolved the usual way (`~`, `$HOME`, globs, `cd` targets, links by real
  path, case- and normalization-insensitive) and refused when it lands in a
  session folder: `ls`, `find`, `stat`, `cat`, `head`, `tail`, `jq`, `wc`,
  `rg`/`grep`, `cp`, `dd if=`/`of=`, redirects (with or without a command:
  `> f`, `$(< f)`), a script's arguments and unknown commands.
  Printers are judged by their file operands only, so
  `rg '~/.claude/projects' .` (a pattern) stays allowed; patternless modes
  (`rg --files`, `grep -f FILE`, `jq --from-file`) take their first word as a
  file. `echo`/`printf` are judged only by their globs
  (`echo ~/.claude/projects/*` lists the folder; the literal path is just
  text). A glob is judged on its pattern first (its literal root, and whether
  its parts can match into an existing session folder), so a folder with more
  files than the expansion cap still refuses.
- **Walks from above:** from a folder above a session folder, these walk into
  it and are refused: a recursive search (`rg x ~/.claude`, `grep -r`,
  `rg --files`; a pattern file is no search root, so `rg -f PATTERNS` run in
  `~/.claude` searches `~/.claude` and is refused), an archive (`tar`,
  `zip -r`, `7z a`, `pax -w`), a recursive copy (`cp -r`, `rsync -a`,
  `scp -r`, `ditto`), a move or link of the parent (`mv`, `ln`) and a
  recursive listing (`ls -R`, `tree`, `du -a`). A source resolved under
  `tar -C` is refused when it is a session folder, lies in one or holds one
  (`tar -C ~/.claude -cf x projects`); `tar -C ~/.claude -cf x skills` is
  allowed. A copy's destination is not a source: `cp -r tool.py ~/` is
  allowed. `ls ~/.claude` is allowed.
- **find and fd print names**, so a `find` whose start folder (or the current
  folder, when none is given) holds an existing session folder is refused,
  `find ~ -name '*.jsonl'` and `find ~/.claude -name '*.md'` included, unless:
  - its `-maxdepth` keeps it above every session folder (`find ~/.claude
    -maxdepth 1` may print the folder's own name, as `ls ~/.claude` does); or
  - its expression prunes each one before anything else runs:
    `find ~/.claude -path '*/.claude/projects' -prune -o -name '*.md' -print`,
    `-name projects -prune -o ...`, or a `\( ... -o ... \) -prune` group.
    Names match as spelled (find compares strings), a pattern with `~` or `$`
    does not count (its quoting is unknown), and `-depth`/`-delete` turn
    prunes off. A prune word that itself resolves into a session folder
    (`cd ~/.claude && find . -path ./projects -prune ...`) is still refused
    as a word.

  `fd` gets the same rule with `--max-depth`; its excludes and its hidden-file
  default are not modelled, so they never allow. `find ~/.claude/skills ...`
  and a `find` in a repo stay allowed.
- **Interpreter code** (`python`, `node`, `ruby`, `perl`, `bun`, `deno`,
  inline `-c`/`-e` code and heredocs) is refused when it names a path there,
  joins one from parts (on one line or across lines:
  `os.path.join(home, '.claude',\n 'projects')`,
  `Path.home() / '.codex' / 'sessions'`), or names a string that resolves
  there from the shell's folder (`cd ~/.claude && python3 -c
  "os.listdir('projects')"`). In Python, a `/` that divides numbers is not a
  path: `print((a+b)/2**10)` is allowed. The guard parses the code to tell
  (`hooks/python_division.py`). Code that does not parse, builds a path with
  `/`, defines a class or names a listed file or `.claude`/`.codex` is judged
  as text, as is a division where a string or a pathlib value takes part.
  Code is parsed only in one plain shape (`hooks/plain_python.py`): Python is
  the first command, with nothing before it but `cd <dir> &&`, and runs
  `-c '...'` in single quotes, a heredoc with a quoted delimiter (`<<'PY'`),
  or a script file. A wrapper, a variable, double quotes, `<<<`, parentheses,
  or a word such as `alias`, `eval` or `set` in the command keeps the text
  check.
- **A named script** (`python3 script.py`, `node x.js`, `bun run x.js`,
  `deno run x.ts`): the guard reads the script once, read-only, at most
  256 KB, and applies the same code check to its text. It follows no imports.
  The entry point is found before the interpreter's options and the script's
  own arguments: `python3 -E script.py`, `python3 script.py -p demo` and
  `python3 -m script` (a local `script.py` or `script/__main__.py`) all get
  the check, and Python flags such as `-E` are never taken for inline code.
  A script that is unreadable or over 256 KB is judged by its arguments only,
  so a big script, or one that imports a module that reads the folders, is
  not refused by this rule.
- **Read, Grep and Glob tools:** Read of a file there; Grep in any output
  mode (names and counts say which sessions mention what) on or above a
  session folder; Glob whose pattern can reach inside one (`**`, or parts
  that match `projects/*/*.jsonl`).

Exceptions:

1. **The session's own transcript**, the exact `transcript_path` in the hook
   payload (and its real path), in a command or in inline code. Any other
   spelling that normalizes to it (`SLUG/../SLUG/OWN.jsonl`) is treated the
   same in Read, `cat` and inline code. The harness
   tells a compacted session to read it. Its folder, every other session's
   file, and code naming both the own transcript and another file stay
   refused; a glob that matches the own transcript lists its folder and is
   refused too.
2. **The session's own saved command output**: a plain file directly in
   `<transcript_path without .jsonl>/tool-results/`, where the harness saves a
   long output and tells the agent to read it. Only for a `transcript_path`
   laid out as `~/.claude/projects/<project>/<session>.jsonl`
   (`tool_results_dirs`), so Codex gains nothing. Read, shell readers and
   inline code alike; both the path as written and its real path must lie
   in that folder. The folder itself, globs, listings, deeper paths, other
   files of the session folder and other sessions' output stay refused.

Both exceptions cover reading that exact file, never a path made from it. The
guard refuses the forms of building one that it can read from the text.

In the shell, a substitution that does more than read the file
(`$(dirname F)`, `$(echo F | sed ...)`) and a changing expansion of a variable
holding it (`${f%/*}`, `${f/a/b}`, `${f:0:9}`) are judged as paths nobody can
read from the text: refused as an argument or redirect of any command but
`echo`, `printf` and `print` (each without `-v`) and the declarers `export`,
`local`, `declare`, `typeset` and `readonly`. A variable follows its latest
value in straight-line order (`f=F; cat "$f"; f=x; ... ${f%.*}`); where the
flow joins (`if`, a loop, `&&`, `||`, a subshell, a function) every value it
can have counts. In a command that names an allowed file, a changing
expansion of a positional, special, subscripted or indirect name, or of a
variable set only at run time, counts as built; so does a variable that
`read`, `mapfile` or `readarray` take from a process substitution that does
more than read the file, and `find` with `-exec`, `-execdir`, `-ok` or
`-okdir` on the file. A substitution only reads the file when the shell
parser finds readers (`cat`, `head`, `tail`, `wc`, `grep`, `rg`, `jq`, `sed`,
`awk`, ...) joined by `|` alone, with the file as the last word of one of them
or as its `<` input, and output sent nowhere but `/dev/null`: `$f`, `${f}`,
`$(cat F)`, `$(tail -5 F | grep x)`, `$(< F)`, `$(wc -l < F)` and
`$(jq '.a | length' F)` stay allowed. A reader that can print the file's own
name does not count: `wc` with the file as an operand, `grep -l`/`-L`/`-H`/
`-r`, `rg -l`/`--json`/`--files`, `head -v`, `strings -f`, `xxd -i`, a `sed`
program with `F`, a `jq` program with `input_filename`, and `grep`, `rg`,
`head` or `tail` given more files than this one. An `awk` program counts
only with no `system`, `getline`, pipe, output redirect, `FILENAME`, `ARGV`
or `PROCINFO`; an `awk` command that uses `FILENAME` with `system`,
`getline`, a pipe or a redirect on the file is refused anywhere.

In inline code the path counts only as the whole first argument of an
opening call (`open`, `readFileSync`, `createReadStream`,
`Path(F).read_text()`, ...) that is not followed by its own `.name` or
`.path`, or through a name assigned that literal (or `Path(` of it) once as a
statement and then used only in such calls, in `.read_text()`,
`.read_bytes()` or `.open()`, or printed (`print(p)`, `console.log(p)`). Any
other use (a parent, a join, a replace, a slice, a `+`, a format) is refused.
Python and JavaScript are read with a tokenizer, so a string or a comment
holding a name's letters is no use of it, unless the code can run text or
reach a name by its text (`exec`, `eval`, `globals`, ...). Code the tokenizer
can't read with certainty (a JavaScript regex or division), and other
languages, count every spelling of the name. Code that binds a read name
itself (`open = ...`, `def open`, `as open`, a parameter named `open`) gets
no allowance. An allowed name holding a space is one name when it is a
whole quoted literal.

3. **A `brain-worker` sub-agent** (`private_dir_agents`): the payload must
   carry a non-empty `agent_id` (a sub-agent) and an `agent_type` of exactly
   `brain-worker` (no plugin or case variants). Claude Code 2.1.353 puts
   `agent_type` and `agent_id` in a sub-agent's PreToolUse payload and neither
   in the main thread's (verified with a real `claude -p` session that
   spawned a brain-worker). A main session started with
   `--agent brain-worker` carries `agent_type` without `agent_id`, so it is
   refused. The exemption covers session folders only; every secret rule
   still applies. Codex payloads carry no agent type, so Codex has no
   exemption.

A refusal names the folder, logs `rule: "private-dir"` and points at
BrainLayer or a brain-worker for past sessions.

## The masked reader

```bash
python3 ~/.claude/hooks/secret-read-guard/scripts/masked-read.py <file>
```

Exactly that argv: `python3 <reader> <files>`. Any interpreter option
(`-I`, `-X`, `-c`, `-m`, `-W`...) or other shape, direct execution included,
is not exempt. It prints the file's structure with every value replaced by
`<redacted len=N sha=xxxxxxxx>` (JSON, YAML, env and TOML aware; unknown
formats print key names only; comments are dropped). Equal values share a
sha, so two files can be compared without showing either.

MCP configs stay auditable: inside any JSON `mcpServers` object, server
names and plain fields (`command`, `args`, `type`, `url`, `cwd`, numbers)
print as they are, while everything under `env` and `headers`, any field
whose key names a credential (token, secret, password, api key, auth,
cookie...), the whole argv element after a credential-named flag in `args`
(even one starting with `-`), the whole value of a credential-named
`name=value` / `Name: value` element (spaces included), URL passwords,
query values whose percent-decoded name names a credential (`api%5Fkey`),
explicit `Bearer`/`Basic`/`Token` values at any length, and strings with a
credential shape (`sk-`, `ghp_`, `sbp_`, `xox*-`, `AKIA`, JWTs, long random
tokens) are redacted. Once inside `env`, `headers` or a credential-named key,
every descendant is redacted; a `mcpServers` nested there never becomes
readable. A `.claude.json` prints only its non-empty `mcpServers` objects,
keyed by path (`projects > /repo > mcpServers`); its other keys hold
history and account data.

```bash
python3 ~/.claude/hooks/secret-read-guard/scripts/masked-read.py --ps [filter...]
```

prints `pid ppid command` for every process, with the same credential shapes
redacted in each command line. A flattened command line has lost its argv
boundaries, so from the first credential marker on (a dash-flag naming a
credential, `NAME=` / `Name:` naming one, or `Bearer`/`Basic`) the rest of
the line is redacted whole: a dash-leading, quoted or spaced value can't be
told apart from the next argument. Filters are case-insensitive substrings
matched against the redacted line, so a filter can't probe a hidden value.
Shapes are a heuristic: a key with no recognizable shape, passed positionally
after a flag whose name doesn't say credential, still prints. Prefer the pid
and name forms when they answer the question.

The guard exempts exactly this file (by real path), not a look-alike. The refusal message names
the reader's path.

## Allowed

`ls`, `stat`, `test -f`, `wc -c`, `shasum`, `chmod`, `grep -c`, `jq 'keys'`,
`. file.env` / `source` with a script or binary after it (the sanctioned way
to use a key), `env NAME=value cmd`,
`cp x.env x.env.bak-<date>` outside a repo, reading `.env.example`, `jq '.mcpServers | keys'
.mcp.json`, `pgrep -x`/`-f`/`-l` (without `-f` and `-l` together, and without
`-a`), `ps -axo pid,ppid,stat,etime,comm`, and every command that names no
listed file.

## Several whole skill files in one call

This rule saves tokens and guards no secret. It lives here because this gate already reads
shell commands on Claude and Codex. One Bash call that would print two or more whole files named
`SKILL.md`, together over 30,000 bytes, is refused (ledger rule `skill-bulk-read`): above that
size a tool result arrives cut to a short preview. Read one file per call, and only the section
the brief names. Whole means `cat`, `bat`, `nl`, `head`/`tail` with a count that covers the file,
or `sed -n 'p'` / `sed -n '1,Np'` that reaches its end. A range, `grep`, `wc`, `ls`, `git diff`, a
redirect to a file, a pipe, a `$(...)`, a group or loop with piped or redirected output, and a
missing file all pass. When the reading is unsure, the call passes. Code: `hooks/skill_bulk.py`.

## Known limits

**This guard is a speed bump plus an audit trail, not a sandbox.** It parses
shell text and cannot enumerate every interpreter, applet, encoding or
indirection an agent could use to read a file or the environment. The primary
control is keeping secrets out of agent-readable files: the keyout lane's
`apiKeyHelper` plus the macOS keychain. Treat a refusal as a nudge toward the
masked reader or a script file, and a pass as "no known shape matched", never
as proof that nothing leaked.

Specific gaps known today:

- Other process viewers that print command lines (`pstree`, `htop`,
  `procs`, `sysctl kern.procargs2`) are not parsed; `ps` and `pgrep` cover
  the shapes seen in transcripts. The `ps` parser judges macOS and procps
  spellings and fails closed on run-time input, but an exotic option spelling
  it misreads can still pass. It also over-refuses a few harmless forms
  (`ps -axo pid,comm -X`, `ps -axo pid,args -c`); use a plain `-o` list.
- The find walk sees the tree as it is when the hook runs; a file created
  between the check and the run is not seen (the same race content Grep
  has). A start folder too big to walk inside the bound is refused; name a
  narrower folder.

- Token printers are matched by CLI name and subcommand. A `gh alias` or
  shell alias for `auth token`, a renamed binary, a command name only known
  at run time (`$CLI auth token`, `xargs -I % %`, `sh -c "$CODE"`,
  `run([cmd, 'auth', 'token'])`), an argv built across statements
  (`a = ['gh']; a += ['auth', 'token']`), and other credential-printing
  subcommands (`aws sts get-session-token`, `aws ecr get-login-password`,
  `git credential fill`, `gh auth git-credential get`) are not covered.
- Interpreter **scripts** (`python3 tool.py`) are not read; only their operands
  and inline code are checked. Languages with only file runners (`go run`)
  are the same.
- Shell text is judged with bash meanings: fish's `set -x` / `set --show`
  list exported variables there, but `set -x` is tracing in bash, so it is
  not refused. Paths built at run time in code
  (`os.path.join(home, ".codex", "auth.json")`) are out of reach.
- `source x.env && echo "$VAR"` is caught only when the variable name looks
  secret (`token`, `secret`, `password`, `api_key`, `credential`...).
- Bash recursive searches inside ordinary repos are not walked; `rg` skips
  hidden files by default, `grep -r` does not. Directory content-Grep now
  checks hidden candidates with Claude's rg flags and retains rg's ignore
  rules. Without rg the superset walk may deny a glob/type-filtered search
  because it also checks ignored or excluded files. Repos over the enumeration
  cap refuse content Grep; use a narrower path. Filesystem changes between
  the check and the actual search remain a TOCTOU race.
- Editing a listed file needs a path that never prints it: Claude's Edit tool
  needs a Read first (refused), and inline code that opens the file is
  refused. Use a script file or the tool that owns the file.
- Session folders: a path only known at run time (`ls "$(cat where)"`,
  xargs input) is not refused by the session-folder rule, and a path built
  in code from variables (`os.path.join(base, sub)`) is out of reach, and so
  is a link below a find or walk root that leads into a session folder
  (`find -L .`). A named script is read up to 256 KB, imports not followed;
  for node, bun, deno, ruby and perl the entry point comes from a table of
  their common options, so an option it misses can hide the script (then
  judged by its arguments only). Inline
  code that merely mentions `.claude/projects` as text is refused, and so is
  any other command word naming the folder exactly (`git commit -m
  ~/.claude/projects`); a sentence around it keeps it text.
- These limits are why the keyout lane also takes secrets out of readable
  files. This guard narrows the accident; it is not a sandbox.

## Measured

Replaying distinct real Bash commands from local Claude transcripts (scratch
HOME, no real file read): round 0, 369 of 25,702 refused (1.44%); round 1
(stricter env, sed and inline-code rules), 379 of 24,904 (1.52%); round 2
(final class rules: any env reference in inline code, no env-dump
exceptions), 431 of 24,892 (1.73%); round 3 (awk/jq/AppleScript/Tcl env
reads, piped stdin code), 432 of 24,880 (1.74%). About 60% of refusals name a file only at
run time; most of the rest touch a listed file or the environment. Hook median
81 ms.

## Wiring

### MCP result warnings

PostToolUse (`mcp__.*`, Claude and Codex) scans `tool_response` strings.
Claude also registers PostToolUseFailure (`mcp__.*`) to scan the root `error`
field when an MCP tool returns an error result. Both events scan strings,
nested JSON and MCP text blocks with the same provider formats and placeholder
exceptions. This detects a value that already arrived; it does not prevent,
hide or block the result. Feedback names only the format and tool, asks the
agent not to reuse or repeat the value, and tells it to notify its lead for
owner rotation. The same ledger receives `{ts, tool, kind, input_sha256,
rule: "mcp-result-value"}`; errors receive `rule: "parse-error"`, `kind: null`.
If the tool name cannot be confirmed, detection still warns and records the
format with tool `<unknown MCP tool>`, alongside a parse-error row.
No value, result text or user field name is logged. Inspection uses the shared
4 MiB, 64-depth and 100,000-node caps; oversized input scans only its first
4 MiB and logs a parse-error too. Its hash covers that inspected prefix (the
whole envelope when within the cap). Nested JSON decoded from a text block
is re-scanned against the same byte budget, so that shape has an effective
limit of about 2 MiB. Uninspected tails may contain values. Values split
across content blocks, base64-encoded values and URL-encoded values are not detected.
The separate warning-only hook fails open. Codex registration requires native
hook trust; source/subprocess tests do not prove installed delivery.

Claude: PreToolUse on every tool (`*`), fail-closed launcher with the existing
5-second timeout (installer watchdog: 4 seconds).
Codex 0.171: native `PreToolUse` hook on `^Bash$` through
`scripts/hooks/codex-policy-hook.py` (Codex has no Read tool; shell is its
read path). Codex runs a new hook only after the owner trusts it from plain
`codex` via `/hooks`. Each denial appends `ts`, `input_sha256` and `rule` to
`~/.claude/logs/secret-read-guard-ledger.jsonl` (override:
`SECRET_READ_GUARD_LEDGER`), never the command text.
