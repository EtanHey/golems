#!/usr/bin/env bats
#
# Covers scripts/ci/pr-size-labels.sh. Every gh call goes through the
# PR_SIZE_LABELS_GH seam and lands in a stub, so the suite never hits GitHub.

setup() {
  REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
  SCRIPT="$REPO_ROOT/scripts/ci/pr-size-labels.sh"
  TEST_ROOT="$(mktemp -d)"
  GH_LOG="$TEST_ROOT/gh.log"
  export PR_SIZE_LABELS_OWNER=EtanHey
}

teardown() {
  rm -rf "$TEST_ROOT"
}

# Writes a gh stub that logs every invocation and answers the two read calls
# the script makes: `label list` and `pr view`. Both are called with
# `--jq '.[].name'`, so both stub payloads are bare names, one per line.
# `pr edit` really changes the PR's labels ($PR_LABELS), so a test can read the
# end state or run the script again on it.
make_gh_stub() {
  local labels="$1" pr_labels="${2:-}"
  export STUB_BODY="${3:-}" STUB_FORK=false STUB_COMMENT_ID="" STUB_FAIL="" STUB_FILES=""
  export PR_LABELS="$TEST_ROOT/pr-labels"
  printf '%s\n' "$pr_labels" > "$PR_LABELS"
  cat > "$TEST_ROOT/gh" <<STUB
#!/usr/bin/env bash
printf '%s\n' "\$*" >> "$GH_LOG"
[[ -z "\$STUB_FAIL" || "\$*" != *"\$STUB_FAIL"* ]] || exit 1
case "\$1 \$2" in
  "label list") printf '%s' '$labels' ;;
  "pr view")
    case "\$*" in
      *"--json body"*) printf '%s' "\$STUB_BODY"; exit ;;
      *"--json isCrossRepository"*) printf '%s' "\$STUB_FORK"; exit ;;
    esac
    cat "\$PR_LABELS" ;;
  "pr edit")
    while [[ \$# -gt 0 ]]; do
      case "\$1" in
        --add-label) grep -qxF "\$2" "\$PR_LABELS" || printf '%s\n' "\$2" >> "\$PR_LABELS" ;;
        --remove-label)
          grep -vxF "\$2" "\$PR_LABELS" > "\$PR_LABELS.new" || true
          mv "\$PR_LABELS.new" "\$PR_LABELS" ;;
      esac
      shift
    done ;;
  "api repos/"*)
    [[ "\$2" != */files ]] || printf '%s' "\$STUB_FILES"
    [[ "\$2" != */files || "\$STUB_FAIL" != files-midway ]] || exit 1 ;;
esac
if [[ "\$*" == *"/comments"* && "\$*" != *"--method"* ]]; then
  printf '%s' "\$STUB_COMMENT_ID"
fi
exit 0
STUB
  chmod +x "$TEST_ROOT/gh"
  export PR_SIZE_LABELS_GH="$TEST_ROOT/gh"
}

@test "classify honours the informational size thresholds at every boundary" {
  run "$SCRIPT" classify 0;   [ "$status" -eq 0 ]; [ "$output" = "size:XS" ]
  run "$SCRIPT" classify 50;  [ "$status" -eq 0 ]; [ "$output" = "size:XS" ]
  run "$SCRIPT" classify 51;  [ "$status" -eq 0 ]; [ "$output" = "size:S" ]
  run "$SCRIPT" classify 150; [ "$status" -eq 0 ]; [ "$output" = "size:S" ]
  run "$SCRIPT" classify 151; [ "$status" -eq 0 ]; [ "$output" = "size:M" ]
  run "$SCRIPT" classify 400; [ "$status" -eq 0 ]; [ "$output" = "size:M" ]
  run "$SCRIPT" classify 401; [ "$status" -eq 0 ]; [ "$output" = "size:L" ]
}

