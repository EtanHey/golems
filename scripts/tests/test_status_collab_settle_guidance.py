import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SKILLS = REPO / "skills/golem-powers"
LARGE_PLAN = SKILLS / "large-plan"
AGENT_ROUTING = SKILLS / "agent-routing"
PR_LOOP = SKILLS / "pr-loop"
CONTRACT = SKILLS / "_shared/lifecycle/CONTRACT.md"


def read(path):
    return path.read_text()


def section(text, heading):
    start = text.index(heading)
    level = heading.split(" ")[0]
    rest = text[start + len(heading):]
    ends = [i for i in (rest.find("\n" + level + " "),) if i >= 0]
    return text[start:start + len(heading) + (min(ends) if ends else len(rest))]


def evals(skill):
    return json.loads(read(skill / "evals/evals.json"))["evals"]


def test_large_plan_skill_points_at_status_and_settles_lanes():
    text = read(LARGE_PLAN / "SKILL.md")
    assert "workflows/collab.md#status-and-wakes" in text
    assert "STATUS.md" in text
    t3 = section(text, "### T3-native execution (default in T3)")
    for token in ("Settle", "task_cancel", "unwatch_pull_request", "Idle"):
        assert token in t3, token


TOUCHED_SKILL_FILES = (
    LARGE_PLAN / "SKILL.md",
    LARGE_PLAN / "workflows/collab.md",
    LARGE_PLAN / "workflows/scaffold.md",
    LARGE_PLAN / "workflows/execute-phase.md",
    LARGE_PLAN / "adapters/codex.md",
    LARGE_PLAN / "evals/evals.json",
    AGENT_ROUTING / "SKILL.md",
    AGENT_ROUTING / "evals/evals.json",
    PR_LOOP / "references/merge-and-verification.md",
)


def test_no_private_tailnet_url_in_public_skills():
    # Review round 1 on #801: the guard covers all nine skill files this lane touched.
    assert len(TOUCHED_SKILL_FILES) == 9
    for path in TOUCHED_SKILL_FILES:
        assert ".ts.net" not in read(path), path


def test_cleanup_receipt_documents_an_executable_parent_path_for_direct_git():
    text = read(CONTRACT)
    for token in ("direct-git worktrees", "parent from outside", "PREFLIGHT_RECEIPT",
                  "git worktree remove rc 0", "path absent (lstat)", "REMOVE_RC=$?",
                  "git worktree list --porcelain"):
        assert token in text, token
    recipe = retirement_recipe()
    assert "worktree prune" not in recipe and "--force" not in recipe
    assert "LAST tool call" not in text


def test_evals_cover_status_questions_settle_and_worktree_cleanup():
    plan = {e["name"]: e for e in evals(LARGE_PLAN) if e["id"] >= 40}
    routing = {e["name"]: e for e in evals(AGENT_ROUTING) if e["id"] >= 100}
    for name in ("lead-pr-done-status-overwrite-one-line", "implementer-done-removes-worktree"):
        assert name in plan, name
    for name in ("worker-routing-question-asks-lead", "result-available-merged-settle-unwatch"):
        assert name in routing, name
    for group in (evals(LARGE_PLAN), evals(AGENT_ROUTING)):
        ids = [e["id"] for e in group]
        assert len(ids) == len(set(ids)), ids


# Review round 2 (L panel) on #801: the retirement recipe is executed, not just grepped.

import os
import re
import subprocess

RECIPE_HEADING = "## Parent retirement path (direct-git worktrees, interim)"


def retirement_recipe():
    text = read(CONTRACT)
    how = text[text.index(RECIPE_HEADING):]
    match = re.search(r"```bash\n(.*?)\n\s*```", how, re.S)
    assert match, "the Cleanup Receipt How path carries one copy-pasteable bash block"
    return match.group(1)


GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
}


