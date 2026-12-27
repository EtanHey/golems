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
            for part in flags environment context codex-resume codex-scan codex; do
                source "$1/$part.zsh" || exit 1
            done
            shift
            _golem_setup_title() { :; }
            _golem_reset_title() { :; }
            _golem_setup_env() { :; }
            _golem_codex_mcp_block_args() { :; }
            _golem_filter_mcp_file() { :; }
            codex() {
                printf "%s\0" "$@" > "$RECORD"
                if [[ -f "$HOME/input" ]]; then cat > "$HOME/received"; fi
            }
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

@test "codex print preserves words around the flag" {
    check_print 'x y' x -p y
    check_print 'x y z' x -p y -- z
    check_print 'x y z' x --print 'y' -s z
}

@test "codex print wraps the ordered task once" {
    use_persona
    check_print 'x y  z *' x --print 'y  z' '*'
    capture_launch "$modules" "$home/actual" --worker x -p y
    expect_args exec -c 'model_reasoning_effort="medium"' -c features.apps=false --model fixture 'x y'
}

@test "codex print ends an image list before the task" {
    local common=(-c 'model_reasoning_effort="medium"' -c features.apps=false --model fixture)
    capture_launch "$modules" "$home/actual" -p task --image a.png
    expect_args exec "${common[@]}" --image a.png -- task
    capture_launch "$modules" "$home/actual" x -p y --image a.png
    expect_args exec "${common[@]}" --image a.png -- 'x y'
    capture_launch "$modules" "$home/actual" x --image a.png -p y
    expect_args exec "${common[@]}" --image a.png -- 'x y'
    capture_launch "$modules" "$home/actual" --worker x -p y -- -i a.png b.png
    expect_args exec "${common[@]}" -i a.png b.png -- 'x y'
    use_persona
    capture_launch "$modules" "$home/actual" --image a.png -p task
    expect_args exec "${common[@]}" --image a.png -- "${persona}task"
}

@test "codex print keeps ordered words separate from raw options" {
    local common=(-c 'model_reasoning_effort="medium"' -c features.apps=false --model fixture)
    capture_launch "$modules" "$home/actual" x -p y -- --json
    expect_args exec "${common[@]}" --json 'x y'
    capture_launch "$modules" "$home/actual" -p task -- --image a.png --json
    expect_args exec "${common[@]}" --image a.png --json task
    capture_launch "$modules" "$home/actual" -p task -- -i a.png --
    expect_args exec "${common[@]}" -i a.png -- task
}

@test "codex resume keeps the selector outside the ordered task" {
    local common=(-c 'model_reasoning_effort="medium"' -c features.apps=false --model fixture)
    capture_launch "$modules" "$home/actual" resume --last x y
    expect_args resume --last 'x y' "${common[@]}"
    capture_launch "$modules" "$home/actual" --worker resume sample x y
    expect_args resume sample 'x y' "${common[@]}"
    capture_launch "$modules" "$home/actual" resume sample --image a.png 'x y'
    expect_args resume sample --image a.png 'x y' "${common[@]}"
}

@test "codex continue keeps the task together before raw passthrough" {
    local common=(-c 'model_reasoning_effort="medium"' -c features.apps=false --model fixture)
    capture_launch "$modules" "$home/actual" x -c y -- --image a.png
    expect_args resume --last "${common[@]}" --image a.png 'x y'
    use_persona
    capture_launch "$modules" "$home/actual" x -c y
    expect_args resume --last "${common[@]}" "${persona}x y"
    capture_launch "$modules" "$home/actual" --worker x -c y
    expect_args resume --last "${common[@]}" 'x y'
    capture_launch "$modules" "$home/actual" resume --last 'x y'
    expect_args resume --last 'x y' "${common[@]}"
}

@test "print without a prompt selects exec and leaves stdin as the task" {
    printf '%s\n' 'piped task' > "$home/input"
    capture_launch "$modules" "$home/actual" -p < "$home/input"
    expect_args exec -c 'model_reasoning_effort="medium"' -c features.apps=false --model fixture
    capture_launch "$modules" "$home/actual" --worker --print < "$home/input"
    expect_args exec -c 'model_reasoning_effort="medium"' -c features.apps=false --model fixture
    cmp "$home/input" "$home/received"
    printf '%s\n' 'image task' > "$home/input"
    capture_launch "$modules" "$home/actual" -p -- --image a.png < "$home/input"
    expect_args exec -c 'model_reasoning_effort="medium"' -c features.apps=false --model fixture --image a.png
    cmp "$home/input" "$home/received"
}

capture_claude() {
    env -i HOME="$home" PATH="$PATH" RALPH_REGISTRY_FILE="$home/registry.json" \
        zsh -f -c '
            for part in flags environment context mcp-deny claude; do
                source "$1/$part.zsh" || exit 1
            done
            shift
            _golem_setup_title() { :; }
            _golem_reset_title() { :; }
            _golem_setup_env() { :; }
            _golem_staging_dir() { return 1; }
            claude() {
                printf "%s\0" "$@" > "$HOME/actual"
                if [[ -n "$inherit_mcp_config" ]]; then
                    printf "%s\n" "$inherit_mcp_config" > "$HOME/config-path"
                    cat "$inherit_mcp_config" > "$HOME/config-copy"
                fi
                if [[ -f "$HOME/input" ]]; then cat > "$HOME/received"; fi
            }
            _golem_launch_claude sample "$HOME/project" -E medium -m fixture "$@"
        ' _ "$modules" "$@"
}

@test "claude print joins two words in order" {
    capture_claude -p a b
    expect_args --print 'a b' --effort medium --model fixture
}