@test "classify reads padded line counts as decimal" {
  run "$SCRIPT" classify 051
  [ "$status" -eq 0 ]
  [ "$output" = "size:S" ]
  run "$SCRIPT" classify 008
  [ "$status" -eq 0 ]
  [ "$output" = "size:XS" ]
}

@test "classify rejects non-numeric input" {
  run "$SCRIPT" classify abc
  [ "$status" -eq 1 ]
  [[ "$output" == *"not a non-negative integer"* ]]
}

@test "no subcommand and unknown subcommands print usage and exit 2" {
  run "$SCRIPT"
  [ "$status" -eq 2 ]
  [[ "$output" == *"usage: pr-size-labels.sh"* ]] || false

  run "$SCRIPT" frobnicate
  [ "$status" -eq 2 ]
}

@test "compute counts only additions on hand-written files" {
  make_gh_stub '' ''
  printf 'src/a.ts\t30\t5\nsrc/b.ts\t10\t0\n' > "$TEST_ROOT/files.tsv"
  run "$SCRIPT" compute 7 --repo golems --dry-run --files-tsv "$TEST_ROOT/files.tsv"
  [ "$status" -eq 0 ]
  # repo	pr	old	new	lines  -> 30+10 = 40; the 5 deletions are exempt
  [ "$output" = $'EtanHey/golems\t7\tnone\tsize:XS\t40' ]
}

@test "compute exempts deletions: 7 added + 7,254 deleted is size:XS (#160 shape)" {
  make_gh_stub '' ''
  cat > "$TEST_ROOT/files.tsv" <<'TSV'
package.json	1	1
skills/golem-powers/orc/SKILL.md	6	12
scripts/cut-tool-allowlist.json	0	22
skills/golem-powers/pane-liveness-check/SKILL.md	0	3000
skills/golem-powers/crash-resume-index/src/index.mjs	0	4219
TSV
  run "$SCRIPT" compute 160 --repo golems --dry-run --files-tsv "$TEST_ROOT/files.tsv"
  [ "$status" -eq 0 ]
  [ "$output" = $'EtanHey/golems\t160\tnone\tsize:XS\t7' ]
}

@test "compute excludes generated, lock, vendored and fixture files" {
  make_gh_stub '' ''
  cat > "$TEST_ROOT/files.tsv" <<'TSV'
bun.lock	5000	1
package-lock.json	4000	0
pnpm-lock.yaml	900	0
go.sum	120	3
packages/x/dist/bundle.js	9000	0
dist/bundle.js	9000	0
node_modules/dep/index.js	800	0
web/.next/static/chunk.js	700	0
vendor/lib.go	600	0
src/__snapshots__/a.test.ts.snap	400	0
scripts/tests/fixtures/sample.json	300	0
packages/y/testdata/big.json	200	0
api/schema.pb.go	150	0
proto/thing_pb2.py	150	0
src/types.generated.ts	150	0
public/app.min.js	100	0
public/app.min.css	100	0
public/app.js.map	100	0
src/real.ts	7	4
TSV
  run "$SCRIPT" compute 7 --repo golems --dry-run --files-tsv "$TEST_ROOT/files.tsv"
  [ "$status" -eq 0 ]
  # only src/real.ts counts, and only its 7 additions
  [ "$output" = $'EtanHey/golems\t7\tnone\tsize:XS\t7' ]
}

@test "compute reports the existing labels it found and stays dry on --dry-run" {
  make_gh_stub '' $'size/XS\nbug'
  printf 'src/a.ts\t500\t0\n' > "$TEST_ROOT/files.tsv"
  run "$SCRIPT" compute 12 --repo EtanHey/golems --dry-run --files-tsv "$TEST_ROOT/files.tsv"
  [ "$status" -eq 0 ]
  [ "$output" = $'EtanHey/golems\t12\tsize/XS\tsize:L\t500' ]

  run grep -c "pr edit" "$GH_LOG"
  [ "$output" = "0" ]
}