def git(cwd, *args):
    env = {**os.environ, **GIT_ENV}
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, env=env,
                          capture_output=True, text=True).stdout


def lane(tmp_path, merged=True):
    """A main checkout with a bare origin and a pushed, clean linked worktree."""
    remote, main, wt = tmp_path / "origin.git", tmp_path / "main", tmp_path / "wt" / "lane"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(tmp_path, "init", "-q", "-b", "master", str(main))
    (main / ".gitignore").write_text("docs.local/\nnode_modules/\n")
    git(main, "add", ".gitignore")
    git(main, "commit", "-q", "-m", "init")
    git(main, "remote", "add", "origin", str(remote))
    git(main, "push", "-q", "origin", "master")
    git(main, "worktree", "add", "-q", "-b", "lane", str(wt))
    (wt / "f.txt").write_text("work\n")
    git(wt, "add", "f.txt")
    git(wt, "commit", "-q", "-m", "work")
    git(wt, "push", "-q", "origin", "lane")
    if merged:
        git(main, "merge", "-q", "--ff-only", "lane")
        git(main, "push", "-q", "origin", "master")
    return main, wt


def retire(wt, caller=None, extra_env=None):
    main = Path(git(wt, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()).parent
    preflight = main.parent / "preflight.json"
    # Fixture parent attests the prose preconditions; this is not guard acceptance.
    preflight.write_text(json.dumps({"path": str(wt), "owner": "fixture-parent", "consumers": []}))
    env = {**os.environ, **GIT_ENV, "MAIN": str(main), "WT": str(wt),
           "EXPECTED_HEAD": git(wt, "rev-parse", "HEAD").strip(), "BASE_REMOTE": "origin",
           "DEFAULT": "master", "PREFLIGHT_RECEIPT": str(preflight), **(extra_env or {})}
    return subprocess.run(["bash", "-c", retirement_recipe()], cwd=caller or main, env=env,
                          capture_output=True, text=True)


def removal_receipt(wt):
    return (f"worktree: removed: {wt}; proof: git worktree remove rc 0; "
            "absent from git worktree list --porcelain; path absent (lstat)")


def test_recipe_parent_removes_a_merged_clean_worktree(tmp_path):
    main, wt = lane(tmp_path)
    out = retire(wt)
    assert out.returncode == 0, out.stderr
    assert not wt.exists()
    assert f"removed: {wt}" in out.stdout
    assert removal_receipt(wt) in out.stdout.splitlines()
    assert "path absent (lstat)" in out.stdout
    assert str(wt) not in git(main, "worktree", "list")


def test_recipe_keeps_an_unpushed_commit(tmp_path):
    _, wt = lane(tmp_path)
    (wt / "g.txt").write_text("local only\n")
    git(wt, "add", "g.txt")
    git(wt, "commit", "-q", "-m", "unpushed")
    out = retire(wt)
    assert wt.exists() and "kept because" in out.stdout and "removed" not in out.stdout


def test_recipe_keeps_ignored_docs_local(tmp_path):
    _, wt = lane(tmp_path)
    (wt / "docs.local").mkdir()
    (wt / "docs.local" / "report.md").write_text("unarchived\n")
    out = retire(wt)
    assert (wt / "docs.local" / "report.md").exists()
    assert "kept because unpreserved tracked, untracked or ignored content" in out.stdout


def test_recipe_keeps_nested_docs_local_without_a_tracked_sibling(tmp_path):
    # Review round 3 BLOCKING on #801: `git status --porcelain --ignored` collapses a
    # directory holding only ignored files to `!! scratch/`, so a status grep misses it.
    _, wt = lane(tmp_path)
    (wt / "scratch" / "docs.local").mkdir(parents=True)
    (wt / "scratch" / "docs.local" / "REPORT.md").write_text("unarchived\n")
    out = retire(wt)
    assert (wt / "scratch" / "docs.local" / "REPORT.md").exists()
    assert "kept because unpreserved tracked, untracked or ignored content" in out.stdout and "removed" not in out.stdout


def test_recipe_removes_when_docs_local_holds_only_empty_dirs(tmp_path):
    # model-role-wiring.test.mjs leaves an empty docs.local/cx28/ in every tree it runs in;
    # nothing there needs archiving, so it must not keep the tree forever.
    _, wt = lane(tmp_path)
    (wt / "docs.local" / "cx28").mkdir(parents=True)
    out = retire(wt)
    assert out.returncode == 0, out.stderr
    assert not wt.exists() and f"removed: {wt}" in out.stdout
    assert removal_receipt(wt) in out.stdout.splitlines()


def test_recipe_keeps_ignored_caches_without_preservation_proof(tmp_path):
    _, wt = lane(tmp_path)
    (wt / "node_modules" / "pkg").mkdir(parents=True)
    (wt / "node_modules" / "pkg" / "index.js").write_text("unique content\n")
    out = retire(wt)
    assert wt.exists() and "kept because" in out.stdout and "removed:" not in out.stdout


def test_recipe_rechecks_identity_and_fresh_merged_coverage():
    recipe = retirement_recipe()
    for token in ("EXPECTED_HEAD", "fetch", "merge-base --is-ancestor", "--ignored", "PREFLIGHT_RECEIPT"):
        assert token in recipe, token
    assert "--force" not in recipe and "worktree prune" not in recipe


def test_recipe_keeps_a_pushed_unmerged_handoff(tmp_path):
    _, wt = lane(tmp_path, merged=False)
    out = retire(wt)
    assert wt.exists() and "kept because HEAD is not on the verified default branch" in out.stdout


def test_recipe_refuses_child_self_removal_even_after_merge(tmp_path):
    _, wt = lane(tmp_path)
    out = retire(wt, caller=wt)
    assert out.returncode != 0 and wt.exists()
    assert "kept because caller is inside retiring worktree" in out.stdout


def test_recipe_preserves_remover_failure_and_both_observations(tmp_path):
    import shutil
    real_git = shutil.which("git")
    main, wt = lane(tmp_path)
    tools = tmp_path / "tools"
    tools.mkdir()
    stub = tools / "git"
    stub.write_text("#!/usr/bin/env python3\nimport os, sys\n"
                    "if sys.argv[3:5] == ['worktree', 'remove']: sys.exit(17)\n"
                    f"os.execv({real_git!r}, [{real_git!r}, *sys.argv[1:]])\n")
    stub.chmod(0o755)
    out = retire(wt, extra_env={"PATH": str(tools) + os.pathsep + os.environ["PATH"]})
    assert out.returncode == 17 and wt.exists()
    assert "remove_rc=17" in out.stdout and "list_rc=0" in out.stdout and "physical_absence_rc=1" in out.stdout
    assert "worktree: removed:" not in out.stdout


def test_recipe_uses_the_upstream_branch_when_the_local_name_differs(tmp_path):
    # Review-fix rounds check out `-B <local> origin/<pr-branch>` and push HEAD:<pr-branch>.
    main, _ = lane(tmp_path)
    wt = tmp_path / "wt" / "fix"
    git(main, "fetch", "-q", "origin")
    git(main, "worktree", "add", "-q", "-b", "fix-local", str(wt), "origin/lane")
    (wt / "h.txt").write_text("fix\n")
    git(wt, "add", "h.txt")
    git(wt, "commit", "-q", "-m", "fix")
    git(wt, "push", "-q", "origin", "HEAD:lane")
    git(main, "fetch", "-q", "origin")
    git(main, "merge", "-q", "--ff-only", "origin/lane")
    git(main, "push", "-q", "origin", "master")
    out = retire(wt)
    assert out.returncode == 0, out.stderr
    assert not wt.exists() and f"removed: {wt}" in out.stdout
    assert removal_receipt(wt) in out.stdout.splitlines()
