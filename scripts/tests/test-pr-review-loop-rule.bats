#!/usr/bin/env bats

setup() {
  REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
  PR_LOOP="$REPO_ROOT/skills/golem-powers/pr-loop/SKILL.md"
  HOOK="$REPO_ROOT/.claude/hooks/block-dangerous-commands.py"
  TEST_ROOT="$(mktemp -d)"
}

teardown() {
  rm -rf "$TEST_ROOT"
}

@test "boot preamble keeps only universal repository rules under 100 lines" {
  run bash -c 'find "$1/.claude/rules" -maxdepth 1 -type f -name "*.md" -print | sed "s#^.*/##" | LC_ALL=C sort' _ "$REPO_ROOT"
  [ "$status" -eq 0 ]
  [ "$output" = $'golems-base.md\ntech-supabase.md' ]

  agents_lines="$(wc -l < "$REPO_ROOT/AGENTS.md" | tr -d ' ')"
  [ "$agents_lines" -le 50 ]

  total_lines="$(wc -l < "$REPO_ROOT/AGENTS.md")"
  total_lines=$((total_lines + $(wc -l < "$REPO_ROOT/CLAUDE.md")))
  total_lines=$((total_lines + $(wc -l < "$REPO_ROOT/.claude/rules/golems-base.md")))
  total_lines=$((total_lines + $(wc -l < "$REPO_ROOT/.claude/rules/tech-supabase.md")))
  [ "$total_lines" -le 100 ]

  run grep -F "Compact Instructions" "$REPO_ROOT/AGENTS.md"
  [ "$status" -ne 0 ]
}

@test "removed ambient rules have no tracked include references" {
  for name in \
    pr-review-loop jobs-pipeline launchd-services traceability \
    background-tasks kilo-safety recurring-protocols; do
    run git -C "$REPO_ROOT" grep -n -- ".claude/rules/$name"
    [ "$status" -ne 0 ]
  done
}

run_review_wrapper() {
  printf '%s\n' '#!/bin/bash' 'echo fixture' > "$TEST_ROOT/git"
  printf '%s\n' '#!/bin/bash' 'if [[ -n "$STRICT" ]]; then case "$*" in review|"review --base main") ;; *) echo "error: unknown option $2" >&2; exit 1 ;; esac; fi' \
    'printf "%s" "$MESSAGE"' 'exit "$CODE"' > "$TEST_ROOT/cr"
  chmod +x "$TEST_ROOT/git" "$TEST_ROOT/cr"
  bats_require_minimum_version 1.5.0
  run --separate-stderr env -i PATH="$TEST_ROOT:/usr/bin:/bin" STRICT="${4:-}" CODE="$2" MESSAGE="$3" \
    bash "$REPO_ROOT/skills/golem-powers/coderabbit/scripts/$1.sh"
}

@test "all review scripts use current options and show findings about sign-in" {
  for kind in accessibility security secrets review pr-ready; do
    run_review_wrapper "$kind" 0 $'Rate limit exceeded: check auth token label at sign-in\n1 finding ✔' strict
    [ "$status" -eq 0 ]
    [[ "$output" == *"Rate limit exceeded: check auth token label at sign-in"* ]] || return 1
  done
}

@test "all review scripts reject empty or unfinished output" {
  for kind in accessibility security secrets review pr-ready; do
    for body in "" $'Starting\nLoading\nConnecting\nPlease sign in\nRetrying\nStopped' $'No findings ✔\nStopped'; do
      run_review_wrapper "$kind" 0 "$body"
      [ "$status" -ne 0 ]
      [[ "$stderr" == *"Review incomplete"* ]] || return 1
      [[ "$stderr" == *"$body"* ]] || return 1
      [[ "$output" != *"✅"* ]] || return 1
    done
  done
}

@test "review accepts the CLI summary followed by file counts and the prompt hint" {
  run_review_wrapper review 0 $'Review complete\n1 finding ✔\n\nMinor    1\n\n19 files reviewed:\n  - example.md\n\nPrint all AI prompts: coderabbit review --show-prompts'
  [ "$status" -eq 0 ]
  [[ "$output" == *"19 files reviewed:"* ]] || return 1
}