@test "compute applies exactly one label and removes every other size:* and size/*" {
  make_gh_stub '' $'size/XS\nsize:M\nsize:L\nenhancement'
  printf 'src/a.ts\t40\t2\n' > "$TEST_ROOT/files.tsv"
  run "$SCRIPT" compute 12 --repo golems --files-tsv "$TEST_ROOT/files.tsv"
  [ "$status" -eq 0 ]

  edit="$(grep '^pr edit' "$GH_LOG")"
  [[ "$edit" == *"--add-label size:XS"* ]] || false
  [[ "$edit" == *"--remove-label size/XS"* ]] || false
  [[ "$edit" == *"--remove-label size:M"* ]] || false
  [[ "$edit" == *"--remove-label size:L"* ]] || false
  [[ "$edit" != *"--remove-label size:S"* ]] || false
  [[ "$edit" != *"enhancement"* ]] || false
  # exactly one add-label
  [ "$(grep -o -- '--add-label' <<<"$edit" | wc -l | tr -d ' ')" = "1" ]
}

@test "compute requires --repo" {
  make_gh_stub '' ''
  run "$SCRIPT" compute 12
  [ "$status" -eq 1 ]
  [[ "$output" == *"--repo <owner/name> is required"* ]]
}

@test "ensure creates all four labels with the fixed colors and descriptions" {
  make_gh_stub 'bug' ''
  run "$SCRIPT" ensure golems
  [ "$status" -eq 0 ]

  grep -qF 'label create size:XS --repo EtanHey/golems --color 0E8A16' "$GH_LOG"
  grep -qF 'label create size:S --repo EtanHey/golems --color FBCA04' "$GH_LOG"
  grep -qF 'label create size:M --repo EtanHey/golems --color D93F0B' "$GH_LOG"
  grep -qF 'label create size:L --repo EtanHey/golems --color B60205' "$GH_LOG"

  # every create is idempotent
  [ "$(grep -c -- '--force' "$GH_LOG")" -eq 4 ]
  # L describes the measured count without imposing a split or justification
  grep -qF 'over 400 hand-written lines added (informational)' "$GH_LOG"
  # descriptions say what is counted: added lines, not changed lines
  [ "$(grep -c 'hand-written lines added' "$GH_LOG")" -eq 4 ]
  run grep -c 'lines changed' "$GH_LOG"
  [ "$output" = "0" ]
  # nothing was renamed: there were no legacy labels
  run grep -c 'label edit' "$GH_LOG"
  [ "$output" = "0" ]
}

@test "ensure renames legacy size/* instead of deleting it" {
  make_gh_stub $'size/XS\nsize/S\nbug' ''
  run "$SCRIPT" ensure golems
  [ "$status" -eq 0 ]

  grep -qF 'label edit size/XS --repo EtanHey/golems --name size:XS' "$GH_LOG"
  grep -qF 'label edit size/S --repo EtanHey/golems --name size:S' "$GH_LOG"
  [[ "$output" == *"RENAMED EtanHey/golems: size/XS -> size:XS"* ]] || false

  # a rename, never a delete -- deleting would strip the label off old PRs
  run grep -c 'label delete' "$GH_LOG"
  [ "$output" = "0" ]
}

@test "ensure refuses to guess when both schemes exist for the same size" {
  make_gh_stub $'size/XS\nsize:XS' ''
  run "$SCRIPT" ensure golems
  [ "$status" -eq 0 ]
  [[ "$output" == *"both size/XS and size:XS exist"* ]] || false

  run grep -c 'label edit' "$GH_LOG"
  [ "$output" = "0" ]
}

@test "ensure is idempotent on a repo already at the target state" {
  make_gh_stub $'size:XS\nsize:S\nsize:M\nsize:L' ''
  run "$SCRIPT" ensure golems
  [ "$status" -eq 0 ]
  [ "$(grep -c 'label create' "$GH_LOG")" -eq 4 ]
  run grep -c 'label edit' "$GH_LOG"
  [ "$output" = "0" ]
}

