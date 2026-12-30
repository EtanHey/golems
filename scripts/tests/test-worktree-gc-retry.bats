#!/usr/bin/env bats
load lib/worktree-gc-fixtures

stub_retry_processes() {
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
