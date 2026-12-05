#!/usr/bin/env bats
load lib/worktree-gc-fixtures

prepare_close() {
  repo="$(make_fixture_repo close)"
  printf 'docs.local/\nnode_modules/\n' >> "$repo/.git/info/exclude"
  worktree="$(add_branch_worktree "$repo" topic)"
  destination="$repo/docs.local/worktrees-closed/$(date +%F)-topic"
  export WORKTREE_GC_LOG_DIR="$TEST_ROOT/log"
}

@test "close archives local files before a non-forcing removal" {
  prepare_close
  mkdir -p "$worktree/docs.local" "$worktree/node_modules"
  printf 'proof\n' > "$worktree/docs.local/proof"
  printf 'local\n' > "$worktree/untracked.txt"
  printf 'package\n' > "$worktree/node_modules/build"
  run "$WORKTREE_GC" --close --repo "$repo" --path "$worktree"
  [ "$status" -eq 0 ]
  [[ "$output" == *"worktree-close: removed $worktree; filed $destination;"* ]] || return 1
  [ "$(cat "$destination/files/docs.local/proof")" = proof ]
  [ "$(cat "$destination/files/untracked.txt")" = local ]
  [ ! -e "$destination/files/node_modules/build" ]
  grep -F node_modules "$destination/README.md"
  [ ! -e "$worktree" ]
}

@test "close preserves independent staged and unstaged patches" {
  prepare_close
  printf 'staged\n' > "$worktree/fixture.txt"
  git -C "$worktree" add fixture.txt
  printf 'working tree\n' > "$worktree/fixture.txt"
  run "$WORKTREE_GC" --close --repo "$repo" --path "$worktree"
  [ "$status" -eq 0 ]
  grep -Fx '+staged' "$destination/staged.patch"
  grep -Fx '+working tree' "$destination/unstaged.patch"
  [ "$(cat "$destination/files/fixture.txt")" = 'working tree' ]
  [ ! -e "$worktree" ]
}

@test "close refuses an unrelated local commit without filing or changing it" {
  prepare_close
  commit_fixture_file "$worktree" unique.txt
  run "$WORKTREE_GC" --close --repo "$repo" --path "$worktree"
  [ "$status" -ne 0 ]
  [[ "$output" == *"KEEP-unpushed"* ]] || return 1
  [ -f "$worktree/unique.txt" ]
  [ ! -e "$destination" ]
}

@test "close refuses existing destination and an escaping symlink by name" {
  prepare_close
  mkdir -p "$destination"
  run "$WORKTREE_GC" --close --repo "$repo" --path "$worktree"
  [ "$status" -ne 0 ]
  [[ "$output" == *"$destination"* ]] || return 1
  rmdir "$destination"
  ln -s "$TEST_ROOT" "$worktree/escape"
  run "$WORKTREE_GC" --close --repo "$repo" --path "$worktree"
  [ "$status" -ne 0 ]
  [[ "$output" == *"escape"* ]] || return 1
  [ -L "$worktree/escape" ]
  [ ! -e "$destination" ]
}

@test "squash proof binds the branch and HEAD and saves its unpushed commit" {
  prepare_close
  commit_fixture_file "$worktree" topic.txt
  head="$(git -C "$worktree" rev-parse HEAD)"
  origin="$(git -C "$repo" remote get-url origin)"
  url=https://github.com/fixture/close.git
  git -C "$repo" remote set-url origin "$url"
  git -C "$repo" config "url.$origin.insteadOf" "$url"
  mkdir -p "$TEST_ROOT/bin"
  cat > "$TEST_ROOT/bin/gh" <<'SH'
#!/usr/bin/env bash
case " $* " in
  *' --state open '*) printf '[]\n' ;;
  *' --state merged --head topic '*' --base main '*) printf '[{"headRefName":"topic","headRefOid":"%s","url":"https://github.com/fixture/close/pull/42"}]\n' "$FIXTURE_HEAD" ;;
  *) exit 31 ;;
esac
SH
  chmod +x "$TEST_ROOT/bin/gh"
  run env "PATH=$TEST_ROOT/bin:$PATH" "FIXTURE_HEAD=$head" "$WORKTREE_GC" --close --repo "$repo" --path "$worktree"
  [ "$status" -eq 0 ]
  [ "$(git -C "$repo" bundle list-heads "$destination/work.bundle")" = "$head HEAD" ]
  grep -Fx 'PR https://github.com/fixture/close/pull/42' "$destination/README.md"
  [ ! -e "$worktree" ]
}

