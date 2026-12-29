import contextlib
import io
import json
import runpy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit


SCRIPT = Path(__file__).resolve().parents[2] / "skills/golem-powers/_shared/research/drive-paths.py"
main = runpy.run_path(str(SCRIPT))["main"]


class DrivePageTests(unittest.TestCase):
    def listing(self, command, pages, *, error=None):
        requests = []

        def fetch(args):
            self.assertLess(len(requests), len(pages), "unexpected extra page request")
            query = parse_qs(urlsplit(args[-1]).query)
            requests.append(query)
            return pages[len(requests) - 1]

        output = io.StringIO()
        with patch.dict(main.__globals__, _load_access_token=lambda: "", _curl_json=fetch,
                        ensure_project_folders=lambda *_: {"folders": {
                            "results": "folder", "context": "folder", "prompts": "folder"}}), \
                patch.object(sys, "argv", ["drive-paths.py", command, "project"]), \
                contextlib.redirect_stdout(output):
            if error is not None:
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    self.assertEqual(main(), 1)
                self.assertIn(error, stderr.getvalue())
                self.assertEqual(output.getvalue(), "")
                return
            self.assertEqual(main(), 0)
        return json.loads(output.getvalue()), requests

    def test_repeated_page_token_stops_before_another_request(self):
        self.listing("list-results", [
            {"nextPageToken": "first"}, {"nextPageToken": "second"}, {"nextPageToken": "first"},
        ], error="repeated page token")

    def test_lists_across_pages_before_filtering_and_sorting(self):
        def item(name):
            return {"id": name, "name": name, "mimeType": "text/plain"}

        pages = [{"files": [item("notes.txt")], "nextPageToken": "a+/=&"},
                 {"files": [], "nextPageToken": "more"},
                 {"files": [item("R1-result.md"), item("R0.md")]}]
        for command, expected in [
            ("list-results", ["R1-result.md"]),
            ("list-prompts", ["R0.md", "R1-result.md"]),
            ("list-context-files", ["R0.md", "R1-result.md", "notes.txt"]),
        ]:
            rows, requests = self.listing(command, pages)
            self.assertEqual([row["name"] for row in rows], expected)
            self.assertEqual([q.pop("pageToken", None) for q in requests], [None, ["a+/=&"], ["more"]])
            self.assertIn("nextPageToken", requests[0]["fields"][0])
            self.assertEqual(requests, [requests[0]] * 3)

    def test_single_page_keeps_file_shape(self):
        rows, requests = self.listing("list-context-files", [
            {"files": [{"id": "1", "name": "notes.txt", "mimeType": "text/plain"}]}])
        self.assertEqual(rows, [{"id": "1", "name": "notes.txt", "mime": "text/plain"}])
        self.assertEqual(len(requests), 1)


if __name__ == "__main__":
    unittest.main()
