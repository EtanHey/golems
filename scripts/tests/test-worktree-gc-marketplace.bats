#!/usr/bin/env bats
# The nightly prunes Codex's leftover plugin-marketplace backups
# (<CODEX_HOME>/.tmp/marketplaces/marketplace-backup-*): only real directories, older than
# 2 hours, never the newest 3, never one a process holds open, never through a symlink.
load lib/worktree-gc-fixtures

MP() { printf '%s\n' "$CODEX_HOME/.tmp/marketplaces"; }

# backup <name> <age-hours>: a small clone-shaped tree, its top-level mtime set last.
backup() {
  local dir; dir="$(MP)/$1"
  mkdir -p "$dir/.git/objects" "$dir/sub"
  printf 'ref\n' > "$dir/.git/HEAD"
  printf 'data\n' > "$dir/sub/file"
  age "$dir" "$2"
}

age() {
  python3 -c 'import os,sys,time; t=time.time()-float(sys.argv[2])*3600; os.utime(sys.argv[1],(t,t),follow_symlinks=False)' "$1" "$2"
}

stub_gc() {
  stub="$TEST_ROOT/stub"
  printf '#!/bin/bash\n%s\nexit 0\n' "${1:-}" > "$stub"
  make_nightly_pin "$stub"
}

run_helper() {
  run python3 "$REPO_ROOT/scripts/lib/marketplace-backup-gc.py" "$CODEX_HOME" --lock "$TEST_ROOT/mp.lock" "$@"
}

@test "marketplace: the nightly removes only old real backup dirs, keeps the newest 3, skips held and symlinked ones" {
  mkdir -p "$(MP)" "$TEST_ROOT/outside"
  printf 'keep me\n' > "$TEST_ROOT/outside/precious"
  backup marketplace-backup-young 0.5
  for h in 3 4 5 6 7; do backup "marketplace-backup-${h}h" "$h"; done
  # A removed backup that links out: the link goes, its target stays.
  ln -s "$TEST_ROOT/outside" "$(MP)/marketplace-backup-5h/sub/out"
  age "$(MP)/marketplace-backup-5h" 5
  backup marketplace-backup-held 8
  ln -s "$TEST_ROOT/outside" "$(MP)/marketplace-backup-link"
  mkdir "$(MP)/marketplace-other"; age "$(MP)/marketplace-other" 9
  printf 'x\n' > "$(MP)/marketplace-backup-file"; age "$(MP)/marketplace-backup-file" 9
  mkdir -p "$CODEX_HOME/.tmp/unrelated"; age "$CODEX_HOME/.tmp/unrelated" 9
  # Hold a file deep inside one candidate open (stdin of a sleeping process).
  sleep 60 < "$(MP)/marketplace-backup-held/sub/file" >/dev/null 2>&1 3>&- &
  holder=$!
  stub_gc
  export GOLEMS_WORKTREE_GC_NOTIFY="$TEST_ROOT/inbox"
  run bash "$NIGHTLY_PIN/scripts/worktree-gc-nightly.sh"
  kill "$holder" 2>/dev/null || true
  [ "$status" -eq 0 ]
  [[ "$output" == *"marketplace-backups: removed=3 kept=3 freed="*"GiB skipped_open=1"* ]] || false
  for gone in 5h 6h 7h; do [ ! -e "$(MP)/marketplace-backup-$gone" ]; done
  for kept in young 3h 4h held; do [ -d "$(MP)/marketplace-backup-$kept/sub" ]; done
  [ -L "$(MP)/marketplace-backup-link" ]
  [ "$(cat "$TEST_ROOT/outside/precious")" = 'keep me' ]
  [ -d "$(MP)/marketplace-other" ]
  [ -f "$(MP)/marketplace-backup-file" ]
  [ -d "$CODEX_HOME/.tmp/unrelated" ]
  # The receipt and the notifier carry the line when something was removed.
  receipt="$(ls "$HOME"/.local/state/golems/worktree-gc/nightly-*.log)"
  grep -q '^marketplace-backups: removed=3 kept=3 ' "$receipt"
  [[ "$(cat "$GOLEMS_WORKTREE_GC_NOTIFY")" == 'worktree-gc removed=0 · marketplace-backups: removed=3 kept=3 freed='*'GiB skipped_open=1 receipt='* ]] || false
}

