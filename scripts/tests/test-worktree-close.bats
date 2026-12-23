#!/usr/bin/env bats
load lib/worktree-gc-fixtures

prepare_close() {
  repo="$(make_fixture_repo close)"
  printf 'docs.local/\nnode_modules/\n' >> "$repo/.git/info/exclude"
  worktree="$(add_branch_worktree "$repo" topic)"
  destination="$(fixture_destination "$worktree")"
  export WORKTREE_GC_LOG_DIR="$TEST_ROOT/log"
}

fixture_destination() {
  local path="$1" head path_id
  head="$(git -C "$path" rev-parse --verify HEAD)"
  path_id="$(printf '%s' "$path" | shasum -a 256)"
  printf '%s\n' "$repo/docs.local/worktrees-closed/$(date +%F)-topic-${head:0:12}-${path_id:0:12}"
}

@test "close archives local files before a non-forcing removal" {
  prepare_close
  mkdir -p "$worktree/docs.local" "$worktree/node_modules"
  printf 'proof\n' > "$worktree/docs.local/proof"
  printf 'local\n' > "$worktree/untracked.txt"
  printf 'package\n' > "$worktree/node_modules/build"
  run "$WORKTREE_GC" --close --repo "$repo" --path "$worktree"
  [ "$status" -eq 0 ]
  [[ "$output" == *"worktree-close: removed $worktree; filed $destination;"* ]] || return 1
  [ "$(cat "$destination/files/docs.local/proof")" = proof ]
  [ "$(cat "$destination/files/untracked.txt")" = local ]
  [ ! -e "$destination/files/node_modules/build" ]
  grep -F node_modules "$destination/README.md"
  [ ! -e "$worktree" ]
}

@test "close preserves independent staged and unstaged patches" {
  prepare_close
  printf 'staged\n' > "$worktree/fixture.txt"
  git -C "$worktree" add fixture.txt
  printf 'working tree\n' > "$worktree/fixture.txt"
  run "$WORKTREE_GC" --close --repo "$repo" --path "$worktree"
  [ "$status" -eq 0 ]
  grep -Fx '+staged' "$destination/staged.patch"
  grep -Fx '+working tree' "$destination/unstaged.patch"
  [ "$(cat "$destination/files/fixture.txt")" = 'working tree' ]
  [ ! -e "$worktree" ]
}

@test "close refuses an unrelated local commit without filing or changing it" {
  prepare_close
  commit_fixture_file "$worktree" unique.txt
  run "$WORKTREE_GC" --close --repo "$repo" --path "$worktree"
  [ "$status" -ne 0 ]
  [[ "$output" == *"KEEP-unpushed"* ]] || return 1
  [ -f "$worktree/unique.txt" ]
  [ ! -e "$destination" ]
}

@test "close refuses existing destination and an escaping symlink by name" {
  prepare_close
  mkdir -p "$destination"
  run "$WORKTREE_GC" --close --repo "$repo" --path "$worktree"
  [ "$status" -ne 0 ]
  [[ "$output" == *"$destination"* ]] || return 1
  rmdir "$destination"
  ln -s "$TEST_ROOT" "$worktree/escape"
  run "$WORKTREE_GC" --close --repo "$repo" --path "$worktree"
  [ "$status" -ne 0 ]
  [[ "$output" == *"escape"* ]] || return 1
  [ -L "$worktree/escape" ]
  [ ! -e "$destination" ]
}

@test "squash proof binds the branch and HEAD and saves its unpushed commit" {
  prepare_close
  python3 - "$repo/base.bin" <<'PYFIX'
import pathlib, random, sys
pathlib.Path(sys.argv[1]).write_bytes(random.Random(1489).randbytes(1024 * 1024))
PYFIX
  git -C "$repo" add base.bin
  git -C "$repo" -c user.name=Fixture -c user.email=fixture@example.com commit -qm 'large base'
  git -C "$repo" push -q origin HEAD:main
  git -C "$worktree" merge --ff-only origin/main
  local base
  base="$(git -C "$worktree" rev-parse HEAD)"
  commit_fixture_file "$worktree" topic.txt
  head="$(git -C "$worktree" rev-parse HEAD)"
  destination="$(fixture_destination "$worktree")"
  origin="$(git -C "$repo" remote get-url origin)"
  url=https://github.com/fixture/close.git
  git -C "$repo" remote set-url origin "$url"
  git -C "$repo" config "url.$origin.insteadOf" "$url"
  mkdir -p "$TEST_ROOT/bin"
  cat > "$TEST_ROOT/bin/gh" <<'SH'
#!/usr/bin/env bash
case " $* " in
  *' --state open '*) printf '[]\n' ;;
  *' --state merged --head topic '*' --base main '*) printf '[{"headRefName":"topic","headRefOid":"%s","url":"https://github.com/fixture/close/pull/42"}]\n' "$FIXTURE_HEAD" ;;
  *) exit 31 ;;
