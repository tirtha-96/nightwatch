"""The dashboard's demo scenarios (frontend/scenarios) must run and tell the story they claim."""
import json
import os
import unittest

from helpers import ROOT, Night
from test_night0 import groups

from nightwatch import session

SCEN = os.path.join(ROOT, "frontend", "scenarios")


def load(name):
    with open(os.path.join(SCEN, name), encoding="utf-8") as fh:
        return json.load(fh)


async def play(night):
    n, out = Night(), {}
    for group in groups(night):
        for g, ans in zip(group, await n.send_all(*(g["event"] for g in group))):
            out.setdefault(g["event"]["seq"], []).append(ans)
    return out


class ScenarioTest(unittest.IsolatedAsyncioTestCase):
    async def test_index_lists_existing_files(self):
        for item in load("index.json"):
            self.assertTrue(os.path.exists(os.path.join(SCEN, item["file"])), item["file"])

    async def test_night0_copy_matches_tests(self):
        with open(os.path.join(ROOT, "tests", "night0.json"), encoding="utf-8") as fh:
            self.assertEqual(load("night0.json"), json.load(fh))

    async def test_takeover_story(self):
        res = await play(load("takeover.json"))
        self.assertTrue(all(st == 200 for answers in res.values() for st, _ in answers))
        d = {seq: answers[0][1] for seq, answers in res.items()}
        self.assertEqual(d[4]["decision"], "APPROVE")
        self.assertEqual((d[8]["decision"], d[8]["matched_rules"], d[8]["balance_after"]),
                         ("HOLD", ["R-ATO-03"], 105000))
        self.assertEqual(d[8]["facts"]["f.failed_logins_45m"], 2)  # the late login was counted
        self.assertEqual((d[9]["decision"], d[9]["actions"]), ("DECLINE", [{"type": "FREEZE", "account_id": "A-201"}]))
        self.assertEqual(res[9][0], res[9][1])  # the resend got the same answer
        self.assertEqual(d[10]["reason_codes"], ["ACCOUNT_FROZEN"])
        self.assertEqual(d[12]["reason_codes"], ["INSUFFICIENT_FUNDS"])
        snap = session.snapshot("S-DEMO")
        self.assertEqual(snap["balances"], {"A-201": 120000, "A-202": 47000})
        self.assertEqual((snap["frozen"], snap["open_holds"], snap["ended"]), (["A-201"], [], True))
        self.assertEqual([r["id"] for r in snap["rules"]["rules"]], ["R-ATO-02", "R-ATO-03"])
        self.assertTrue(all(r["compiled"] for r in snap["rules"]["rules"]))

    async def test_snapshot_unknown(self):
        Night()
        self.assertIsNone(session.snapshot("nope"))


if __name__ == "__main__":
    unittest.main()
