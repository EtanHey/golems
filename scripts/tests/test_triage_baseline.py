import datetime
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gates"))
import triage_ledger as ledger


class BaselineScope(unittest.TestCase):
    def test_only_selected_mail_counts(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        state = ledger.empty_ledger()

        def mail(key):
            return dict(id=key, file=key, path=key, offset=0, poster="demo", addressees=["orc"])

        other, prior, new = map(mail, ["other", "prior", "new"])
        ledger.update_items(state, [other, prior], now)
        answer = {"by": "ack", "at": now.isoformat()}
        state["items"]["prior"]["answered"] = answer.copy()
        self.assertEqual(ledger.baseline(state, [], now), (0, 0))
        reply = dict(mail("reply"), poster="orc", addressees=["demo"])
        self.assertEqual(ledger.baseline(state, [prior, new, new, reply], now), (1, 1))
        self.assertIsNone(state["items"]["other"]["answered"])
        self.assertEqual(state["items"]["prior"]["answered"], answer)
        self.assertEqual(state["items"]["new"]["answered"]["by"], "baseline")


if __name__ == "__main__":
    unittest.main()