esac
SH
  chmod +x "$TEST_ROOT/bin/gh"
  run env "PATH=$TEST_ROOT/bin:$PATH" "FIXTURE_HEAD=$head" "$WORKTREE_GC" --close --repo "$repo" --path "$worktree"
  [ "$status" -eq 0 ]
  [ "$(git -C "$repo" bundle list-heads "$destination/work.bundle")" = "$head HEAD" ]
  grep -Fx 'PR https://github.com/fixture/close/pull/42' "$destination/README.md"
  python3 - "$destination/work.bundle" "$base" <<'PYFIX'
import pathlib, sys
bundle = pathlib.Path(sys.argv[1])
data = bundle.read_bytes()
assert b"\n-" + sys.argv[2].encode() + b" " in data.split(b"\n\n", 1)[0], "bundle has no base prerequisite"
assert len(data) < 16384, f"bundle is {len(data)} bytes for one small change"
print(f"Bundle footprint with a 1 MiB remote base: {len(data)} bytes")
PYFIX
  [ ! -e "$worktree" ]
}

@test "an open file from another cwd blocks close and exposes only process identity" {
  prepare_close
  printf 'hold\n' > "$worktree/hold"
  mkfifo "$TEST_ROOT/release"
  python3 - "$worktree/hold" "$TEST_ROOT/ready" "$TEST_ROOT/release" <<'PY' &
import pathlib, sys
with open(sys.argv[1]):
    pathlib.Path(sys.argv[2]).touch()
    with open(sys.argv[3]) as release:
        release.read()
PY
  owner=$!
  for attempt in {1..100}; do
    [[ ! -f "$TEST_ROOT/ready" ]] || break
    sleep 0.02
  done
  if [[ ! -f "$TEST_ROOT/ready" ]]; then
    kill "$owner"
    wait "$owner" || true
    return 1
  fi
  run "$WORKTREE_GC" --close --repo "$repo" --path "$worktree"
  printf 'x' > "$TEST_ROOT/release"
  wait "$owner"
  [ "$status" -ne 0 ]
  [[ "$output" == *"open handles: $owner/"* ]] || return 1
  [[ "$output" != *"$worktree/hold"* ]] || return 1
  [ -f "$worktree/hold" ]
  [ ! -e "$destination" ]
}

@test "a Git refusal restores staged and unstaged work and untracked files" {
  prepare_close
  printf 'staged\n' > "$worktree/fixture.txt"
  git -C "$worktree" add fixture.txt
  printf 'working\n' > "$worktree/fixture.txt"
  printf 'untracked\n' > "$worktree/extra"
  mkdir -p "$TEST_ROOT/bin"
  local real_git
  real_git="$(command -v git)"
  cat > "$TEST_ROOT/bin/git" <<'SH'
#!/usr/bin/env bash
if [[ "${3:-}" == worktree && "${4:-}" == remove ]]; then
  printf 'refusal from fixture Git\n' >&2
  exit 1
fi
exec "$FIXTURE_GIT" "$@"
SH
  chmod +x "$TEST_ROOT/bin/git"
  run env "PATH=$TEST_ROOT/bin:$PATH" "FIXTURE_GIT=$real_git" "$WORKTREE_GC" --close --repo "$repo" --path "$worktree"
  [ "$status" -ne 0 ]
  [[ "$output" == *"refusal from fixture Git"* ]] || return 1
  [ "$(git -C "$worktree" show :fixture.txt)" = staged ]
  [ "$(cat "$worktree/fixture.txt")" = working ]
  [ "$(cat "$worktree/extra")" = untracked ]
  [ -f "$destination/manifest.json" ]
}

