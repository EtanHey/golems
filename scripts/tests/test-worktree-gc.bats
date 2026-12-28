#!/usr/bin/env bats
load lib/worktree-gc-fixtures

@test "refuses a worktree with uncommitted files" {
  repo="$(make_fixture_repo dirty-repo)"
  worktree="$(add_branch_worktree "$repo" dirty-branch)"
  printf 'uncommitted\n' > "$worktree/dirty.txt"

  run "$WORKTREE_GC" --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · "* ]] &&
    [[ "$output" == *" · KEEP-dirty · "* ]] &&
    [ -d "$worktree" ]
}

@test "refuses a worktree with commits absent from the fresh remote base" {
  repo="$(make_fixture_repo unpushed-repo)"
  worktree="$(add_branch_worktree "$repo" unpushed-branch)"
  commit_fixture_file "$worktree" unpushed.txt

  run "$WORKTREE_GC" --repo "$repo"

  [ "$status" -ne 0 ] &&
    [[ "$output" == *" · $worktree · "* ]] &&
    [[ "$output" == *" · ahead=1 · KEEP-unpushed · "* ]] &&
    [ -d "$worktree" ]
}

@test "fetches immediately before judging instead of trusting a stale safe census" {
  repo="$(make_fixture_repo stale-census-repo)"
  worktree="$(add_branch_worktree "$repo" stale-census-branch)"
  commit_fixture_file "$worktree" remote-only-until-fetch.txt
  worktree_head="$(git -C "$worktree" rev-parse HEAD)"

  git -C "$repo" update-ref refs/remotes/origin/main "$worktree_head"
  [ "$(git -C "$worktree" rev-list --count origin/main..HEAD)" -eq 0 ]

  run "$WORKTREE_GC" --repo "$repo"

  [ "$status" -ne 0 ] &&
    [[ "$output" == *" · $worktree · "* ]] &&
    [[ "$output" == *" · ahead=1 · KEEP-unpushed · "* ]] &&
    [ -d "$worktree" ]
}

@test "classifies an uncontained detached HEAD as KEEP-detached" {
  repo="$(make_fixture_repo detached-repo)"
  worktree="$repo/.worktrees/detached-worktree"
  git -C "$repo" worktree add -q --detach "$worktree" origin/main
  worktree="$(cd "$worktree" && pwd -P)"
  commit_fixture_file "$worktree" detached-only.txt

  run "$WORKTREE_GC" --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · (detached) · "* ]] &&
    [[ "$output" == *" · KEEP-detached · "* ]] &&
    [[ "$output" != *" · $worktree · (detached) · "*"KEEP-unpushed"* ]] &&
    [ -d "$worktree" ]
}

@test "reports an eligible worktree without removing it" {
  repo="$(make_fixture_repo dry-run-repo)"
  worktree="$(add_branch_worktree "$repo" dry-run-branch)"

  run "$WORKTREE_GC" --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · dry-run-branch · dirty=0 · ahead=0 · REMOVE · eligible; report only"* ]] &&
    [ -d "$worktree" ]
}

# #664 (f68dc738) retired --apply ("removal is permanently a human act").
# Etan's 2026-10-06 21:50 ruling ("nightly prune", "fix that shit") supersedes
# it: --apply removes an eligible worktree, behind #664's written revival bar.
@test "apply removes an eligible idle worktree" {
  repo="$(make_fixture_repo apply-repo)"
  worktree="$(add_branch_worktree "$repo" apply-branch)"

  run "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · apply-branch · dirty=0 · ahead=0 · REMOVED · "* ]] &&
    [ ! -e "$worktree" ] &&
    [[ "$(git -C "$repo" worktree list --porcelain)" != *"$worktree"* ]]
}

@test "apply keeps an eligible worktree with an active KEEP marker" {
  repo="$(make_fixture_repo keep-repo)"
  worktree="$(add_branch_worktree "$repo" keep-branch)"
  admin="$(git -C "$worktree" rev-parse --absolute-git-dir)"
  expiry="$(python3 -c 'from datetime import *; print((datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))')"
  printf '{"who":"fixture worker","why":"release handoff","expires":"%s"}\n' "$expiry" > "$admin/golems-keep.json"

  run "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *"KEEP-marker"*"fixture worker"*"release handoff"* ]] &&
    [ -d "$worktree" ]
}

@test "apply reports an expired KEEP marker and removes an eligible worktree" {
  repo="$(make_fixture_repo expired-repo)"
  worktree="$(add_branch_worktree "$repo" expired-branch)"
  admin="$(git -C "$worktree" rev-parse --absolute-git-dir)"
  printf '{"who":"fixture worker","why":"release handoff","expires":"2000-01-01T00:00:00Z"}\n' > "$admin/golems-keep.json"

  run "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *"expired KEEP marker"*"REMOVED"* ]] &&
    [ ! -e "$worktree" ]
}

@test "apply keeps an eligible worktree with a malformed KEEP marker" {
  repo="$(make_fixture_repo malformed-repo)"
  worktree="$(add_branch_worktree "$repo" malformed-branch)"
  admin="$(git -C "$worktree" rev-parse --absolute-git-dir)"
  printf '{"who":"fixture worker","why":"release handoff"}\n' > "$admin/golems-keep.json"

  run "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *"KEEP-marker"*"WARNING: malformed KEEP marker"* ]] &&
    [ -d "$worktree" ]
}

@test "apply keeps an eligible worktree with a dangling KEEP marker symlink" {
  repo="$(make_fixture_repo symlink-keep-repo)"
  worktree="$(add_branch_worktree "$repo" symlink-keep-branch)"
  admin="$(git -C "$worktree" rev-parse --absolute-git-dir)"
  ln -s "$admin/missing.json" "$admin/golems-keep.json"

  run "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *"KEEP-marker"*"WARNING: malformed KEEP marker"* ]] &&
    [ -d "$worktree" ]
}

@test "falls back to origin master when origin main does not exist" {
  repo="$(make_fixture_repo master-repo master)"
  worktree="$(add_branch_worktree "$repo" master-candidate origin/master)"

  run "$WORKTREE_GC" --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · master-candidate · dirty=0 · ahead=0 · REMOVE · "* ]] &&
    [[ "$output" == *"represented by origin/master"* ]] &&
    [ -d "$worktree" ]
}

@test "uses origin default even when neither main nor master exists" {
  repo="$(make_fixture_repo trunk-repo trunk)"
  worktree="$(add_branch_worktree "$repo" trunk-candidate origin/trunk)"

  run "$WORKTREE_GC" --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · trunk-candidate · dirty=0 · ahead=0 · REMOVE · "* ]] &&
    [ -d "$worktree" ]
}

@test "skips a repo-local cmux worktree namespace entirely" {
  repo="$(make_fixture_repo cmux-namespace-repo)"
  worktree="$repo/.cmux/worktrees/tool-owned"
  mkdir -p "$(dirname "$worktree")"
  git -C "$repo" worktree add -q -b cmux-owned "$worktree" origin/main
  worktree="$(cd "$worktree" && pwd -P)"

  run "$WORKTREE_GC" --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" != *"$worktree"* ]] &&
    [ -d "$worktree" ]
}

@test "skips the codex-workflows tool namespace entirely" {
  repo="$(make_fixture_repo codex-namespace-repo)"
  fake_home="$TEST_ROOT/home"
  worktree="$fake_home/Gits/worktrees/.codex-workflows/tool-owned"
  mkdir -p "$(dirname "$worktree")"
  git -C "$repo" worktree add -q -b codex-workflows-owned "$worktree" origin/main
  worktree="$(cd "$worktree" && pwd -P)"

  run env HOME="$fake_home" "$WORKTREE_GC" --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" != *"$worktree"* ]] &&
    [ -d "$worktree" ]
}

