# Fixture-only destructive GC harness. Never inherit TMPDIR inside a repository.
setup() {
  cwd_holder_pid=
  REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd -P)"
  export GC_ENV_SCRUB="$REPO_ROOT/scripts/lib/worktree-git-env.sh"
  source "$GC_ENV_SCRUB"
  fixture_parent="${GC_FIXTURE_PARENT:-$HOME/.local/state/golems/gc-fixtures}"
  mkdir -p "$fixture_parent"
  if [[ -n "${GC_FIXTURE_PARENT:-}" ]]; then
    fixture_parent="$(cd "$fixture_parent" && pwd -P)"
    [[ "$fixture_parent" == "$REPO_ROOT/docs.local/"* ]] || return 1
  elif git -C "$fixture_parent" rev-parse --show-toplevel >/dev/null 2>&1; then
    echo "Refusing fixture parent inside a repository" >&2; return 1
  fi
  TEST_ROOT="$(mktemp -d "$fixture_parent/test.XXXXXXXX")"
  export HOME="$TEST_ROOT/home" GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
  # The nightly prunes Codex marketplace backups; never let it see an ambient Codex home.
  export CODEX_HOME="$HOME/.codex"
  unset GOLEMS_WORKTREE_GC_PIN_ROOT GOLEMS_WORKTREE_GC_REEXEC
  mkdir -p "$HOME"
  export NOTICE_INBOX="$TEST_ROOT/notice-inbox" WORKTREE_GC_NOTICE_DIR="$TEST_ROOT/notices"
  mkdir -p "$HOME/.config/golems"
  : > "$NOTICE_INBOX"
  printf '{"inbox":"%s","leads":{"sample":"@sample"},"default":"@fallback"}\n' "$NOTICE_INBOX" > "$HOME/.config/golems/worktree-gc-notify.json"
  export WORKTREE_GC_REPORT_DIR="$TEST_ROOT/report" WORKTREE_GC_T3_DB="$TEST_ROOT/t3.sqlite"
  sqlite3 "$WORKTREE_GC_T3_DB" '
    CREATE TABLE orchestration_v2_projection_threads(thread_id TEXT PRIMARY KEY,payload_json TEXT,deleted_at TEXT);
    CREATE TABLE orchestration_v2_projection_runs(thread_id TEXT,status TEXT);
    CREATE TABLE orchestration_v2_projection_provider_sessions(thread_id TEXT,status TEXT);'
  export WORKTREE_GC_CMUX_REGISTRY="$TEST_ROOT/registry.jsonl" GOLEMS_HEAVY_LOCK="$TEST_ROOT/lock"
  : > "$WORKTREE_GC_CMUX_REGISTRY"
  export GOLEMS_WORKTREE_GC_LOCK="$TEST_ROOT/gc.lock"
  export GC_FIXTURE_ROOT="$TEST_ROOT" GC_SOURCE="$REPO_ROOT/scripts/worktree-gc.sh"
  export GC_FIXTURE_AGE="$BATS_TEST_DIRNAME/lib/worktree-gc-age-fixtures.py"
  export WORKTREE_GC="$TEST_ROOT/contained-gc"
  cat > "$WORKTREE_GC" <<'GUARD'
#!/usr/bin/env bash
set -euo pipefail
source "$GC_ENV_SCRUB"
candidate=""
args=("$@")
while (( $# )); do
  case "$1" in --repo|--path) candidate="${2:?}"; shift ;; esac
  shift
done
if [[ -n "$candidate" ]]; then
  top="$(git -C "$candidate" rev-parse --show-toplevel 2>/dev/null || true)"
  [[ -n "$top" ]] || top="$candidate"
  top="$(cd "$top" && pwd -P)"
  [[ "$top" == "$GC_FIXTURE_ROOT/"* ]] || { echo "CONTAINMENT refused $top" >&2; exit 97; }
  # Positive fixtures must actually BE their own repo; no upward fallback.
  if git -C "$top" rev-parse --show-toplevel >/dev/null 2>&1; then
    [[ "$(git -C "$top" rev-parse --show-toplevel)" == "$top" ]] || exit 97
  fi
else
  [[ "$HOME" == "$GC_FIXTURE_ROOT/"* ]] || { echo "CONTAINMENT refused default HOME" >&2; exit 97; }
fi
# Fixture candidates are over an hour old unless a test asks for the true
# minutes-old state (GC_FIXTURE_FRESH=1, test-worktree-gc-fresh.bats).
[[ "${GC_FIXTURE_FRESH:-0}" == 1 ]] || python3 "$GC_FIXTURE_AGE" "$GC_FIXTURE_ROOT"
exec "$GC_SOURCE" ${args[@]+"${args[@]}"}
GUARD
  chmod +x "$WORKTREE_GC"
  export WORKTREE_GC_NIGHTLY="$TEST_ROOT/contained-nightly"
  cat > "$WORKTREE_GC_NIGHTLY" <<'NIGHTLY'
#!/usr/bin/env bash
set -euo pipefail
source "$GC_ENV_SCRUB"
source "$GC_FIXTURE_HELPERS"
make_nightly_pin "$GC_SOURCE"
GC_SOURCE="$NIGHTLY_PIN/scripts/worktree-gc-nightly.sh" exec "$WORKTREE_GC" "$@"
NIGHTLY
  export GC_FIXTURE_HELPERS="$BATS_TEST_DIRNAME/lib/worktree-gc-fixtures.bash"
  export REPO_ROOT TEST_ROOT
  chmod +x "$WORKTREE_GC_NIGHTLY"
}

