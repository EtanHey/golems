#!/usr/bin/env bats
load lib/worktree-gc-fixtures

process_fixture() {
  mkdir -p "$HOME/Gits" "$TEST_ROOT/bin"
  mv "$(make_fixture_repo sample)" "$HOME/Gits/"
  repo="$HOME/Gits/sample"
  worktree="$(add_branch_worktree "$repo" candidate)"
  hold_fixture_cwd "$worktree"
  # Inspect only the child we started. Other processes may come and go on a busy host.
  printf '#!/bin/sh\nexec "%s" -p %s -o pid=,stat=,lstart=\n' "$(command -v ps)" "$cwd_holder_pid" > "$TEST_ROOT/bin/ps"
  printf '#!/bin/sh\necho look >> "%s/looks"\nexec "%s" -a -p %s -d cwd -Fpn\n' \
    "$TEST_ROOT" "$(command -v lsof)" "$cwd_holder_pid" > "$TEST_ROOT/bin/lsof"
  chmod +x "$TEST_ROOT/bin/ps" "$TEST_ROOT/bin/lsof"
}

run_process_cleanup() {
  run env -i PATH="$TEST_ROOT/bin:$PATH" HOME="$HOME" GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 \
    GC_ENV_SCRUB="$GC_ENV_SCRUB" GC_FIXTURE_ROOT="$GC_FIXTURE_ROOT" GC_SOURCE="$GC_SOURCE" \
    GC_FIXTURE_AGE="$GC_FIXTURE_AGE" WORKTREE_GC_T3_DB="$WORKTREE_GC_T3_DB" \
    WORKTREE_GC_LOG_DIR="$TEST_ROOT/log" WORKTREE_GC_REPORT_DIR="$WORKTREE_GC_REPORT_DIR" \
    "$WORKTREE_GC" --apply --idle-hours 0
  [ "$status" -eq 0 ]
}

@test "a running process keeps only its own worktree" {
  process_fixture
  other="$(add_branch_worktree "$repo" sibling)"
  run_process_cleanup
  grep -F " · $worktree · " <<< "$output" | grep -F " · KEEP-live · a running process has its cwd inside the worktree"
  [ -d "$worktree" ]
  grep -F " · $other · " <<< "$output" | grep -F " · REMOVED · "
  [ ! -e "$other" ]
  [ "$(wc -l < "$TEST_ROOT/looks")" -eq 3 ] # Both candidates, plus a last look before removal.
}

@test "an unreadable process list keeps every candidate" {
  process_fixture
  other="$(add_branch_worktree "$repo" sibling)"
  printf '#!/bin/sh\nexit 1\n' > "$TEST_ROOT/bin/ps"
  run_process_cleanup
  for tree in "$worktree" "$other"; do
    grep -F " · $tree · " <<< "$output" | grep -F " · KEEP-undetermined · ps failed;"
    [ -d "$tree" ]
  done
}

@test "R2d undetermined non-git paths appear in the owner report" {
  path="$TEST_ROOT/broken"
  mkdir -p "$path" "$WORKTREE_GC_REPORT_DIR"
  journal="$TEST_ROOT/journal.jsonl"
  : > "$journal"
  run python3 "$REPO_ROOT/scripts/lib/worktree-gc-state.py" add "$journal" fixture "$path" candidate \
    KEEP-undetermined 'cannot resolve HEAD'
  [ "$status" -eq 0 ]
  run python3 "$REPO_ROOT/scripts/lib/worktree-gc-state.py" finish "$journal" "$WORKTREE_GC_REPORT_DIR" 0 1
  [ "$status" -eq 0 ]
  python3 - "$WORKTREE_GC_REPORT_DIR/latest.json" "$WORKTREE_GC_REPORT_DIR/latest.md" "$path" <<'PY'
import json, sys
row, = json.load(open(sys.argv[1]))['owners']['fixture']
assert row['path'] == sys.argv[3] and row['branch'] == 'unknown'
assert row['birth_epoch'] is None and row['reason'] == 'KEEP-undetermined'
assert row['detail'] == 'cannot resolve HEAD'
assert row['path'] in open(sys.argv[2]).read()
PY
}

@test "R2d undetermined rows and reasons appear in owner reports even for young worktrees" {
  process_fixture
  printf '#!/bin/sh\nexit 1\n' > "$TEST_ROOT/bin/ps"
  run_process_cleanup
  [[ "$output" == *" · KEEP-undetermined · ps failed;"* ]] || return 1
  [ -d "$worktree" ]
  python3 - "$WORKTREE_GC_REPORT_DIR/latest.json" "$WORKTREE_GC_REPORT_DIR/latest.md" "$worktree" <<'PY'
import json, sys
row, = json.load(open(sys.argv[1]))['owners']['sample']
assert row['path'] == sys.argv[3]
assert row['reason'] == 'KEEP-undetermined' and 'ps failed' in row['detail']
markdown = open(sys.argv[2]).read()
assert row['path'] in markdown and row['reason'] in markdown and row['detail'] in markdown
PY
}