@test "check adds the missing label, and a second run changes nothing" {
  make_gh_stub '' $'bug\nenhancement'
  export STUB_FILES=$'src/a.ts\t200\t9000\nbun.lock\t5000\t0\n'
  run "$SCRIPT" check 42 --repo golems
  [ "$status" -eq 0 ]
  [[ "$output" == *"OK EtanHey/golems#42 labelled size:M for 200 hand-written lines (was: none)"* ]] || false
  [[ "$output" != *"::warning::"* ]] || false
  [ "$(cat "$PR_LABELS")" = $'bug\nenhancement\nsize:M' ]

  : > "$GH_LOG"
  run "$SCRIPT" check 42 --repo golems
  [ "$status" -eq 0 ]
  [[ "$output" == *"OK EtanHey/golems#42 size:M covers 200 hand-written lines"* ]] || false
  ! grep -qE 'pr edit|--method' "$GH_LOG"
}

@test "check keeps the right label of several, and a second run changes nothing" {
  make_gh_stub '' $'size:XS\nsize:M\nsize:L\nbug'
  export STUB_FILES=$'src/a.ts\t200\t0\n'
  run "$SCRIPT" check 42 --repo golems
  [ "$status" -eq 0 ]
  [ "$(cat "$PR_LABELS")" = $'size:M\nbug' ]

  : > "$GH_LOG"
  run "$SCRIPT" check 42 --repo golems
  [ "$status" -eq 0 ]
  ! grep -qE 'pr edit|--method' "$GH_LOG"
}

@test "check replaces several wrong labels with the right one" {
  make_gh_stub '' $'size:XS\nsize:L'
  export STUB_FILES=$'src/a.ts\t200\t0\n'
  run "$SCRIPT" check 42 --repo golems
  [ "$status" -eq 0 ]
  [ "$(cat "$PR_LABELS")" = 'size:M' ]
}

@test "check removes retired labels alongside a current size without shrinking it" {
  for size in M L; do
    make_gh_stub '' "size:$size"$'\nsize/XS\nbug'
    export STUB_FILES=$'src/a.ts\t200\t0\n'
    run "$SCRIPT" check 42 --repo golems
    [ "$status" -eq 0 ]
    [ "$(cat "$PR_LABELS")" = "size:$size"$'\nbug' ]
  done
}

@test "check refuses mixed sizes on a fork without writing" {
  make_gh_stub '' $'size:M\nsize/XS\nbug'
  export STUB_FILES=$'src/a.ts\t200\t0\n' STUB_FORK=true
  run "$SCRIPT" check 42 --repo golems
  [ "$status" -eq 1 ]
  ! grep -q 'pr edit' "$GH_LOG"
}

@test "check replaces a retired slash label" {
  make_gh_stub '' $'size/XS\nbug'
  export STUB_FILES=$'src/a.ts\t200\t0\n'
  run "$SCRIPT" check 42 --repo golems
  [ "$status" -eq 0 ]
  [ "$(cat "$PR_LABELS")" = $'bug\nsize:M' ]
}

@test "check only warns when any call that adds the missing label fails" {
  for failing in isCrossRepository '/files' files-midway 'pr edit'; do
    make_gh_stub '' 'bug'
    export STUB_FILES=$'src/a.ts\t200\t0\n' STUB_FAIL="$failing"
    run "$SCRIPT" check 42 --repo golems
    [ "$status" -eq 0 ]
    [[ "$output" == *"::warning::EtanHey/golems#42 has no size:* label"* ]] || false
    [ "$(cat "$PR_LABELS")" = 'bug' ]
  done
}

