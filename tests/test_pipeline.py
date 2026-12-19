"""Money pipeline (Problem Statement §10.2): funds, freeze, holds, capacity, verdicts, credits."""
import unittest

from helpers import Night, customer, event, rule, ruleset, start, transfer

from nightwatch import session

BIG = {"fact": "event.amount", "op": "gte", "value": 10000}


def bal(sid="S-1"):
    return session.SESSIONS[sid].balances


class PipelineTest(unittest.IsolatedAsyncioTestCase):
    async def test_approve_moves_money(self):
        n = Night()
        await n.send(start())
        st, body = await n.send(transfer(2, "23:00", 3000))
        self.assertEqual((st, body["decision"], body["balance_after"]), (200, "APPROVE", 97000))
        self.assertEqual(body["reason_codes"], ["NONE"])

    async def test_insufficient_funds_before_rules(self):
        n = Night()
        await n.send(start(rules=ruleset(rule("R1", BIG, "DECLINE", "MULE_ACTIVITY", freeze=True))))
        st, body = await n.send(transfer(2, "23:00", 200000))
        self.assertEqual(body["reason_codes"], ["INSUFFICIENT_FUNDS"])
        self.assertEqual((body["matched_rules"], body["actions"], body["facts"]), ([], [], {}))
        self.assertEqual(body["balance_after"], 100000)

    async def test_freeze_then_every_payment_declined(self):
        n = Night()
        await n.send(start(rules=ruleset(rule("R1", BIG, "DECLINE", "ACCOUNT_TAKEOVER", freeze=True))))
        _, body = await n.send(transfer(2, "23:00", 20000))
        self.assertEqual(body["actions"], [{"type": "FREEZE", "account_id": "A-1"}])
        self.assertEqual(body["balance_after"], 100000)
        _, body = await n.send(transfer(3, "23:01", 10))
        self.assertEqual(body["reason_codes"], ["ACCOUNT_FROZEN"])

    async def test_hold_takes_money_and_fraud_verdict_returns_it(self):
        n = Night()
        await n.send(start(rules=ruleset(rule("R1", BIG, "HOLD", "MULE_ACTIVITY"))))
        _, body = await n.send(transfer(2, "23:00", 20000, payee="X-9"))
        self.assertEqual((body["decision"], body["balance_after"]), ("HOLD", 80000))
        await n.send(event("ANALYST_VERDICT", 3, "23:05", ref_seq=2, verdict="FRAUD"))
        self.assertEqual(bal()["A-1"], 100000)
        self.assertIn(("s", "X-9"), session.SESSIONS["S-1"].fraud_payees)

    async def test_confirmed_fraud_payee_fact(self):
        n = Night()
        cf = {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True}
        await n.send(start(rules=ruleset(rule("R1", BIG, "HOLD", "MULE_ACTIVITY", priority=1),
                                         rule("R2", cf, "DECLINE", "MULE_ACTIVITY", priority=2))))
        await n.send(transfer(2, "23:00", 20000, payee="X-9"))
        await n.send(event("ANALYST_VERDICT", 3, "23:05", ref_seq=2, verdict="FRAUD"))
        _, body = await n.send(transfer(4, "23:10", 50, payee="X-9"))
        self.assertEqual((body["decision"], body["facts"]["counterparty.confirmed_fraud"]), ("DECLINE", True))

    async def test_legit_verdict_on_internal_hold_credits_receiver(self):
        n = Night()
        await n.send(start(accounts={"A-1": ("C-1", 100000), "A-2": ("C-2", 0)},
                           rules=ruleset(rule("R1", BIG, "HOLD", "MULE_ACTIVITY"))))
        await n.send(transfer(2, "23:00", 20000, rail="INTERNAL", payee="A-2"))
        self.assertEqual(bal(), {"A-1": 80000, "A-2": 0})
        await n.send(event("ANALYST_VERDICT", 3, "23:05", ref_seq=2, verdict="LEGIT"))
        self.assertEqual(bal(), {"A-1": 80000, "A-2": 20000})
        await n.send(event("ANALYST_VERDICT", 4, "23:06", ref_seq=2, verdict="FRAUD"))  # already closed
        self.assertEqual(bal(), {"A-1": 80000, "A-2": 20000})

    async def test_internal_approve_credits_receiver(self):
        n = Night()
        await n.send(start(accounts={"A-1": ("C-1", 100000), "A-2": ("C-2", 5)}))
        await n.send(transfer(2, "23:00", 1000, rail="INTERNAL", payee="A-2"))
        self.assertEqual(bal(), {"A-1": 99000, "A-2": 1005})

    async def test_hold_capacity_per_dhaka_hour(self):
        n = Night()
        await n.send(start(hold_cap=1, rules=ruleset(rule("R1", BIG, "HOLD", "MULE_ACTIVITY"))))
        _, b1 = await n.send(transfer(2, "23:00", 10000))
        _, b2 = await n.send(transfer(3, "23:59", 10000))
        self.assertEqual(b1["decision"], "HOLD")
        self.assertEqual((b2["decision"], b2["reason_codes"], b2["matched_rules"]),
                         ("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R1"]))
        self.assertEqual(b2["balance_after"], 80000)

    async def test_hold_capacity_resets_next_hour(self):
        n = Night()
        await n.send(start(hold_cap=1, rules=ruleset(rule("R1", BIG, "HOLD", "MULE_ACTIVITY"))))
        await n.send(transfer(2, "23:00", 10000))
        nxt = transfer(3, "00:10", 10000)
        nxt["ts"] = nxt["received_at"] = "2026-12-11T00:10:00+06:00"
        _, body = await n.send(nxt)
        self.assertEqual(body["decision"], "HOLD")

    async def test_money_in_always_credited(self):
        n = Night()
        await n.send(start(rules=ruleset(rule("R1", {"all": []}, "DECLINE", "MULE_ACTIVITY", freeze=True))))
        st, body = await n.send(event("SALARY_CREDIT", 2, "23:00", customer=customer(), account_id="A-1",
                                      amount=5000, source="ACME"))
        self.assertEqual((body["decision"], body["balance_after"], body["matched_rules"]), ("APPROVE", 105000, []))

    async def test_non_money_events_ack(self):
        n = Night()
        await n.send(start())
        st, body = await n.send(event("SIM_SWAP", 2, "23:00", customer=customer()))
        self.assertEqual((st, body), (200, {"decision": "ACK", "reason_codes": ["NONE"],
                                            "matched_rules": [], "actions": []}))

    async def test_rules_update_replaces_ruleset(self):
        n = Night()
        await n.send(start(rules=ruleset(rule("R1", BIG, "DECLINE", "MULE_ACTIVITY"))))
        st, body = await n.send(event("RULES_UPDATE", 2, "23:00", rules=ruleset(version="R-2")))
        self.assertEqual(body["decision"], "ACK")
        _, body = await n.send(transfer(3, "23:01", 20000))
        self.assertEqual(body["decision"], "APPROVE")

    async def test_facts_list_the_table_facts_the_rules_read(self):
        n = Night()
        when = {"all": [{"fact": "account.balance", "op": "gte", "value": 0},
                        {"fact": "txn.hour", "op": "eq", "value": 23},
                        {"fact": "txn.geo_is_home", "op": "eq", "value": False},
                        {"fact": "txn.amount_pct_of_monthly_avg", "op": "gte", "value": 0},
                        {"fact": "counterparty.first_seen_days", "op": "is_missing", "value": None}]}
        await n.send(start(rules=ruleset(rule("R1", when, "HOLD", "MULE_ACTIVITY"))))
        _, body = await n.send(transfer(2, "23:00", 4500))
        self.assertEqual(body["facts"], {"account.balance": 100000, "txn.hour": 23, "txn.geo_is_home": False,
                                         "txn.amount_pct_of_monthly_avg": 15,
                                         "counterparty.first_seen_days": None})
        self.assertEqual(body["decision"], "HOLD")


if __name__ == "__main__":
    unittest.main()
