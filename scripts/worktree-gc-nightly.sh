#!/usr/bin/env bash
# Nightly worktree prune (launchd com.golems.worktree-gc, 06:00, clear of BrainLayer's 03:00-05:30
# backup/scrub window). A perl parent holds a dedicated single-instance GC lock.
# Scans run without the heavy-suite lock; worktree-gc.sh takes it nonblocking only
# around archive/removal, keeping busy candidates for the next night. A held GC
# lock, or one it cannot open, skips the night (logged, exit 0).
# The child never inherits the lock fd (close-on-exec), so no daemon a child spawns (git
# fsmonitor, ...) can keep the lock after the run. The run is time-limited
# (WORKTREE_GC_NIGHTLY_TIMEOUT seconds, default 3600): on expiry the child's process group is
# killed and the exit is 124. A completed run exits 0 even when it KEEPs unpushed worktrees.
# The hard timeout is only a backstop. Each pass gets a soft deadline inside the budget
# (WORKTREE_GC_NIGHTLY_BUDGET seconds, default three quarters of the timeout; the list-only
# --prune-plan gets its first third, --apply the rest). A pass that reaches its deadline
# finishes the worktree it is on, starts no new one, logs `PARTIAL: <done>/<total>, resumes at
# <worktree>` and exits 4. Apply saves a resume cursor (owner-only, under
# ~/.local/state/golems/worktree-gc/), and the next night continues from it, so the tail of a
# large fleet is never starved. Exit 4 is PARTIAL: an expected, resumable result that the
# notifier does not alarm on. 124 now means one worktree outran the whole backstop.
# Extra arguments pass through to worktree-gc.sh --apply. The hourly launcher uses
# --marketplace-only to run the same verified marketplace step on its own.
set -uo pipefail
# Release scripts must stay identical to their verified manifest after execution.
export PYTHONDONTWRITEBYTECODE=1