@test "check still fails on several labels when it cannot correct them" {
  make_gh_stub '' $'size:XS\nsize:L'
  export STUB_FILES=$'src/a.ts\t200\t0\n' STUB_FAIL='pr edit'
  run "$SCRIPT" check 42 --repo golems
  [ "$status" -eq 1 ]
  [[ "$output" == *"::error::EtanHey/golems#42 has multiple size:* labels"* ]]
}

@test "check warns without writing when a fork PR has no size label" {
  make_gh_stub '' $'bug\nenhancement'
  export STUB_FORK=true
  run "$SCRIPT" check 42 --repo golems
  [ "$status" -eq 0 ]
  [[ "$output" == *"::warning::EtanHey/golems#42 has no size:* label"* ]] || false
  ! grep -q 'pr edit' "$GH_LOG"
}

@test "check warns on the retired slash scheme on a fork" {
  make_gh_stub '' $'size/M'
  export STUB_FORK=true
  run "$SCRIPT" check 42 --repo golems
  [ "$status" -eq 0 ]
  [[ "$output" == *"::warning::"* ]] || false
  [[ "$output" == *"retired size/* scheme"* ]] || false
  ! grep -q 'pr edit' "$GH_LOG"
}

@test "check is quiet and green when the PR is labeled" {
  make_gh_stub '' $'size:M\nbug'
  printf 'src/a.ts\t200\t0\n' > "$TEST_ROOT/files.tsv"
  run "$SCRIPT" check 42 --repo golems --files-tsv "$TEST_ROOT/files.tsv"
  [ "$status" -eq 0 ]
  [[ "$output" != *"::warning::"* ]] || false
  [[ "$output" == *"OK EtanHey/golems#42 size:M covers 200 hand-written lines"* ]]
}

@test "fork under-reporting retains failure" {
  make_gh_stub '' $'size:XS\nbug'
  export STUB_FORK=true
  printf 'src/a.ts\t401\t0\n' > "$TEST_ROOT/files.tsv"
  run "$SCRIPT" check 42 --repo golems --files-tsv "$TEST_ROOT/files.tsv"
  [ "$status" -eq 1 ]
  [[ "$output" == *"::notice::EtanHey/golems#42 is size:XS but has 401 hand-written lines (requires size:L)"* ]]
}

@test "check allows a conservative label larger than the measured size" {
  make_gh_stub '' $'size:M\nbug'
  printf 'src/a.ts\t10\t11\n' > "$TEST_ROOT/files.tsv"
  run "$SCRIPT" check 42 --repo golems --files-tsv "$TEST_ROOT/files.tsv"
  [ "$status" -eq 0 ]
  [[ "$output" == *"OK EtanHey/golems#42 size:M covers 10 hand-written lines"* ]]
}

@test "L without justification passes without warning or reading the body" {
  make_gh_stub '' 'size:L'
  printf 'src/a.ts\t401\t0\n' > "$TEST_ROOT/files.tsv"
  run "$SCRIPT" check 42 --repo golems --files-tsv "$TEST_ROOT/files.tsv"
  [ "$status" -eq 0 ]
  [[ "$output" != *"::warning::"* ]] || false
  ! grep -q -- '--json body' "$GH_LOG"
}

@test "L with legacy justification also passes without reading the body" {
  make_gh_stub '' 'size:L' 'size-why: callers must land together'
  printf 'src/a.ts\t401\t0\n' > "$TEST_ROOT/files.tsv"
  run "$SCRIPT" check 42 --repo golems --files-tsv "$TEST_ROOT/files.tsv"
  [ "$status" -eq 0 ]
  [[ "$output" != *"::warning::"* ]] || false
  ! grep -q -- '--json body' "$GH_LOG"
}

