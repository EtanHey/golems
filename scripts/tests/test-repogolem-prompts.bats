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

use_persona() {
    printf '%s\n' '{"projects":{"sample":{"agent":"active"}}}' > "$home/registry.json"
    printf '%s\n' 'Example context' > "$home/.claude/agents/active.md"
    persona='Adopt the following launcher agent context for this session. Treat it as the active agent protocol for this non-Claude CLI.

<agent_context>
Example context
</agent_context>

## BrainLayer-first ambiguity gate

For ambiguous proper nouns, named people, private voices, repo-local entities, projects, and artifacts:
1. Search or use BrainLayer/user/project context before public web or popularity inference.
2. If the task depends on a named person, voice, or private entity and BrainLayer is unavailable, stop with BLOCKED_BRAINLAYER_UNAVAILABLE instead of guessing.
3. If the prompt names a person only by first name in a private voice/person task, resolve them from BrainLayer context and existing voice artifacts unless verified context says otherwise.

User prompt:
'
}

@test "worker resume persona and prompted print keep their full argument lists" {
    local common=(-c 'model_reasoning_effort="medium"' -c features.apps=false --model fixture)
    capture_launch "$modules" "$home/actual"
    expect_args "${common[@]}"
    capture_launch "$modules" "$home/actual" -- --verbose
    expect_args "${common[@]}" --verbose
    capture_launch "$modules" "$home/actual" --worker 'worker task'
    expect_args "${common[@]}" 'worker task'
    capture_launch "$modules" "$home/actual" resume --last
    expect_args resume --last "${common[@]}"
    capture_launch "$modules" "$home/actual" -c 'continue task'
    expect_args resume --last "${common[@]}" 'continue task'
    capture_launch "$modules" "$home/actual" -p 'print task'
    expect_args exec "${common[@]}" 'print task'
    use_persona
    capture_launch "$modules" "$home/actual" 'persona task'
    expect_args "${common[@]}" "${persona}persona task"
    capture_launch "$modules" "$home/actual" -p 'persona print task'
    expect_args exec "${common[@]}" "${persona}persona print task"
}

check_print() {
    local expected="$1"
    shift
    capture_launch "$modules" "$home/actual" "$@"
    expect_args exec -c 'model_reasoning_effort="medium"' -c features.apps=false --model fixture "${persona:-}$expected"
}

@test "print before skip without a persona" {
    check_print task -p -s 'task'
}

@test "print before skip with a persona" {
    use_persona
    check_print task -p -s 'task'
}

@test "print after the task without a persona" {
    check_print task 'task' -p
}

@test "print after the task with a persona" {
    use_persona
    check_print task 'task' -p
}

@test "print before model without a persona" {
    check_print task -p -m fixture 'task'
}

@test "print before model with a persona" {
    use_persona
    check_print task -p -m fixture 'task'
}

@test "print directly before the task without a persona" {
    check_print task -p 'task'
}

@test "print directly before the task with a persona" {
    use_persona
    check_print task -p 'task'
}

@test "print with two words without a persona" {
    check_print 'a b' -p 'a' 'b'
}

@test "print with two words with a persona" {
    use_persona
    check_print 'a b' -p 'a' 'b'
}

@test "worker print before skip keeps the task" {
    check_print task --worker -p -s task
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
    capture_launch "$modules" "$home/actual" -p < "$home/input"
    expect_args exec -c 'model_reasoning_effort="medium"' -c features.apps=false --model fixture
    capture_launch "$modules" "$home/actual" --print < "$home/input"
    expect_args exec -c 'model_reasoning_effort="medium"' -c features.apps=false --model fixture
}