@test "dry sweep reports bytes without fetching or changing a checkout" {
  prepare_close
  mkdir -p "$worktree/docs.local" "$worktree/node_modules"
  printf 'note' > "$worktree/docs.local/note"
  printf 'cache' > "$worktree/node_modules/drop"
  git -C "$repo" update-ref refs/remotes/origin/stale HEAD
  admin="$(git -C "$worktree" rev-parse --absolute-git-dir)"
  before="$(git -C "$repo" for-each-ref --format='%(refname) %(objectname)')"
  index="$(git -C "$repo" hash-object "$admin/index")"
  run env GC_FIXTURE_FRESH=1 "$WORKTREE_GC" --close --sweep --root "$repo" --dry-run
  [ "$status" -eq 0 ]
  [[ "$output" == *"$worktree · topic · MERGED · busy="*"would-file=4 · would-drop=5"* ]] || return 1
  [ "$(git -C "$repo" for-each-ref --format='%(refname) %(objectname)')" = "$before" ]
  [ "$(git -C "$repo" hash-object "$admin/index")" = "$index" ]
  [ "$(cat "$worktree/docs.local/note")" = note ]
  [ "$(cat "$worktree/node_modules/drop")" = cache ]
  [ ! -e "$destination" ]
  [ ! -d "$WORKTREE_GC_REPORT_DIR" ]
}

prepare_settle() {
  prepare_close
  t3tree="$HOME/.t3/worktrees/close/topic"
  mkdir -p "$(dirname "$t3tree")"
  git -C "$repo" worktree move "$worktree" "$t3tree"
  destination="$(fixture_destination "$t3tree")"
  mkdir -p "$t3tree/docs.local" "$t3tree/node_modules"
  printf 'keep\n' > "$t3tree/docs.local/note"
  printf 'rebuild\n' > "$t3tree/node_modules/output"
  sqlite3 "$WORKTREE_GC_T3_DB" "
    CREATE TABLE orchestration_v2_projection_runtime_requests(thread_id TEXT,status TEXT);
    CREATE TABLE orchestration_v2_projection_provider_threads(thread_id TEXT,status TEXT,payload_json TEXT);
    CREATE TABLE orchestration_v2_projection_turn_items(thread_id TEXT,status TEXT);
    CREATE TABLE scheduled_tasks(thread_id TEXT,enabled INTEGER);
    CREATE TABLE projection_projects(workspace_root TEXT);
    INSERT INTO orchestration_v2_projection_threads
      VALUES ('fixture', json_object('worktreePath','$t3tree','settledOverride','settled','settledAt',datetime('now')), NULL);
  "
  settle_command="$(python3 - "$REPO_ROOT/docs/trim-builds.md" <<'PYFIX'
import json, pathlib, sys
doc = pathlib.Path(sys.argv[1]).read_text()
fence = chr(96) * 3
print(json.loads(doc.split(fence + "json\n", 1)[1].split(fence, 1)[0])["scripts"][0]["command"])
PYFIX
  )"
  settle_command="${settle_command/\$T3CODE_PROJECT_ROOT\/scripts\/settle-worktree/$REPO_ROOT/scripts/settle-worktree}"
  export T3CODE_PROJECT_ROOT="$repo" T3CODE_WORKTREE_PATH="$t3tree"
}

@test "settle files before T3 can remove the worktree after the command returns" {
  prepare_settle
  # Simulate the T3 terminal's original cwd and POSIX command subshell.
  # At command return, T3 can close the terminal and remove the checkout.
  run bash -c 'cd "$T3CODE_WORKTREE_PATH" || exit
    (eval "$1") || exit
    git -C "$T3CODE_PROJECT_ROOT" worktree remove "$T3CODE_WORKTREE_PATH"
    test -f "$2/files/docs.local/note"' _ "$settle_command" "$destination"
  [ ! -e "$t3tree" ]
  [ "$status" -eq 0 ]
  grep -Fx keep "$destination/files/docs.local/note"
  [[ "$output" == *TRIMMED*"T3 owns removal"* ]] || return 1
}

@test "settle trims unmerged work and keeps the checkout" {
  prepare_settle
  commit_fixture_file "$t3tree" unmerged.txt
  run bash -c 'cd "$T3CODE_PROJECT_ROOT" && exec "$1" "$T3CODE_WORKTREE_PATH"' _ "$REPO_ROOT/scripts/settle-worktree"
  [ "$status" -eq 0 ]
  [[ "$output" == *"not merged, kept $t3tree"* ]] || return 1
  [ ! -e "$t3tree/node_modules" ]
  [ -f "$t3tree/docs.local/note" ]
  [ ! -e "$destination" ]
}

@test "settle keeps build output while another process works in the worktree" {
  prepare_settle
  commit_fixture_file "$t3tree" unmerged.txt
  # A detached push or suite: cwd in the worktree, no descriptor under node_modules.
  (cd "$t3tree" && exec sleep 60) &
  sleeper=$!
  run bash -c 'cd "$T3CODE_PROJECT_ROOT" && exec "$1" "$T3CODE_WORKTREE_PATH"' _ "$REPO_ROOT/scripts/settle-worktree"
  kill "$sleeper"
  wait "$sleeper" || true
  [ "$status" -ne 0 ]
  [[ "$output" == *"REFUSED"*"in use: process working directory inside worktree (pid $sleeper)"* ]] || return 1
  [ -f "$t3tree/node_modules/output" ]
  grep -F "REFUSED worktree: in use" "$repo/docs.local/trim-builds/receipts.tsv"
}

