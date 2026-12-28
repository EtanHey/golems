from pathlib import Path
import runpy
import unittest
from unittest.mock import Mock


module = runpy.run_path(str(Path(__file__).resolve().parents[1] / "migrate_obsidian_to_drive.py"))
Backend = module["GoogleDriveSyncBackend"]


class Preview(unittest.TestCase):
    def test_missing_project(self):
        sync = Backend.__new__(Backend)
        sync.backend = Mock(root_id="root")
        sync.backend.find_folder.return_value = None
        sync.backend.create_folder.return_value = {"id": "new"}
        sync._find_file = Mock(return_value=None)
        sync._upload = Mock()
        args = ("sample", "prompts", "R01.md", Path(__file__))
        self.assertEqual(sync.sync_file(*args, dry_run=True), "planned")
        sync.backend.create_folder.assert_not_called()
        sync._upload.assert_not_called()
        self.assertEqual(sync.sync_file(*args, dry_run=False), "uploaded")
        sync._upload.assert_called_once()

    def test_identical_file(self):
        sync = Backend.__new__(Backend)
        sync.backend = Mock(root_id="root")
        sync.backend.find_folder.side_effect = lambda parent, name: None if name == "Research" else {"id": name}
        source = Path(__file__)
        sync._find_file = Mock(return_value={"md5Checksum": module["md5_for_path"](source)})
        self.assertEqual(sync.sync_file("sample", "context", "nested/x", source, True), "skipped")
        sync.backend.create_folder.assert_not_called()


if __name__ == "__main__":
    unittest.main()
