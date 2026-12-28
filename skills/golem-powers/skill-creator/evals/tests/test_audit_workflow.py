import os
from pathlib import Path
import subprocess


EVALS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = EVALS_DIR.parents[3]
AUDIT_WORKFLOW = (
    REPO_ROOT
    / "skills"
    / "golem-powers"
    / "skill-creator"
    / "workflows"
    / "audit-skill.md"
)


def test_audit_workflow_explicitly_skips_archived_skill_results(tmp_path) -> None:
    workflow = AUDIT_WORKFLOW.read_text()

    assert "SKIP_ARCHIVED_EVAL_RESULTS" in workflow
    assert "skills/golem-powers/_archive/" in workflow

    section = workflow.split("## 6. Eval Result Provenance", 1)[1]
    snippet = section.split("```bash\n", 1)[1].split("```", 1)[0]
    root = tmp_path.resolve()
    env = {"HOME": str(root), "PATH": f"{root}{os.pathsep}{os.environ['PATH']}"}
    subprocess.run(["git", "init", "-q"], cwd=root, env=env, check=True)
    recorder = root / "node"
    recorder.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >> calls\n')
    recorder.chmod(0o755)
    log = root / "calls"
    skills = Path("skills/golem-powers")
    checker = root / skills / "skill-creator/evals/eval-provenance-check.mjs"
    for archived in (False, True):
        skill = skills / ("_archive/sample" if archived else "sample")
        result = skill / "evals/results/sample.json"
        (root / result).parent.mkdir(parents=True)
        (root / result).write_text("{}")
        for path in (skill, root / skill):
            log.write_text("")
            proc = subprocess.run(
                ["bash", "-ec", snippet], cwd=root, check=True,
                env={**env, "SKILL_PATH": str(path)}, capture_output=True, text=True,
            )
            if archived:
                assert proc.stdout.strip() == f"SKIP_ARCHIVED_EVAL_RESULTS {path}"
                assert log.read_text() == ""
            else:
                assert log.read_text().splitlines() == [
                    str(checker), str(path / "evals/results/sample.json"),
                ]