@test "default mode scans only top-level repositories with git directories under HOME Gits" {
  repo="$(make_fixture_repo scanned-repo)"
  fake_home="$TEST_ROOT/default-home"
  mkdir -p "$fake_home/Gits"
  mv "$repo" "$fake_home/Gits/scanned-repo"
  repo="$fake_home/Gits/scanned-repo"
  worktree="$(add_branch_worktree "$repo" scanned-candidate)"
  mkdir "$fake_home/Gits/not-a-repo"

  run env HOME="$fake_home" "$WORKTREE_GC" --idle-hours 0

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · scanned-candidate · dirty=0 · ahead=0 · REMOVE · "* ]] &&
    [ -d "$worktree" ]
}

check_logged_rows() {
  mkdir "$TEST_ROOT/bin"
  printf '#!/bin/sh\necho 101\n' > "$TEST_ROOT/bin/ps"
  printf '#!/bin/sh\necho p%s\necho fcwd\necho n/outside\n' "$1" > "$TEST_ROOT/bin/lsof"
  chmod +x "$TEST_ROOT/bin/"{ps,lsof}
  repo="$(make_fixture_repo logged-repo)"
  worktree="$(add_branch_worktree "$repo" logged-branch)"
  other="$(add_branch_worktree "$repo" second-branch)"
  echo dirty > "$other/local.txt"

  run env -i PATH="$TEST_ROOT/bin:$PATH" HOME="$HOME" GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 \
    GC_ENV_SCRUB="$GC_ENV_SCRUB" GC_FIXTURE_ROOT="$GC_FIXTURE_ROOT" GC_SOURCE="$GC_SOURCE" \
    GC_FIXTURE_AGE="$GC_FIXTURE_AGE" WORKTREE_GC_T3_DB="$WORKTREE_GC_T3_DB" \
    WORKTREE_GC_CMUX_REGISTRY="$WORKTREE_GC_CMUX_REGISTRY" WORKTREE_GC_REPORT_DIR="$WORKTREE_GC_REPORT_DIR" \
    "$WORKTREE_GC" --repo "$repo"
  [ "$status" -eq 0 ]
  [[ "$output" == *" · $worktree · "* && "$output" == *" · $other · "* ]] || false

  log_paths="$(rg -l -F -- "$worktree" "$REPO_ROOT"/docs.local/worktree-gc-*.log)"

  [ "$(printf '%s\n' "$log_paths" | wc -l | tr -d ' ')" -eq 1 ]
  diff -u <(printf '%s\n' "$output" | LC_ALL=C sort) \
    <(grep -F ' · dirty=' "$log_paths" | LC_ALL=C sort)
}

@test "writes each output row to a durable docs local log in any order" {
  check_logged_rows 101
  if grep -Fx 'partial open-file process coverage' "$log_paths"; then return 1; fi
}

@test "writes each output row after a partial open-file coverage warning" {
  check_logged_rows 102
  grep -Fx 'partial open-file process coverage' "$log_paths"
}

@test "prunes deleted remote base refs before deciding a detached worktree is represented" {
  repo="$(make_fixture_repo deleted-base-repo)"
  worktree="$repo/.worktrees/deleted-base-detached"
  git -C "$repo" worktree add -q --detach "$worktree" origin/main
  worktree="$(cd "$worktree" && pwd -P)"
  git -C "$TEST_ROOT/deleted-base-repo-origin.git" update-ref -d refs/heads/main

  run "$WORKTREE_GC" --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · (detached) · dirty=not-checked · ahead=undetermined · KEEP-undetermined · "* ]] &&
    [ -d "$worktree" ]
}

@test "reporting never prunes a temporarily unavailable worktree registration" {
  repo="$(make_fixture_repo dry-prune-repo)"
  worktree="$(add_branch_worktree "$repo" unavailable-branch)"
  moved_worktree="$worktree-temporarily-away"
  admin_dir="$(sed -n 's/^gitdir: //p' "$worktree/.git")"
  git -C "$repo" config gc.worktreePruneExpire now
  mv "$worktree" "$moved_worktree"

  run "$WORKTREE_GC" --repo "$repo"

  [ -d "$admin_dir" ]
  mv "$moved_worktree" "$worktree"
  census="$(git -C "$repo" worktree list --porcelain)"
  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · unavailable-branch · "*"KEEP-undetermined"* ]] &&
    [[ "$census" == *"worktree $worktree"* ]]
}

@test "re-fetches immediately before a REMOVE verdict when the remote changes after the repo fetch" {
  repo="$(make_fixture_repo removal-race-repo)"
  worktree="$repo/.worktrees/removal-race-detached"
  git -C "$repo" worktree add -q --detach "$worktree" origin/main
  worktree="$(cd "$worktree" && pwd -P)"
  wrapper_dir="$TEST_ROOT/git-wrapper"
  wrapper_state="$TEST_ROOT/git-wrapper-state"
  mkdir -p "$wrapper_dir"
  printf '%s\n' \
    '#!/usr/bin/env bash' \
    '"$REAL_GIT" "$@"' \
    'command_status=$?' \
    'if [[ "$command_status" -eq 0 && " $* " == *" fetch origin "* && ! -e "$RACE_STATE" ]]; then' \
    '  : > "$RACE_STATE"' \
    '  "$REAL_GIT" -C "$RACE_ORIGIN" update-ref -d refs/heads/main' \
    'fi' \
    'exit "$command_status"' > "$wrapper_dir/git"
  chmod +x "$wrapper_dir/git"

  run env REAL_GIT="$(command -v git)" RACE_ORIGIN="$TEST_ROOT/removal-race-repo-origin.git" \
    RACE_STATE="$wrapper_state" PATH="$wrapper_dir:$PATH" \
    "$WORKTREE_GC" --repo "$repo"

  [ "$status" -eq 0 ] &&
    [ -e "$wrapper_state" ] &&
    ! git -C "$TEST_ROOT/removal-race-repo-origin.git" show-ref --verify --quiet refs/heads/main &&
    [[ "$output" == *" · $worktree · (detached) · "*"KEEP-undetermined"* ]] &&
    [ -d "$worktree" ]
}

# Etan 2026-10-06: ignored files are rebuildable caches or 1Password-materialized
# secrets and no longer block (#664 counted node_modules as dirty, so it never
# freed a byte). docs.local is archived before removal; see the apply tests.
@test "ignored-only data does not block an eligible verdict" {
  repo="$(make_fixture_repo ignored-data-repo)"
  worktree="$(add_branch_worktree "$repo" ignored-data-branch)"
  printf '.env\nnode_modules/\n' >> "$repo/.git/info/exclude"
  printf 'local secret fixture\n' > "$worktree/.env"
  mkdir -p "$worktree/node_modules/pkg"
  printf 'cache\n' > "$worktree/node_modules/pkg/index.js"
  [ -z "$(git -C "$worktree" status --porcelain)" ]

  run "$WORKTREE_GC" --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · ignored-data-branch · dirty=0 · ahead=0 · REMOVE · "* ]] &&
    [ -d "$worktree" ]
}

@test "overrides status config that hides ordinary untracked data" {
  repo="$(make_fixture_repo hidden-untracked-repo)"
  worktree="$(add_branch_worktree "$repo" hidden-untracked-branch)"
  git -C "$repo" config status.showUntrackedFiles no
  printf 'local-only fixture\n' > "$worktree/local-only.txt"
  [ -z "$(git -C "$worktree" status --porcelain)" ]

  run "$WORKTREE_GC" --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · hidden-untracked-branch · dirty=1 · "*"KEEP-dirty"* ]]
}

