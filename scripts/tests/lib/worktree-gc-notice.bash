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
