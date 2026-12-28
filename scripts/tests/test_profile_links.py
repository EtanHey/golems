import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class ProfileLinksTest(unittest.TestCase):
    def test_fix_keeps_local_instructions(self):
        scratch = ROOT / "docs.local"
        scratch.mkdir(exist_ok=True)
        home = Path(tempfile.mkdtemp(dir=scratch))
        self.addCleanup(home.rmdir)
        gits = home / "Gits"
        profiles = gits / "golem-profiles"
        source = profiles / "content/CLAUDE.md"
        destination = gits / "contentGolem/CLAUDE.md"
        source.parent.mkdir(parents=True)
        destination.parent.mkdir()
        (profiles / "owner-profile.md").write_text("owner")
        source.write_text("shared")
        destination.write_text("local")

        def fix():
            return subprocess.run(
                ["zsh", "-f", ROOT / "scripts/setup-golem-profiles.sh", "--fix"],
                env={"HOME": str(home), "PATH": os.environ["PATH"]},
                capture_output=True, text=True,
            )

        try:
            result = fix()
            self.assertEqual(destination.read_text(), "local")
            self.assertFalse(destination.is_symlink())
            self.assertNotEqual(result.returncode, 0)
            destination.unlink()
            destination.symlink_to("missing")
            fix().check_returncode()
            self.assertEqual(destination.readlink(), source)
            before = destination.lstat()
            self.assertIn("already correct", fix().stdout)
            self.assertEqual(destination.lstat().st_ino, before.st_ino)
        finally:
            for name in ("golems", "contentGolem", "monitorGolem", "tellerGolem"):
                folder = gits / name
                rules = folder / ".claude/rules"
                (rules / "owner-profile.md").unlink(missing_ok=True)
                (folder / "CLAUDE.md").unlink(missing_ok=True)
                for path in (rules, rules.parent, folder):
                    if path.exists():
                        path.rmdir()
            source.unlink()
            source.parent.rmdir()
            (profiles / "owner-profile.md").unlink()
            profiles.rmdir()
            gits.rmdir()


if __name__ == "__main__":
    unittest.main()