@test "explicitly refreshes origin bases despite a custom fetch refspec" {
  repo="$(make_fixture_repo custom-refspec-repo)"
  seed="$TEST_ROOT/custom-refspec-repo-seed"
  remote="$TEST_ROOT/custom-refspec-repo-origin.git"
  release_head="$(git -C "$repo" rev-parse origin/main)"
  printf 'second remote commit\n' > "$seed/second.txt"
  git -C "$seed" add second.txt
  git -C "$seed" -c user.name=Fixture -c user.email=fixture@example.invalid \
    commit -qm 'second remote commit'
  git -C "$seed" push -q origin main
  git -C "$seed" branch release "$release_head"
  git -C "$seed" push -q origin release
  git -C "$repo" fetch -q origin
  worktree="$repo/.worktrees/custom-refspec-detached"
  git -C "$repo" worktree add -q --detach "$worktree" origin/main
  worktree="$(cd "$worktree" && pwd -P)"
  git -C "$repo" config --unset-all remote.origin.fetch
  git -C "$repo" config --add remote.origin.fetch \
    '+refs/heads/release:refs/remotes/origin/release'
  git -C "$remote" update-ref -d refs/heads/main

  run "$WORKTREE_GC" --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · (detached) · "*"KEEP-undetermined"* ]]
}

@test "keeps a worktree explicitly locked in the Git census" {
  repo="$(make_fixture_repo locked-repo)"
  worktree="$(add_branch_worktree "$repo" locked-branch)"
  git -C "$repo" worktree lock --reason preserve "$worktree"

  run "$WORKTREE_GC" --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · locked-branch · "*"KEEP-undetermined"*"locked"* ]]
}

@test "keeps worktrees containing submodules whose local data cannot be fully classified" {
  child_remote="$TEST_ROOT/submodule-child-origin.git"
  child_seed="$TEST_ROOT/submodule-child-seed"
  git init -q --bare "$child_remote"
  git init -q -b main "$child_seed"
  printf '*.local\n' > "$child_seed/.gitignore"
  printf 'child fixture\n' > "$child_seed/child.txt"
  git -C "$child_seed" add .gitignore child.txt
  git -C "$child_seed" -c user.name=Fixture -c user.email=fixture@example.invalid \
    commit -qm 'initial child fixture'
  git -C "$child_seed" remote add origin "$child_remote"
  git -C "$child_seed" push -q -u origin main
  git -C "$child_remote" symbolic-ref HEAD refs/heads/main

  repo="$(make_fixture_repo submodule-parent-repo)"
  git -C "$repo" -c protocol.file.allow=always submodule add -q \
    "$child_remote" modules/child
  git -C "$repo" add .gitmodules modules/child
  git -C "$repo" -c user.name=Fixture -c user.email=fixture@example.invalid \
    commit -qm 'add child submodule'
  git -C "$repo" push -q origin main
  git -C "$repo" fetch -q origin
  worktree="$(add_branch_worktree "$repo" submodule-parent-branch)"
  git -C "$worktree" -c protocol.file.allow=always submodule update --init -q
  printf 'ignored submodule-only data\n' > "$worktree/modules/child/private.local"
  [ -z "$(git -C "$worktree" -c status.showUntrackedFiles=all \
    status --porcelain --ignored --untracked-files=all)" ]

  run "$WORKTREE_GC" --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · submodule-parent-branch · "*"KEEP-undetermined"*"submodule"* ]]
}

@test "refuses a linked worktree root without sweeping its sibling" {
  repo="$(make_fixture_repo linked-repo-path)"
  requested_worktree="$(add_branch_worktree "$repo" requested-linked-branch)"
  reported_worktree="$(add_branch_worktree "$repo" reported-linked-branch)"

  run "$WORKTREE_GC" --repo "$requested_worktree"

  [ "$status" -eq 2 ]
  [ -d "$requested_worktree" ] && [ -d "$reported_worktree" ] || return 1
  [[ "$output" != *" · "* ]] || false
}

@test "normal H index tags are not hidden flags under C locale" {
  repo="$(make_fixture_repo normal-index-c)"
  worktree="$(add_branch_worktree "$repo" normal-index-c-branch)"
  [[ "$(env LC_ALL=C LANG=C git -C "$worktree" ls-files -v fixture.txt)" == H\ * ]] || false

  run env LC_ALL=C LANG=C "$WORKTREE_GC" --idle-hours 0 --repo "$repo"
  row="$(printf '%s\n' "$output" | grep -F " · $worktree · ")"

  [ "$status" -eq 0 ] &&
    [ "$row" = "normal-index-c · $worktree · normal-index-c-branch · dirty=0 · ahead=0 · REMOVE · eligible; report only; clean and fully represented by origin/main" ]
}

@test "normal H index tags are not hidden flags under en_US.UTF-8 locale" {
  repo="$(make_fixture_repo normal-index-utf8)"
  worktree="$(add_branch_worktree "$repo" normal-index-utf8-branch)"
  [[ "$(env LC_ALL=en_US.UTF-8 LANG=en_US.UTF-8 git -C "$worktree" ls-files -v fixture.txt)" == H\ * ]] || false

  run env LC_ALL=en_US.UTF-8 LANG=en_US.UTF-8 "$WORKTREE_GC" --idle-hours 0 --repo "$repo"
  row="$(printf '%s\n' "$output" | grep -F " · $worktree · ")"

  [ "$status" -eq 0 ] &&
    [ "$row" = "normal-index-utf8 · $worktree · normal-index-utf8-branch · dirty=0 · ahead=0 · REMOVE · eligible; report only; clean and fully represented by origin/main" ]
}

@test "keeps a worktree whose tracked contents are hidden by assume-unchanged" {
  repo="$(make_fixture_repo hidden-assume-index)"
  worktree="$(add_branch_worktree "$repo" assume-hidden-branch)"
  git -C "$worktree" update-index --assume-unchanged fixture.txt
  printf 'assume-unchanged local content\n' > "$worktree/fixture.txt"
  [[ "$(git -C "$worktree" ls-files -v fixture.txt)" == h\ * ]] || false
  [ -z "$(git -C "$worktree" -c status.showUntrackedFiles=all \
    status --porcelain --ignored --untracked-files=all)" ]

  run "$WORKTREE_GC" --repo "$repo"
  row="$(printf '%s\n' "$output" | grep -F " · $worktree · ")"

  [ "$status" -eq 0 ] &&
    [ "$row" = "hidden-assume-index · $worktree · assume-hidden-branch · dirty=not-checked · ahead=undetermined · KEEP-undetermined · tracked paths use an assume-unchanged or skip-worktree index flag" ] &&
    [[ "$row" != *" · REMOVE · "* ]]
}

@test "keeps a worktree whose tracked contents are hidden by skip-worktree" {
  repo="$(make_fixture_repo hidden-skip-index)"
  worktree="$(add_branch_worktree "$repo" skip-hidden-branch)"
  git -C "$worktree" update-index --skip-worktree fixture.txt
  printf 'skip-worktree local content\n' > "$worktree/fixture.txt"
  [[ "$(git -C "$worktree" ls-files -v fixture.txt)" == S\ * ]] || false
  [ -z "$(git -C "$worktree" -c status.showUntrackedFiles=all \
    status --porcelain --ignored --untracked-files=all)" ]

  run "$WORKTREE_GC" --repo "$repo"
  row="$(printf '%s\n' "$output" | grep -F " · $worktree · ")"

  [ "$status" -eq 0 ] &&
    [ "$row" = "hidden-skip-index · $worktree · skip-hidden-branch · dirty=not-checked · ahead=undetermined · KEEP-undetermined · tracked paths use an assume-unchanged or skip-worktree index flag" ] &&
    [[ "$row" != *" · REMOVE · "* ]]
}