@test "an open file from another cwd blocks close and exposes only process identity" {
  prepare_close
  printf 'hold\n' > "$worktree/hold"
  mkfifo "$TEST_ROOT/release"
  python3 - "$worktree/hold" "$TEST_ROOT/ready" "$TEST_ROOT/release" <<'PY' &
import pathlib, sys
with open(sys.argv[1]):
    pathlib.Path(sys.argv[2]).touch()
    with open(sys.argv[3]) as release:
        release.read()
PY
  owner=$!
  for attempt in {1..100}; do
    [[ ! -f "$TEST_ROOT/ready" ]] || break
    sleep 0.02
  done
  if [[ ! -f "$TEST_ROOT/ready" ]]; then
    kill "$owner"
    wait "$owner" || true
    return 1
  fi
  run "$WORKTREE_GC" --close --repo "$repo" --path "$worktree"
  printf 'x' > "$TEST_ROOT/release"
  wait "$owner"
  [ "$status" -ne 0 ]
  [[ "$output" == *"open handles: $owner/"* ]] || return 1
  [[ "$output" != *"$worktree/hold"* ]] || return 1
  [ -f "$worktree/hold" ]
  [ ! -e "$destination" ]
}

@test "a Git refusal restores staged and unstaged work and untracked files" {
  prepare_close
  printf 'staged\n' > "$worktree/fixture.txt"
  git -C "$worktree" add fixture.txt
  printf 'working\n' > "$worktree/fixture.txt"
  printf 'untracked\n' > "$worktree/extra"
  mkdir -p "$TEST_ROOT/bin"
  local real_git
  real_git="$(command -v git)"
  cat > "$TEST_ROOT/bin/git" <<'SH'
#!/usr/bin/env bash
if [[ "${3:-}" == worktree && "${4:-}" == remove ]]; then
  printf 'refusal from fixture Git\n' >&2
  exit 1
fi
exec "$FIXTURE_GIT" "$@"
SH
  chmod +x "$TEST_ROOT/bin/git"
  run env "PATH=$TEST_ROOT/bin:$PATH" "FIXTURE_GIT=$real_git" "$WORKTREE_GC" --close --repo "$repo" --path "$worktree"
  [ "$status" -ne 0 ]
  [[ "$output" == *"refusal from fixture Git"* ]] || return 1
  [ "$(git -C "$worktree" show :fixture.txt)" = staged ]
  [ "$(cat "$worktree/fixture.txt")" = working ]
  [ "$(cat "$worktree/extra")" = untracked ]
  [ -f "$destination/manifest.json" ]
}

@test "dry sweep reports bytes without fetching or changing a checkout" {
  prepare_close
  mkdir -p "$worktree/docs.local" "$worktree/node_modules"
  printf 'note' > "$worktree/docs.local/note"
  printf 'cache' > "$worktree/node_modules/drop"
  git -C "$repo" update-ref refs/remotes/origin/stale HEAD
  admin="$(git -C "$worktree" rev-parse --absolute-git-dir)"
  before="$(git -C "$repo" for-each-ref --format='%(refname) %(objectname)')"
  index="$(git -C "$repo" hash-object "$admin/index")"
  run env GC_FIXTURE_FRESH=1 "$WORKTREE_GC" --close --sweep --root "$repo" --dry-run
  [ "$status" -eq 0 ]
  [[ "$output" == *"$worktree · topic · MERGED · busy="*"would-file=4 · would-drop=5"* ]] || return 1
  [ "$(git -C "$repo" for-each-ref --format='%(refname) %(objectname)')" = "$before" ]
  [ "$(git -C "$repo" hash-object "$admin/index")" = "$index" ]
  [ "$(cat "$worktree/docs.local/note")" = note ]
  [ "$(cat "$worktree/node_modules/drop")" = cache ]
  [ ! -e "$destination" ]
  [ ! -d "$WORKTREE_GC_REPORT_DIR" ]
}