@test "word filters ignore branch and file names but keep the findings" {
  local names=$'Compare   : fix/auth-token-label → main\nDirectory : auth-token-label\n\n  minor [Functional Correctness]\n  → scripts/secrets-auth-label.sh:52\n\n  %s\n\nReview complete\n1 finding ✔\n\n1 file reviewed:\n  - scripts/secrets-auth-label.sh'
  for kind in accessibility security secrets; do
    run_review_wrapper "$kind" 0 "${names/\%s/Remove the unmatched fi.}"
    [ "$status" -eq 0 ]
    [[ "$output" == *"✅"* ]] || return 1
    run_review_wrapper "$kind" 0 "${names/\%s/The auth token label is hardcoded.}"
    [ "$status" -eq 0 ]
    [[ "$output" == *"The auth token label is hardcoded."* ]] || return 1
    [[ "$output" != *"✅"* ]] || return 1
  done
}

@test "review requires success even with a completion line" {
  for body in "No changes detected" "No committed changes detected" "No uncommitted changes detected" "3 findings ✔" "No new findings ✔ · 2 previous findings"; do
    run_review_wrapper review 0 "$body"
    [ "$status" -eq 0 ]
    run_review_wrapper review 1 "$body"
    [ "$status" -ne 0 ]
  done
}

@test "secrets rejects unfinished reviews" {
  for code in 1 0; do
    run_review_wrapper secrets "$code" "Please sign in"
    [ "$status" -ne 0 ]
    [[ "$stderr" == *"Review incomplete"* ]] || return 1
    [[ "$output" != *"No hardcoded secrets detected"* ]] || return 1
  done
}

@test "the documented commit hook blocks findings and unfinished scans" {
  mkdir -p "$TEST_ROOT/scripts"
  awk '/^## Pre-commit Integration/ { part = 1 } part && /^```$/ { exit } code { print } part && /^```bash$/ { code = 1 }' \
    "$REPO_ROOT/skills/golem-powers/coderabbit/workflows/secrets.md" > "$TEST_ROOT/hook"
  while IFS='|' read -r code text want; do
    printf '#!/bin/bash\necho "%s"\nexit %s\n' "$text" "$code" > "$TEST_ROOT/scripts/secrets.sh"
    chmod +x "$TEST_ROOT/scripts/secrets.sh"
    cd "$TEST_ROOT"
    run bash hook
    [ "$status" -eq "$want" ]
  done <<< $'0|clean|0\n0|🚨 found|1\n1|Review incomplete|1'
}

@test "review rejects unfinished reviews and closes the fence" {
  for code in 1 0; do
    run_review_wrapper review "$code" "Rate limit exceeded"
    [ "$status" -ne 0 ]
    [[ "$stderr" == *"Review incomplete"* ]] || return 1
    [[ "$output" != *"Review completed"* ]] || return 1
    [ "$(grep -cx '```' <<< "$output")" -eq 2 ]
  done
}

@test "secrets filters only finished reviews" {
  run_review_wrapper secrets 0 "No findings ✔"
  [ "$status" -eq 0 ]
  [[ "$output" == *"No hardcoded secrets detected"* ]] || return 1
  run_review_wrapper secrets 0 $'Hardcoded token in config\n1 finding ✔'
  [ "$status" -eq 0 ]
  [[ "$output" == *"Potential secrets found"* ]] || return 1
  [[ "$output" == *"Hardcoded token in config"* ]] || return 1
  [[ "$output" != *"No hardcoded secrets detected"* ]] || return 1
}

@test "review shows finished text inside one fence" {
  for body in "No findings ✔" $'Hardcoded token in config\n1 finding ✔'; do
    run_review_wrapper review 0 "$body"
    [ "$status" -eq 0 ]
    [[ "$output" == *$'```\n'"$body"$'\n```'* ]] || return 1
    [ "$(grep -cx '```' <<< "$output")" -eq 2 ]
  done
}