hold_fixture_cwd() {
  local ready="$TEST_ROOT/cwd-ready" deadline=$((SECONDS + 20))
  (cd "$1" && : > "$ready" && exec sleep 60) &
  cwd_holder_pid=$!
  until [[ -f "$ready" ]]; do
    if (( SECONDS >= deadline )) || ! kill -0 "$cwd_holder_pid" 2>/dev/null; then
      echo "Child did not enter $1" >&2
      return 1
    fi
    sleep 0.05
  done
}

release_fixture_cwd() {
  if [[ -n "${cwd_holder_pid:-}" ]]; then
    kill "$cwd_holder_pid" 2>/dev/null || true
    wait "$cwd_holder_pid" 2>/dev/null || true
    cwd_holder_pid=
  fi
}

teardown() {
  release_fixture_cwd
  python3 - "$fixture_parent" "$TEST_ROOT" <<'CLEANUP'
import pathlib, shutil, sys
parent, root = map(pathlib.Path, sys.argv[1:])
assert root.parent == parent and root.name.startswith("test.") and not root.is_symlink()
shutil.rmtree(root)
CLEANUP
}

# Exercise the first nightly pass before probing the actual removal locks.
announce_before_probe() {
  WORKTREE_GC_NOTICE_NOW=1700000000 "$WORKTREE_GC_NIGHTLY" --idle-hours 0 "$@" || return 1
  export WORKTREE_GC_NOTICE_NOW=1700086400
}

make_fixture_repo() {
  local name="$1"
  local base_branch="${2:-main}"
  local remote="$TEST_ROOT/$name-origin.git"
  local seed="$TEST_ROOT/$name-seed"
  local repo="$TEST_ROOT/$name"

  git init -q --bare "$remote"
  git init -q -b "$base_branch" "$seed"
  printf 'fixture\n' > "$seed/fixture.txt"
  git -C "$seed" add fixture.txt
  git -C "$seed" -c user.name=Fixture -c user.email=fixture@example.com \
    commit -qm 'initial fixture'
  git -C "$seed" remote add origin "$remote"
  git -C "$seed" push -q -u origin "$base_branch"
  git -C "$remote" symbolic-ref HEAD "refs/heads/$base_branch"
  git clone -q "$remote" "$repo"

  printf '%s\n' "$repo"
}

add_branch_worktree() {
  local repo="$1"
  local branch="$2"
  local base_ref="${3:-origin/main}"
  local worktree="$repo/.worktrees/$branch-worktree"

  git -C "$repo" worktree add -q -b "$branch" "$worktree" "$base_ref"
  (cd "$worktree" && pwd -P)
}

commit_fixture_file() {
  local worktree="$1"
  local filename="$2"

  printf 'fixture change\n' > "$worktree/$filename"
  git -C "$worktree" add "$filename"
  git -C "$worktree" -c user.name=Fixture -c user.email=fixture@example.com \
    commit -qm "add $filename"
}

# A synthetic golems repository supplies the nightly pin; never use an installed pin.
make_nightly_pin() {
  local gc_source="$1" repo="$HOME/Gits/golems"
  NIGHTLY_PIN="$repo/.worktrees/hooks-live"
  export NIGHTLY_PIN
  [[ -d "$NIGHTLY_PIN" ]] && return 0
  mkdir -p "$repo/scripts/lib"
  cp "$REPO_ROOT/scripts/"{worktree-gc-nightly,marketplace-gc-hourly}.sh "$repo/scripts/"
  cp "$gc_source" "$repo/scripts/worktree-gc.sh"
  cp -R "$REPO_ROOT/scripts/lib/." "$repo/scripts/lib/"
  git init -q -b master "$repo"
  printf '.worktrees/\ndocs.local/\n' > "$repo/.git/info/exclude"
  # Model the production safety boundary with local fixture-only commits.
  git -C "$repo" -c user.name=Fixture -c user.email=fixture@example.com commit -qm 'before GC safety floor' --allow-empty
  git -C "$repo" -c user.name=Fixture -c user.email=fixture@example.com commit -qm 'GC safety floor' --allow-empty
  local floor
  floor="$(git -C "$repo" rev-parse HEAD)"
  sed -E "s/^GC_MIN_SAFE_SHA=[a-f0-9]+$/GC_MIN_SAFE_SHA=$floor/" \
    "$repo/scripts/worktree-gc-nightly.sh" > "$repo/scripts/nightly.fixture"
  mv "$repo/scripts/nightly.fixture" "$repo/scripts/worktree-gc-nightly.sh"
  chmod +x "$repo/scripts/worktree-gc-nightly.sh"
  git -C "$repo" add scripts
  git -C "$repo" -c user.name=Fixture -c user.email=fixture@example.com commit -qm 'nightly fixture'
  git -C "$repo" update-ref refs/remotes/origin/master HEAD
  git -C "$repo" worktree add -q --detach "$NIGHTLY_PIN" HEAD
}
