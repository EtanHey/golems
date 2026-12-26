#!/usr/bin/env bats
# Budget-aware nightly GC: a fleet too large for one night ends PARTIAL (exit 4) with a
# resume cursor instead of being killed at the hard timeout (124) before it reaches the tail.
load lib/worktree-gc-fixtures

nightly() {
  GOLEMS_HEAVY_LOCK="$TEST_ROOT/heavy-suite.lock" "$WORKTREE_GC_NIGHTLY" "$@"
}

cursor() { printf '%s\n' "$HOME/.local/state/golems/worktree-gc/cursor"; }

# Every `git status` inside a worktree whose path contains $SLOW_MATCH sleeps
# $SLOW_SECONDS: an expensive KEEP worktree, the shape that starved the M4 tail.
slow_status_git() {
  export REAL_GIT="$(command -v git)"
  mkdir -p "$TEST_ROOT/bin"
  cat > "$TEST_ROOT/bin/git" <<'SHIM'
#!/usr/bin/env bash
path=""; args=("$@")
for ((i = 0; i < ${#args[@]}; i++)); do
  [[ "${args[i]}" == -C ]] && path="${args[i+1]}"
  if [[ "${args[i]}" == status && "$path" == *"$SLOW_MATCH"* ]]; then
    sleep "$SLOW_SECONDS"
  fi
done
exec "$REAL_GIT" "$@"
SHIM
  chmod +x "$TEST_ROOT/bin/git"
  export PATH="$TEST_ROOT/bin:$PATH"
}

make_dirty() {
  printf 'local work\n' > "$1/uncommitted.txt"
}

@test "budget: an oversized night ends PARTIAL and the next night finishes from the cursor" {
  repo="$(make_fixture_repo budget)"
  keeps=()
  for n in 1 2 3 4; do
    keeps+=("$(add_branch_worktree "$repo" "a-keep-$n")")
    make_dirty "${keeps[$((n - 1))]}"
  done
  free1="$(add_branch_worktree "$repo" z-free-1)"
  free2="$(add_branch_worktree "$repo" z-free-2)"
  export SLOW_MATCH=/a-keep- SLOW_SECONDS=3
  slow_status_git
  # Sleep alone is 2 passes x 4 keeps x 3 s = 24 s = the hard limit, so a run with no
  # budget is always killed while apply is still on the keeps, before the free tail.
  export WORKTREE_GC_NIGHTLY_TIMEOUT=24 WORKTREE_GC_NIGHTLY_BUDGET=18

  run nightly --idle-hours 0 --repo "$repo"
  printf 'night 1 (exit %s):\n%s\n' "$status" "$output"
  [ "$status" -eq 4 ]
  [[ "$output" == *"PARTIAL: "*"/6, resumes at $repo/.worktrees/"* ]] || false
  [[ "$output" != *"TIMEOUT"* ]] || false
  [ -f "$(cursor)" ]
  # Portable mode read: GNU `stat -f` is filesystem status, not a format flag.
  [ "$(python3 -c 'import os,stat,sys; print(format(stat.S_IMODE(os.stat(sys.argv[1]).st_mode), "o"))' "$(cursor)")" = 600 ]
  [ -d "$free1" ] && [ -d "$free2" ]

  run nightly --idle-hours 0 --repo "$repo"
  printf 'night 2 (exit %s):\n%s\n' "$status" "$output"
  [ "$status" -eq 0 ]
  [[ "$output" == *"Resuming budgeted cycle at $repo"* ]] || false
  [[ "$output" == *" · $free1 · z-free-1 · "*"KEEP-announced"* ]] || false
  [[ "$output" == *" · $free2 · z-free-2 · "*"KEEP-announced"* ]] || false
  [ -d "$free1" ] && [ -d "$free2" ]
  [ ! -e "$(cursor)" ]
  for keep in "${keeps[@]}"; do
    [ -f "$keep/uncommitted.txt" ]
  done
}

@test "budget: KEEP worktrees are never removed across resumed partial nights" {
  repo="$(make_fixture_repo budget-keep)"
  dirty="$(add_branch_worktree "$repo" b-dirty)"
  make_dirty "$dirty"
  unpushed="$(add_branch_worktree "$repo" c-unpushed)"
  commit_fixture_file "$unpushed" local-only.txt
  unpushed_head="$(git -C "$unpushed" rev-parse HEAD)"
  detached="$repo/.worktrees/d-detached"
  git -C "$repo" worktree add -q --detach "$detached" origin/main
  commit_fixture_file "$detached" detached-only.txt
  detached_head="$(git -C "$detached" rev-parse HEAD)"
  free="$(add_branch_worktree "$repo" e-free)"
  # Freeze the fixture clock. On night 1, both budgeted passes see their deadline
  # as reached. GC still judges the first tree before checking the deadline.
  export FIXTURE_REAL_DATE="$(command -v date)"
  export FIXTURE_NOW="$("$FIXTURE_REAL_DATE" +%s)" FIXTURE_EXPIRE_BUDGET=1
  mkdir -p "$TEST_ROOT/bin"
  cat > "$TEST_ROOT/bin/date" <<'SHIM'
#!/usr/bin/env bash
if [[ $# -eq 1 && "$1" == +%s ]]; then
  if [[ "${FIXTURE_EXPIRE_BUDGET:-0}" == 1 && -n "${WORKTREE_GC_DEADLINE:-}" ]]; then
    printf '%s\n' "$WORKTREE_GC_DEADLINE"
  else
    printf '%s\n' "$FIXTURE_NOW"
  fi
  exit 0
fi
exec "$FIXTURE_REAL_DATE" "$@"
SHIM
  chmod +x "$TEST_ROOT/bin/date"
  export PATH="$TEST_ROOT/bin:$PATH"
  export WORKTREE_GC_NIGHTLY_TIMEOUT=120 WORKTREE_GC_NIGHTLY_BUDGET=30

  for night in 1 2; do
    run nightly --idle-hours 0 --repo "$repo"
    printf 'night %s (exit %s):\n%s\n' "$night" "$status" "$output"
    [ -f "$dirty/uncommitted.txt" ]
    [ "$(git -C "$unpushed" rev-parse HEAD)" = "$unpushed_head" ]
    [ "$(git -C "$detached" rev-parse HEAD)" = "$detached_head" ]
    if [[ "$night" == 1 ]]; then
      [ "$status" -eq 4 ]
      [[ "$output" == *"PARTIAL: 1/4, resumes at $unpushed"* ]] || false
      [ "$(cat "$(cursor)")" = "$(printf 'worktree-gc-cursor-v1\n%s\n%s' "$repo" "$unpushed")" ]
      [ -d "$free" ]
      unset FIXTURE_EXPIRE_BUDGET
    else
      [ "$status" -eq 0 ]
      [[ "$output" == *"Resuming budgeted cycle at $repo $unpushed"* ]] || false
      [[ "$output" == *" · $free · e-free · "*"KEEP-announced"* ]] || false
    fi
  done
  [ -d "$free" ]
  [ ! -e "$(cursor)" ]
  run git -C "$repo" worktree list --porcelain
  [[ "$output" == *"worktree $dirty"* && "$output" == *"worktree $unpushed"* && "$output" == *"worktree $detached"* ]] || false
}

@test "budget: a symlink made after apply's snapshot still keeps the worktree" {
  repo="$(make_fixture_repo late-link)"
  worktree="$(add_branch_worktree "$repo" late-link-branch)"
  export REAL_GIT="$(command -v git)" LATE_TARGET="$worktree" LATE_LINK="$HOME/.codex/late-link"
  mkdir -p "$HOME/.codex" "$TEST_ROOT/bin"
  # The first status inside the tree runs after apply took its run-start symlink
  # snapshot, so only a live check just before removal can see this link.
  cat > "$TEST_ROOT/bin/git" <<'SHIM'
#!/usr/bin/env bash
if [[ " $* " == *" status "* && " $* " == *" -C $LATE_TARGET "* && ! -L "$LATE_LINK" ]]; then
  ln -s "$LATE_TARGET" "$LATE_LINK"
fi
exec "$REAL_GIT" "$@"
SHIM
  chmod +x "$TEST_ROOT/bin/git"
  run env PATH="$TEST_ROOT/bin:$PATH" "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"
  [ -L "$LATE_LINK" ]
  [[ "$output" == *" · $worktree · late-link-branch · "*"KEEP-live · live-symlink-target $LATE_LINK"* ]] || false
  [ -f "$worktree/fixture.txt" ]
}

@test "budget: a prefix of empty repositories cannot starve a later worktree" {
  # Review r1 of #1437: apply fetched every empty repository, and those fetches were not
  # progress, so four slow empty repositories outran the limit every night with no cursor.
  export REAL_GIT="$(command -v git)"
  mkdir -p "$HOME/Gits" "$TEST_ROOT/bin"
  for n in 1 2 3 4; do
    mv "$(make_fixture_repo "empty-$n")" "$HOME/Gits/a-$n"
  done
  mv "$(make_fixture_repo z-target)" "$HOME/Gits/z-target"
  free="$(add_branch_worktree "$HOME/Gits/z-target" z-free)"
  cat > "$TEST_ROOT/bin/git" <<'SHIM'
#!/bin/bash
if [[ " $* " == *" fetch "* && " $* " == *"/Gits/a-"* ]]; then sleep 3; fi
exec "$REAL_GIT" "$@"
SHIM
  chmod +x "$TEST_ROOT/bin/git"
  export PATH="$TEST_ROOT/bin:$PATH" WORKTREE_GC_NIGHTLY_TIMEOUT=8 WORKTREE_GC_NIGHTLY_BUDGET=3
  for night in 1 2; do
    run nightly --idle-hours 0
    printf 'night %s (exit %s):\n%s\n' "$night" "$status" "$output"
    [[ "$status" -eq 0 || "$status" -eq 4 ]] || false
    [[ "$output" != *"TIMEOUT"* ]] || false
    grep -Fq "$free" "$NOTICE_INBOX" && break
  done
  [ -d "$free" ]
  [[ "$output" == *" · $free · z-free · "*"KEEP-announced"* ]] || false
}

@test "budget: the nightly treats PARTIAL (exit 4) as a non-alarm result" {
  stub="$TEST_ROOT/stub"
  printf '#!/bin/bash\n[[ "$*" != *--prune-plan* ]] || exit 4\nprintf "fixture · tree · branch · dirty=0 · ahead=0 · REMOVED · removed\\n"\nprintf "PARTIAL: 1/9, resumes at /fixture/tree\\n"\nexit 4\n' > "$stub"
  make_nightly_pin "$stub"
  export GOLEMS_WORKTREE_GC_NOTIFY="$TEST_ROOT/inbox"
  run bash "$NIGHTLY_PIN/scripts/worktree-gc-nightly.sh"
  [ "$status" -eq 4 ]
  [[ "$output" != *"FAILED"* ]] || false
  [ "$(wc -l < "$GOLEMS_WORKTREE_GC_NOTIFY")" -eq 1 ]
  [[ "$(cat "$GOLEMS_WORKTREE_GC_NOTIFY")" == 'worktree-gc partial removed=1 receipt='* ]]
}

@test "budget: a budget above the hard timeout is refused" {
  stub="$TEST_ROOT/stub"
  printf '#!/bin/bash\nexit 0\n' > "$stub"
  make_nightly_pin "$stub"
  run env WORKTREE_GC_NIGHTLY_TIMEOUT=60 WORKTREE_GC_NIGHTLY_BUDGET=61 bash "$NIGHTLY_PIN/scripts/worktree-gc-nightly.sh"
  [ "$status" -eq 2 ]
  [[ "$output" == *"invalid budget"* ]]
}

@test "budget: the suite is registered with CI and the partial exit is documented" {
  run python3 - "$REPO_ROOT/scripts/ci/bats-suites.json" <<'PY'
import json,sys
assert 'test-worktree-gc-budget.bats' in json.load(open(sys.argv[1]))['run']
PY
  [ "$status" -eq 0 ]
  run cat "$REPO_ROOT/docs/worktree-gc.md"
  [[ "$output" == *'4 = PARTIAL'* ]]
}