@test "check excludes generated files before validating the label" {
  make_gh_stub '' 'size:XS'
  printf 'dist/bundle.js\t500\t0\nsrc/a.ts\t10\t10\n' > "$TEST_ROOT/files.tsv"
  run "$SCRIPT" check 42 --repo golems --files-tsv "$TEST_ROOT/files.tsv"
  [ "$status" -eq 0 ]
  [[ "$output" != *"::warning::"* ]] || false
  [[ "$output" == *"OK EtanHey/golems#42 size:XS covers 10 hand-written lines"* ]]
}

@test "check passes size:XS on a deletion-heavy PR and does not warn" {
  make_gh_stub '' 'size:XS'
  printf 'src/a.ts\t7\t7254\n' > "$TEST_ROOT/files.tsv"
  run "$SCRIPT" check 160 --repo golems --files-tsv "$TEST_ROOT/files.tsv"
  [ "$status" -eq 0 ]
  [[ "$output" != *"::"* ]] || false
  [[ "$output" == *"OK EtanHey/golems#160 size:XS covers 7 hand-written lines"* ]]
}

@test "under-report corrects label and creates marker comment" {
  make_gh_stub '' 'size:S'
  printf 'src/a.ts\t223\t0\n' > "$TEST_ROOT/files.tsv"
  run "$SCRIPT" check 42 --repo golems --files-tsv "$TEST_ROOT/files.tsv"
  [ "$status" -eq 0 ]
  grep -q -- '--add-label size:M --remove-label size:S' "$GH_LOG"
  grep -q -- '--method POST' "$GH_LOG"
  grep -q 'size label corrected: size:S → size:M (223 hand-written lines)' "$GH_LOG"
}

@test "later correction edits existing marker comment" {
  make_gh_stub '' 'size:S'
  export STUB_COMMENT_ID=123
  printf 'src/a.ts\t223\t0\n' > "$TEST_ROOT/files.tsv"
  run "$SCRIPT" check 42 --repo golems --files-tsv "$TEST_ROOT/files.tsv"
  [ "$status" -eq 0 ]
  grep -q 'issues/comments/123 --method PATCH' "$GH_LOG"
  ! grep -q -- '--method POST' "$GH_LOG"
}

@test "correct label leaves comments unchanged" {
  make_gh_stub '' 'size:M'
  printf 'src/a.ts\t223\t0\n' > "$TEST_ROOT/files.tsv"
  run "$SCRIPT" check 42 --repo golems --files-tsv "$TEST_ROOT/files.tsv"
  [ "$status" -eq 0 ]
  ! grep -q '/comments' "$GH_LOG"
}

@test "API errors fail the check" {
  make_gh_stub '' 'size:S'
  export STUB_FAIL='pr edit'
  printf 'src/a.ts\t223\t0\n' > "$TEST_ROOT/files.tsv"
  run "$SCRIPT" check 42 --repo golems --files-tsv "$TEST_ROOT/files.tsv"
  [ "$status" -eq 1 ]
}

@test "suggest prints classification for branch diff and excludes generated files" {
  mkdir "$TEST_ROOT/bin"
  cat > "$TEST_ROOT/bin/git" <<'STUB'
#!/usr/bin/env bash
[[ "$*" == 'diff --numstat origin/master...HEAD' ]] || exit 1
printf '223\t0\tsrc/a.ts\n9000\t0\tdist/app.js\n'
STUB
  chmod +x "$TEST_ROOT/bin/git"
  run env PATH="$TEST_ROOT/bin:$PATH" "$SCRIPT" suggest
  [ "$status" -eq 0 ]
  [ "$output" = 'size:M' ]
}

@test "check still rejects size:XS and size:L together on a fork" {
  make_gh_stub '' $'size:XS\nsize:L'
  export STUB_FORK=true
  printf 'src/a.ts\t401\t0\n' > "$TEST_ROOT/files.tsv"
  run "$SCRIPT" check 42 --repo golems --files-tsv "$TEST_ROOT/files.tsv"
  [ "$status" -eq 1 ]
  [[ "$output" == *"::error::EtanHey/golems#42 has multiple size:* labels"* ]]
}