@test "settle trims with undetermined state and filing can retry once T3 state is available" {
  prepare_settle
  sqlite3 "$WORKTREE_GC_T3_DB" "UPDATE orchestration_v2_projection_threads SET payload_json=json_remove(payload_json,'$.settledAt');"
  run bash -c 'cd "$T3CODE_PROJECT_ROOT" && exec "$1" "$T3CODE_WORKTREE_PATH"' _ "$REPO_ROOT/scripts/settle-worktree"
  [ "$status" -ne 0 ]
  [ ! -e "$t3tree/node_modules" ]
  [ -f "$t3tree/docs.local/note" ]
  [ ! -e "$destination" ]
  sqlite3 "$WORKTREE_GC_T3_DB" "UPDATE orchestration_v2_projection_threads SET payload_json=json_set(payload_json,'$.settledAt',datetime('now'));"
  run bash -c 'cd "$T3CODE_PROJECT_ROOT" && exec "$1" "$T3CODE_WORKTREE_PATH"' _ "$REPO_ROOT/scripts/settle-worktree"
  [ "$status" -eq 0 ]
  grep -Fx keep "$destination/files/docs.local/note"
  [ -d "$t3tree" ]
}

@test "settle trims and files while the fixture suite lock excludes removals" {
  prepare_settle
  run python3 - "$REPO_ROOT/scripts/settle-worktree" <<'PYFIX'
import fcntl, os, subprocess, sys
with open(os.environ["GOLEMS_HEAVY_LOCK"], "a") as fixture_lock:
    fcntl.flock(fixture_lock, fcntl.LOCK_SH)
    result = subprocess.run([sys.argv[1], os.environ["T3CODE_WORKTREE_PATH"]], cwd=os.environ["T3CODE_PROJECT_ROOT"])
    sys.exit(result.returncode)
PYFIX
  [ "$status" -eq 0 ]
  [ ! -e "$t3tree/node_modules" ]
  grep -Fx keep "$destination/files/docs.local/note"
  [ -d "$t3tree" ]
}

# Another T3 thread row: id, worktreePath, then extra json_object pairs.
add_t3_thread() {
  local id="$1" path="$2" extra="${3:+,$3}"
  sqlite3 "$WORKTREE_GC_T3_DB" "INSERT INTO orchestration_v2_projection_threads
    VALUES ('$id', json_object('worktreePath','$path'$extra), NULL);"
}

run_settle() {
  run bash -c 'cd "$T3CODE_PROJECT_ROOT" && exec "$1" "$T3CODE_WORKTREE_PATH"' _ "$REPO_ROOT/scripts/settle-worktree"
}

@test "KEEP marker holds trim and settlement before filing, until it expires" {
  prepare_settle
  marker="$(git -C "$t3tree" rev-parse --absolute-git-dir)/golems-keep.json"
  expires="$(python3 -c 'from datetime import datetime, timedelta, timezone; print((datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))')"
  for kind in active malformed unreadable expired; do
    case "$kind" in
      active) printf '{"who":"fixture","why":"QA build","expires":"%s"}\n' "$expires" > "$marker"; reason='KEEP marker: fixture: QA build' ;;
      malformed) printf '{}\n' > "$marker"; reason='malformed KEEP marker (expected' ;;
      unreadable) ln -s missing.json "$marker"; reason='malformed KEEP marker (cannot open' ;;
      expired) printf '{"who":"fixture","why":"QA build","expires":"2000-01-01T00:00:00Z"}\n' > "$marker"; reason='expired KEEP marker: fixture: QA build' ;;
    esac
    for command in trim-builds settle-worktree; do
      mkdir -p "$t3tree/node_modules"
      printf 'rebuild\n' > "$t3tree/node_modules/output"
      run bash -c 'cd "$T3CODE_PROJECT_ROOT" && exec "$1" "$T3CODE_WORKTREE_PATH"' _ "$REPO_ROOT/scripts/$command"
      if [[ "$kind" == expired ]]; then
        [ "$status" -eq 0 ]
        [ ! -e "$t3tree/node_modules" ]
      else
        [ "$status" -eq 4 ]
        [ -f "$t3tree/node_modules/output" ]
        [ ! -e "$destination" ]
      fi
      [[ "$output" == *"$reason"* ]] || false
    done
    if [[ "$kind" == active ]]; then
      run "$REPO_ROOT/scripts/trim-builds" --dry-run "$t3tree"
      [ "$status" -eq 4 ]
      [[ "$output" == *"would keep worktree: $reason"* && -f "$t3tree/node_modules/output" ]] || false
    fi
    rm "$marker"
  done
  [ -f "$destination/files/docs.local/note" ]
}