@test "marketplace: the newest 3 survive even when every backup is old" {
  mkdir -p "$(MP)"
  for h in 5 6 7 8; do backup "marketplace-backup-${h}h" "$h"; done
  run_helper
  [ "$status" -eq 0 ]
  [[ "$output" == *"removed=1 kept=3 "* ]] || false
  [ ! -e "$(MP)/marketplace-backup-8h" ]
  for h in 5 6 7; do [ -d "$(MP)/marketplace-backup-${h}h" ]; done
  run_helper
  [[ "$output" == 'marketplace-backups: removed=0 kept=3 freed=0.00GiB skipped_open=0' ]] || false
}

@test "marketplace: a backup under 2 hours old stays even outside the newest 3" {
  mkdir -p "$(MP)"
  for n in 1 2 3; do backup "marketplace-backup-new$n" 0.1; done
  backup marketplace-backup-1h 1
  backup marketplace-backup-1h55m 1.92
  backup marketplace-backup-3h 3
  run_helper
  [ "$status" -eq 0 ]
  [[ "$output" == *"removed=1 kept=5 "* ]] || false
  [ ! -e "$(MP)/marketplace-backup-3h" ]
  [ -d "$(MP)/marketplace-backup-1h" ]
  [ -d "$(MP)/marketplace-backup-1h55m" ]
}

@test "marketplace hourly: removes a 31-minute backup and keeps a 29-minute backup" {
  for n in 1 2 3; do backup "marketplace-backup-new$n" 0.1; done
  backup marketplace-backup-29m 0.4833
  backup marketplace-backup-31m 0.5167
  stub_gc 'echo UNEXPECTED-WORKTREE-PASS'
  run bash "$NIGHTLY_PIN/scripts/worktree-gc-nightly.sh" --marketplace-only
  [ "$status" -eq 0 ]
  [[ "$output" == *'marketplace-backups: removed=1 kept=4 '* ]] || false
  [[ "$output" != *'UNEXPECTED-WORKTREE-PASS'* ]] || false
  [ -d "$(MP)/marketplace-backup-29m" ]
  [ ! -e "$(MP)/marketplace-backup-31m" ]
}

@test "marketplace hourly: keeps the newest 3 even when they are past the floor" {
  for h in 0.6 0.7 0.8 0.9; do backup "marketplace-backup-$h" "$h"; done
  stub_gc
  run bash "$NIGHTLY_PIN/scripts/worktree-gc-nightly.sh" --marketplace-only
  [ "$status" -eq 0 ]
  [[ "$output" == *'marketplace-backups: removed=1 kept=3 '* ]] || false
  for h in 0.6 0.7 0.8; do [ -d "$(MP)/marketplace-backup-$h" ]; done
  [ ! -e "$(MP)/marketplace-backup-0.9" ]
}

@test "marketplace hourly: skips promptly when the shared marketplace lock is held" {
  for h in 3 4 5 6; do backup "marketplace-backup-${h}h" "$h"; done
  stub_gc 'echo UNEXPECTED-WORKTREE-PASS'
  run python3 - "$GOLEMS_WORKTREE_GC_LOCK.marketplace-backups" "$NIGHTLY_PIN/scripts/marketplace-gc-hourly.sh" <<'PY_LOCK'
import fcntl
import subprocess
import sys

with open(sys.argv[1], 'a') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    sys.exit(subprocess.run(['bash', sys.argv[2]], timeout=10).returncode)
PY_LOCK
  [ "$status" -eq 0 ]
  [[ "$output" == *'marketplace-backups: SKIP another run holds the lock'* ]] || false
  [[ "$output" != *'UNEXPECTED-WORKTREE-PASS'* ]] || false
  [ -d "$(MP)/marketplace-backup-6h" ]
}