@test "rechecks hidden index flags immediately before a REMOVE verdict" {
  repo="$(make_fixture_repo hidden-index-race)"
  worktree="$(add_branch_worktree "$repo" hidden-index-race-branch)"
  wrapper_dir="$TEST_ROOT/hidden-index-wrapper"
  wrapper_state="$TEST_ROOT/hidden-index-wrapper-state"
  mkdir -p "$wrapper_dir"
  printf '%s\n' \
    '#!/usr/bin/env bash' \
    '"$REAL_GIT" "$@"' \
    'command_status=$?' \
    'if [[ "$command_status" -eq 0 && " $* " == *" -C $RACE_WORKTREE ls-files -v "* && ! -e "$RACE_STATE" ]]; then' \
    '  : > "$RACE_STATE"' \
    '  "$REAL_GIT" -C "$RACE_WORKTREE" update-index --assume-unchanged fixture.txt' \
    '  printf "hidden after initial index scan\\n" > "$RACE_WORKTREE/fixture.txt"' \
    'fi' \
    'exit "$command_status"' > "$wrapper_dir/git"
  chmod +x "$wrapper_dir/git"

  run env REAL_GIT="$(command -v git)" RACE_WORKTREE="$worktree" \
    RACE_STATE="$wrapper_state" PATH="$wrapper_dir:$PATH" \
    "$WORKTREE_GC" --repo "$repo"
  row="$(printf '%s\n' "$output" | grep -F " · $worktree · ")"

  [ "$status" -eq 0 ] &&
    [ -e "$wrapper_state" ] &&
    [[ "$(git -C "$worktree" ls-files -v fixture.txt)" == h\ * ]] &&
    [ -z "$(git -C "$worktree" -c status.showUntrackedFiles=all \
      status --porcelain --ignored --untracked-files=all)" ] &&
    [ "$row" = "hidden-index-race · $worktree · hidden-index-race-branch · dirty=not-checked · ahead=undetermined · KEEP-undetermined · tracked paths use an assume-unchanged or skip-worktree index flag" ] &&
    [[ "$row" != *" · REMOVE · "* ]]
}

@test "keeps the installer-pinned hooks-live worktree even when unlocked and clean" {
  repo="$(make_fixture_repo hooks-live-repo)"
  git -C "$repo" worktree add -q --detach "$repo/.worktrees/hooks-live" origin/main
  worktree="$(cd "$repo/.worktrees/hooks-live" && pwd -P)"

  run "$WORKTREE_GC" --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · (detached) · "*"KEEP-pinned"*"install-hooks"* ]] &&
    [[ "$output" != *" · $worktree · "*" · REMOVE · "* ]]
}

@test "apply archives an ignored docs.local and verifies the copy before removing" {
  repo="$(make_fixture_repo archive-repo)"
  worktree="$(add_branch_worktree "$repo" archive-branch)"
  printf 'docs.local/\n' >> "$repo/.git/info/exclude"
  mkdir -p "$worktree/docs.local/evidence"
  printf 'receipt\n' > "$worktree/docs.local/evidence/run.log"
  printf 'notes\n' > "$worktree/docs.local/notes.md"
  archive="$(cd "$repo" && pwd -P)/docs.local/worktree-archive/$(basename "$worktree")"

  run "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · "*"REMOVED"*"archived 1 path(s), 2 file(s) to $archive"* ]] &&
    [ "$(cat "$archive/docs.local/evidence/run.log")" = "receipt" ] &&
    [ "$(cat "$archive/docs.local/notes.md")" = "notes" ] &&
    grep -q $'^docs.local/notes.md\tfile\t6\t' "$archive/RECEIPT.tsv" &&
    [ ! -e "$worktree" ]
}

late_save() {
  local save="$1"
  repo="$(make_fixture_repo late-save)"
  printf 'docs.local/\nnotes.txt\n' >> "$repo/.git/info/exclude"
  mkdir "$TEST_ROOT/bin"
  printf '%s\n' '#!/bin/bash' \
    'if [[ "$1" == */worktree-gc-state.py && "$2" == live-symlink && -z "$WORKTREE_GC_SYMLINK_SNAPSHOT" ]]; then' \
    '  case "$SAVE" in' \
    '    edit) printf newer > "$3/docs.local/note" ;;' \
    '    create) printf newer > "$3/notes.txt" ;;' \
    '    archive) printf newer > "$COPY/docs.local/note" ;;' \
    '    receipt) printf newer > "$COPY/RECEIPT.tsv" ;;' \
    '  esac' \
    'fi' 'exec "$PYTHON" "$@"' > "$TEST_ROOT/bin/python3"
  chmod +x "$TEST_ROOT/bin/python3"
  worktree="$(add_branch_worktree "$repo" "$save")"
  dest="$repo/docs.local/worktree-archive/$save-worktree"
  if [[ "$save" != create ]]; then
    mkdir "$worktree/docs.local"
    printf first > "$worktree/docs.local/note"
    printf other > "$worktree/notes.txt"
  fi
  if [[ "$save" == unchanged ]]; then
    mkdir -p "$dest"
    dest="$dest-$(git -C "$worktree" rev-parse --short=12 HEAD)"
  fi
  run env -i PATH="$TEST_ROOT/bin:$PATH" HOME="$HOME" GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 \
    PYTHON="$(command -v python3)" SAVE="$save" COPY="$dest" WORKTREE_GC_LOG_DIR="$TEST_ROOT/log" \
    WORKTREE_GC_T3_DB="$WORKTREE_GC_T3_DB" GC_ENV_SCRUB="$GC_ENV_SCRUB" GC_FIXTURE_ROOT="$TEST_ROOT" \
    GC_FIXTURE_AGE="$GC_FIXTURE_AGE" GC_SOURCE="$GC_SOURCE" "$WORKTREE_GC" --apply --idle-hours 0 --path "$worktree"
  [ "$status" -eq 0 ]
  if [[ "$save" == unchanged ]]; then
    [ ! -e "$worktree" ]
    [ "$(cat "$dest/docs.local/note")" = first ]
  else
    [ -d "$worktree" ]
    [[ "$output" == *KEEP-undetermined* ]] || false
    case "$save" in
      edit) [ "$(cat "$worktree/docs.local/note")" = newer ] ;;
      create) [ "$(cat "$worktree/notes.txt")" = newer ] ;;
      archive) [ "$(cat "$dest/docs.local/note")" = newer ] ;;
      receipt) [ "$(cat "$dest/RECEIPT.tsv")" = newer ] ;;
    esac
  fi
}

@test "apply rechecks late saves to an earlier ignored root" {
  late_save edit
}

@test "apply rechecks late saves when no archive was needed" {
  late_save create
}

@test "apply rechecks late saves to the archived copy" {
  late_save archive
}

@test "apply rechecks late saves to the archive receipt" {
  late_save receipt
}

@test "apply rechecks late saves against the fallback archive" {
  late_save unchanged
}

@test "apply keeps the worktree when both archive destinations already exist" {
  repo="$(make_fixture_repo archive-clash-repo)"
  worktree="$(add_branch_worktree "$repo" archive-clash-branch)"
  printf 'docs.local/\n' >> "$repo/.git/info/exclude"
  mkdir -p "$worktree/docs.local"
  printf 'evidence\n' > "$worktree/docs.local/a.md"
  head="$(git -C "$worktree" rev-parse HEAD)"
  archive="$repo/docs.local/worktree-archive/$(basename "$worktree")"
  mkdir -p "$archive" "$archive-${head:0:12}"

  run "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · "*"KEEP-undetermined"*"archive destination already exists"* ]] &&
    [ -f "$worktree/docs.local/a.md" ]
}

@test "apply keeps a worktree a running process uses as its cwd" {
  repo="$(make_fixture_repo live-cwd-repo)"
  worktree="$(add_branch_worktree "$repo" live-cwd-branch)"
  mkdir -p "$worktree/sub"
  hold_fixture_cwd "$worktree/sub"

  run "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · live-cwd-branch · "*"KEEP-live"* ]] &&
    [ -d "$worktree" ]
}

@test "apply fails closed when lsof lists no process cwd" {
  repo="$(make_fixture_repo blind-lsof-repo)"
  worktree="$(add_branch_worktree "$repo" blind-lsof-branch)"
  wrapper_dir="$TEST_ROOT/blind-lsof"
  mkdir -p "$wrapper_dir"
  printf '#!/usr/bin/env bash\nexit 0\n' > "$wrapper_dir/lsof"
  chmod +x "$wrapper_dir/lsof"

  run env PATH="$wrapper_dir:$PATH" "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · "*"KEEP-undetermined"*"lsof listed no process cwd"* ]] &&
    [ -d "$worktree" ]
}