@test "claude print between words keeps their order" {
    capture_claude a --print b
    expect_args --print 'a b' --effort medium --model fixture
}

@test "claude print across skip keeps both words" {
    capture_claude -p -s a b
    expect_args --print 'a b' --dangerously-skip-permissions --effort medium --model fixture
}

@test "claude print keeps the task before raw and registry options" {
    printf '%s\n' '{"projects":{"sample":{"agent":"active"}}}' > "$home/registry.json"
    capture_claude --resume x -p 'a b' --output-format json
    expect_args --print 'a b' --effort medium --model fixture --resume x --output-format json --agent active
}

@test "claude print keeps the task before inherited MCP config" {
    mkdir -p "$home/shared"
    printf '%s\n' '{"projects":{"sample":{"mcpInheritFrom":"shared"},"shared":{"path":"~/shared"}}}' > "$home/registry.json"
    printf '%s\n' '{"mcpServers":{"sample":{"command":"sample-server"}}}' > "$home/shared/.mcp.json"
    capture_claude -p 'a b'
    cmp "$home/shared/.mcp.json" "$home/config-copy"
    expect_args --print 'a b' --effort medium --model fixture --mcp-config "$(cat "$home/config-path")"
}

@test "claude print keeps the task before raw allowed tools" {
    capture_claude -p 'a b' --allowedTools Read Grep
    expect_args --print 'a b' --effort medium --model fixture --allowedTools Read Grep
}

@test "claude print leaves piped stdin intact without a prompt argument" {
    printf '%s\n' 'piped task' > "$home/input"
    printf '%s\n' 'piped task' | capture_claude -p
    expect_args --print --effort medium --model fixture
    cmp "$home/input" "$home/received"
}

@test "claude interactive keeps two separate words" {
    capture_claude a b
    expect_args --effort medium --model fixture a b
}

capture_agy() {
    mkdir -p "$home/.gemini/antigravity-cli/agents"
    : > "$home/.gemini/antigravity-cli/agents/shell-worker.md"
    env -i HOME="$home" PATH="$PATH" RALPH_REGISTRY_FILE="$home/registry.json" \
        zsh -f -c '
            for part in flags environment context agy gemini; do
                source "$1/$part.zsh" || exit 1
            done
            shift
            _golem_setup_title() { :; }
            _golem_reset_title() { :; }
            _golem_setup_env() { :; }
            _golem_sync_agy_workspace() { :; }
            agy() {
                printf "%s\0" "$@" > "$HOME/actual"
                if [[ "$argv[-1]" == --print ]]; then cat > "$HOME/received"; fi
            }
            _golem_launch_gemini sample "$HOME/project" -m fixture "$@"
        ' _ "$modules" "$@"
}

@test "agy print joins words in their original order" {
    capture_agy -p a b
    expect_args --model fixture --print 'a b'
    capture_agy a --print 'b  c' '*'
    expect_args --model fixture --print 'a b  c *'
}

@test "agy print keeps a task across flags" {
    capture_agy -p -s task
    expect_args --dangerously-skip-permissions --model fixture --print task
    capture_agy task -p
    expect_args --model fixture --print task
    capture_agy -p -m other task
    expect_args --model other --print task
}

@test "agy persona wraps the complete print task once" {
    use_persona
    capture_agy -p a b
    expect_args --model fixture --print "${persona}a b"
    capture_agy -p -s task
    expect_args --dangerously-skip-permissions --model fixture --print "${persona}task"
    capture_agy task -p
    expect_args --model fixture --print "${persona}task"
    capture_agy -p -m other task
    expect_args --model other --print "${persona}task"
}

@test "agy worker print keeps the whole task without a persona" {
    use_persona
    capture_agy --worker -p a b
    expect_args --agent shell-worker --model fixture --print 'a b'
    capture_agy --worker -p -s task
    expect_args --dangerously-skip-permissions --agent shell-worker --model fixture --print task
    capture_agy --worker task -p
    expect_args --agent shell-worker --model fixture --print task
}

@test "agy print without text passes stdin through with no prompt argument" {
    printf '%s\n' 'piped task' > "$home/input"
    capture_agy -p < "$home/input"
    expect_args --model fixture --print
    cmp "$home/input" "$home/received"
    use_persona
    printf '%s\n' 'another task' > "$home/input"
    capture_agy --print < "$home/input"
    expect_args --model fixture --print
    cmp "$home/input" "$home/received"
    printf '%s\n' 'worker task' > "$home/input"
    capture_agy --worker -p < "$home/input"
    expect_args --agent shell-worker --model fixture --print
    cmp "$home/input" "$home/received"
}

@test "agy keeps existing interactive and direct print arguments" {
    capture_agy
    expect_args --model fixture
    capture_agy --verbose
    expect_args --model fixture --verbose
    capture_agy a b
    expect_args --model fixture --prompt-interactive 'a b'
    capture_agy -c task
    expect_args --continue --model fixture --prompt-interactive task
    capture_agy -p 'a b'
    expect_args --model fixture --print 'a b'
    capture_agy --verbose -p task
    expect_args --model fixture --verbose --print task
    use_persona
    capture_agy --worker task
    expect_args --agent shell-worker --model fixture --prompt-interactive task
    capture_agy --worker -p task
    expect_args --agent shell-worker --model fixture --print task
    capture_agy task
    expect_args --model fixture --prompt-interactive "${persona}task"
    capture_agy -p task
    expect_args --model fixture --print "${persona}task"
    capture_agy -c -p task
    expect_args --continue --model fixture --print "${persona}task"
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
