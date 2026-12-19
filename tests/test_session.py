"""Ordering, duplicates and gaps: out-of-order waves, resends, PAYLOAD_MISMATCH, STALE_SEQ."""
import asyncio
import unittest

from helpers import Night, customer, event, login, rule, ruleset, start, transfer

from nightwatch import session

TWO_FAILS = {"fact": "f.failed_logins_45m", "op": "gte", "value": 2}


class OrderingTest(unittest.IsolatedAsyncioTestCase):
    async def test_out_of_order_wave_is_processed_in_seq_order(self):
        n = Night()
        await n.send(start(rules=ruleset(rule("R1", TWO_FAILS, "HOLD", "ACCOUNT_TAKEOVER"))))
        # seq 4 arrives first, then 2, then 3: the transfer must still see both failed logins
        res = await n.send_all(transfer(4, "23:10", 500), login(2, "23:00", False), login(3, "23:01", False))
        self.assertEqual(res[0][1]["decision"], "HOLD")
        self.assertEqual(res[0][1]["facts"], {"f.failed_logins_45m": 2})
        self.assertEqual([e["seq"] for e in session.SESSIONS["S-1"].history], [1, 2, 3, 4])

    async def test_duplicate_returns_the_stored_answer(self):
        n = Night()
        await n.send(start())
        ev = transfer(2, "23:00", 3000)
        first = await n.send(ev)
        resend = dict(ev, received_at="2026-12-10T23:00:09+06:00")
        self.assertEqual(await n.send(resend), first)
        self.assertEqual(session.SESSIONS["S-1"].balances["A-1"], 97000)  # charged once

    async def test_same_seq_different_payload_is_409(self):
        n = Night()
        await n.send(start())
        await n.send(transfer(2, "23:00", 3000))
        self.assertEqual(await n.send(transfer(2, "23:00", 3001)), (409, {"error": "PAYLOAD_MISMATCH"}))

    async def test_duplicate_while_buffered(self):
        n = Night()
        await n.send(start(gap_ms=300))
        ev = transfer(3, "23:05", 100)
        t1 = asyncio.ensure_future(n.send(ev))
        await asyncio.sleep(0.02)
        self.assertEqual(await n.send(dict(ev, amount=101)), (409, {"error": "PAYLOAD_MISMATCH"}))
        t2 = asyncio.ensure_future(n.send(ev))
        await n.send(login(2, "23:00", True))
        a, b = await t1, await t2
        self.assertEqual(a, b)
        self.assertEqual(a[1]["decision"], "APPROVE")

    async def test_gap_times_out_then_late_copy_is_stale(self):
        n = Night()
        await n.send(start(gap_ms=200))
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        st, body = await n.send(transfer(3, "23:05", 100))  # seq 2 never comes in time
        self.assertEqual((st, body["decision"]), (200, "APPROVE"))
        self.assertGreaterEqual(loop.time() - t0, 0.18)
        self.assertEqual(await n.send(login(2, "23:00", True)), (409, {"error": "STALE_SEQ"}))

    async def test_second_session_start_is_a_duplicate(self):
        n = Night()
        first = await n.send(start())
        self.assertEqual(await n.send(start()), first)
        changed = start()
        changed["config"]["hold_capacity_per_hour"] = 9
        self.assertEqual(await n.send(changed), (409, {"error": "PAYLOAD_MISMATCH"}))

    async def test_sessions_are_independent(self):
        n = Night()
        await n.send(start("S-1"))
        await n.send(start("S-2"))
        await n.send(transfer(2, "23:00", 1000, sid="S-1"))
        self.assertEqual(session.SESSIONS["S-2"].balances["A-1"], 100000)

    async def test_session_end_then_gc(self):
        n = Night()
        await n.send(start())
        await n.send(event("SESSION_END", 2, "23:30"))
        session.SESSIONS["S-1"].ended_at -= 7200
        session.gc_sessions()
        self.assertNotIn("S-1", session.SESSIONS)


if __name__ == "__main__":
    unittest.main()
