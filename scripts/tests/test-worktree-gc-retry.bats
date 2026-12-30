#!/usr/bin/env bats
load lib/worktree-gc-fixtures

stub_retry_processes() {
  # Even an empty registry asks /bin/ps for process starts. Use the empty fixture home.
  unset WORKTREE_GC_CMUX_REGISTRY
  mkdir -p "$TEST_ROOT/bin"
  printf '%s\n' '#!/bin/sh' 'echo "42 S start"' > "$TEST_ROOT/bin/ps"
  cat > "$TEST_ROOT/bin/lsof" <<'SH'
#!/bin/sh
cwd=/outside
if [ -n "$ARRIVAL_RECEIPT" ] && [ -f "$ARRIVAL_RECEIPT" ]; then
  cwd="$ARRIVAL_CWD"
fi
printf 'p42\nfcwd\nn%s\n' "$cwd"
SH
  chmod +x "$TEST_ROOT/bin/ps" "$TEST_ROOT/bin/lsof"
  export PATH="$TEST_ROOT/bin:$PATH" WORKTREE_GC_LOG_DIR="$TEST_ROOT/log"
}

@test "mid-repository resume counts sibling exclusions once" {
  stub_retry_processes
  mkdir -p "$HOME/Gits"
  mv "$(make_fixture_repo sample)" "$HOME/Gits/"
  repo="$HOME/Gits/sample"
  sibling="$repo-worktrees/standalone"
  mkdir -p "$sibling"
  for name in a b; do
    tree="$(add_branch_worktree "$repo" "$name")"
    git -C "$repo" worktree lock --reason fixture "$tree"
  done
  for deadline in 9999999999 1 9999999999; do
    run env WORKTREE_GC_DEADLINE="$deadline" "$WORKTREE_GC" --apply --idle-hours 0
    if [[ "$deadline" == 1 ]]; then
      [ "$status" -eq 4 ]
      [[ "$output" == *"resumes at $tree"* ]] || false
    else
      [ "$status" -eq 0 ]
    fi
  done
  [[ "$output" == *"Resuming budgeted cycle"* ]] || false
  python3 - "$WORKTREE_GC_REPORT_DIR" "$sibling" <<'PY'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
rows = json.loads((root / 'latest.json').read_text())['owners']['sample']
counts = [json.loads(line)['retained'] for line in (root / 'receipts.jsonl').read_text().splitlines()]
siblings = [r for r in rows if r['path'] == sys.argv[2] and r['reason'] == 'KEEP-out-of-scope']
assert len(siblings) == 1 and counts == [3, 2, 3], ('resume exclusion count', siblings, counts)
PY
}

@test "quiet retry after two late arrivals preserves each prior archive" {
  stub_retry_processes
  repo="$(make_fixture_repo arriving)"
  tree="$(add_branch_worktree "$repo" target)"
  printf 'notes/\n' >> "$repo/.git/info/exclude"
  mkdir "$tree/notes"
  head="$(git -C "$tree" rev-parse HEAD)"
  first="$repo/docs.local/worktree-archive/target-worktree"
  second="$first-${head:0:12}"
  # Each new receipt is the barrier. The first scan is clear and the
  # locked post-copy scan sees the helper inside this checkout.
  for dest in "$first" "$second"; do
    [ ! -e "$dest" ]
    printf '%s\n' "$dest" > "$tree/notes/data"
    run env ARRIVAL_RECEIPT="$dest/RECEIPT.tsv" ARRIVAL_CWD="$tree/notes" \
      "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"
    [ "$status" -eq 0 ]
    [[ "$output" == *"KEEP-live"*"cwd inside"* ]] || false
    [ -d "$tree" ]
    cmp "$tree/notes/data" "$dest/notes/data"
    cp "$dest/RECEIPT.tsv" "$TEST_ROOT/$(basename "$dest").tsv"
  done
  printf latest > "$tree/notes/data"
  run "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"
  [ "$status" -eq 0 ]
  for dest in "$first" "$second"; do
    [ "$(cat "$dest/notes/data")" = "$dest" ]
    cmp "$dest/RECEIPT.tsv" "$TEST_ROOT/$(basename "$dest").tsv"
  done
  if [[ -e "$tree" || "$output" != *" · REMOVED · "* ]]; then
    echo "quiet retry did not remove: $output"
    return 1
  fi
  [ "$(cat "$second-2/notes/data")" = latest ]
  [ -s "$second-2/RECEIPT.tsv" ]
}