@test "settle files and trims owned T3 worktree while leaving removal to T3" {
  prepare_close
  local t3tree="$HOME/.t3/worktrees/close/topic"
  mkdir -p "$(dirname "$t3tree")"
  git -C "$repo" worktree move "$worktree" "$t3tree"
  mkdir -p "$t3tree/docs.local" "$t3tree/node_modules"
  printf 'keep\n' > "$t3tree/docs.local/note"
  printf 'rebuild\n' > "$t3tree/node_modules/output"
  printf 'untracked\n' > "$t3tree/local"
  sqlite3 "$WORKTREE_GC_T3_DB" "
    CREATE TABLE orchestration_v2_projection_runtime_requests(thread_id TEXT,status TEXT);
    CREATE TABLE orchestration_v2_projection_provider_threads(thread_id TEXT,status TEXT,payload_json TEXT);
    CREATE TABLE orchestration_v2_projection_turn_items(thread_id TEXT,status TEXT);
    CREATE TABLE scheduled_tasks(thread_id TEXT,enabled INTEGER);
    CREATE TABLE projection_projects(workspace_root TEXT);
    INSERT INTO orchestration_v2_projection_threads
      VALUES ('fixture', json_object('worktreePath','$t3tree','settledAt',datetime('now')), NULL);
  "
  # The POSIX settle wrapper starts a subshell, retaining the parent cwd
  # until the wrapper sees the command succeed and the terminal exits.
  run bash -c 'cd "$1" || exit
    (cd "$2" && exec "$3" --after-terminal "$1") || exit
    test ! -e "$4"' _ "$t3tree" "$repo" "${SETTLE_UNDER_TEST:-$REPO_ROOT/scripts/settle-worktree}" "$destination"
  [ "$status" -eq 0 ]
  [[ "$output" == *'filing queued; receipt '* ]] || return 1
  local receipt="${output##*; receipt }"
  for attempt in {1..100}; do
    if grep -q '^TRIMMED' "$receipt"; then break; fi
    sleep 0.05
  done
  grep -F 'T3 owns removal' "$receipt"
  grep -F 'TRIMMED' "$receipt"
  [ "$(cat "$destination/files/docs.local/note")" = keep ]
  [ "$(cat "$destination/files/local")" = untracked ]
  [ "$(cat "$t3tree/local")" = untracked ]
  [ ! -e "$t3tree/node_modules" ]
  git -C "$repo" worktree list --porcelain | grep -Fx "worktree $t3tree"
  commit_fixture_file "$t3tree" unmerged.txt
  mkdir "$t3tree/node_modules"
  printf 'leave me\n' > "$t3tree/node_modules/unmerged-output"
  run bash -c 'cd "$1" && exec "$2" "$3"' _ "$repo" "$REPO_ROOT/scripts/settle-worktree" "$t3tree"
  [ "$status" -eq 0 ]
  [[ "$output" == *"not merged, kept $t3tree"* ]] || return 1
  [ -f "$t3tree/node_modules/unmerged-output" ]
}

@test "path close refuses the primary and a worktree from another repository" {
  prepare_close
  other="$(make_fixture_repo other)"
  foreign="$(add_branch_worktree "$other" foreign)"
  run bash -c 'cd "$1" && exec "$2" "$3"' _ "$repo" "$REPO_ROOT/scripts/worktree-close" "$repo"
  [ "$status" -ne 0 ]
  [[ "$output" == *KEEP-not-a-worktree* ]] || return 1
  run bash -c 'cd "$1" && exec "$2" "$3"' _ "$repo" "$REPO_ROOT/scripts/worktree-close" "$foreign"
  [ "$status" -ne 0 ]
  [[ "$output" == *KEEP-not-a-worktree* ]] || return 1
  [ -f "$foreign/fixture.txt" ]
  [ -f "$repo/fixture.txt" ]
}

@test "dry sweep reports a stale Git file without losing other rows" {
  prepare_close
  local stale="$TEST_ROOT/stale"
  mkdir "$stale"
  printf 'gitdir: %s\n' "$TEST_ROOT/missing" > "$stale/.git"
  run env GC_FIXTURE_FRESH=1 "$WORKTREE_GC" --close --sweep --root "$TEST_ROOT" --dry-run
  [ "$status" -eq 2 ]
  [[ "$output" == *"$stale · - · UNKNOWN"*'cannot identify repository'* ]] || return 1
  [[ "$output" == *"$worktree · topic · MERGED"* ]] || return 1
  [ -f "$stale/.git" ]
}