@test "apply keeps a worktree with HEAD or index activity inside the idle window" {
  repo="$(make_fixture_repo active-repo)"
  worktree="$(add_branch_worktree "$repo" active-branch)"

  run "$WORKTREE_GC" --apply --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · active-branch · "*"KEEP-active"*"within 6h"* ]] &&
    [ -d "$worktree" ]
}

@test "apply never removes a dirty or unpushed worktree" {
  repo="$(make_fixture_repo apply-guard-repo)"
  dirty="$(add_branch_worktree "$repo" apply-dirty)"
  printf 'uncommitted\n' > "$dirty/new.txt"
  unpushed="$(add_branch_worktree "$repo" apply-unpushed)"
  commit_fixture_file "$unpushed" local-only.txt

  run "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 3 ] &&
    [[ "$output" == *" · $dirty · apply-dirty · "*"KEEP-dirty"* ]] &&
    [[ "$output" == *" · $unpushed · apply-unpushed · "*"KEEP-unpushed"* ]] &&
    [ -f "$dirty/new.txt" ] && [ -f "$unpushed/local-only.txt" ]
}

@test "path mode judges only the named worktree and never the main checkout" {
  repo="$(make_fixture_repo path-mode-repo)"
  target="$(add_branch_worktree "$repo" path-target)"
  bystander="$(add_branch_worktree "$repo" path-bystander)"
  main="$(cd "$repo" && pwd -P)"

  run "$WORKTREE_GC" --apply --idle-hours 0 --path "$target"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $target · path-target · "*"REMOVED"* ]] &&
    [[ "$output" != *"$bystander"* ]] &&
    [[ "$output" != *" · $main · "* ]] &&
    [ ! -e "$target" ] && [ -d "$bystander" ] && [ -d "$main/.git" ]
}

@test "keeps Claude Code managed .claude/worktrees" {
  repo="$(make_fixture_repo claude-managed-repo)"
  mkdir -p "$repo/.claude/worktrees"
  git -C "$repo" worktree add -q -b claude-agent "$repo/.claude/worktrees/agent-1" origin/main
  worktree="$(cd "$repo/.claude/worktrees/agent-1" && pwd -P)"

  run "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · claude-agent · "*"KEEP-pinned"* ]] &&
    [ -d "$worktree" ]
}

@test "keeps a worktree that has another worktree nested inside it" {
  repo="$(make_fixture_repo nested-repo)"
  outer="$(add_branch_worktree "$repo" nested-outer)"
  printf 'inner/\n' >> "$repo/.git/info/exclude"
  git -C "$repo" worktree add -q -b nested-inner "$outer/inner" origin/main

  run "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $outer · nested-outer · "*"KEEP-undetermined"*"nested inside"* ]] &&
    [ -d "$outer" ] &&
    [[ "$(git -C "$repo" worktree list --porcelain)" == *"worktree $outer"$'\n'* ]]
}

@test "nightly wrapper skips the night while the GC instance lock is held" {
  repo="$(make_fixture_repo nightly-held-repo)"
  worktree="$(add_branch_worktree "$repo" nightly-held-branch)"
  lock="$TEST_ROOT/heavy-suite.lock"
  ready="$TEST_ROOT/holder-ready"
  perl -MFcntl=:flock -e 'open(my $fh, ">>", $ARGV[0]) or die; flock($fh, LOCK_EX) or die;
    open(my $r, ">", $ARGV[1]) or die; close $r; sleep 30' "$lock" "$ready" &
  holder=$!
  for _ in $(seq 50); do [ -e "$ready" ] && break; sleep 0.1; done

  run env GOLEMS_WORKTREE_GC_LOCK="$lock" "$WORKTREE_GC_NIGHTLY" --idle-hours 0 --repo "$repo"
  kill "$holder" 2>/dev/null || true

  [ -e "$ready" ] &&
    [ "$status" -eq 0 ] &&
    [[ "$output" == *"SKIP worktree-gc lock held"* ]] &&
    [[ "$output" != *"$worktree"* ]] &&
    [ -d "$worktree" ]
}

@test "nightly removal holds the heavy-suite lock" {
  repo="$(make_fixture_repo nightly-free-repo)"
  worktree="$(add_branch_worktree "$repo" nightly-free-branch)"
  announce_before_probe --repo "$repo"
  lock="$TEST_ROOT/heavy-suite.lock"
  wrapper_dir="$TEST_ROOT/lock-probe"
  mkdir -p "$wrapper_dir"
  # A git wrapper that records, during the prune, whether the lock is free to a third party.
  printf '%s\n' \
    '#!/usr/bin/env bash' \
    'if [[ " $* " == *" worktree remove "* ]]; then' \
    '  perl -MFcntl=:flock -e '"'"'open(my $f, ">>", $ARGV[0]) or die; print flock($f, LOCK_EX|LOCK_NB) ? "free" : "held"'"'"' "$PROBE_LOCK" > "$PROBE_OUT"' \
    'fi' \
    'exec "$REAL_GIT" "$@"' > "$wrapper_dir/git"
  chmod +x "$wrapper_dir/git"

  run env GOLEMS_HEAVY_LOCK="$lock" PROBE_LOCK="$lock" PROBE_OUT="$TEST_ROOT/probe" \
    REAL_GIT="$(command -v git)" PATH="$wrapper_dir:$PATH" \
    "$WORKTREE_GC_NIGHTLY" --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · nightly-free-branch · "*"REMOVED"* ]] &&
    [ "$(cat "$TEST_ROOT/probe")" = "held" ] &&
    [ ! -e "$worktree" ]
}

# --- R1 (#703 review: H1, H2, M1, M2, M3, L1, L2; brainlayer 23:28 open-PR rule) ---

@test "H1: a registered worktree outside managed .worktrees and same-repo sibling roots stays out of scope" {
  repo="$(make_fixture_repo scope-repo)"
  outside="$TEST_ROOT/runtime-checkout"
  git -C "$repo" worktree add -q --detach "$outside" origin/main
  outside="$(cd "$outside" && pwd -P)"

  run "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $outside · (detached) · "*"KEEP-out-of-scope"* ]] &&
    [ -d "$outside" ]
}

@test "H2: a nested ignored docs.local at any depth is archived with a hash receipt before removal" {
  repo="$(make_fixture_repo nested-docs-repo)"
  worktree="$(add_branch_worktree "$repo" nested-docs-branch)"
  printf 'docs.local/\n' >> "$repo/.git/info/exclude"
  mkdir -p "$worktree/packages/x/docs.local/deep"
  printf 'run log\n' > "$worktree/packages/x/docs.local/deep/run.log"
  archive="$(cd "$repo" && pwd -P)/docs.local/worktree-archive/$(basename "$worktree")"
  sum="$(printf 'run log\n' | { sha256sum 2>/dev/null || shasum -a 256; } | cut -d' ' -f1)"

  run "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · "*"REMOVED"* ]] &&
    [ "$(cat "$archive/packages/x/docs.local/deep/run.log")" = "run log" ] &&
    grep -q "^packages/x/docs.local/deep/run.log	file	8	$sum$" "$archive/RECEIPT.tsv" &&
    [ ! -e "$worktree" ]
}

@test "H2: an ignored nested clone keeps the worktree" {
  repo="$(make_fixture_repo nested-clone-repo)"
  worktree="$(add_branch_worktree "$repo" nested-clone-branch)"
  printf 'scratch/\n' >> "$repo/.git/info/exclude"
  git init -q "$worktree/scratch/clone"
  printf 'unpushed\n' > "$worktree/scratch/clone/a.txt"
  git -C "$worktree/scratch/clone" add a.txt
  git -C "$worktree/scratch/clone" -c user.name=F -c user.email=f@example.invalid commit -qm local-only

  run "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · "*"KEEP-undetermined"*"nested git repository"*"scratch/clone"* ]] &&
    [ -f "$worktree/scratch/clone/a.txt" ]
}

