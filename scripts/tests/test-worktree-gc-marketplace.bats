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
  [ -d "$(MP)/marketplace-other" ] && [ -f "$(MP)/marketplace-backup-file" ] && [ -d "$CODEX_HOME/.tmp/unrelated" ]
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
  [ -d "$(MP)/marketplace-backup-1h" ] && [ -d "$(MP)/marketplace-backup-1h55m" ]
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
  [[ "$output" == *'own process not listed'* ]] || false
  [ -d "$(MP)/marketplace-backup-6h" ]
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
  [[ "$output" == *'deadline reached; 2 left for the next night'* && "$output" == *'removed=0 kept=5 '* ]] || false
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
assert 'scripts/lib/marketplace-backup-gc.py' in json.load(open(root+'/scripts/release/shipped-paths.json'))['support']
PY
  [ "$status" -eq 0 ]
  grep -q 'marketplace-backups: removed=' "$REPO_ROOT/docs/worktree-gc.md"
}
