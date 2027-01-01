#!/usr/bin/env bats
load lib/worktree-gc-notice.bash

@test "a night without settings leaves the notices it did not visit" {
  candidate
  other="$(add_branch_worktree "$repo" zed)"
  night 0
  mv "$config" "$TEST_ROOT/config"
  export WORKTREE_GC_NOTICE_NOW=1700086400 WORKTREE_GC_NIGHTLY_NOTICE=1
  run env WORKTREE_GC_DEADLINE=1 "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"
  [ "$status" = 4 ]
  mv "$TEST_ROOT/config" "$config"
  night 25
  [ -d "$tree" ]
  [ ! -e "$other" ]
}

@test "failed append after preparation cannot authorize the following night" {
  candidate
  fail_append 0
  [ ! -s "$NOTICE_INBOX" ]
  night 24
  [ -d "$tree" ]
  grep -F "$tree" "$NOTICE_INBOX"
}

@test "a failed removal post retries the archive once even with no linked worktrees" {
  candidate
  printf 'docs.local/\n' >> "$repo/.git/info/exclude"
  mkdir "$tree/docs.local"
  echo saved > "$tree/docs.local/data"
  night 0
  fail_append 24
  [ ! -e "$tree" ]
  archive="$repo/docs.local/worktree-archive/topic-worktree"
  [ "$(cat "$archive/docs.local/data")" = saved ]
  [ "$(grep -c '^###' "$NOTICE_INBOX")" = 1 ]
  fail_append 48
  night 72
  grep -F '0 removed today, 1 removed earlier' "$NOTICE_INBOX"
  grep -F -- "- Removed · $tree" "$NOTICE_INBOX" | grep -F "$archive"
  night 96
  [ "$(grep -c '^###' "$NOTICE_INBOX")" = 2 ]
}

@test "retrying a removal post gives a new candidate no permission" {
  candidate
  night 0
  other="$(add_branch_worktree "$repo" second)"
  fail_append 24
  [ ! -e "$tree" ]
  [ -d "$other" ]
  night 48
  [ -d "$other" ]
  grep -F -- "- Removed · $tree" "$NOTICE_INBOX"
  grep -F -- "- Tomorrow · $other" "$NOTICE_INBOX"
  night 49
  [ -d "$other" ]
  [ "$(grep -c '^###' "$NOTICE_INBOX")" = 2 ]
}

@test "an expired budget leaves untouched candidates for the cursor" {
  candidate
  other="$(add_branch_worktree "$repo" zed)"
  export WORKTREE_GC_NOTICE_NOW=1700000000 WORKTREE_GC_NIGHTLY_NOTICE=1
  run env WORKTREE_GC_DEADLINE=1 "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"
  [ "$status" = 4 ]
  grep -F "$tree" "$NOTICE_INBOX"
  ! grep -F "$other" "$NOTICE_INBOX" || return 1
  night 24
  grep -F "$other" "$NOTICE_INBOX"
  [ -d "$tree" ]
  [ -d "$other" ]
  night 25
  [ ! -e "$tree" ]
  [ -d "$other" ]
}

@test "same basename in two repositories has independent notices" {
  candidate
  first="$tree"
  night 0
  mkdir "$TEST_ROOT/nested"
  mv "$(make_fixture_repo alternate)" "$TEST_ROOT/nested/sample"
  repo="$TEST_ROOT/nested/sample"
  second="$(add_branch_worktree "$repo" topic)"
  night 24
  [ -d "$first" ]
  [ -d "$second" ]
  [ "$(grep -c '^###' "$NOTICE_INBOX")" = 2 ]
  grep -F "$second" "$NOTICE_INBOX"
  repo="$TEST_ROOT/sample"
  night 25
  [ ! -d "$first" ]
  [ -d "$second" ]
}

@test "owned close still works immediately without notice configuration" {
  candidate
  printf 'docs.local/\n' >> "$repo/.git/info/exclude"
  mv "$config" "$TEST_ROOT/config"
  [[ "$tree" == "$TEST_ROOT/"* ]] || false
  run "$REPO_ROOT/scripts/worktree-close" "$tree"
  printf '%s\n' "$output"
  [ "$status" = 0 ]
  [ ! -e "$tree" ]
  [ ! -s "$NOTICE_INBOX" ]
}