@test "H2: regenerable caches are not archived" {
  repo="$(make_fixture_repo cache-only-repo)"
  worktree="$(add_branch_worktree "$repo" cache-only-branch)"
  printf 'node_modules/\n__pycache__/\n' >> "$repo/.git/info/exclude"
  mkdir -p "$worktree/ui/node_modules/pkg" "$worktree/src/__pycache__"
  printf 'x\n' > "$worktree/ui/node_modules/pkg/i.js"
  printf 'x\n' > "$worktree/src/__pycache__/m.pyc"

  run "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · "*"REMOVED"*"no archive needed"* ]] &&
    [ ! -e "$repo/docs.local/worktree-archive/$(basename "$worktree")" ]
}

@test "M2: a file hidden by core.excludesFile is archived, not lost" {
  repo="$(make_fixture_repo excludes-repo)"
  worktree="$(add_branch_worktree "$repo" excludes-branch)"
  printf 'NOTES.md\n' > "$TEST_ROOT/global-ignore"
  git -C "$repo" config core.excludesFile "$TEST_ROOT/global-ignore"
  printf 'personal\n' > "$worktree/NOTES.md"
  [ -z "$(git -C "$worktree" status --porcelain)" ]
  archive="$(cd "$repo" && pwd -P)/docs.local/worktree-archive/$(basename "$worktree")"

  run "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · "*"REMOVED"* ]] &&
    [ "$(cat "$archive/NOTES.md")" = "personal" ] &&
    grep -q "^NOTES.md	file	9	" "$archive/RECEIPT.tsv"
}

@test "M1: apply never prunes a KEEP worktree's registration" {
  repo="$(make_fixture_repo keep-prune-repo)"
  worktree="$(add_branch_worktree "$repo" keep-prune-branch)"
  commit_fixture_file "$worktree" local-only.txt
  admin_dir="$(sed -n 's/^gitdir: //p' "$worktree/.git")"
  mv "$worktree" "$worktree-away"
  eligible="$(add_branch_worktree "$repo" keep-prune-eligible)"

  run "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ -d "$admin_dir" ] &&
    [[ "$output" == *" · $eligible · "*"REMOVED"* ]] &&
    [[ "$(git -C "$repo" worktree list --porcelain)" == *"worktree $worktree"* ]]
}

@test "M3: a non-zero lsof exit with partial output fails closed" {
  repo="$(make_fixture_repo partial-lsof-repo)"
  worktree="$(add_branch_worktree "$repo" partial-lsof-branch)"
  wrapper_dir="$TEST_ROOT/partial-lsof"
  mkdir -p "$wrapper_dir"
  printf '#!/usr/bin/env bash\nprintf "p1\\nn/elsewhere\\n"\nexit 1\n' > "$wrapper_dir/lsof"
  chmod +x "$wrapper_dir/lsof"

  run env PATH="$wrapper_dir:$PATH" "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · "*"KEEP-undetermined"*"lsof exited 1"* ]] &&
    [ -d "$worktree" ]
}

@test "M3: a live cmux agent registered with its cwd inside keeps the worktree" {
  repo="$(make_fixture_repo cmux-live-repo)"
  worktree="$(add_branch_worktree "$repo" cmux-live-branch)"
  sleep 60 &
  agent=$!
  printf '{"cwd": "%s", "pid": %s, "cli": "codex"}\n' "$worktree" "$agent" > "$TEST_ROOT/registry.jsonl"

  run env WORKTREE_GC_CMUX_REGISTRY="$TEST_ROOT/registry.jsonl" \
    "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"
  kill "$agent" 2>/dev/null || true

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · "*"KEEP-live"*"cmux"* ]] &&
    [ -d "$worktree" ]
}

@test "M3: an unreadable cmux registry fails closed" {
  repo="$(make_fixture_repo cmux-blind-repo)"
  worktree="$(add_branch_worktree "$repo" cmux-blind-branch)"
  printf '{}\n' > "$TEST_ROOT/registry.jsonl"
  chmod 000 "$TEST_ROOT/registry.jsonl"
  [ -r "$TEST_ROOT/registry.jsonl" ] && skip "running as a user who can read mode-000 files"

  run env WORKTREE_GC_CMUX_REGISTRY="$TEST_ROOT/registry.jsonl" \
    "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"
  chmod 600 "$TEST_ROOT/registry.jsonl"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · "*"KEEP-undetermined"*"registry"* ]] &&
    [ -d "$worktree" ]
}

make_github_origin() {
  local repo="$1" slug="$2"
  git -C "$repo" config "url.$(git -C "$repo" remote get-url origin).insteadOf" "https://github.com/$slug"
  git -C "$repo" remote set-url origin "https://github.com/$slug"
}

@test "a worktree whose branch has an OPEN PR is kept, parked or not" {
  repo="$(make_fixture_repo open-pr-repo)"
  make_github_origin "$repo" fixture/open-pr
  worktree="$(add_branch_worktree "$repo" open-pr-branch)"
  other="$(add_branch_worktree "$repo" no-pr-branch)"
  stub="$TEST_ROOT/gh-stub"
  mkdir -p "$stub"
  cat > "$stub/gh" <<'STUB'
#!/usr/bin/env bash
[[ " $* " == *" pr list "* && " $* " == *" --repo fixture/open-pr "* ]] || exit 9
case " $* " in
  *" --state merged "*) echo '[]';;
  *) echo '[{"headRefName":"open-pr-branch","number":1}]';;
esac
STUB
  chmod +x "$stub/gh"

  run env PATH="$stub:$PATH" "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · open-pr-branch · "*"KEEP-open-pr"* ]] &&
    [[ "$output" == *" · $other · no-pr-branch · "*"REMOVED"* ]] &&
    [ -d "$worktree" ]
}

@test "a failed open-PR lookup retains heads without default-branch proof" {
  repo="$(make_fixture_repo pr-blind-repo)"
  make_github_origin "$repo" fixture/pr-blind
  worktree="$(add_branch_worktree "$repo" pr-blind-branch)"
  commit_fixture_file "$worktree" unmerged
  stub="$TEST_ROOT/gh-fail"
  mkdir -p "$stub"
  printf '#!/usr/bin/env bash\nexit 1\n' > "$stub/gh"
  chmod +x "$stub/gh"

  run env PATH="$stub:$PATH" "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · "*"KEEP-undetermined"*"open PR lookup"* ]] &&
    [ -d "$worktree" ]
}

@test "L1: --path refuses a symlink" {
  repo="$(make_fixture_repo symlink-path-repo)"
  worktree="$(add_branch_worktree "$repo" symlink-path-branch)"
  ln -s "$worktree" "$TEST_ROOT/innocent"

  run "$WORKTREE_GC" --apply --idle-hours 0 --path "$TEST_ROOT/innocent"

  [ "$status" -eq 2 ] &&
    [[ "$output" == *"symlink"* ]] &&
    [ -d "$worktree" ]
}

@test "L2: --path on a non-worktree prints a row and exits non-zero" {
  repo="$(make_fixture_repo not-wt-repo)"
  main="$(cd "$repo" && pwd -P)"
  mkdir -p "$main/sub"

  run "$WORKTREE_GC" --apply --idle-hours 0 --path "$main/sub"

  [ "$status" -eq 2 ] &&
    [[ "$output" == *" · $main/sub · "*"KEEP-not-a-worktree"* ]]
}

@test "M3: an lsof that exits 0 but sees only a fraction of this user's processes fails closed" {
  repo="$(make_fixture_repo blind-ok-lsof-repo)"
  worktree="$(add_branch_worktree "$repo" blind-ok-lsof-branch)"
  hold_fixture_cwd "$worktree"
  wrapper_dir="$TEST_ROOT/blind-ok-lsof"
  mkdir -p "$wrapper_dir"
  printf '#!/usr/bin/env bash\nprintf "p1\\nn/\\n"\nexit 0\n' > "$wrapper_dir/lsof"
  chmod +x "$wrapper_dir/lsof"

  run env PATH="$wrapper_dir:$PATH" "$WORKTREE_GC" --apply --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · "*"KEEP-undetermined"*"lsof saw"* ]] &&
    [ -d "$worktree" ]
}

