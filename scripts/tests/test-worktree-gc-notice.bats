#!/usr/bin/env bats
load lib/worktree-gc-fixtures

candidate() {
  repo="$(make_fixture_repo sample)"
  tree="$(add_branch_worktree "$repo" topic)"
  admin="$(git -C "$tree" rev-parse --absolute-git-dir)"
  config="$HOME/.config/golems/worktree-gc-notify.json"
}

night() {
  local key
  local -a fixture_env=()
  for key in PATH HOME CODEX_HOME GIT_CONFIG_GLOBAL GIT_CONFIG_NOSYSTEM TEST_ROOT REPO_ROOT \
      GC_ENV_SCRUB GC_FIXTURE_HELPERS GC_FIXTURE_ROOT GC_FIXTURE_AGE GC_SOURCE WORKTREE_GC \
      WORKTREE_GC_NOTICE_DIR WORKTREE_GC_REPORT_DIR WORKTREE_GC_T3_DB \
      GOLEMS_HEAVY_LOCK GOLEMS_WORKTREE_GC_LOCK NOTICE_INBOX REAL_PYTHON; do
    fixture_env+=("$key=${!key:-}")
  done
  run env -i "${fixture_env[@]}" WORKTREE_GC_NOTICE_NOW="$((1700000000 + $1 * 3600))" \
    "$WORKTREE_GC_NIGHTLY" --idle-hours 0 --repo "$repo" "${@:3}"
  printf '%s\n' "$output"
  [ "$status" -eq "${2:-0}" ]
}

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

bad_state() {
  candidate
  night 0
  state="$(find "$WORKTREE_GC_NOTICE_DIR" -name '*.json' -type f)"
  [ -f "$state" ]
  case "$1" in
    malformed) echo '{"entries":42}' > "$state" ;;
    unreadable) chmod 000 "$state" ;;
    link) mv "$state" "$TEST_ROOT/other"; ln -s "$TEST_ROOT/other" "$state" ;;
    interrupted) mv "$state" "$state.pending" ;;
  esac
  night 24 2
  [[ "$output" == *KEEP-announced*notice* ]] || false
  [ -d "$tree" ]
}

@test "malformed notice state blocks deletion" { bad_state malformed; }
@test "unreadable notice state blocks deletion" { bad_state unreadable; }
@test "symlink notice state blocks deletion" { bad_state link; }
@test "interrupted notice state blocks deletion" { bad_state interrupted; }

bad_delivery() {
  candidate
  night 0
  other="$(add_branch_worktree "$repo" second)"
  local want=2
  case "$1" in
    config) mv "$config" "$TEST_ROOT/config"; want=0 ;;
    missing) mv "$NOTICE_INBOX" "$TEST_ROOT/original" ;;
    readonly) chmod 400 "$NOTICE_INBOX" ;;
  esac
  night 24 "$want"
  [ -d "$tree" ]
  [ -d "$other" ]
  case "$1" in
    config) mv "$TEST_ROOT/config" "$config" ;;
    missing) [ ! -e "$NOTICE_INBOX" ]; mv "$TEST_ROOT/original" "$NOTICE_INBOX" ;;
    readonly) chmod 600 "$NOTICE_INBOX" ;;
  esac
  night 48
  [ -d "$tree" ]
  [ -d "$other" ]
  grep -F "$other" "$NOTICE_INBOX"
}

@test "missing notice config blocks deletion" { bad_delivery config; }
@test "missing inbox blocks deletion" { bad_delivery missing; }
@test "read-only inbox blocks deletion" { bad_delivery readonly; }

@test "an outbox that was carried away is made again and still permits removal" {
  candidate
  printf '{"inbox":"%s","leads":{},"default":"@sample","create":true}' "$NOTICE_INBOX" > "$config"
  mv "$NOTICE_INBOX" "$NOTICE_INBOX.carried"
  night 0
  grep -F '1 worktrees go tomorrow' "$NOTICE_INBOX"
  mv "$NOTICE_INBOX" "$NOTICE_INBOX.carried"
  night 24
  [ ! -e "$tree" ]
  grep -F '1 removed today' "$NOTICE_INBOX"
}

@test "a carried outbox in a folder that is not there still blocks deletion" {
  candidate
  night 0
  printf '{"inbox":"%s","leads":{},"default":"@sample","create":true}' "$HOME/no-such-folder/inbox" > "$config"
  night 24 2
  [ -d "$tree" ]
}

@test "a Mac without notice settings keeps every checkout and ends well" {
  candidate
  rm "$config"
  night 0
  [[ -d "$tree" && "$output" == *"NOTICE-SKIPPED $repo: no $config, so 1 worktrees stay"* ]] || false
}

@test "notice settings that cannot be read still fail the night" {
  candidate
  echo '{' > "$config"
  night 0 2
}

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

fail_append() {
  export REAL_PYTHON="$(command -v python3)"
  mkdir -p "$TEST_ROOT/bin"
  cat > "$TEST_ROOT/bin/python3" <<'SH'
#!/bin/bash
if [[ "$1" == */worktree-gc-notice.py && "$2" == finish ]]; then
  chmod 400 "$NOTICE_INBOX"
fi
exec "$REAL_PYTHON" "$@"
SH
  chmod +x "$TEST_ROOT/bin/python3"
  PATH="$TEST_ROOT/bin:$PATH" night "$1" 2
  chmod 600 "$NOTICE_INBOX"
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
