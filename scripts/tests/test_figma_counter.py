import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHECK = ROOT / "skills/golem-powers/figma-loop/scripts/check.sh"


class CounterTest(unittest.TestCase):
    def test_failure_resets_consecutive_passes(self):
        for reason in ('Label "Save" is clipped', "line\nbreak\\end", "", "spacing off"):
            with self.subTest(reason=reason):
                folder = Path(tempfile.mkdtemp())
                self.addCleanup(folder.rmdir)
                state = folder / "state.json"
                self.addCleanup(state.unlink, missing_ok=True)
                self.addCleanup((folder / "state.json.tmp").unlink, missing_ok=True)

                def check(*args):
                    return subprocess.check_output(
                        ["bash", CHECK, *args], text=True, timeout=15,
                        env={"PATH": os.environ["PATH"], "FIGMA_LOOP_DIR": str(folder)},
                    )

                component = 'Button "Save"\\large\nactive'
                node_id = 'node "1"\\2\n3'
                check("init", component, node_id)
                initial = json.loads(state.read_text())
                self.assertEqual(initial["component"], component)
                self.assertEqual(initial["nodeId"], node_id)
                check("pass")
                check("pass")
                check("fail", reason)
                saved = json.loads(state.read_text())
                self.assertEqual(saved["passes"], 0)
                self.assertEqual(saved["totalChecks"], 3)
                self.assertEqual(saved["checks"][-1]["reason"], reason)
                self.assertNotIn("DONE", check("pass"))
                self.assertEqual(json.loads(state.read_text())["passes"], 1)


if __name__ == "__main__":
    unittest.main()