# Refused before both steps: nothing trimmed, nothing filed, one receipt row.
assert_settle_refused() {
  [ "$status" -ne 0 ]
  [[ "$output" == *"REFUSED	$t3tree	$1"* ]] || return 1
  [[ "$output" == *"settle-worktree: kept $t3tree"* ]] || return 1
  [[ "$output" != *TRIMMED* ]] || return 1
  [ -f "$t3tree/node_modules/output" ]
  [ ! -e "$destination" ]
  [ -d "$t3tree" ]
  tail -n 1 "$repo/docs.local/trim-builds/receipts.tsv" | awk -F '\t' -v want="REFUSED worktree: $1" -v who="$2" '
    index($5, want) == 1 && index($4, who) == 1 { ok = 1 } END { exit !ok }'
}

@test "settle refuses both steps when another settled thread is bound by the same path" {
  prepare_settle
  # Same path by T3's key (trailing slash), so it cannot be the settler, whose
  # written path T3 passes verbatim as T3CODE_WORKTREE_PATH.
  add_t3_thread sibling "$t3tree/" "'settledOverride','settled','settledAt',datetime('now')"
  run_settle
  assert_settle_refused 'another T3 thread is bound to worktree (sibling)' 't3-settle thread=fixture (the one settled thread'
}

@test "settle refuses both steps when another thread is bound through a symlinked alias" {
  prepare_settle
  ln -s "$t3tree" "$TEST_ROOT/alias"
  add_t3_thread aliased "$TEST_ROOT/alias/"
  run_settle
  assert_settle_refused 'another T3 thread is bound to worktree (aliased)' 't3-settle thread=fixture (the one settled thread'
}

@test "settle refuses both steps when an archived sibling is bound" {
  prepare_settle
  # Settled and archived, through a subdirectory of the worktree: never the settler.
  add_t3_thread archived "$t3tree/pkg" "'settledOverride','settled','archivedAt',datetime('now')"
  run_settle
  assert_settle_refused 'another T3 thread is bound to worktree (archived)' 't3-settle thread=fixture (the one settled thread'
}

@test "settle refuses both steps when two settled candidates could be settling" {
  prepare_settle
  sqlite3 "$WORKTREE_GC_T3_DB" "UPDATE orchestration_v2_projection_threads SET thread_id='first'"
  add_t3_thread second "$t3tree" "'settledOverride','settled','settledAt',datetime('now')"
  run_settle
  assert_settle_refused 'cannot tell which thread is settling: 2 settled threads bound by T3CODE_WORKTREE_PATH could be the settling one (first,second)' 't3-settle thread=unknown (2 settled threads'
}

@test "settle still trims and files when only the settling thread is bound" {
  prepare_settle
  add_t3_thread elsewhere "$HOME/.t3/worktrees/close/topic-other" "'settledOverride','settled','settledAt',datetime('now')"
  add_t3_thread gone "$t3tree" "'settledOverride','settled','settledAt',datetime('now')"
  sqlite3 "$WORKTREE_GC_T3_DB" "UPDATE orchestration_v2_projection_threads SET deleted_at=datetime('now') WHERE thread_id='gone'"
  run_settle
  [ "$status" -eq 0 ]
  [[ "$output" == *TRIMMED* ]] || return 1
  [ ! -e "$t3tree/node_modules" ]
  grep -Fx keep "$destination/files/docs.local/note"
}

# lsof stub that inserts a settled sibling (same path by T3's key) at its Nth call
# whose arguments contain $2 (default: any), then runs the real lsof.
late_binding_lsof() {
  local nth="$1" match="${2:-}" real_lsof
  # Resolve the real lsof before the stub shadows it: it is /usr/sbin/lsof on
  # macOS but /usr/bin/lsof on Linux CI runners.
  real_lsof="$(command -v lsof)" || skip "lsof is required for late-binding tests"
  mkdir -p "$TEST_ROOT/bin"
  : > "$TEST_ROOT/lsof-calls"
  cat > "$TEST_ROOT/bin/lsof" <<SH
#!/usr/bin/env bash
case "\$*" in *"$match"*) printf x >> "$TEST_ROOT/lsof-calls";; esac
if [[ "\$(wc -c < "$TEST_ROOT/lsof-calls" | tr -d ' ')" == "$nth" && ! -e "$TEST_ROOT/inserted" ]]; then
  sqlite3 "\$WORKTREE_GC_T3_DB" "INSERT INTO orchestration_v2_projection_threads VALUES ('late-sibling',json_object('worktreePath','\$T3CODE_WORKTREE_PATH/','settledOverride','settled','settledAt',datetime('now')),NULL)"
  touch "$TEST_ROOT/inserted"
