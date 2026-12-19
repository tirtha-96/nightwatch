"""Every 400 code, and the type traps (booleans are not ints, first_seen key must exist)."""
import json
import unittest

from helpers import Night, customer, start, transfer, login, event

from nightwatch.validate import Bad, payload_key, validate


def code(ev):
    try:
        validate(ev)
    except Bad as b:
        return b.code
    return None


class ValidateTest(unittest.TestCase):
    def test_good_events_pass(self):
        self.assertIsNone(code(start()))
        self.assertIsNone(code(transfer(2, "23:00", 500)))
        self.assertIsNone(code(login(2, "23:00", False)))

    def test_missing_field(self):
        ev = transfer(2, "23:00", 500)
        del ev["amount"]
        self.assertEqual(code(ev), "MISSING_FIELD")
        ev = transfer(2, "23:00", 500)
        ev["customer"]["home_geo"] = None
        self.assertEqual(code(ev), "MISSING_FIELD")

    def test_first_seen_may_be_null_but_key_must_exist(self):
        self.assertIsNone(code(transfer(2, "23:00", 500, first_seen=None)))
        ev = transfer(2, "23:00", 500)
        del ev["counterparty"]["first_seen"]
        self.assertEqual(code(ev), "MISSING_FIELD")
        self.assertEqual(code(transfer(2, "23:00", 500, first_seen="2026-13-01")), "INVALID_FIELD")

    def test_memo_is_optional(self):
        self.assertIsNone(code(transfer(2, "23:00", 500)))
        self.assertIsNone(code(transfer(2, "23:00", 500, memo=None)))
        self.assertEqual(code(transfer(2, "23:00", 500, memo=5)), "INVALID_FIELD")

    def test_unknown_type(self):
        self.assertEqual(code(event("TELEPORT", 2, "23:00")), "UNKNOWN_TYPE")

    def test_booleans_are_not_ints(self):
        self.assertEqual(code(transfer(2, "23:00", True)), "INVALID_FIELD")
        self.assertEqual(code(transfer(True, "23:00", 500)), "INVALID_FIELD")

    def test_invalid_values(self):
        self.assertEqual(code(transfer(2, "23:00", 0)), "INVALID_FIELD")
        self.assertEqual(code(transfer(2, "23:00", -5)), "INVALID_FIELD")
        self.assertEqual(code(transfer(2, "23:00", 1.5)), "INVALID_FIELD")
        self.assertEqual(code(transfer(2, "23:00", 500, rail="SWIFT")), "INVALID_FIELD")
        ev = transfer(2, "23:00", 500)
        ev["customer"] = customer(segment="ALIEN")
        self.assertEqual(code(ev), "INVALID_FIELD")
        ev = login(2, "23:00", "false")
        self.assertEqual(code(ev), "INVALID_FIELD")

    def test_timestamps_need_dhaka_offset(self):
        ev = transfer(2, "23:00", 500)
        ev["ts"] = "2026-12-10T23:00:00Z"
        self.assertEqual(code(ev), "INVALID_FIELD")
        ev["ts"] = "2026-12-10T25:00:00+06:00"
        self.assertEqual(code(ev), "INVALID_FIELD")

    def test_payload_key_ignores_received_at(self):
        a = transfer(2, "23:00", 500)
        b = json.loads(json.dumps(a))
        b["received_at"] = "2026-12-10T23:59:00+06:00"
        self.assertEqual(payload_key(a), payload_key(b))
        b["amount"] = 501
        self.assertNotEqual(payload_key(a), payload_key(b))


class SessionCodesTest(unittest.IsolatedAsyncioTestCase):
    async def test_malformed_json(self):
        n = Night()
        self.assertEqual(await n.send_raw("{not json"), (400, {"error": "MALFORMED_JSON"}))
        self.assertEqual(await n.send_raw("[1, 2]"), (400, {"error": "MALFORMED_JSON"}))

    async def test_unknown_session(self):
        n = Night()
        self.assertEqual(await n.send(transfer(2, "23:00", 500)), (400, {"error": "UNKNOWN_SESSION"}))

    async def test_unknown_account(self):
        n = Night()
        await n.send(start())
        self.assertEqual(await n.send(transfer(2, "23:00", 500, account="A-404")),
                         (400, {"error": "UNKNOWN_ACCOUNT"}))
        self.assertEqual(await n.send(transfer(2, "23:00", 500, rail="INTERNAL", payee="A-404")),
                         (400, {"error": "UNKNOWN_ACCOUNT"}))

    async def test_rejected_event_does_not_take_the_seq_turn(self):
        n = Night()
        await n.send(start())
        bad = transfer(2, "23:00", 500)
        del bad["amount"]
        self.assertEqual((await n.send(bad))[0], 400)
        st, body = await n.send(transfer(2, "23:00", 500))
        self.assertEqual((st, body["decision"]), (200, "APPROVE"))


if __name__ == "__main__":
    unittest.main()
