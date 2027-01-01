import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SKILLS = REPO / "skills/golem-powers"
PR_LOOP = SKILLS / "pr-loop"
LARGE_PLAN = SKILLS / "large-plan"


def read(path):
    return path.read_text()


def eval_text(skill):
    return json.dumps(json.loads(read(skill / "evals/evals.json"))["evals"])


def test_evals_cover_receipt_on_merge_and_on_phase_close():
    assert "CLEANUP RECEIPT" in eval_text(PR_LOOP)
    assert "cleanup-receipt" in eval_text(PR_LOOP)
    assert "CLEANUP RECEIPT" in eval_text(LARGE_PLAN)
    assert "git worktree prune" in eval_text(LARGE_PLAN)
    # No lead-authored substitute (Codex round 1 on #351): the phase stays open
    # until the worker's own receipt exists.
    assert "no-lead-authored-substitute" in eval_text(LARGE_PLAN)
    assert "records C's worktree, branch and files itself" not in eval_text(LARGE_PLAN)