fi
exec "$real_lsof" "\$@"
SH
  chmod +x "$TEST_ROOT/bin/lsof"
  export PATH="$TEST_ROOT/bin:$PATH"
}

@test "settle files nothing when a thread binds after the check and the trim refuses" {
  prepare_settle
  # Inserted at the trim's first lsof; its fresh T3 read under the receipt lock
  # (before any removal) sees it, so the refusal names the candidate.
  late_binding_lsof 1
  run_settle
  [ -e "$TEST_ROOT/inserted" ]
  [ "$status" -eq 4 ]
  [[ "$output" == *"REFUSED	$t3tree/node_modules	another T3 thread is bound to worktree (late-sibling)"* ]] || return 1
  [[ "$output" == *"settle-worktree: kept $t3tree; nothing filed"* ]] || return 1
  [[ "$output" != *"worktree-close:"* ]] || return 1
  [ -f "$t3tree/node_modules/output" ]
  [ ! -e "$destination" ]
}

@test "settle files nothing when a thread binds after the trim" {
  prepare_settle
  # The second lsof +D runs under the receipt lock after the trim's last T3 read.
  late_binding_lsof 2 '+D'
  run_settle
  [ -e "$TEST_ROOT/inserted" ]
  [ "$status" -ne 0 ]
  [[ "$output" == *TRIMMED* ]] || return 1
  [[ "$output" == *"REFUSED	$t3tree	another T3 thread is bound to worktree (late-sibling)"* ]] || return 1
  [[ "$output" == *"settle-worktree: kept $t3tree; nothing filed"* ]] || return 1
  [ ! -e "$destination" ]
  [ -f "$t3tree/docs.local/note" ]
}

@test "settle trims and files when the settler's only other thread is its settled subagent" {
  prepare_settle
  # T3's storage cleanup counts this pair as one owner and can remove the
  # worktree after the script returns (storageCleanup.ts:241-268), so file it.
  sqlite3 "$WORKTREE_GC_T3_DB" "UPDATE orchestration_v2_projection_threads SET payload_json=json_set(payload_json,'$.lineage',json_object('parentThreadId',NULL,'rootThreadId','fixture'))"
  add_t3_thread child "$t3tree" "'settledOverride','settled','settledAt',datetime('now'),'lineage',json_object('parentThreadId','fixture','rootThreadId','fixture','relationshipToParent','subagent')"
  run_settle
  [ "$status" -eq 0 ]
  [[ "$output" == *TRIMMED* ]] || return 1
  [ ! -e "$t3tree/node_modules" ]
  grep -Fx keep "$destination/files/docs.local/note"
}

@test "settle trims and files when the settler's settled subagent is bound through a symlinked alias" {
  prepare_settle
  # T3 groups owners by real path (storageCleanup.ts:1496-1508, :1561-1565), so this child
  # is the settler's own chain and T3 can remove the worktree after the script returns (#1522).
  ln -s "$t3tree" "$TEST_ROOT/alias"
  sqlite3 "$WORKTREE_GC_T3_DB" "UPDATE orchestration_v2_projection_threads SET payload_json=json_set(payload_json,'$.lineage',json_object('parentThreadId',NULL,'rootThreadId','fixture'))"
  add_t3_thread aliased-child "$TEST_ROOT/alias/" "'settledOverride','settled','settledAt',datetime('now'),'lineage',json_object('parentThreadId','fixture','rootThreadId','fixture','relationshipToParent','subagent')"
  run_settle
  [ "$status" -eq 0 ]
  [[ "$output" == *TRIMMED* ]] || return 1
  [ ! -e "$t3tree/node_modules" ]
  grep -Fx keep "$destination/files/docs.local/note"
}