# $1 and $2: process lists before and after lsof looks; $3: the ones lsof shows.
# $4, if given: all three from the second look on. $5: one at work in the worktree.
# $6: the ones lsof shows from the second look on. $7: --apply instead of the plan.
# $8: a PID with a different start time on the next look.
# $9: after list from the second look. $10: a complete third look.
plan_with_process_lists() {
  repo="$(make_fixture_repo process-lists)"
  worktree="$(add_branch_worktree "$repo" process-lists-branch)"
  lists="$TEST_ROOT/lists"
  mkdir -p "$lists"
  echo "$1" > "$lists/before"
  echo "$2" > "$lists/after"
  echo "$3" > "$lists/seen"
  echo "${4:-}" > "$lists/later"
  printf '%s\n%s\n' "${5:-none}" "$worktree" > "$lists/inside"
  echo "${6:-${4:-}}" > "$lists/later-seen"
  echo "${8:-none}" > "$lists/reused"
  echo "${9:-${4:-}}" > "$lists/later-after"
  echo "${10:-}" > "$lists/third"
  cat > "$lists/ps" <<'SHIM'
#!/bin/sh
cd "${0%/*}" || exit 1
snapshot() {
  case "$*" in
    *lstart=*)
      read -r replacement < reused
      while read -r pid; do
        day=10
        if [ -e retry ] && [ "$pid" = "$replacement" ]; then day=11; fi
        printf '%s S Mon Aug %s 12:00:00 2026\n' "$pid" "$day"
      done ;;
    *) cat ;;
  esac
}
if [ -e looked ]; then
  rm looked
  snapshot "$@" < after
  echo look >> looks
  if [ -e retry ] && [ "$(cat third)" ]; then
    cp third before; cp third after; cp third seen
  elif [ "$(cat later)" ]; then
    cp later before; cp later-after after; cp later-seen seen
  fi
  : > retry
else
  snapshot "$@" < before
fi
SHIM
  cat > "$lists/lsof" <<'SHIM'
#!/bin/sh
cd "${0%/*}" || exit 1
list=before
case "$*" in *"-d cwd"*) : > looked; list=seen ;; esac # not the look for open files
{ read -r worker; read -r tree; } < inside
while read -r pid; do
  case "$pid" in *:unknown) echo "p${pid%:unknown}"; continue ;; esac
  if [ "$pid" = "$worker" ]; then dir=$tree; else dir=/outside; fi
  printf 'p%s\nfcwd\nn%s\n' "$pid" "$dir"
done < "$list"
SHIM
  chmod +x "$lists/ps" "$lists/lsof"
  run env PATH="$lists:$PATH" "$WORKTREE_GC" "${7:---prune-plan}" --idle-hours 0 --repo "$repo"
}

@test "M3: processes that end while lsof looks are not held against its view" {
  plan_with_process_lists "$(seq 1 20)" "$(seq 1 9; echo '  10')" "$(seq 1 10)"
  [[ "$output" == *" · $worktree · "*" · REMOVE · "* ]]
}

@test "M3: one steady process missing from a changing list fails closed" {
  plan_with_process_lists "$(seq 1 11)" "$(seq 1 10)" "$(seq 1 9)"
  [[ "$output" == *" · $worktree · "*"KEEP-undetermined"*"lsof saw 9 of 11 processes, 9 of the 10 that stayed"* ]]
}

@test "M3: processes that stay and that lsof never lists still fail closed" {
  plan_with_process_lists "$(seq 1 20)" "$(seq 1 20)" "$(seq 1 10)"
  [[ "$output" == *" · $worktree · "*"KEEP-undetermined"*"lsof saw 10 of 20"* ]]
}

@test "M3: new processes do not make up for steady ones that lsof misses" {
  plan_with_process_lists "$(seq 1 10)" "$(seq 1 20)" "$(seq 1 8; seq 11 20)"
  [[ "$output" == *" · $worktree · "*"KEEP-undetermined"*"8 of the 10 that stayed"* ]]
}

@test "M3: new processes that lsof never lists fail closed" {
  plan_with_process_lists "$(seq 1 20)" "$(seq 1 10; seq 21 30)" "$(seq 1 10)"
  [[ "$output" == *" · $worktree · "*"KEEP-undetermined"*"10 of the 10 that stayed, 10 of the 20 there afterwards"* ]]
}

@test "M3: a look that misses one steady process is taken again" {
  plan_with_process_lists "$(seq 1 11)" "$(seq 1 10)" "$(seq 1 9)" "$(seq 1 10)"
  [[ "$output" == *" · $worktree · "*" · REMOVE · "* ]]
}

@test "cwd retry keeps the tree when the same worker is still missing" {
  plan_with_process_lists "$(seq 1 11)" "$(seq 1 10)" "$(seq 1 9)" "$(seq 1 10)" 10 "$(seq 1 9)" --apply
  [ -d "$worktree" ]
  [[ "$output" == *" · $worktree · "*"KEEP-undetermined"*"lsof saw 9 of 10"* ]]
}

@test "cwd retry keeps a worker born during the first look and missed again" {
  plan_with_process_lists "$(seq 1 10; seq 21 30)" "$(seq 1 12)" "$(seq 1 10)" "$(seq 1 12)" 12 "$(seq 1 11)" --apply
  [ -d "$worktree" ]
  [ "$(wc -l < "$lists/looks")" -eq 8 ]
  [[ "$output" == *" · $worktree · "*"KEEP-undetermined"*"1 unresolved"* ]]
}

@test "cwd retry settles new workers seen outside on the second look" {
  plan_with_process_lists "$(seq 1 10; seq 21 30)" "$(seq 1 12)" "$(seq 1 10)" "$(seq 1 12)" none "$(seq 1 12)" --apply
  [ "$(wc -l < "$lists/looks")" -eq 3 ] # two to settle, one more right before removal
  [[ "$output" == *" · $worktree · "*" · REMOVED · "* ]] || return 1
  [ ! -e "$worktree" ]
}

@test "cwd retry remembers an unseen arrival even if it is absent from the next before list" {
  plan_with_process_lists "$(seq 1 10)" "$(seq 1 12)" "$(seq 1 10)" "$(seq 1 10)" 12 "$(seq 1 10)" --apply none "$(seq 1 10; echo 12)"
  [ -d "$worktree" ]
  [[ "$output" == *" · $worktree · "*"KEEP-undetermined"*"1 unresolved"* ]]
}

@test "cwd retry keeps the tree at 90 percent steady coverage" {
  plan_with_process_lists "$(seq 1 10)" "$(seq 1 10)" "$(seq 1 9)" "$(seq 1 10)" 10 "$(seq 1 9)" --apply
  [ -d "$worktree" ]
  [ "$(wc -l < "$lists/looks")" -eq 8 ]
  [[ "$output" == *" · $worktree · "*"KEEP-undetermined"*"1 unresolved"* ]]
}

@test "cwd retry at 90 percent removes only after the second look sees all steady processes" {
  plan_with_process_lists "$(seq 1 10)" "$(seq 1 10)" "$(seq 1 9)" "$(seq 1 10)" none "$(seq 1 10)" --apply
  [ "$(wc -l < "$lists/looks")" -eq 3 ] # two to settle, one more right before removal
  [[ "$output" == *" · $worktree · "*" · REMOVED · "* ]] || return 1
  [ ! -e "$worktree" ]
}

@test "cwd retry allows fresh arrivals during each look of an idle tree" {
  plan_with_process_lists "$(seq 1 10)" "$(seq 1 12)" "$(seq 1 10)" "$(seq 1 12)" none "$(seq 1 12)" --apply none "$(seq 1 13)"
  [ "$(wc -l < "$lists/looks")" -eq 3 ] # two to settle, one more right before removal
  [[ "$output" == *" · $worktree · "*" · REMOVED · "* ]] || return 1
  [ ! -e "$worktree" ]
}

