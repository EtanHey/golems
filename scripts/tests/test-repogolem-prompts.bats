#!/usr/bin/env bats

setup() {
    modules="${PROMPT_MODULES:-$BATS_TEST_DIRNAME/../repogolem/dispatch}"
    home="$BATS_TEST_TMPDIR/home"
    mkdir -p "$home/.claude/agents" "$home/project"
    printf '%s\n' '{}' > "$home/registry.json"
}

capture_launch() {
    local source_dir="$1" record="$2"
    shift 2
    : > "$record"
    env -i HOME="$home" PATH="$PATH" RECORD="$record" RALPH_REGISTRY_FILE="$home/registry.json" \
        zsh -f -c '
            for part in flags environment context codex-resume codex; do
                source "$1/$part.zsh" || exit 1
            done
            shift
            _golem_setup_title() { :; }
            _golem_reset_title() { :; }
            _golem_setup_env() { :; }
            _golem_codex_mcp_block_args() { :; }
            _golem_filter_mcp_file() { :; }
            codex() { printf "%s\0" "$@" > "$RECORD"; }
            _golem_launch_codex sample "$HOME/project" -E medium -m fixture "$@"
        ' _ "$source_dir" "$@"
    [ -s "$record" ]
}

expect_args() {
    printf '%s\0' "$@" > "$home/expected"
    cmp "$home/expected" "$home/actual"
}

@test "fresh launch keeps the prompt without a persona" {
    capture_launch "$modules" "$home/actual" 'two  words' 'and *'
    expect_args -c 'model_reasoning_effort="medium"' -c features.apps=false --model fixture 'two  words and *'
}

@test "fresh launch keeps the prompt when the persona file is missing" {
    printf '%s\n' '{"projects":{"sample":{"agent":"absent"}}}' > "$home/registry.json"
    capture_launch "$modules" "$home/actual" 'keep this'
    expect_args -c 'model_reasoning_effort="medium"' -c features.apps=false --model fixture 'keep this'
}

compare_launch() {
    capture_launch "$PROMPT_BASE" "$home/before" "$@"
    capture_launch "$modules" "$home/actual" "$@"
    cmp "$home/before" "$home/actual"
}

@test "worker resume persona and prompted print keep their full argument lists" {
    [ -n "${PROMPT_BASE:-}" ] || skip "requires base dispatch modules"
    compare_launch
    compare_launch -- --verbose
    compare_launch --worker 'worker task'
    compare_launch resume --last
    compare_launch -c 'continue task'
    compare_launch -p 'print task'
    printf '%s\n' '{"projects":{"sample":{"agent":"active"}}}' > "$home/registry.json"
    printf '%s\n' 'Example context' > "$home/.claude/agents/active.md"
    compare_launch 'persona task'
    compare_launch -p 'persona print task'
}

@test "print without a prompt selects exec and leaves stdin as the task" {
    printf '%s\n' 'piped task' > "$home/input"
    capture_launch "$modules" "$home/actual" -p < "$home/input"
    expect_args exec -c 'model_reasoning_effort="medium"' -c features.apps=false --model fixture
    capture_launch "$modules" "$home/actual" --worker --print < "$home/input"
    expect_args exec -c 'model_reasoning_effort="medium"' -c features.apps=false --model fixture
}

@test "print from stdin omits the persona argument" {
    printf '%s\n' '{"projects":{"sample":{"agent":"active"}}}' > "$home/registry.json"
    printf '%s\n' 'Example context' > "$home/.claude/agents/active.md"
    printf '%s\n' 'piped task' > "$home/input"
    capture_launch "$modules" "$home/actual" --print < "$home/input"
    expect_args exec -c 'model_reasoning_effort="medium"' -c features.apps=false --model fixture
}