@test "settle trims and files when the settler's settled parent is bound through a symlinked alias" {
  prepare_settle
  # Reverse of the case above: the parent stores the alias, the settling subagent the real path.
  # T3 runs this child's script (paths differ, ThreadSettlementService.ts:810-816) and
  # worktreeOwner returns the parent (storageCleanup.ts:245-271), so T3 can remove the worktree.
  ln -s "$t3tree" "$TEST_ROOT/alias"
  add_t3_thread aliased-parent "$TEST_ROOT/alias" "'settledOverride','settled','settledAt',datetime('now'),'lineage',json_object('parentThreadId',NULL,'rootThreadId','aliased-parent')"
  sqlite3 "$WORKTREE_GC_T3_DB" "UPDATE orchestration_v2_projection_threads SET payload_json=json_set(payload_json,'$.lineage',json_object('parentThreadId','aliased-parent','rootThreadId','aliased-parent','relationshipToParent','subagent')) WHERE thread_id='fixture'"
  run_settle
  [ "$status" -eq 0 ]
  [[ "$output" == *TRIMMED* ]] || return 1
  [ ! -e "$t3tree/node_modules" ]
  grep -Fx keep "$destination/files/docs.local/note"
}

@test "settle refuses both steps when the settler and an aliased subagent are each other's parent" {
  prepare_settle
  # No unique top: T3's worktreeOwner returns undefined and keeps the worktree as shared
  # (storageCleanup.ts:250-251, :1653-1654), so nothing is folded.
  ln -s "$t3tree" "$TEST_ROOT/alias"
  sqlite3 "$WORKTREE_GC_T3_DB" "UPDATE orchestration_v2_projection_threads SET payload_json=json_set(payload_json,'$.lineage',json_object('parentThreadId','aliased-child','rootThreadId','fixture','relationshipToParent','subagent'))"
  add_t3_thread aliased-child "$TEST_ROOT/alias" "'settledOverride','settled','settledAt',datetime('now'),'lineage',json_object('parentThreadId','fixture','rootThreadId','fixture','relationshipToParent','subagent')"
  run_settle
  assert_settle_refused 'another T3 thread is bound to worktree (aliased-child)' 't3-settle thread=fixture (the one settled thread'
}

@test "settle refuses both steps when an unrelated settled thread is bound through a symlinked alias" {
  prepare_settle
  ln -s "$t3tree" "$TEST_ROOT/alias"
  sqlite3 "$WORKTREE_GC_T3_DB" "UPDATE orchestration_v2_projection_threads SET payload_json=json_set(payload_json,'$.lineage',json_object('parentThreadId',NULL,'rootThreadId','fixture'))"
  add_t3_thread aliased-child "$TEST_ROOT/alias/" "'settledOverride','settled','settledAt',datetime('now'),'lineage',json_object('parentThreadId','fixture','rootThreadId','fixture','relationshipToParent','subagent')"
  add_t3_thread aliased-unrelated "$TEST_ROOT/alias" "'settledOverride','settled','settledAt',datetime('now')"
  run_settle
  assert_settle_refused 'another T3 thread is bound to worktree (aliased-unrelated)' 't3-settle thread=fixture (the one settled thread'
}

@test "settle refuses both steps when a settled fork shares the settler's path" {
  prepare_settle
  sqlite3 "$WORKTREE_GC_T3_DB" "UPDATE orchestration_v2_projection_threads SET payload_json=json_set(payload_json,'$.lineage',json_object('parentThreadId',NULL,'rootThreadId','fixture'))"
  add_t3_thread fork "$t3tree" "'settledOverride','settled','settledAt',datetime('now'),'lineage',json_object('parentThreadId','fixture','rootThreadId','fixture','relationshipToParent','fork')"
  run_settle
  assert_settle_refused 'another T3 thread is bound to worktree (fork)' 't3-settle thread=fixture (the one settled thread'
}

@test "settle refuses both steps when a thread record cannot be read" {
  prepare_settle
  sqlite3 "$WORKTREE_GC_T3_DB" "INSERT INTO orchestration_v2_projection_threads VALUES ('broken','{broken',NULL)"
  run_settle
  assert_settle_refused 'cannot read T3 thread bindings: unreadable T3 thread record (broken)' 't3-settle thread=unknown (T3 state unreadable'
}

