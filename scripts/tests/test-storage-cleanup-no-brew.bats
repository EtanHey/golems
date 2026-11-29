#!/usr/bin/env bats
# Dry run of the real storage-cleanup.sh: HOME is a sandbox and every external
# command it calls (brew, pnpm, pip3, xcrun, df) is a stub that records its argv.

setup() {
  REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd -P)"
  export HOME="$BATS_TEST_TMPDIR/home"
  mkdir -p "$HOME/.golems-zikaron" "$BATS_TEST_TMPDIR/bin"
  CALLS="$BATS_TEST_TMPDIR/calls.log"
  : > "$CALLS"
  for cmd in brew pnpm pip3 xcrun; do
    printf '#!/bin/sh\nprintf "%%s %%s\\n" "%s" "$*" >> "%s"\n' "$cmd" "$CALLS" > "$BATS_TEST_TMPDIR/bin/$cmd"
  done
  printf '#!/bin/sh\nprintf "Filesystem 1K-blocks Used Available\\nfake 100 50 50\\n"\n' > "$BATS_TEST_TMPDIR/bin/df"
  chmod +x "$BATS_TEST_TMPDIR/bin/"*
  export PATH="$BATS_TEST_TMPDIR/bin:$PATH"
}

@test "storage cleanup never runs brew cleanup and logs why it skips it" {
  run "$REPO_ROOT/scripts/storage-cleanup.sh"
  [ "$status" -eq 0 ]
  # The stubs prove the run went past the Homebrew step.
  grep -qx 'pnpm store prune' "$CALLS"
  grep -qx 'pip3 cache purge' "$CALLS"
  if grep '^brew' "$CALLS"; then
    echo "storage-cleanup.sh invoked brew" >&2
    false
  fi
  grep -q 'Skipped Homebrew cleanup: only a named brew cleanup <formula> after a verified upgrade' \
    "$HOME/.golems-zikaron/storage-cleanup.log"
}