@test "cwd retry removes the idle tree after seeing the missing process" {
  plan_with_process_lists "$(seq 1 11)" "$(seq 1 10)" "$(seq 1 9)" "$(seq 1 10)" none "$(seq 1 10)" --apply
  [[ "$output" == *" · $worktree · "*" · REMOVED · "* ]] || return 1
  [ ! -e "$worktree" ]
}

@test "cwd retry removes the idle tree after the missing process exits" {
  plan_with_process_lists "$(seq 1 11)" "$(seq 1 10)" "$(seq 1 9)" "$(seq 1 9)" 10 "$(seq 1 9)" --apply
  [[ "$output" == *" · $worktree · "*" · REMOVED · "* ]] || return 1
  [ ! -e "$worktree" ]
}

@test "cwd retry keeps the tree when a process number was reused" {
  plan_with_process_lists "$(seq 1 11)" "$(seq 1 10)" "$(seq 1 9)" "$(seq 1 10)" none "$(seq 1 10)" --apply 10
  [ -d "$worktree" ]
  [[ "$output" == *" · $worktree · "*"KEEP-undetermined"* ]]
}

@test "cwd retry needs a directory for the missing process" {
  plan_with_process_lists "$(seq 1 11)" "$(seq 1 10)" "$(seq 1 9)" "$(seq 1 10)" 10 "$(seq 1 9; echo 10:unknown)" --apply
  [ -d "$worktree" ]
  [[ "$output" == *" · $worktree · "*"KEEP-undetermined"* ]]
}

@test "M3: a missed process at work in the worktree is found by the next look" {
  plan_with_process_lists "$(seq 1 11)" "$(seq 1 10)" "$(seq 1 9)" "$(seq 1 10)" 10
  [[ "$output" == *" · $worktree · "*"KEEP-live"* ]]
}

@test "M3: a later look does not forget a process that an earlier one saw in the worktree" {
  plan_with_process_lists "$(seq 1 11)" "$(seq 1 10)" "$(seq 2 10)" "$(seq 1 10)" 10 "$(seq 1 9)" --prune-plan none "" "$(seq 1 9)"
  [[ "$output" == *" · $worktree · "*"KEEP-live"* ]]
}

@test "M3: apply keeps a worktree whose process only the first look saw" {
  plan_with_process_lists "$(seq 1 11)" "$(seq 1 10)" "$(seq 2 10)" "$(seq 1 10)" 10 "$(seq 1 9)" --apply none "" "$(seq 1 9)"
  [ -d "$worktree" ]
  [[ "$output" == *" · $worktree · "*"KEEP-live"* ]]
}

@test "M3: a look disturbed by processes coming and going is taken again" {
  plan_with_process_lists "$(seq 1 20)" "$(seq 1 10; seq 21 30)" "$(seq 1 10)" "$(seq 1 10; seq 21 30)"
  [[ "$output" == *" · $worktree · "*" · REMOVE · "* ]]
}

@test "nightly wrapper: the prune's children never inherit the heavy-suite lock fd" {
  command -v lsof >/dev/null || skip "lsof unavailable"
  repo="$(make_fixture_repo nightly-fd-repo)"
  worktree="$(add_branch_worktree "$repo" nightly-fd-branch)"
  lock="$TEST_ROOT/heavy-suite.lock"
  wrapper_dir="$TEST_ROOT/fd-probe"
  mkdir -p "$wrapper_dir"
  printf '%s\n' \
    '#!/usr/bin/env bash' \
    'if [[ " $* " == *" worktree remove "* ]]; then' \
    '  lsof -a -p $$ "$PROBE_LOCK" >/dev/null 2>&1 && echo inherited > "$PROBE_OUT" || echo clean > "$PROBE_OUT"' \
    'fi' \
    'exec "$REAL_GIT" "$@"' > "$wrapper_dir/git"
  chmod +x "$wrapper_dir/git"

  announce_before_probe --repo "$repo"
  run env GOLEMS_HEAVY_LOCK="$lock" PROBE_LOCK="$lock" PROBE_OUT="$TEST_ROOT/fd" \
    REAL_GIT="$(command -v git)" PATH="$wrapper_dir:$PATH" \
    "$WORKTREE_GC_NIGHTLY" --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · "*"REMOVED"* ]] &&
    [ "$(cat "$TEST_ROOT/fd")" = "clean" ]
}

@test "nightly wrapper skips when the lock cannot be opened" {
  repo="$(make_fixture_repo nightly-noopen-repo)"
  worktree="$(add_branch_worktree "$repo" nightly-noopen-branch)"
  mkdir -p "$TEST_ROOT/ro"
  chmod 500 "$TEST_ROOT/ro"
  [ -w "$TEST_ROOT/ro" ] && skip "running as a user who can write a mode-500 dir"

  run env GOLEMS_WORKTREE_GC_LOCK="$TEST_ROOT/ro/heavy-suite.lock" \
    "$WORKTREE_GC_NIGHTLY" --idle-hours 0 --repo "$repo"
  chmod 700 "$TEST_ROOT/ro"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *"SKIP cannot open worktree-gc lock"* ]] &&
    [ -d "$worktree" ]
}

@test "nightly wrapper kills a prune that outlives its time limit" {
  repo="$(make_fixture_repo nightly-timeout-repo)"
  worktree="$(add_branch_worktree "$repo" nightly-timeout-branch)"
  wrapper_dir="$TEST_ROOT/slow-git"
  mkdir -p "$wrapper_dir"
  printf '#!/usr/bin/env bash\n[[ " $* " == *" fetch "* ]] && sleep 30\nexec "$REAL_GIT" "$@"\n' > "$wrapper_dir/git"
  chmod +x "$wrapper_dir/git"

  SECONDS=0
  run env GOLEMS_HEAVY_LOCK="$TEST_ROOT/heavy-suite.lock" WORKTREE_GC_NIGHTLY_TIMEOUT=2 \
    REAL_GIT="$(command -v git)" PATH="$wrapper_dir:$PATH" \
    "$WORKTREE_GC_NIGHTLY" --idle-hours 0 --repo "$repo"

  [ "$status" -eq 124 ] &&
    [[ "$output" == *"TIMEOUT after 2s"* ]] &&
    [ "$SECONDS" -lt 20 ] &&
    [ -d "$worktree" ]
}

@test "nightly wrapper exits 0 on a completed run that keeps unpushed work" {
  repo="$(make_fixture_repo nightly-keep-repo)"
  worktree="$(add_branch_worktree "$repo" nightly-keep-branch)"
  commit_fixture_file "$worktree" local-only.txt

  run env GOLEMS_HEAVY_LOCK="$TEST_ROOT/heavy-suite.lock" \
    "$WORKTREE_GC_NIGHTLY" --idle-hours 0 --repo "$repo"

  [ "$status" -eq 0 ] &&
    [[ "$output" == *" · $worktree · "*"KEEP-unpushed"* ]] &&
    [ -f "$worktree/local-only.txt" ]
}

@test "prune plan skips remote lookups when census has no linked worktrees" {
  repo="$(make_fixture_repo empty-plan)"
  export REAL_GIT="$(command -v git)" REMOTE_CALLS="$TEST_ROOT/remote-calls"
  mkdir -p "$TEST_ROOT/bin"
  cat > "$TEST_ROOT/bin/git" <<'STUB'
#!/usr/bin/env bash
for arg in "$@"; do
  if [[ "$arg" == fetch || "$arg" == ls-remote ]]; then
    printf '%s\n' "$*" >> "$REMOTE_CALLS"
    exit 88
  fi
 done
exec "$REAL_GIT" "$@"
STUB
  chmod +x "$TEST_ROOT/bin/git"
  export PATH="$TEST_ROOT/bin:$PATH"
  run "$WORKTREE_GC" --prune-plan --repo "$repo"
  [ "$status" -eq 0 ] || { printf '%s\n' "$output"; return 1; }
  [ ! -e "$REMOTE_CALLS" ]
  plan="$(printf '%s\n' "$output" | sed -n 's/^List-only plan TSV: //p')"
  [ "$(wc -l < "$plan" | tr -d ' ')" -eq 1 ]
}