@test "path close finds the linked worktree owner from a foreign cwd" {
  prepare_close
  other="$(make_fixture_repo other)"
  printf 'docs.local/\n' >> "$other/.git/info/exclude"
  foreign="$(add_branch_worktree "$other" foreign)"
  run bash -c 'cd "$1" && exec "$2" "$3"' _ "$repo" "$REPO_ROOT/scripts/worktree-close" "$repo"
  [ "$status" -ne 0 ]
  [[ "$output" == *KEEP-not-a-worktree* ]] || return 1
  mkdir "$foreign/subdir"
  run bash -c 'cd "$1" && exec "$2" "$3"' _ "$repo" "$REPO_ROOT/scripts/worktree-close" "$foreign/subdir"
  [ "$status" -ne 0 ]
  [[ "$output" == *KEEP-not-a-worktree* ]] || return 1
  run bash -c 'cd "$1" && exec "$2" "$3"' _ "$repo" "$REPO_ROOT/scripts/worktree-close" "$foreign"
  if [[ "$status" -ne 0 ]]; then echo "$output"; return 1; fi
  [[ "$output" == *"worktree-close: removed $foreign; filed "* ]] || return 1
  [ ! -e "$foreign" ]
  [ -f "$repo/fixture.txt" ]
}

@test "two detached worktrees at the same head are both filed separately" {
  prepare_close
  local detached
  for detached in "$repo/.worktrees/detached+one" "$repo/.worktrees/detached=one"; do
    git -C "$repo" worktree add -q --detach "$detached" origin/main
    printf '%s\n' "${detached##*/}" > "$detached/receipt.txt"
    run "$WORKTREE_GC" --close --repo "$repo" --path "$detached"
    if [[ "$status" -ne 0 ]]; then echo "$output"; return 1; fi
    [ ! -e "$detached" ]
  done
  local receipt
  local -a receipts=("$repo/docs.local/worktrees-closed/"*/files/receipt.txt)
  [ "${#receipts[@]}" -eq 2 ]
  for receipt in "${receipts[@]}"; do cat "$receipt"; done | sort > "$TEST_ROOT/detached-receipts"
  [ "$(cat "$TEST_ROOT/detached-receipts")" = $'detached+one\ndetached=one' ]
}

@test "scoped sweep plans and applies to exactly the requested roots" {
  prepare_close
  local other third fresh dirty tree admin
  other="$(add_branch_worktree "$repo" other)"
  third="$(add_branch_worktree "$repo" third)"
  fresh="$(add_branch_worktree "$repo" fresh)"
  dirty="$(add_branch_worktree "$repo" dirty)"
  git -C "$repo" worktree move "$other" "$worktree-outside"
  other="$worktree-outside"
  printf 'uncommitted\n' > "$dirty/untracked"
  for tree in "$worktree" "$other" "$third" "$dirty"; do
    admin="$(git -C "$tree" rev-parse --absolute-git-dir)"
    touch -t 200001010000 "$admin"/{commondir,HEAD,index,logs/HEAD}
    mkdir -p "$tree/docs.local"
    printf '%s\n' "${tree##*/}" > "$tree/docs.local/proof"
  done
  local close="$REPO_ROOT/scripts/worktree-close"
  local args=(--sweep --root "$worktree/" --root "$third" --root "$fresh" --root "$dirty")
  run "$close" "${args[@]}" --dry-run
  if [[ "$status" -ne 0 ]]; then echo "$output"; return 1; fi
  local plan="$output"
  run "$close" "${args[@]}" --apply
  if [[ "$status" -ne 0 ]]; then echo "$output"; return 1; fi
  grep -F "$worktree · topic · MERGED · " <<< "$plan" | grep -F ' · close-verdict=REMOVE · '
  grep -F "$third · third · MERGED · " <<< "$plan" | grep -F ' · close-verdict=REMOVE · '
  [[ "$plan" == *close-verdict=KEEP-active* && "$plan" == *close-verdict=KEEP-dirty* ]] || return 1
  [[ "$plan" != *"$other"* ]] || return 1
  [ ! -e "$worktree" ]
  [ ! -e "$third" ]
  [ -d "$other" ]
  [ -d "$fresh" ]
  [ -f "$dirty/untracked" ]
  [ "$(cat "$repo/docs.local/worktree-archive/${worktree##*/}/docs.local/proof")" = "${worktree##*/}" ]
  [ "$(cat "$repo/docs.local/worktree-archive/${third##*/}/docs.local/proof")" = "${third##*/}" ]
}

@test "dry sweep reports a stale Git file without losing other rows" {
  prepare_close
  local stale="$TEST_ROOT/stale"
  mkdir "$stale"
  printf 'gitdir: %s\n' "$TEST_ROOT/missing" > "$stale/.git"
  run env GC_FIXTURE_FRESH=1 "$WORKTREE_GC" --close --sweep --root "$TEST_ROOT" --dry-run
  [ "$status" -eq 2 ]
  [[ "$output" == *"$stale · - · UNKNOWN"*'cannot identify repository'* ]] || return 1
  [[ "$output" == *"$worktree · topic · MERGED"* ]] || return 1
  [ -f "$stale/.git" ]
}
