"""Prove failed lock acquisition leaves no unowned scratch."""
import fcntl
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_stalker_delivery_recovery import DeliveryFixture


class BusyScratch(DeliveryFixture):
    def busy(self, queue, *, shorter_budget=False):
        self.prepare(True)
        scratch = self.root / "scratch"
        scratch.mkdir()
        self.env["TMPDIR"] = str(scratch)
        # BSD and GNU mktemp differ when given no template. Pin every
        # allocation to this fixture and keep an independent creation log.
        allocator = self.root / "mktemp"
        allocator.write_text('#!/bin/sh\npath=$(/usr/bin/mktemp "$TMPDIR/delivery.XXXXXXXX") || exit 1\n'
                             'echo "$path" >> "$HOME/created"\necho "$path"\n')
        allocator.chmod(0o700)
        if shorter_budget:
            self.env.update(STALKER_DELIVERY_LOCK_SECONDS="3", STALKER_BRAINLAYER_INGEST_TIMEOUT="1s")
        fd = os.open(self.run_dir, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            busy = self.queue() if queue else self.ingest("busy")
            if shorter_budget:
                self.assertEqual(busy.returncode, 124, "delivery budget did not cap lock wait")
                self.assertIn("timed out", busy.stderr)
            else:
                self.assertNotEqual(busy.returncode, 0)
                self.assertEqual(busy.stderr, "Delivery lock still busy after 0 seconds\n")
            self.assertEqual(list(scratch.iterdir()), [], "busy delivery leaked scratch")
            self.assertFalse((self.root / "created").exists(), "allocated scratch before lock acquisition")
            self.assertFalse(self.stage.exists())
            self.assertFalse(self.state.exists())
            self.assertFalse(self.replay.exists())
        finally:
            os.close(fd)
        self.env.pop("STALKER_BRAINLAYER_INGEST_TIMEOUT", None)
        healthy = self.queue() if queue else self.ingest("healthy")
        self.assertEqual(healthy.returncode, 0, healthy.stderr)
        self.assertTrue((self.root / "created").read_text().strip())
        self.assertEqual(list(scratch.iterdir()), [])

    def test_ingest_busy(self):
        self.busy(False)

    def test_queue_busy(self):
        self.busy(True)

    def test_ingest_budget_caps_lock_wait(self):
        self.busy(False, shorter_budget=True)

    def test_queue_budget_caps_lock_wait(self):
        self.busy(True, shorter_budget=True)


if __name__ == "__main__":
    unittest.main()