@test "filtered reviews report interrupted checks" {
  printf '%s\n' '#!/bin/bash' 'if [[ "$MESSAGE" == "No findings ✔" ]]; then echo "$MESSAGE"; else echo "$MESSAGE" >&2; fi' 'exit "$CODE"' > "$TEST_ROOT/cr"
  printf '%s\n' '#!/bin/bash' 'echo fixture' > "$TEST_ROOT/git"
  chmod +x "$TEST_ROOT/cr" "$TEST_ROOT/git"
  for kind in accessibility security pr-ready; do
    script="$REPO_ROOT/skills/golem-powers/coderabbit/scripts/$kind.sh"
    for code in 0 1; do
      for message in "Rate limit exceeded" "Please sign in" "Login required"; do
        run env -i PATH="$TEST_ROOT:/usr/bin:/bin" MESSAGE="$message" CODE="$code" bash "$script"
        [ "$status" -ne 0 ]
        [[ "$output" == *"$message"* ]] || return 1
        [[ "$output" != *"✅"* ]] || return 1
      done
    done
    run env -i PATH="$TEST_ROOT:/usr/bin:/bin" MESSAGE="Server unavailable" CODE=1 bash "$script"
    [ "$status" -ne 0 ]
    [[ "$output" == *"Server unavailable"* ]] || return 1
    run env -i PATH="$TEST_ROOT:/usr/bin:/bin" MESSAGE="No findings ✔" CODE=0 bash "$script"
    [ "$status" -eq 0 ]
    [[ "$output" == *"✅"* ]] || return 1
  done
}

@test "review diagnostics respect streams and reuse the filtered review" {
  printf '%s\n' '#!/bin/bash' 'echo fixture' > "$TEST_ROOT/git"
  printf '%s\n' '#!/bin/bash' 'echo "$*" >> "$LOG"' \
    'if [[ "$*" == "review --base main" ]]; then' \
    '  if [[ -n "$FULL" ]]; then echo "$FULL" >&2; exit 1; fi' \
    '  echo "No findings ✔"' \
    'else printf "%b\\n" "$BODY"; fi' > "$TEST_ROOT/cr"
  chmod +x "$TEST_ROOT/cr" "$TEST_ROOT/git"
  script="$REPO_ROOT/skills/golem-powers/coderabbit/scripts/pr-ready.sh"
  run env -i PATH="$TEST_ROOT:/usr/bin:/bin" LOG="$TEST_ROOT/log" FULL="Full review stopped" bash "$script"
  [ "$status" -eq 1 ]
  [[ "$output" == *"Full review stopped"* ]] || return 1
  [[ "$output" != *"✅"* ]] || return 1
  for body in "Rate limit exceeded" "Please sign in" "Login required"; do
    run env -i PATH="$TEST_ROOT:/usr/bin:/bin" LOG="$TEST_ROOT/log" BODY="$body" bash "$script"
    [ "$status" -eq 1 ]
    [[ "$output" == *"Review incomplete"* ]] || return 1
    [[ "$output" != *"✅"* ]] || return 1
  done
  run env -i PATH="$TEST_ROOT:/usr/bin:/bin" LOG="$TEST_ROOT/log" BODY='requests are not authenticated\n1 finding ✔' bash "$script"
  [ "$status" -eq 0 ]
  [[ "$output" == *"Security issues found"* ]] || return 1
  run env -i PATH="$TEST_ROOT:/usr/bin:/bin" LOG="$TEST_ROOT/count" BODY='Rate limit exceeded\nauth\ntoken\naria\nmore\n3 findings ✔' bash "$script"
  [ "$status" -eq 0 ]
  [[ "$output" == *"Security issues found"* ]] || return 1
  [[ "$output" == *"Potential secrets found"* ]] || return 1
  [[ "$output" == *"Accessibility issues found"* ]] || return 1
  [ "$(wc -l < "$TEST_ROOT/count")" -eq 2 ]
}