@test "marketplace hourly: an active hourly prune cannot suppress the nightly worktree pass" {
  for h in 3 4 5 6; do backup "marketplace-backup-${h}h" "$h"; done
  stub_gc 'echo "WORKTREE-PASS $1"'
  export HOURLY_LSOF_READY="$TEST_ROOT/hourly-in-lsof"
  export HOURLY_LSOF_RELEASE="$TEST_ROOT/release-hourly"
  cat > "$TEST_ROOT/gated-lsof" <<'LSOF'
#!/bin/bash
: > "$HOURLY_LSOF_READY"
while [[ ! -e "$HOURLY_LSOF_RELEASE" ]]; do sleep 0.05; done
exit 1
LSOF
  chmod +x "$TEST_ROOT/gated-lsof"

  run python3 - "$NIGHTLY_PIN/scripts" "$TEST_ROOT/gated-lsof" <<'PY_RACE'
import os
from pathlib import Path
import subprocess
import sys
import time

scripts, lsof = sys.argv[1:]
ready = Path(os.environ['HOURLY_LSOF_READY'])
release = Path(os.environ['HOURLY_LSOF_RELEASE'])
with subprocess.Popen(['bash', scripts + '/marketplace-gc-hourly.sh'],
                      env=dict(os.environ, WORKTREE_GC_MARKETPLACE_LSOF=lsof),
                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as hourly:
    try:
        deadline = time.monotonic() + 5
        while not ready.exists() and time.monotonic() < deadline and hourly.poll() is None:
            time.sleep(0.05)
        assert ready.exists() and hourly.poll() is None, 'hourly did not reach lsof with the lock held'
        nightly = subprocess.run(['bash', scripts + '/worktree-gc-nightly.sh'], timeout=8)
        assert nightly.returncode == 0, nightly.returncode
        assert hourly.poll() is None, 'hourly left the gate before the nightly finished'
    finally:
        release.touch()
        output, _ = hourly.communicate(timeout=10)
        assert hourly.returncode == 0, output
PY_RACE
  [ "$status" -eq 0 ]
  [[ "$output" == *'marketplace-backups: SKIP another run holds the lock'* ]] || false
  [[ "$output" == *'WORKTREE-PASS --prune-plan'* ]] || false
  [[ "$output" == *'WORKTREE-PASS --apply'* ]] || false
  [ -d "$(MP)/marketplace-backup-6h" ]
}

@test "marketplace hourly: the launchd entry point emits an hourly receipt without invoking the worktree pass" {
  stub_gc 'echo UNEXPECTED-WORKTREE-PASS'
  run bash "$NIGHTLY_PIN/scripts/marketplace-gc-hourly.sh"
  [ "$status" -eq 0 ]
  [[ "$output" == *'marketplace-backups: removed=0 kept=0 '* ]] || false
  [[ "$output" != *'UNEXPECTED-WORKTREE-PASS'* ]] || false
  grep -q '^marketplace-backups: removed=0 kept=0 ' "$HOME"/.local/state/golems/worktree-gc/marketplace-hourly-*.log
}

@test "marketplace hourly: rotates old hourly receipts and preserves other files" {
  stub_gc
  export GOLEMS_WORKTREE_GC_RECEIPT_DIR="$TEST_ROOT/receipts"
  mkdir -p "$GOLEMS_WORKTREE_GC_RECEIPT_DIR"
  local receipt_dir="$GOLEMS_WORKTREE_GC_RECEIPT_DIR"
  local n stamp
  for ((n=0; n<50; n++)); do
    printf -v stamp '20250101T0000%02d' "$n"
    : > "$receipt_dir/marketplace-hourly-$stamp-90000000.log"
  done
  : > "$receipt_dir/nightly-20250101T000000-90000000.log"
  : > "$receipt_dir/marketplace-hourly-manual.log"
  : > "$receipt_dir/marketplace-hourly-20250101T000000-$$.log"
  ln -s "$receipt_dir/nightly-20250101T000000-90000000.log" "$receipt_dir/marketplace-hourly-20250101T000000-90000001.log"

  run bash "$NIGHTLY_PIN/scripts/marketplace-gc-hourly.sh"
  [ "$status" -eq 0 ]
  [ ! -e "$receipt_dir/marketplace-hourly-20250101T000002-90000000.log" ]
  [ -f "$receipt_dir/marketplace-hourly-20250101T000003-90000000.log" ]
  [ -f "$receipt_dir/marketplace-hourly-20250101T000049-90000000.log" ]
  [ -f "$receipt_dir/nightly-20250101T000000-90000000.log" ]
  [ -f "$receipt_dir/marketplace-hourly-manual.log" ]
  [ -f "$receipt_dir/marketplace-hourly-20250101T000000-$$.log" ]
  [ -L "$receipt_dir/marketplace-hourly-20250101T000000-90000001.log" ]
}

@test "marketplace: a quiet night stays silent in the notifier" {
  stub_gc
  export GOLEMS_WORKTREE_GC_NOTIFY="$TEST_ROOT/inbox"
  run bash "$NIGHTLY_PIN/scripts/worktree-gc-nightly.sh"
  [ "$status" -eq 0 ]
  [[ "$output" == *'marketplace-backups: removed=0 kept=0 freed=0.00GiB skipped_open=0'* ]] || false
  [ ! -e "$GOLEMS_WORKTREE_GC_NOTIFY" ]
}

@test "marketplace: an unproven open-file check removes nothing" {
  mkdir -p "$(MP)"
  for h in 3 4 5 6; do backup "marketplace-backup-${h}h" "$h"; done
  run_helper --lsof "$TEST_ROOT/no-such-lsof"
  [ "$status" -eq 0 ]
  [[ "$output" == *'removed=0 kept=4 '* && "$output" == *'SKIP open-file check unavailable'* ]] || false
  [ -d "$(MP)/marketplace-backup-6h" ]
  printf '#!/bin/bash\necho p1\necho n/x\n' > "$TEST_ROOT/fake-lsof"; chmod +x "$TEST_ROOT/fake-lsof"
  run_helper --lsof "$TEST_ROOT/fake-lsof"
  [[ "$output" == *'malformed lsof output'* ]] || false
  [ -d "$(MP)/marketplace-backup-6h" ]
}

# run_patched <python patch> [helper args]: run the real helper in-process (runpy) after the
# patch installs a synchronization hook. MP and OUT are available to the patch.
run_patched() {
  local patch="$1"; shift
  run env PATCH="$patch" MP="$(MP)" OUT="$TEST_ROOT/out" python3 - "$REPO_ROOT/scripts/lib/marketplace-backup-gc.py" \
    "$CODEX_HOME" --lock "$TEST_ROOT/mp.lock" "$@" <<'PY'
import glob, os, runpy, subprocess, sys, time
MP, OUT = os.environ['MP'], os.environ['OUT']
exec(os.environ['PATCH'])
sys.argv = sys.argv[1:]
try:
    runpy.run_path(sys.argv[0], run_name='__main__')
except SystemExit:
    pass
PY
}

@test "marketplace r1 P1: a backup moved out of marketplaces mid-delete keeps every file" {
  mkdir -p "$(MP)"
  for h in 3 4 5 6; do backup "marketplace-backup-${h}h" "$h"; done
  run_patched '
real_scandir = os.scandir
target = os.lstat(os.path.join(MP, "marketplace-backup-6h")).st_ino
def spy(p="."):
    # As soon as the helper lists the opened tree, move that tree outside marketplaces.
    if isinstance(p, int) and os.fstat(p).st_ino == target and not os.path.exists(OUT):
        for c in [os.path.join(MP, "marketplace-backup-6h")] + glob.glob(os.path.join(MP, ".gc-quarantine-*", "marketplace-backup-6h")):
            if os.path.isdir(c) and os.lstat(c).st_ino == target:
                os.rename(c, OUT)
                break
    return real_scandir(p)
os.scandir = spy
'
  [ "$status" -eq 0 ]
  [ -f "$TEST_ROOT/out/sub/file" ]
  [ -f "$TEST_ROOT/out/.git/HEAD" ]
  [[ "$output" == *'KEEP marketplace-backup-6h'* ]] || false
}

@test "marketplace r1 P2: a fresh directory swapped in under a candidate's name is not deleted" {
  mkdir -p "$(MP)"
  for h in 3 4 5 6; do backup "marketplace-backup-${h}h" "$h"; done
  run_patched '
real_run = subprocess.run
def spy(cmd, *a, **k):
    if cmd[0].endswith("lsof") and not os.path.exists(OUT):
        t = os.path.join(MP, "marketplace-backup-6h")
        os.rename(t, OUT); os.mkdir(t)
        open(os.path.join(t, "fresh"), "w").write("new")
    return real_run(cmd, *a, **k)
subprocess.run = spy
'
  [ "$status" -eq 0 ]
  [ -f "$(MP)/marketplace-backup-6h/fresh" ]
  [ -f "$TEST_ROOT/out/sub/file" ]
  [[ "$output" == *'removed=0 '* ]] || false
}

@test "marketplace r1 P2: a retained backup moved onto a candidate's name survives" {
  mkdir -p "$(MP)"
  backup marketplace-backup-young 0.5
  for h in 3 4 5 6 7; do backup "marketplace-backup-${h}h" "$h"; done
  run_patched '
real_run = subprocess.run
def spy(cmd, *a, **k):
    if cmd[0].endswith("lsof") and not os.path.exists(OUT):
        os.rename(os.path.join(MP, "marketplace-backup-7h"), OUT)
        os.rename(os.path.join(MP, "marketplace-backup-young"), os.path.join(MP, "marketplace-backup-7h"))
    return real_run(cmd, *a, **k)
subprocess.run = spy
'
  [ "$status" -eq 0 ]
  # The young tree now named 7h is one of the newest 3 in the fresh listing and stays;
  # 5h and 6h were eligible, with the same identity, on both sides of the snapshot.
  [ -f "$(MP)/marketplace-backup-7h/sub/file" ]
  [ ! -e "$(MP)/marketplace-backup-5h" ]
  [ ! -e "$(MP)/marketplace-backup-6h" ]
  [[ "$output" == *'removed=2 kept=3 '* ]] || false
}

@test "marketplace r1 P3: held-open backups whose names lsof escapes are kept" {
  mkdir -p "$(MP)"
  for n in 1 2 3; do backup "marketplace-backup-new$n" 0.1; done
  run python3 - "$(MP)" "$REPO_ROOT/scripts/lib/marketplace-backup-gc.py" "$CODEX_HOME" "$TEST_ROOT/mp.lock" <<'PY'
import os, subprocess, sys, time
mp, helper, home, lock = sys.argv[1:]
names = ['marketplace-backup-old\nsecond', 'marketplace-backup-ctl\x01', 'marketplace-backup-back\\slash',
         'marketplace-backup-sp ace', 'marketplace-backup-été']
held = []
for name in names:
    d = os.path.join(mp, name); os.makedirs(os.path.join(d, 'sub'))
    with open(os.path.join(d, 'sub', 'file'), 'w') as f: f.write('data')
    t = time.time() - 5 * 3600; os.utime(d, (t, t))
    held.append(open(os.path.join(d, 'sub', 'file')))
out = subprocess.run([sys.executable, helper, home, '--lock', lock], capture_output=True, text=True).stdout
print(out)
missing = [n for n in names if not os.path.exists(os.path.join(mp, n, 'sub', 'file'))]
print('MISSING', repr(missing))
sys.exit(1 if missing else 0)
PY
  echo "$output"
  [ "$status" -eq 0 ]
  [[ "$output" == *'kept 5 old backup(s) whose names lsof cannot match exactly'* ]] || false
}

@test "marketplace r1 P4: a partial or warning lsof listing that includes the helper is refused" {
  mkdir -p "$(MP)"
  for h in 3 4 5 6; do backup "marketplace-backup-${h}h" "$h"; done
  sleep 60 < "$(MP)/marketplace-backup-6h/sub/file" >/dev/null 2>&1 3>&- &
  holder=$!
  # Exit 1 with only the helper's own pid.
  printf '#!/bin/bash\nprintf "p%%s\\0\\n" "$PPID"\nexit 1\n' > "$TEST_ROOT/partial-lsof"
  # Exit 0 with only the helper's own pid (no lock file, so not a complete listing).
  printf '#!/bin/bash\nprintf "p%%s\\0\\n" "$PPID"\n' > "$TEST_ROOT/own-only-lsof"
  # A full real listing plus a warning on stderr.
  printf '#!/bin/bash\nlsof "$@"\necho "lsof: WARNING: can'"'"'t stat() nfs file system" >&2\n' > "$TEST_ROOT/warn-lsof"
  # The reviewer's exact fixture: NL framing, the helper's own pid, exit 1.
  printf '#!/bin/sh\nprintf "p%%s\\n" "$PPID"\nexit 1\n' > "$TEST_ROOT/nl-partial-lsof"
  chmod +x "$TEST_ROOT"/*-lsof
  for fake in nl-partial partial own-only warn; do
    run_helper --lsof "$TEST_ROOT/$fake-lsof"
    [[ "$output" == *'removed=0 kept=4 '*'SKIP open-file check unavailable'* ]] || { kill "$holder"; echo "$fake: $output"; false; }
    [ -f "$(MP)/marketplace-backup-6h/sub/file" ] || { kill "$holder"; false; }
  done
  kill "$holder" 2>/dev/null || true
}

@test "marketplace r1 P5: one slow tree stops at the deadline and is put back whole-named" {
  mkdir -p "$(MP)"
  for h in 3 4 5; do backup "marketplace-backup-${h}h" "$h"; done
  backup marketplace-backup-6h 6
  for n in $(seq 50); do printf 'x\n' > "$(MP)/marketplace-backup-6h/f$n"; done
  age "$(MP)/marketplace-backup-6h" 6
  start=$(date +%s)
  # A 6 s whole-second deadline leaves well over the 2 s the open-file check needs even when
  # `date +%s` truncates almost a second and the interpreter is slow to start (CI saw a 3 s
  # deadline fall under the floor). Deleting all 50 files would take at least 10 s.
  run_patched '
real_unlink = os.unlink
def slow(*a, **k):
    time.sleep(0.2)
    return real_unlink(*a, **k)
os.unlink = slow
' --deadline "$((start + 6))"
  elapsed=$(( $(date +%s) - start ))
  echo "elapsed $elapsed; $output"
  [ "$status" -eq 0 ]
  (( elapsed < 9 )) || return 1
  [ -d "$(MP)/marketplace-backup-6h" ]
  [[ "$output" == *'deadline reached inside marketplace-backup-6h; put it back'* ]] || false
  [ -z "$(ls -A "$(MP)" | grep '^\.gc-quarantine-' || true)" ]
}

@test "marketplace r1 P5: a hung step is killed with its process group and the worktree pass still starts" {
  mkdir -p "$(MP)"
  for h in 3 4 5 6; do backup "marketplace-backup-${h}h" "$h"; done
  printf '#!/bin/bash\necho $$ > "%s/lsof.pid"\nexec sleep 30\n' "$TEST_ROOT" > "$TEST_ROOT/hang-lsof"
  chmod +x "$TEST_ROOT/hang-lsof"
  stub_gc "touch '$TEST_ROOT/gc-ran'"
  start=$(date +%s)
  run env WORKTREE_GC_MARKETPLACE_LSOF="$TEST_ROOT/hang-lsof" WORKTREE_GC_MARKETPLACE_HARD_TIMEOUT=2 \
    bash "$NIGHTLY_PIN/scripts/worktree-gc-nightly.sh"
  elapsed=$(( $(date +%s) - start ))
  [ "$status" -eq 0 ]
  [[ "$output" == *'marketplace-backups: TIMEOUT after 2s; killing the step'* ]] || false
  [ -f "$TEST_ROOT/gc-ran" ]
  (( elapsed < 15 )) || { echo "elapsed $elapsed"; false; }
  ! kill -0 "$(cat "$TEST_ROOT/lsof.pid")" 2>/dev/null || return 1
  [ -d "$(MP)/marketplace-backup-6h" ]
}

@test "marketplace: only literal fp. marks an open Darwin fileport" {
  for h in 3 4 5 6 7; do backup "marketplace-backup-${h}h" "$h"; done
  export held_file="$(MP)/marketplace-backup-6h/sub/file"
  export lock_file="$TEST_ROOT/mp.lock"
  cat > "$TEST_ROOT/fake-lsof" <<'LSOF'
#!/bin/bash
printf 'p%s\0\nf3\0n%s\0\nf%s\0n%s\0\n' "$PPID" "$lock_file" "$fd" "$held_file"
LSOF
  chmod +x "$TEST_ROOT/fake-lsof"
  export fd
  for fd in fp fp.. fpx fp.1; do
    run_helper --lsof "$TEST_ROOT/fake-lsof"
    echo "$fd: $output"
    [[ "$output" == *'removed=0 kept=5 '*'malformed lsof output'* ]] || false
    [ -f "$held_file" ]
    [ -f "$(MP)/marketplace-backup-7h/sub/file" ]
  done
  fd=fp.
  run_helper --lsof "$TEST_ROOT/fake-lsof"
  echo "$fd: $output"
  [[ "$output" == *'removed=1 kept=3 '*'skipped_open=1'* ]] || false
  [ -f "$held_file" ]
  [ ! -e "$(MP)/marketplace-backup-7h" ]
}

@test "marketplace r2 P2: a valid lock proof does not excuse a malformed lsof listing" {
  mkdir -p "$(MP)"
  for h in 3 4 5 6; do backup "marketplace-backup-${h}h" "$h"; done
  sleep 60 < "$(MP)/marketplace-backup-6h/sub/file" >/dev/null 2>&1 3>&- &
  holder=$!
  lock="$TEST_ROOT/mp.lock"
  # The reviewer's case: a valid own-pid/own-lock record, then an unknown tag. Exit 0, no stderr.
  printf '#!/bin/bash\nprintf "p%%s\\0\\nf3\\0n%%s\\0\\nzINVALID\\0\\n" "$PPID" "%s"\n' "$lock" > "$TEST_ROOT/ztail-lsof"
  # A name record with no fd record before it.
  printf '#!/bin/bash\nprintf "p%%s\\0\\nn%%s\\0\\n" "$PPID" "%s"\n' "$lock" > "$TEST_ROOT/nofd-lsof"
  # A file set before any process set.
  printf '#!/bin/bash\nprintf "f3\\0n%%s\\0\\np%%s\\0\\nf3\\0n%%s\\0\\n" "%s" "$PPID" "%s"\n' "$lock" "$lock" > "$TEST_ROOT/orphan-lsof"
  chmod +x "$TEST_ROOT"/*-lsof
  # Check every fake on a fresh copy of the held tree, and report each one that was accepted.
  accepted=""
  for fake in ztail nofd orphan; do
    [ -f "$(MP)/marketplace-backup-6h/sub/file" ] || { backup marketplace-backup-6h 6; kill "$holder"; sleep 60 < "$(MP)/marketplace-backup-6h/sub/file" >/dev/null 2>&1 3>&- & holder=$!; }
    run_helper --lsof "$TEST_ROOT/$fake-lsof"
    echo "$fake: $output"
    [[ "$output" == *'removed=0 kept=4 '*'SKIP open-file check unavailable (malformed lsof output)'* && -f "$(MP)/marketplace-backup-6h/sub/file" ]] || accepted+=" $fake"
  done
  [ -z "$accepted" ] || { kill "$holder"; echo "accepted:$accepted"; false; }
  # Control: the same proof without the bad record is accepted, and the held tree is skipped.
  printf '#!/bin/bash\nprintf "p%%s\\0\\nf3\\0n%%s\\0\\n" "$PPID" "%s"\nlsof -n -P -F0pfn\n' "$lock" > "$TEST_ROOT/good-lsof"
  chmod +x "$TEST_ROOT/good-lsof"
  run_helper --lsof "$TEST_ROOT/good-lsof"
  kill "$holder" 2>/dev/null || true
  [[ "$output" == *'removed=0 kept=3 '*'skipped_open=1'* ]] || { echo "good: $output"; false; }
}

@test "marketplace r2 P1: a subfolder swapped before it is opened stops the tree" {
  mkdir -p "$(MP)"
  for h in 3 4 5 6; do backup "marketplace-backup-${h}h" "$h"; done
  run_patched '
real_open = os.open
def swap(name, *a, **k):
    # Just before the helper opens sub, replace it with a fresh directory.
    if name == "sub" and "dir_fd" in k and not os.path.exists(OUT):
        os.rename("sub", OUT, src_dir_fd=k["dir_fd"])
        os.mkdir("sub", dir_fd=k["dir_fd"])
        f = real_open("sub/fresh", os.O_WRONLY | os.O_CREAT, 0o600, dir_fd=k["dir_fd"])
        os.write(f, b"new"); os.close(f)
    return real_open(name, *a, **k)
os.open = swap
'
  [ "$status" -eq 0 ]
  [ -f "$(MP)/marketplace-backup-6h/sub/fresh" ]
  [ -f "$TEST_ROOT/out/file" ]
  [[ "$output" == *'KEEP marketplace-backup-6h: changed while claimed; put it back'* ]] || false
}

@test "marketplace: a tree a killed run left in its quarantine is recovered" {
  mkdir -p "$(MP)"
  for n in 1 2 3; do backup "marketplace-backup-new$n" 0.1; done
  q="$(MP)/.gc-quarantine-99999-abcd"; mkdir -m 700 "$q"
  backup marketplace-backup-old 5
  mv "$(MP)/marketplace-backup-old" "$q/"
  run_helper
  [ "$status" -eq 0 ]
  [[ "$output" == *'recovered marketplace-backup-old from .gc-quarantine-99999-abcd'* && "$output" == *'removed=1 kept=3 '* ]] || false
  [ ! -e "$q" ]
  [ ! -e "$(MP)/marketplace-backup-old" ]
}

@test "marketplace: a symlinked marketplaces dir is refused and its target untouched" {
  mkdir -p "$CODEX_HOME/.tmp" "$TEST_ROOT/elsewhere/marketplace-backup-x"
  age "$TEST_ROOT/elsewhere/marketplace-backup-x" 9
  for n in a b c; do mkdir "$TEST_ROOT/elsewhere/marketplace-backup-$n"; age "$TEST_ROOT/elsewhere/marketplace-backup-$n" 9; done
  ln -s "$TEST_ROOT/elsewhere" "$(MP)"
  run_helper
  [ "$status" -eq 0 ]
  [[ "$output" == *'removed=0 '* && "$output" == *'SKIP cannot open'* ]] || false
  [ -d "$TEST_ROOT/elsewhere/marketplace-backup-x" ]
}

@test "marketplace: a passed deadline removes nothing and says what is left" {
  mkdir -p "$(MP)"
  for h in 3 4 5 6 7; do backup "marketplace-backup-${h}h" "$h"; done
  run_helper --deadline 1
  [ "$status" -eq 0 ]
  [[ "$output" == *'less than the open-file check needs'* && "$output" == *'removed=0 kept=5 '* ]] || false
  [ -d "$(MP)/marketplace-backup-7h" ]
}

@test "marketplace: the step runs before the worktree pass, so a timed-out night still frees the space" {
  mkdir -p "$(MP)"
  for h in 3 4 5 6; do backup "marketplace-backup-${h}h" "$h"; done
  stub_gc 'sleep 30'
  export GOLEMS_WORKTREE_GC_NOTIFY="$TEST_ROOT/inbox"
  run env WORKTREE_GC_NIGHTLY_TIMEOUT=2 WORKTREE_GC_NIGHTLY_BUDGET=1 bash "$NIGHTLY_PIN/scripts/worktree-gc-nightly.sh"
  [ "$status" -eq 124 ]
  [[ "$output" == *'marketplace-backups: removed=1 kept=3 '* ]] || false
  [ ! -e "$(MP)/marketplace-backup-6h" ]
  [[ "$(cat "$GOLEMS_WORKTREE_GC_NOTIFY")" == 'ALARM worktree-gc exit=124 '* ]] || false
}

@test "marketplace: a held step lock skips the step without blocking the night" {
  mkdir -p "$(MP)" "$(dirname "$GOLEMS_WORKTREE_GC_LOCK")"
  for h in 3 4 5 6; do backup "marketplace-backup-${h}h" "$h"; done
  stub_gc
  perl -MFcntl=:flock -e 'open(my $f, ">>", $ARGV[0]) or die; flock($f, LOCK_EX) or die; print "locked\n"; $| = 1; sleep 30' \
    "$GOLEMS_WORKTREE_GC_LOCK.marketplace-backups" > "$TEST_ROOT/locked" 2>&1 3>&- &
  locker=$!
  for _ in $(seq 50); do [ -s "$TEST_ROOT/locked" ] && break; perl -e 'select undef, undef, undef, 0.1'; done
  run bash "$NIGHTLY_PIN/scripts/worktree-gc-nightly.sh"
  kill "$locker" 2>/dev/null || true
  [ "$status" -eq 0 ]
  [[ "$output" == *'SKIP another run holds the lock'* ]] || false
  [ -d "$(MP)/marketplace-backup-6h" ]
}

@test "marketplace: the suite is registered, the helper ships, and the step is documented" {
  run python3 - "$REPO_ROOT" <<'PY'
import json,sys
root=sys.argv[1]
assert 'test-worktree-gc-marketplace.bats' in json.load(open(root+'/scripts/ci/bats-suites.json'))['run']
support = json.load(open(root+'/scripts/release/shipped-paths.json'))['support']
assert {'scripts/lib/marketplace-backup-gc.py', 'scripts/marketplace-gc-hourly.sh'} <= set(support)
PY
  [ "$status" -eq 0 ]
  grep -q 'marketplace-backups: removed=' "$REPO_ROOT/docs/worktree-gc.md"
}
