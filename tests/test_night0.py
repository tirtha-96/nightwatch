"""Night 0 end to end, in-process: every graded field of every answer must match night0.json.

Rule texts come from rules_cache.json (no LLM call). For the live service use tools/replay.py.
"""
import json
import os
import unittest

from helpers import Night

HERE = os.path.dirname(os.path.abspath(__file__))
GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts", "error")


def groups(night):
    """Split deliveries into single sends and out-of-order waves (sent in the wave's order)."""
    dels, i = night["deliveries"], 0
    while i < len(dels):
        d = dels[i]
        if d["wave"] == "seq":
            yield [d]
            i += 1
            continue
        j = i
        while j < len(dels) and dels[j]["wave"] == d["wave"] and dels[j].get("block") == d.get("block"):
            j += 1
        group = dels[i:j]
        order = next((w["order"] for w in night["waves"] if w["kind"] == d["wave"]), None)
        if order:
            group.sort(key=lambda g: order.index(g["event"]["seq"]) if g["event"]["seq"] in order else 99)
        yield group
        i = j


class Night0Test(unittest.IsolatedAsyncioTestCase):
    async def test_night0(self):
        with open(os.path.join(HERE, "night0.json"), encoding="utf-8") as fh:
            night = json.load(fh)
        n = Night()
        for group in groups(night):
            answers = await n.send_all(*(g["event"] for g in group))
            for g, (status, body) in zip(group, answers):
                with self.subTest(seq=g["event"]["seq"]):
                    self.assertEqual(status, g["status"])
                    for k in GRADED:
                        self.assertEqual(body.get(k), g["body"].get(k), k)


if __name__ == "__main__":
    unittest.main()