@test "PR loop prevents worker self-merge" {
  grep -F 'A worker must hand the reviewed PR to its lead unmerged.' "$PR_LOOP"

  run grep -F 'Default endpoint is a merged PR plus cleanup.' "$PR_LOOP"
  [ "$status" -ne 0 ]
  run grep -F 'FLAG ⇒ finish the loop to MERGED' "$PR_LOOP"
  [ "$status" -ne 0 ]
  run grep -F 'If round 3 still has new issues, merge and create follow-up ticket.' "$PR_LOOP"
  [ "$status" -ne 0 ]
  grep -F 'does not waive the review gate' "$PR_LOOP"
  grep -F 'only after at least one review' "$PR_LOOP"
  run grep -F 'self-merge only if CI is green' "$PR_LOOP"
  [ "$status" -ne 0 ]
  run grep -F 'self-merge ONLY if CI green' "$PR_LOOP"
  [ "$status" -ne 0 ]
}

@test "PR merge receipts distinguish the commit message from the PR body" {
  grep -F -- '--body` on `gh pr merge` sets the MERGE COMMIT message, **not** the PR description.' "$PR_LOOP"
  grep -F 'git log is where you look when you already know something is wrong; the PR page is where you look to find out.' \
    "$REPO_ROOT/skills/golem-powers/pr-loop/references/merge-and-verification.md"
}

@test "unique recurring and launchd guidance is preserved on demand" {
  grep -F 'import "../lib/load-env"' "$REPO_ROOT/skills/golem-powers/cyber/references/shell.md"
  grep -F 'use a clean temporary worktree or sandbox' "$REPO_ROOT/skills/golem-powers/whats-new/SKILL.md"
  grep -F 'temporarily remove two or three candidate rule files there' "$REPO_ROOT/skills/golem-powers/whats-new/SKILL.md"
}

@test "tracked Supabase project references use public-safe indirection" {
  for file in \
    .claude/agents/migration-worker.md \
    .claude/rules/tech-supabase.md; do
    run grep -E '(Project ID|projectId|project_id|project:)[^[:cntrl:]]*[a-z0-9]{20}' "$REPO_ROOT/$file"
    [ "$status" -ne 0 ]
  done

  grep -F 'GOLEMS_SUPABASE_PROJECT_REF' "$REPO_ROOT/.claude/agents/migration-worker.md"
  grep -F 'GOLEMS_SUPABASE_PROJECT_REF' "$REPO_ROOT/.claude/rules/tech-supabase.md"

  SUPABASE_RULE="$REPO_ROOT/.claude/rules/tech-supabase.md"
  grep -F '@golems/shared/lib/supabase-factory' "$SUPABASE_RULE"
  run grep -E 'dashboard|tax-helper' "$SUPABASE_RULE"
  [ "$status" -ne 0 ]
}

@test "golems base omits stale claims and launcher law stays in the canon" {
  BASE="$REPO_ROOT/.claude/rules/golems-base.md"
  run grep -E 'lucide-react|ralph[.]zsh|ln -s ../node_modules|cp ../[.]env' "$BASE"
  [ "$status" -ne 0 ]
  run grep -E 'lucide-react|SVG file creation' "$HOOK"
  [ "$status" -ne 0 ]

  # Launcher law is no longer golems-base's to state. standards/fleet-canon.md
  # rule 6 owns it, and that file's own Overlap Reconciliation table records the
  # move: "launchers | `repogolem` skill; launcher scripts; W0.2 seat registry |
  # Canon owns default launcher naming, registry override precedence, and
  # skip-perms law". This assertion follows the law to its home instead of
  # asking the boot preamble to restate it, which is the duplication canon
  # exists to prevent.
  grep -F 'repoGolem launchers' "$REPO_ROOT/standards/fleet-canon.md"

  run grep -F 'AIDEV' "$BASE"
  [ "$status" -ne 0 ]
  grep -F 'non-null assertions' "$BASE"
  grep -F 'docs/architecture/' "$BASE"
}

@test "Kilo is fail-closed in protected repositories" {
  run env -u CLAUDE_WORKER bash -c \
    'cd "$1" && printf "%s" '\''{"tool_name":"Bash","tool_input":{"command":"kilo inspect"}}'\'' | python3 "$2"' \
    _ "$REPO_ROOT" "$HOOK"

  [ "$status" -eq 2 ]
  [[ "$output" == *'"decision": "block"'* ]] || false
  [[ "$output" == *'Kilo blocked'* ]]
}

