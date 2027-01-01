#!/usr/bin/env bats
load lib/worktree-gc-notice.bash

@test "nightly preview leaves an announced checkout and skips marketplace cleanup" {
  candidate
  night 0
  [[ "$output" == *KEEP-announced* ]] || false
  night 24 0 --dry-run
  [ -d "$tree" ]
  [[ "$output" == *" · REMOVE · "* && "$output" != *"marketplace-backups:"* ]] || false
  night 24
  [ ! -e "$tree" ]
}

@test "ordinary preview refuses apply in either order" {
  candidate
  python3 "$GC_FIXTURE_AGE" "$GC_FIXTURE_ROOT"
  for flags in '--dry-run --apply' '--apply --dry-run' '--dry-run'; do
    run env -i PATH="$PATH" HOME="$HOME" GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 \
      WORKTREE_GC_T3_DB="$WORKTREE_GC_T3_DB" WORKTREE_GC_LOG_DIR="$TEST_ROOT/log" \
      "$GC_SOURCE" --repo "$repo" --idle-hours 0 $flags
    if [[ "$flags" == --dry-run ]]; then
      [ "$status" -eq 0 ]
      [[ "$output" == *" · REMOVE · "* ]] || false
    else
      [ "$status" -eq 2 ]
    fi
    [ -d "$tree" ]
  done
}

@test "nightly logs both verdicts without writing a manual inventory" {
  candidate
  echo dirty > "$tree/local.txt"
  night 0
  logs="$HOME/Gits/golems/docs.local"
  [ "$(grep -hF " · $tree · topic · " "$logs"/worktree-gc-*.log | grep -c KEEP-dirty)" -eq 2 ]
  if compgen -G "$logs/worktree-gc-*.log.plan.tsv"; then return 1; fi
}

@test "nightly posts once then reports the actual archive after 24 hours" {
  candidate
  printf 'docs.local/\n' >> "$repo/.git/info/exclude"
  mkdir "$tree/docs.local"
  echo saved > "$tree/docs.local/data"
  night 0
  [ -d "$tree" ]
  [[ "$output" == *KEEP-announced* ]] || false
  grep -F '### worktree-gc -> @sample (' "$NOTICE_INBOX"
  grep -F 'sample: 1 worktrees go tomorrow, 0 removed today' "$NOTICE_INBOX"
  grep -F "$tree" "$NOTICE_INBOX" | grep topic | grep "$(git -C "$tree" rev-parse --short=12 HEAD)"
  advice="$(tail -1 "$NOTICE_INBOX")"
  [[ "$advice" == *".worktrees/"*"golems-keep.json"*"T3"*"git worktree lock --reason"* ]] || false
  [[ "$advice" != *worktree-gc-pins.txt* ]] || false
  night 24
  [ ! -e "$tree" ]
  archive="$repo/docs.local/worktree-archive/topic-worktree"
  [ "$(cat "$archive/docs.local/data")" = saved ]
  grep -F '0 worktrees go tomorrow, 1 removed today' "$NOTICE_INBOX"
  grep -F "$tree" "$NOTICE_INBOX" | grep -F "$archive"
  [ "$(grep -c '^###' "$NOTICE_INBOX")" = 2 ]
}

@test "two removals add only the post separator and no extra blank lines" {
  candidate
  other="$(add_branch_worktree "$repo" second)"
  night 0
  : > "$NOTICE_INBOX"
  night 24
  [ ! -e "$tree" ]
  [ ! -e "$other" ]
  grep -F '2 removed today' "$NOTICE_INBOX"
  [ "$(grep -c '^$' "$NOTICE_INBOX")" -eq 1 ]
}

@test "19 hours stays silent, exactly 20 hours permits removal" {
  candidate
  night 0
  night 19
  [ -d "$tree" ]
  [[ "$output" == *KEEP-announced* ]] || false
  [ "$(grep -c '^###' "$NOTICE_INBOX")" = 1 ]
  night 20
  [ ! -e "$tree" ]
}

@test "over seven days needs a new announcement" {
  candidate
  night 0
  night 169
  [ -d "$tree" ]
  [ "$(grep -c '^###' "$NOTICE_INBOX")" = 2 ]
}

@test "changed HEAD and recreated checkout each require a new post" {
  candidate
  other="$(add_branch_worktree "$repo" second)"
  night 0
  commit_fixture_file "$repo" next
  git -C "$repo" push -q origin main
  git -C "$tree" checkout -q --detach "$(git -C "$repo" rev-parse HEAD)"
  git -C "$repo" worktree remove "$other"
  git -C "$repo" worktree add -q "$other" second
  night 24
  [ -d "$tree" ]
  [ -d "$other" ]
  [ "$(grep -c '2 worktrees go tomorrow' "$NOTICE_INBOX")" = 2 ]
  grep -F "$tree" "$NOTICE_INBOX" | grep detached
}

@test "pin and keep marker cancel prior notice even after release" {
  candidate
  other="$(add_branch_worktree "$repo" second)"
  night 0
  echo "$other" > "$HOME/.config/golems/worktree-gc-pins.txt"
  printf '{"who":"fixture","why":"test","expires":"%s"}' "$(python3 -c 'import time; print(time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime(time.time()+86400)))')" > "$admin/golems-keep.json"
  night 24
  [[ "$output" == *KEEP-pinned* && "$output" == *KEEP-marker* ]] || false
  [ "$(grep -c '^###' "$NOTICE_INBOX")" = 1 ]
  mv "$admin/golems-keep.json" "$TEST_ROOT/expired"
  : > "$HOME/.config/golems/worktree-gc-pins.txt"
  night 48
  [ -d "$tree" ]
  [ -d "$other" ]
  [ "$(grep -c '2 worktrees go tomorrow' "$NOTICE_INBOX")" = 2 ]
}
