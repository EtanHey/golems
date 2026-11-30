# Temporary root refusal

Status: source hook behavior; installed/native Mac and post-merge receipts are separate gates.
Owner decision 2026-11-24: literal scratch child deletes already pass. This change
adds no new cleanup permission and introduces no name allowlist.

Recursive deletion of a temporary root or its ancestor is refused. Roots include /tmp, /private/tmp,
/var/tmp, /private/var/tmp, the live and statically resolved TMPDIR, and canonical
macOS per-user /var/folders/<bucket>/<user>/T roots. Filesystem identity uses
samefile; realpath plus casefold provides a conservative fallback. This protects
case aliases such as the same APFS directory spelled with lowercase /t, and symlink
aliases. A normal literal child remains eligible under the existing path policy.
Ancestor checks use casefolded physical containment and protect macOS
/var/folders containers through the bucket and user levels, even without an
existing per-user tree. The same check covers find-delete roots, rsync-delete
destinations, move sources and rmdir operands. Temp-root refusals explain the
shared-root risk and tell the caller to name a child path instead.

The existing unresolved-variable refusal now ends with an actionable sentence:
`Name the path literally, e.g. rm -r "$TMPDIR/<dir>".`

## Fix round 1

The initial mktemp-resolution approach was withdrawn after independent Neon review.
No FreshTemp value, mktemp parser, symbolic name or new cd/find/mv eligibility remains.
P1-1 through P1-5 and P2-2/P2-3 are addressed by removing that entire allowance;
P1-6 is covered by identity and case-alias root tests. P2-1 retains the unchanged
size-rm ceiling: rm.py measures 1077 lines (ceiling 1078). P3 is addressed by the
complete repair sentence and /var/tmp root aliases.

`hooks/tests/test_temp_roots.py` sends classification-only payloads through the real
source hook and Codex adapter. Its 56 Neon attack rows retain DENY; root spellings,
aliases, literal child controls and unchanged tmp-block writes have separate rows.
The reviewer scripts retain their original, superseded mktemp-ALLOW expectations;
those mismatches are expected after the scope reduction and are reported separately.
Passing source-hook checks does not establish installed-hook enforcement or grant
ownership/deletion authority. No live hooks were installed by this lane.

Builder source receipts (2026-11-27): revised focused suite 84/84 PASS; combined
guard suites 2123 PASS, 1 SKIP, 1378 subtests PASS. The final focused run includes
the extra literal /etc append-mutation repro added after broad-suite collection.
Root/control fail-first replay using the extracted base hook: 14 FAIL / 6 PASS;
the candidate root/control selection passes 20/20. Neon probe.py reports only two
obsolete mktemp-ALLOW expectations; verify_all.py's 39-row matrix has zero newly
allowed commands. Its historical 71-case score remains HEAD 38/33, BASE 32/39.

## Fix round 2 (unknown shell cwd)

A cd the scanner cannot follow leaves the shell cwd unknown (the empty string),
which is distinct from a cwd that was never given (None). `is_dangerous_rm` now
keeps that unknown value when it recurses into `sh -c`, `bash -c` and `eval`,
instead of falling back to the hook's own process cwd. `git_safety_impl/shell_scope.py`
saves the cwd at each `(` and restores it at the matching `)`, so a cd inside a
subshell or command substitution never repairs or moves the outer cwd. An
unmatched `)` (such as a case pattern) leaves the cwd unknown. A cd in a pipeline
or a background job also leaves it unknown, because zsh runs a pipeline's last
command in the current shell. So does a cd straight after a `)` (a case arm, or
an operand as in `echo $(true) cd /x`) and a cd with an extra operand, which
fails with too many arguments. rmdir's temp-root check refuses a relative target
when the cwd is unknown. Moving segment splitting into `shell_scope.py` puts rm.py
at 1057 lines (ceiling 1078). `hooks/tests/test_temp_roots.py` has 20 fail-first
deny shapes and 15 recovery controls.

## Brace groups and coproc

`{` and `coproc` (including bash's `coproc NAME { ... }`) are shell control
prefixes, so the command after them is inspected: `{ rm -rf ~/; }` and
`{ git reset --hard; }` are now denied like the bare commands (both were allowed
on master). A function definition (`name() { ... }`, `function name() { ... }`)
does not run its body, so its commands stay uninspected, as #460 requires; a
call is inspected through the executed-payload path. A cd in a brace group or a
function body leaves the cwd unknown. `hooks/tests/test_control_prefixes.py`
holds the deny shapes and the definition controls.

## Final round (lead-accepted)

A case pattern's `)` (and its optional `(`) is not a subshell paren, so it used
to restore an enclosing subshell's saved cwd: `cd SAFE; (cd; case x in x) :;;
esac; rm -r .config)` was judged at SAFE. Any case statement (a `case` word with
an `esac` word at or after it) now makes the cwd unknown for the rest of the
command. A cd or pushd whose target is not an existing, enterable directory when
the hook runs fails in the shell, so it makes the cwd unknown instead of
inventing the target. Accepted over-refusals, each pinned by an expected-deny
test: `mkdir -p X && cd X && rm -r child`, and a relative rm after any case
statement. Every cwd the scan has known stays a protected anchor
(`shell_scope.add_anchor`), so going unknown never drops a repo the shell may
still be in: `cd REPO; cd missing; rm -rf REPO-PARENT` stays refused. The
pristine delta `mined-004` (`cd /outside && rm -rf child`) records the new
reason text; that command is blocked either way. rm.py is 1061 lines (ceiling 1078).

## CI fix: executed payloads use the tracked or unknown cwd

shell.py rescans executed payloads (eval arguments, `$()` bodies, invoked
functions, printed text piped or fed to a shell, here-strings, process
substitutions). It used the payload cwd, so `cd N; eval 'rm -r child'` was
measured against the payload repo, and `cd; x="$(rm -r .config)"` was allowed.
When the command may change directory (cd/pushd/popd, or eval/source/.), those
payloads now start from an unknown cwd. An eval's own argument is rm-scanned
only by rm.py's eval branch, with the tracked cwd, exactly like `sh -c`.
`_executed_payloads` keeps assignment-shaped eval arguments, and also scans the
bash reading of `\$` and "\`" inside double quotes. `hooks/tests/test_eval_tracked_cwd.py`
uses a fixture HOME and a top-level fixture repo, so it does not depend on
whether the checkout is nested inside another repo.
