#!/usr/bin/env bats
# Tests for the skill-symlink section of
# skills/golem-powers/golem-install/scripts/validate.sh (--skills-only).
#
# AIDEV-NOTE: the old invariant greped `ls -l ~/.claude/commands` for
# 'skills/golem-powers'. The golems-cli backfill wrote commands/<name> ->
# ~/.claude/skills/<name>, which does NOT match that string — so the check passed
# while Claude Code still recursively listed every sub-file. validate.sh must fail
# on every legacy shape, not just the one that mentions golem-powers in its target.

setup() {
  SCRIPT="$BATS_TEST_DIRNAME/../../skills/golem-powers/golem-install/scripts/validate.sh"
  FAKE_HOME="$(mktemp -d "${BATS_TEST_TMPDIR:-/tmp}/validate-skills.XXXXXX")"
  export HOME="$FAKE_HOME"
  export GOLEMS_DIR="$FAKE_HOME/golems"

  COMMANDS="$FAKE_HOME/.claude/commands"
  SKILLS="$FAKE_HOME/.claude/skills"
  mkdir -p "$COMMANDS" "$SKILLS" "$FAKE_HOME/.config/golems" "$FAKE_HOME/.agents/skills"

  for name in github context7 coderabbit cyber prd; do
    mkdir -p "$GOLEMS_DIR/skills/golem-powers/$name"
    printf '# %s\n' "$name" > "$GOLEMS_DIR/skills/golem-powers/$name/SKILL.md"
    ln -s "$GOLEMS_DIR/skills/golem-powers/$name" "$SKILLS/$name"
  done
}

@test "unknown dependency options return JSON errors" {
  for args in "--json --unknown" "--unknown --json"; do
    run env -i PATH=/usr/bin:/bin /bin/bash "${SCRIPT%/*}/check-deps.sh" $args
    [ "$status" -eq 1 ]
    [[ "$output" == '{"error":"Unknown option"}' ]] || return 1
  done
}

teardown() {
  [ -n "${FAKE_HOME:-}" ] && rm -rf "$FAKE_HOME"
}

# validate.sh colours its [PASS]/[FAIL] labels; assert on the plain text, and keep
# validate.sh's own exit code (not sed's) as $status.
run_validate() {
  run bash -c "bash '$SCRIPT' --skills-only >'$BATS_TEST_TMPDIR/out' 2>&1; rc=\$?; sed \$'s/\033\\[[0-9;]*m//g' '$BATS_TEST_TMPDIR/out'; exit \$rc"
}

@test "dependency JSON is one document even in verbose mode" {
  bin="$BATS_TEST_TMPDIR/bin"
  mkdir -p "$bin"
  for name in gh op gum fswatch jq git bun cr; do
    printf '%s\n' '#!/bin/bash' 'echo version' > "$bin/$name"
    chmod +x "$bin/$name"
  done
  for name in head wc tr; do
    ln -s "$(command -v "$name")" "$bin/$name"
  done
  run env -i PATH="$bin" /bin/bash "${SCRIPT%/*}/check-deps.sh" --verbose --json
  [ "$status" -eq 0 ]
  python3 -c 'import json,sys; assert json.load(sys.stdin)["complete"]' <<< "$output"
  rm "$bin/gh" "$bin/cr"
  run env -i PATH="$bin" /bin/bash "${SCRIPT%/*}/check-deps.sh" --json
  [ "$status" -eq 1 ]
  python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["missing"] == ["gh"] and d["optional_missing"] == ["cr"]' <<< "$output"
}

@test "--skills-only passes on a clean skills/-only install" {
  run_validate
  [ "$status" -eq 0 ]
  [[ "$output" == *"[PASS] no legacy golem-powers entries in ~/.claude/commands/"* ]]
}

@test "--skills-only fails on the golems-cli backfill commands/<name> -> ~/.claude/skills/<name>" {
  ln -s "$SKILLS/cyber" "$COMMANDS/cyber"
  run_validate
  [ "$status" -eq 1 ]
  [[ "$output" == *"[FAIL] no legacy golem-powers entries in ~/.claude/commands/"* ]]
}

@test "--skills-only fails on a commands/<name> symlink into golems" {
  ln -s "$GOLEMS_DIR/skills/golem-powers/cyber" "$COMMANDS/cyber"
  run_validate
  [ "$status" -eq 1 ]
  [[ "$output" == *"[FAIL] no legacy golem-powers entries in ~/.claude/commands/"* ]]
}

