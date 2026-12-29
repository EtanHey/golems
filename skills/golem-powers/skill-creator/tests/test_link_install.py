import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SKILL = Path(__file__).resolve().parents[1]


def scratch():
    directory = SKILL.parents[2] / "docs.local" / "skill-tests"
    directory.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=directory))


class LinkInstall(unittest.TestCase):
    def test_run_through_installed_link(self):
        home = scratch()
        link = home / ".claude/skills/skill-creator"
        for root in (SKILL, link):
            subprocess.run(["bash", str(root / "scripts/install.sh")], check=True,
                           env={"HOME": str(home), "PATH": os.environ["PATH"]})
            self.assertTrue((link / "SKILL.md").is_file())
            self.assertTrue((home / ".claude/agents/skill-creator.md").is_file())


if __name__ == "__main__":
    unittest.main()
