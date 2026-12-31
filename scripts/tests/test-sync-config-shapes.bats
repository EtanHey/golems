#!/usr/bin/env bats

setup() {
  SCRIPT="$BATS_TEST_DIRNAME/../sync/sync-config.sh"
  export GOLEMS_REPOS_PATH="$BATS_TEST_TMPDIR/repos"
  CONFIG="$BATS_TEST_TMPDIR/config.yaml"
  mkdir -p "$GOLEMS_REPOS_PATH"/{demo,other}
  printf '%s\n' '{"mcpServers":{"old":{}}}' > "$BATS_TEST_TMPDIR/original"
  for repo in demo other; do
    cp "$BATS_TEST_TMPDIR/original" "$GOLEMS_REPOS_PATH/$repo/.mcp.json"
  done
}

reject_config() {
  run bash "$SCRIPT" --config "$CONFIG" "$1"
  echo "$output"
  [ "$status" -eq 1 ] || return 1
  [[ "$output" != *Traceback* ]] || return 1
  for repo in demo other; do
    cmp "$BATS_TEST_TMPDIR/original" "$GOLEMS_REPOS_PATH/$repo/.mcp.json" || return 1
  done
}

@test "rejects a non-mapping root" {
  printf '%s\n' '[]' > "$CONFIG"
  reject_config --validate
  [[ "$output" == *"[sync-config] ERROR: config root must be a mapping"* ]]
}

@test "reports all malformed profiles and policy maps together" {
  printf '%s\n' \
    'contextProfiles:' \
    '  demo: null' \
    '  other: {mcps: []}' \
    '  third: {mcps: {allow: 0, block: text}}' \
    'mcpServers: [svc]' \
    'mcpDefinitions: 3' \
    'global: {mcps: text}' > "$CONFIG"
  for mode in --validate --diff --enforce; do
    reject_config "$mode" || return 1
    for key in contextProfiles.demo contextProfiles.other.mcps mcpServers mcpDefinitions global.mcps; do
      [[ "$output" == *"[sync-config] ERROR: $key must be a mapping"* ]] || return 1
    done
    for key in allow block; do
      [[ "$output" == *"[sync-config] ERROR: contextProfiles.third.mcps.$key must be a list"* ]] || return 1
    done
  done
}

@test "rejects malformed server definitions before writing either repo" {
  printf '%s\n' \
    'contextProfiles: {demo: {}, other: {mcps: {allow: [svc]}}}' \
    'mcpServers: {svc: null, second: [], third: text, fourth: 3}' > "$CONFIG"
  reject_config --enforce
  for key in svc second third fourth; do
    [[ "$output" == *"mcpServers.$key must be a mapping"* ]] || return 1
  done
}

@test "reports malformed profile and global containers" {
  printf '%s\n' 'contextProfiles: text' 'global: 0' 'mcpServers: {svc: {}}' > "$CONFIG"
  reject_config --diff
  [[ "$output" == *"contextProfiles must be a mapping"* ]] || return 1
  [[ "$output" == *"global must be a mapping"* ]]
}

@test "accepts missing and null profile mcps" {
  printf '%s\n' 'contextProfiles: {demo: {}, other: {mcps: null}}' 'mcpServers: {svc: {}}' > "$CONFIG"
  run bash "$SCRIPT" --config "$CONFIG" --validate
  [ "$status" -eq 0 ]
}