GC_MIN_SAFE_SHA=e0ea3fd5a5cafb51fd70e5ccf23a296c80c60149
PIN="${GOLEMS_WORKTREE_GC_PIN_ROOT-$HOME/Gits/golems/.worktrees/hooks-live}"
PIN_SHA=unavailable
NIGHTLY_RECEIPT=unavailable
receipt_kind=nightly
min_age=7200
if [[ "${1:-}" == --marketplace-only ]]; then
  [[ $# == 1 ]] || exit 2
  receipt_kind=marketplace-hourly
  min_age=1800
fi
nightly_finish() {
  local rc=$?
  trap - EXIT
  if [[ -n "${GOLEMS_WORKTREE_GC_NOTIFY:-}" ]]; then
    /usr/bin/python3 - "$GOLEMS_WORKTREE_GC_NOTIFY" "$rc" "$NIGHTLY_RECEIPT" <<'NOTIFY'
import os,sys,re
path,rc,receipt=sys.argv[1:]; rc=int(rc)
count=0
backups=''
# A raw failure always alarms, even if capture never opened or was truncated.
# 4 = PARTIAL: the budget ended the night early and a resume cursor carries on. Not an alarm.
if rc in (0,3,4) and receipt != 'unavailable':
    try:
        with open(receipt, errors='replace') as f:
            for line in f:
                count+=bool(re.search(r' · dirty=[01] · ahead=[0-9]+ · REMOVED · ', line))
                m=re.fullmatch(r'marketplace-backups: removed=[1-9][0-9]* kept=[0-9]+ freed=[0-9.]+GiB skipped_open=[0-9]+\n?', line)
                if m: backups=' · '+line.strip()
    except OSError:
        rc=2; receipt='unreadable'
partial = 'partial ' if rc == 4 else ''
line = (f'ALARM worktree-gc exit={rc} receipt={receipt}\n' if rc not in (0,3,4)
        else f'worktree-gc {partial}removed={count}{backups} receipt={receipt}\n' if count or backups else '')
if line:
    data=line.encode()
    if len(data)>4096: raise ValueError('notification too long')
    fd=os.open(path, os.O_WRONLY|os.O_APPEND|os.O_CREAT, 0o600)
    try:
        if os.write(fd,data)!=len(data): raise OSError('short notification write')
    finally: os.close(fd)
NOTIFY
  fi
  exit "$rc"
}
[[ "$receipt_kind" != nightly ]] || trap nightly_finish EXIT
# Match install-hooks.mjs: porcelain must not trust flags, caches or replacements.
git() {
  GIT_NO_REPLACE_OBJECTS=1 command git -c core.fsmonitor=false -c core.untrackedCache=false -c core.commitGraph=false "$@"
}
log_pin_lag() {
  local lag
  lag="$(git -C "${ancestry_repo:-$PIN}" rev-list --count "$PIN_SHA"..refs/remotes/origin/master 2>/dev/null)" || lag=unavailable
  if [[ "$lag" =~ ^[0-9]+$ ]]; then
    echo "worktree-gc-nightly: pin is $lag commits behind origin/master" >&2
  else
    echo 'worktree-gc-nightly: pin lag unavailable' >&2
  fi
}
refuse_pin() {
  log_pin_lag
  echo "worktree-gc-nightly: REFUSE $1 (pin=$PIN, pin SHA $PIN_SHA)" >&2
  exit 2
}
if [[ "${GOLEMS_WORKTREE_GC_PIN_ROOT+x}" == x ]]; then
  echo "worktree-gc-nightly: WARNING GOLEMS_WORKTREE_GC_PIN_ROOT override in use: $PIN" >&2
fi
PYTHON=/usr/bin/python3
[[ -x "$PYTHON" ]] || PYTHON=python3
realpath() {
  "$PYTHON" -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$1"
}
WRAPPER="$(realpath "${BASH_SOURCE[0]}" 2>/dev/null)" || refuse_pin 'cannot resolve wrapper'
HERE="$(cd "$(dirname "$WRAPPER")" && pwd -P)" || refuse_pin 'cannot resolve wrapper directory'
source "$HERE/lib/worktree-git-env.sh"

# The root checkout can lag the installed safety fixes. Never execute its GC.
[[ -d "$PIN" ]] || refuse_pin 'pin missing'
PIN="$(cd "$PIN" && pwd -P)" || refuse_pin 'cannot resolve pin'
if [[ -f "$PIN/MANIFEST.json" && ! -e "$PIN/.git" ]]; then
  main="$(golems_main_repo "$HOME/Gits/golems" 2>/dev/null)" || refuse_pin 'main checkout unavailable'
  PIN_SHA="$("$PYTHON" - "$PIN" "$HOME/.golems" "$main" <<'RELEASE'
import hashlib,json,os,pathlib,re,stat,sys,subprocess
pin,prefix,main=map(pathlib.Path,sys.argv[1:])
def git(*args):
    env=dict(os.environ,GIT_NO_REPLACE_OBJECTS='1')
    return subprocess.check_output(['git','--literal-pathspecs','-c','core.commitGraph=false','-C',str(main),*args],env=env)
try:
    assert pin == (prefix/'current').resolve()
    assert pin.parent == (prefix/'releases').resolve()
    raw=(pin/'MANIFEST.json').read_bytes(); manifest=json.loads(raw)
    receipt=json.loads((prefix/'release.json').read_text())
    sha=manifest['commit']; assert re.fullmatch('[0-9a-f]{40}',sha)
    assert receipt['commit']==sha and receipt['version']==manifest['version']
    assert receipt['manifest_sha256']==hashlib.sha256(raw).hexdigest()
    tree={}
    for entry in git('ls-tree','-rz','--full-tree',sha).split(b'\0'):
        if not entry: continue
        meta,name=entry.split(b'\t',1)
        mode,kind,oid=meta.decode().split()
        tree[os.fsdecode(name)]=(mode,kind,oid)
    seen=set()
    for row in manifest['files']:
        name=row['path']; rel=pathlib.PurePosixPath(name)
        assert not rel.is_absolute() and '..' not in rel.parts and name not in seen
        seen.add(name); target=pin/name
        assert target.resolve()==target and stat.S_ISREG(target.lstat().st_mode)
        assert row['mode'] in ('0644','0755')
        assert stat.S_IMODE(target.stat().st_mode)==int(row['mode'],8)
        content=target.read_bytes()
        assert hashlib.sha256(content).hexdigest()==row['sha256']
        mode,kind,oid=tree[name]
        assert kind=='blob' and mode==('100755' if row['mode']=='0755' else '100644')
        if name=='package.json':
            # build-release projects the root package to the runtime dependency set.
            source=json.loads(git('cat-file','blob',oid))
            expected=dict(name='golems-release',private=True,type='module',dependencies={k:source['dependencies'][k] for k in ('ajv','yaml','varlock')})
            assert content==(json.dumps(expected,indent=2,ensure_ascii=False)+'\n').encode()
        else:
            digest=hashlib.sha1 if len(oid)==40 else hashlib.sha256
            assert digest(b'blob '+str(len(content)).encode()+b'\0'+content).hexdigest()==oid
    assert {'scripts/worktree-gc.sh','scripts/worktree-gc-nightly.sh','scripts/lib/worktree-git-env.sh'} <= seen
    for root in ('scripts',):
        for target in (pin/root).rglob('*'):
            assert not target.is_symlink()
            if target.is_file(): assert str(target.relative_to(pin)) in seen
    print(sha)
except Exception as e:
    print('release verification failed: '+str(e),file=sys.stderr); sys.exit(2)
RELEASE
)" || { PIN_SHA=unavailable; refuse_pin 'release verification failed'; }
  # Ancestry must use the main checkout, never upward discovery from a release.
  ancestry_repo="$main"
else
pin_head="$(git -C "$PIN" rev-parse --verify 'HEAD^{commit}' 2>/dev/null)" || refuse_pin 'pin HEAD unavailable'
PIN_SHA="$pin_head"
top="$(git -C "$PIN" rev-parse --show-toplevel 2>/dev/null)" || refuse_pin 'not a golems worktree'
[[ "$top" == "$PIN" ]] || refuse_pin 'not a golems worktree'
admin="$(git -C "$PIN" rev-parse --absolute-git-dir 2>/dev/null)" || refuse_pin 'not a golems worktree'
common="$(git -C "$PIN" rev-parse --git-common-dir 2>/dev/null)" || refuse_pin 'not a golems worktree'
[[ "$common" == /* ]] || common="$PIN/$common"
common="$(cd "$common" && pwd -P)" || refuse_pin 'not a golems worktree'
main="$(golems_main_repo "$HOME/Gits/golems" 2>/dev/null)" || refuse_pin 'not a golems worktree'
main_admin="$(git -C "$main" rev-parse --absolute-git-dir 2>/dev/null)" || refuse_pin 'not a golems worktree'
[[ "$common" == "$main_admin" && "$admin" != "$common" ]] || refuse_pin 'not a golems worktree'
replaced="$(git -C "$PIN" for-each-ref --format='%(refname)' refs/replace/ 2>/dev/null)" || refuse_pin 'cannot inspect replace refs'
[[ -z "$replaced" ]] || refuse_pin 'replace refs present'
grafts="$(git -C "$PIN" rev-parse --git-path info/grafts)" || refuse_pin 'cannot inspect pin grafts'
(cd "$PIN" && [[ ! -f "$grafts" ]]) || refuse_pin 'pin grafts present'
flags="$(git -C "$PIN" ls-files -v 2>/dev/null)" || refuse_pin 'pin index unavailable'
while IFS= read -r entry; do
  [[ ! "$entry" =~ ^(S|[a-z])[[:space:]] ]] || refuse_pin 'pin dirty (index flags hide content)'
done <<< "$flags"
pin_status="$(git -C "$PIN" status --porcelain --untracked-files=all 2>/dev/null)" || refuse_pin 'pin status unavailable'
[[ -z "$pin_status" ]] || refuse_pin 'pin dirty'
git -C "$PIN" diff --quiet --no-ext-diff --ignore-submodules=none HEAD -- 2>/dev/null || refuse_pin 'pin dirty (HEAD content differs)'
  ancestry_repo="$PIN"
fi
replaced="$(git -C "$ancestry_repo" for-each-ref --format='%(refname)' refs/replace/)" || refuse_pin 'cannot inspect replace refs'
[[ -z "$replaced" ]] || refuse_pin 'replace refs present'
grafts="$(git -C "$ancestry_repo" rev-parse --git-path info/grafts)" || refuse_pin 'cannot inspect grafts'
(cd "$ancestry_repo" && [[ ! -f "$grafts" ]]) || refuse_pin 'grafts present'
git -C "$ancestry_repo" rev-parse --verify refs/remotes/origin/master >/dev/null 2>&1 || refuse_pin 'origin/master missing'
git -C "$ancestry_repo" merge-base --is-ancestor "$PIN_SHA" refs/remotes/origin/master 2>/dev/null || refuse_pin 'HEAD is not on origin/master'
git -C "$ancestry_repo" merge-base --is-ancestor "$GC_MIN_SAFE_SHA" "$PIN_SHA" 2>/dev/null || refuse_pin 'pin predates GC safety floor'
GC_SCRIPT="$(realpath "$PIN/scripts/worktree-gc.sh" 2>/dev/null)" || refuse_pin 'cannot resolve GC script'
[[ "$GC_SCRIPT" == "$PIN/"* ]] || refuse_pin 'GC script outside pin'
[[ -f "$GC_SCRIPT" ]] || refuse_pin 'GC script missing'
log_pin_lag
echo "worktree-gc-nightly: verified pin SHA $PIN_SHA ($PIN)" >&2
if [[ "$receipt_kind" == nightly ]]; then
  # Keep preview logs out of the verified pin and require registry coverage in both modes.
  export WORKTREE_GC_LOG_DIR="${WORKTREE_GC_LOG_DIR-$main/docs.local}"
  export WORKTREE_GC_REPORT_DIR="${WORKTREE_GC_REPORT_DIR-$main/docs.local/worktree-gc}"
  export WORKTREE_GC_CMUX_REGISTRY="${WORKTREE_GC_CMUX_REGISTRY-$HOME/.cmuxlayer/session-registry.jsonl}"
fi
# Preview only the verified plan, before marketplace cleanup or re-exec of
# an older pinned wrapper that could still schedule the apply pass.
for arg in "$@"; do
  if [[ "$arg" == --dry-run || "$arg" == --prune-plan ]]; then
    exec /bin/bash "$GC_SCRIPT" --prune-plan --verdicts-only "$@"
  fi
done
if [[ "$WRAPPER" != "$PIN/"* ]]; then
  # Older pinned drivers could interpret the new mode as a normal worktree pass.
  [[ "$receipt_kind" == nightly ]] || refuse_pin 'hourly driver must run from the pin'
  [[ -z "${GOLEMS_WORKTREE_GC_REEXEC:-}" ]] || refuse_pin 're-exec loop'
  pinned_wrapper="$(realpath "$PIN/scripts/worktree-gc-nightly.sh" 2>/dev/null)" || refuse_pin 'cannot resolve pinned wrapper'
  [[ "$pinned_wrapper" == "$PIN/"* && -x "$pinned_wrapper" ]] || refuse_pin 'pinned wrapper missing or outside pin'
  export GOLEMS_WORKTREE_GC_REEXEC=1
  trap - EXIT
  exec "$PIN/scripts/worktree-gc-nightly.sh" "$@"
fi

LOCK="${GOLEMS_WORKTREE_GC_LOCK:-$HOME/.local/state/golems/worktree-gc.lock}"
if [[ "$receipt_kind" == nightly ]]; then
  LIMIT="${WORKTREE_GC_NIGHTLY_TIMEOUT:-3600}"

  # Refuse upward Git discovery before even trying to take the lock.
  args=("$@")
  for ((i=0; i<${#args[@]}; i++)); do
    if [[ "${args[i]}" == --repo ]]; then
      requested="${args[i+1]:-}"
      golems_main_repo "$requested" >/dev/null || {
        echo "worktree-gc-nightly: --repo must be the main repository toplevel" >&2; exit 2;
      }
    fi
  done
  [[ "$LIMIT" =~ ^[1-9][0-9]*$ ]] || { echo "worktree-gc-nightly: invalid timeout" >&2; exit 2; }
  default_budget=$((LIMIT * 3 / 4))
  (( default_budget > 0 )) || default_budget=1
  BUDGET="${WORKTREE_GC_NIGHTLY_BUDGET:-$default_budget}"
  if [[ ! "$BUDGET" =~ ^[1-9][0-9]*$ ]] || (( BUDGET > LIMIT )); then
    echo "worktree-gc-nightly: invalid budget (must be a positive number of seconds, at most the timeout)" >&2
    exit 2
  fi
fi

if ! mkdir -p "$(dirname "$LOCK")" 2>/dev/null; then
  echo "$receipt_kind: SKIP cannot create the lock dir for $LOCK" >&2
  exit 0
fi

# AIDEV-NOTE: perl opens fds above $^F (2) close-on-exec, so the child below
# never holds the lock; only this parent does, and only until the child exits.
receipt_dir="${GOLEMS_WORKTREE_GC_RECEIPT_DIR:-$HOME/.local/state/golems/worktree-gc}"
mkdir -p "$receipt_dir" || exit 2
NIGHTLY_RECEIPT="$receipt_dir/$receipt_kind-$(date -u +%Y%m%dT%H%M%S)-$$.log"
# Bash waits asynchronously so launchd signals can be forwarded immediately.
supervisor_pid=
pending_signal=
forward_signal() {
  local signal="$1" code="$2"
  if [[ -z "$supervisor_pid" ]]; then
    pending_signal="$signal:$code"
    return
  fi
  trap '' TERM INT HUP
  kill -s "$signal" "$supervisor_pid" 2>/dev/null || true
  wait "$supervisor_pid" || true
  exit "$code"
}
trap 'forward_signal TERM 143' TERM
trap 'forward_signal INT 130' INT
trap 'forward_signal HUP 129' HUP
# Codex marketplace backups run first, before the worktree budget clock starts, under their
# own lock and soft deadline, so neither pass can starve the other. A hard timeout (alarm,
# not wall-clock arithmetic) kills the step's whole process group, and the worktree pass
# starts whatever the step did. The step itself always exits 0.
MP_BUDGET="${WORKTREE_GC_MARKETPLACE_BUDGET:-600}"
[[ "$MP_BUDGET" =~ ^[1-9][0-9]*$ ]] || MP_BUDGET=600
MP_HARD="${WORKTREE_GC_MARKETPLACE_HARD_TIMEOUT:-$((MP_BUDGET + 30))}"
[[ "$MP_HARD" =~ ^[1-9][0-9]*$ ]] || MP_HARD=$((MP_BUDGET + 30))
# Reaping the leader alone says nothing about descendants. Inspect states
# directly: signal 0 can still find zombies (or report EPERM on macOS).
group_wait='
  use Time::HiRes qw(clock_gettime CLOCK_MONOTONIC);
  sub wait_group {
    my ($pid, $label) = @_;
    my $end = clock_gettime(CLOCK_MONOTONIC) + 3;
    do {
      my $reaped = waitpid($pid, WNOHANG) != 0;
      my $live = 0;
      if (open my $ps, "-|", "ps", "-A", "-o", "pgid=,stat=") {
        while (<$ps>) {
          $live = 1 if /^\s*$pid\s+[^Z\s]/;
        }
        return if close($ps) && $reaped && !$live;
      }
      select undef, undef, undef, 0.05;
    } while (clock_gettime(CLOCK_MONOTONIC) < $end);
    warn "$label: could not confirm group $pid stopped within 3s after KILL\n";
  }
'
perl -MPOSIX=:sys_wait_h,:signal_h -e "$group_wait" -e '
  my ($limit, @cmd) = @ARGV;
  # Hold shutdown signals until the child has its own group and the handlers are set.
  my $mask = POSIX::SigSet->new(SIGTERM, SIGINT, SIGHUP);
  my $old = POSIX::SigSet->new();
  sigprocmask(SIG_BLOCK, $mask, $old) or die "marketplace-backups: signal block failed: $!\n";
  my $pid = fork() // die "marketplace-backups: fork failed: $!\n";
  if (!$pid) {
    POSIX::setpgid(0, 0); sigprocmask(SIG_SETMASK, $old);
    exec @cmd or die "marketplace-backups: exec failed: $!\n";
  }
  POSIX::setpgid($pid, $pid);
  my $stop = sub {
    my ($code, $reason) = @_;
    local $SIG{TERM} = "IGNORE"; local $SIG{INT} = "IGNORE";
    local $SIG{HUP} = "IGNORE"; local $SIG{ALRM} = "IGNORE";
    alarm 0;
    print "marketplace-backups: $reason; killing the step\n";
    kill "TERM", -$pid; sleep 2; kill "KILL", -$pid;
    wait_group($pid, "marketplace-backups"); exit $code;
  };
  $SIG{TERM} = sub { $stop->(143, "TERM") };
  $SIG{INT} = sub { $stop->(130, "INT") };
  $SIG{HUP} = sub { $stop->(129, "HUP") };
  $SIG{ALRM} = sub { $stop->(124, "TIMEOUT after ${limit}s") };
  alarm $limit;
  sigprocmask(SIG_SETMASK, $old);
  waitpid($pid, 0);
  alarm 0;
  exit(WIFEXITED($?) ? WEXITSTATUS($?) : 128 + WTERMSIG($?));
' "$MP_HARD" "$PYTHON" "$HERE/lib/marketplace-backup-gc.py" "${CODEX_HOME:-$HOME/.codex}" \
  --lock "$LOCK.marketplace-backups" --min-age "$min_age" --keep 3 --deadline "$(($(date +%s) + MP_BUDGET))" \
  --lsof "${WORKTREE_GC_MARKETPLACE_LSOF:-lsof}" \
  >> "$NIGHTLY_RECEIPT" 2>&1 &
supervisor_pid=$!
if [[ -n "$pending_signal" ]]; then
  forward_signal "${pending_signal%:*}" "${pending_signal#*:}"
fi
marketplace_rc=0
wait "$supervisor_pid" || marketplace_rc=$?
supervisor_pid=
if (( marketplace_rc != 0 )); then
  echo "marketplace-backups: ERROR step exit $marketplace_rc" >> "$NIGHTLY_RECEIPT"
fi
if [[ "$receipt_kind" == marketplace-hourly ]]; then
  cat "$NIGHTLY_RECEIPT" || exit 2
  # Strict names and liveness checks keep unrelated or in-flight receipts out of rotation.
  "$PYTHON" - "$receipt_dir" <<'ROTATE_HOURLY' || echo 'marketplace-backups: WARN hourly receipt rotation failed' >&2
import os
import re
import sys

root = sys.argv[1]
receipts = []
with os.scandir(root) as entries:
    for entry in entries:
        match = re.fullmatch(r'marketplace-hourly-[0-9]{8}T[0-9]{6}-([1-9][0-9]{0,8})[.]log', entry.name)
        if match and entry.is_file(follow_symlinks=False):
            receipts.append((entry.name, int(match[1])))

for name, pid in sorted(receipts, reverse=True)[48:]:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        try:
            os.unlink(os.path.join(root, name))
        except FileNotFoundError:
            pass  # A concurrent rotation already expired this log.
    except PermissionError:
        pass  # Keep receipts for any process we cannot inspect.
ROTATE_HOURLY
  exit "$marketplace_rc"
fi
started="$(date +%s)"
# Capture the actual apply rows and raw exit; KEEP-only 3 is normalized below.
perl -MFcntl=:flock -MPOSIX=:sys_wait_h,:signal_h -e "$group_wait" -e '
  my ($lock, $limit, @cmd) = @ARGV;
  my $fh;
  if (!open($fh, ">>", $lock)) {
    print STDERR "worktree-gc-nightly: SKIP cannot open worktree-gc lock $lock ($!); next night retries\n";
    exit 0;
  }
  if (!flock($fh, LOCK_EX | LOCK_NB)) {
    print STDERR "worktree-gc-nightly: SKIP worktree-gc lock held ($lock); next night retries\n";
    exit 0;
  }
  # Block shutdown signals until the child owns its group and handlers are ready.
  my $mask = POSIX::SigSet->new(SIGTERM, SIGINT, SIGHUP);
  my $old = POSIX::SigSet->new();
  sigprocmask(SIG_BLOCK, $mask, $old) or die "signal block failed: $!";
  pipe(my $ready, my $writer) or die "pipe failed: $!";
  my $pid = fork() // die "worktree-gc-nightly: fork failed: $!\n";
  if (!$pid) {
    close $ready;
    POSIX::setpgid(0, 0) == 0 or die "process group failed: $!";
    print $writer "ready\n"; close $writer;
    sigprocmask(SIG_SETMASK, $old);
    exec @cmd or die "worktree-gc-nightly: exec failed: $!\n";
  }
  close $writer;
  my $stop = sub {
    my ($code, $reason) = @_;
    local $SIG{TERM} = "IGNORE"; local $SIG{INT} = "IGNORE";
    local $SIG{HUP} = "IGNORE"; local $SIG{ALRM} = "IGNORE";
    alarm 0;
    print STDERR "worktree-gc-nightly: $reason; killing the prune\n";
    kill "TERM", -$pid; sleep 5; kill "KILL", -$pid;
    wait_group($pid, "worktree-gc-nightly"); flock($fh, LOCK_UN); exit $code;
  };
  $SIG{TERM} = sub { $stop->(143, "TERM") };
  $SIG{INT} = sub { $stop->(130, "INT") };
  $SIG{HUP} = sub { $stop->(129, "HUP") };
  $SIG{ALRM} = sub { $stop->(124, "TIMEOUT after ${limit}s") };
  (<$ready> // "") eq "ready\n" or die "child group not ready";
  close $ready;
  sigprocmask(SIG_SETMASK, $old);
  alarm $limit;
  waitpid($pid, 0);
  alarm 0;
  my $rc = WIFEXITED($?) ? WEXITSTATUS($?) : 128 + WTERMSIG($?);
  flock($fh, LOCK_UN);
  # 3 = completed with KEEP-unpushed; 4 = PARTIAL (budget reached, cursor saved).
  # A runtime crash (1) remains a failure.
  print STDERR "worktree-gc-nightly: FAILED gc exit $rc\n" if $rc && $rc != 3 && $rc != 4;
  exit $rc;
' "$LOCK" "$LIMIT" /bin/bash -c '
  script=$1 plan_deadline=$2 apply_deadline=$3; shift 3
  WORKTREE_GC_DEADLINE=$plan_deadline /bin/bash "$script" --prune-plan --verdicts-only "$@"
  plan_rc=$?
  [[ "$plan_rc" == 0 || "$plan_rc" == 3 || "$plan_rc" == 4 ]] || exit "$plan_rc"
  WORKTREE_GC_NIGHTLY_NOTICE=1 WORKTREE_GC_DEADLINE=$apply_deadline exec /bin/bash "$script" --apply "$@"
' nightly "$GC_SCRIPT" "$((started + BUDGET / 3))" "$((started + BUDGET))" "$@" >> "$NIGHTLY_RECEIPT" 2>&1 &
supervisor_pid=$!
if [[ -n "$pending_signal" ]]; then
  forward_signal "${pending_signal%:*}" "${pending_signal#*:}"
fi
wait "$supervisor_pid"
rc=$?
cat "$NIGHTLY_RECEIPT"
# 3 becomes 0. 4 (PARTIAL) stays 4, so launchd's last exit tells a resumable night from a timeout.
[[ "$rc" != 3 ]] || rc=0
exit "$rc"