@test "--skills-only fails on a REAL commands/<name> directory" {
  mkdir -p "$COMMANDS/prd"
  printf '# prd\n' > "$COMMANDS/prd/SKILL.md"
  run_validate
  [ "$status" -eq 1 ]
  [[ "$output" == *"[FAIL] no legacy golem-powers entries in ~/.claude/commands/"* ]]
}

@test "--skills-only fails on a dead symlink in ~/.claude/skills/" {
  ln -s "$FAKE_HOME/gone/sync-to-mac" "$SKILLS/sync-to-mac"
  run_validate
  [ "$status" -eq 1 ]
  [[ "$output" == *"[FAIL] skill catalog has no dotted directories or broken symlinks"* ]]
}

@test "--skills-only leaves unrelated commands/ entries alone" {
  printf '# my own command\n' > "$COMMANDS/mine.md"
  run_validate
  [ "$status" -eq 0 ]
}

@test "--skills-only skips a spot-check skill that no longer exists in the repo" {
  # github/ and context7/ were removed from golem-powers but stayed hardcoded here,
  # so validate.sh reported a broken install on a perfectly healthy machine.
  rm -rf "$GOLEMS_DIR/skills/golem-powers/github" "$SKILLS/github"
  run_validate
  [ "$status" -eq 0 ]
  [[ "$output" == *"[SKIP] github skill"* ]]
}

@test "--skills-only still fails when a skill present in the repo is not linked" {
  rm -f "$SKILLS/coderabbit"
  run_validate
  [ "$status" -eq 1 ]
  [[ "$output" == *"[FAIL] coderabbit skill"* ]]
}

# Every op call asks Etan for Touch ID (2026-11-01): a default validate run must never call op.
fake_op() {
  mkdir -p "$FAKE_HOME/bin"
  printf '#!/bin/sh\necho "op $*" >> "%s/op-calls"\nexit 0\n' "$FAKE_HOME" > "$FAKE_HOME/bin/op"
  chmod +x "$FAKE_HOME/bin/op"
}

@test "default validate never calls op; key files are checked for presence and mode" {
  fake_op
  printf 'K=x\n' > "$FAKE_HOME/.config/golems/anthropic-api.env"; chmod 600 "$FAKE_HOME/.config/golems/anthropic-api.env"
  printf 'K=x\n' > "$FAKE_HOME/.config/golems/openai-api.env"; chmod 644 "$FAKE_HOME/.config/golems/openai-api.env"
  run bash -c "PATH='$FAKE_HOME/bin':\$PATH bash '$SCRIPT' 2>&1 | sed \$'s/\033\\[[0-9;]*m//g'"
  [ ! -e "$FAKE_HOME/op-calls" ]
  [[ "$output" == *"[PASS] anthropic-api.env present, mode 0600"* ]] || false
  [[ "$output" != *"[PASS] openai-api.env present, mode 0600"* ]] || false
  [[ "$output" != *"=== 1Password"* ]]
}

@test "--with-1password runs the op checks" {
  fake_op
  run bash -c "PATH='$FAKE_HOME/bin':\$PATH bash '$SCRIPT' --with-1password 2>&1"
  [ -s "$FAKE_HOME/op-calls" ]
  grep -q "op account list" "$FAKE_HOME/op-calls"
}

@test "file_mode works with GNU stat (no BSD fallback output mixed in)" {
  mkdir -p "$FAKE_HOME/bin"
  # GNU-style stat: -c works; -f means filesystem and prints metadata (the bug being guarded).
  cat > "$FAKE_HOME/bin/stat" <<'GNU'
#!/bin/sh
if [ "$1" = "-c" ]; then perl -e 'printf "%o\n", (stat $ARGV[0])[2] & 07777' "$3"; exit $?; fi
if [ "$1" = "-f" ]; then echo "  File: \"$3\" ID: 0 Namelen: 255 Type: apfs"; exit 1; fi
exit 2
GNU
  chmod +x "$FAKE_HOME/bin/stat"
  printf 'K=x\n' > "$FAKE_HOME/.config/golems/anthropic-api.env"; chmod 600 "$FAKE_HOME/.config/golems/anthropic-api.env"
  run bash -c "PATH='$FAKE_HOME/bin':\$PATH bash '$SCRIPT' 2>&1 | sed \$'s/\033\\[[0-9;]*m//g'"
  [[ "$output" == *"[PASS] anthropic-api.env present, mode 0600"* ]]
}