@test "Kilo remains allowed outside protected repositories" {
  mkdir -p "$TEST_ROOT/allowed-project"

  run env -u CLAUDE_WORKER bash -c \
    'cd "$1" && printf "%s" '\''{"tool_name":"Bash","tool_input":{"command":"kilo inspect"}}'\'' | python3 "$2"' \
    _ "$TEST_ROOT/allowed-project" "$HOOK"

  [ "$status" -eq 0 ]
  [ "$output" = "{}" ]
}

@test "review rounds match canon 9 without a forced second clean review" {
  grep -F 'One clean review covering `headRefOid`, with required checks green at that exact head, may merge; round 2 only for BLOCKING findings; no round 3 (canon #9): after round 2 the lead verifies the final fixes, or the unfinished behaviour is parked.' "$PR_LOOP"
  run grep -Ei 'minimum (2|two)|Max 3|go to round 3|round 3 requires|lead exception written' "$REPO_ROOT/skills/golem-powers/pr-loop/references/review-loop.md" "$REPO_ROOT/skills/golem-powers/pr-loop/references/dispatch-and-handoffs.md"
  [ "$status" -eq 1 ]
}

@test "review reads paginate discussion inline comments and review bodies" {
  REVIEW="$REPO_ROOT/skills/golem-powers/pr-loop/references/review-loop.md"
  for endpoint in issues/'{N}'/comments pulls/'{N}'/comments pulls/'{N}'/reviews; do
    grep -F "gh api --paginate repos/{owner}/{repo}/$endpoint" "$REVIEW"
  done
  run grep -F 'gh pr view <N> --comments' "$REVIEW"
  [ "$status" -eq 1 ]
  for adapter in codex; do
    run grep -F 'gh pr view <N> --comments' "$REPO_ROOT/skills/golem-powers/pr-loop/adapters/$adapter.md"
    [ "$status" -eq 1 ]
  done
}

@test "bot panel example scopes the full roster to core diffs" {
  grep -F '# Bot tiering (canon #9): full panel on core diffs only. Reviewer selection and counts:' "$REPO_ROOT/skills/golem-powers/pr-loop/references/review-loop.md"
  grep -F '# /agent-routing § Routing rules (SSOT).' "$REPO_ROOT/skills/golem-powers/pr-loop/references/review-loop.md"
  run grep -F 'Core diffs only; non-core = @coderabbitai + one.' "$REPO_ROOT/skills/golem-powers/pr-loop/references/review-loop.md"
  [ "$status" -eq 1 ]
}

@test "Loop-record is a readiness gate and the docs give the same-vendor allowance lines" {
  [ ! -e "$REPO_ROOT/skills/golem-powers/pr-loop/adapters/cursor.md" ]
  grep -F 'Missing Loop-record = not ready.' "$PR_LOOP"
  for adapter in claude.md capabilities.yaml codex.md; do
    grep -F 'effort is allowed only on the Loop-record line' "$REPO_ROOT/skills/golem-powers/pr-loop/adapters/$adapter"
  done
  CREATION="$REPO_ROOT/skills/golem-powers/pr-loop/references/pr-creation.md"
  grep -F 'Loop-record: implementer=<vendor/model/effort> reviewer=<vendor/model|none> rounds=<inner>/<remote> defects=<n> role=<lead|worker>' "$CREATION"
  grep -F 'Vendor-refusal: pr=<N> vendor=<vendor> category=<word>' "$CREATION"
  grep -F 'Same-vendor-allowance: pr=<N> allowed-by=<owner|orc> evidence=<link to that comment> reason=<text>' "$CREATION"
}

@test "cron example never dispatches merge solely on MERGEABLE" {
  run grep -E 'dispatch (admin-)?merge' "$REPO_ROOT/skills/golem-powers/collab-monitor/evals/fixtures/cron-payloads/compliant-pr-gate-payload.md" "$REPO_ROOT/skills/golem-powers/collab-monitor/evals/fixtures/cron-payloads/compliant-drive-to-completion-tick.md"
  [ "$status" -eq 1 ]
  run grep -F 'dispatch merge' "$REPO_ROOT/skills/golem-powers/collab-monitor/references/cron-payloads.md"
  [ "$status" -eq 1 ]
}
