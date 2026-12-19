"""Keyword table features (Rule Language §2): keys, windows (both ends included), current or not."""
import unittest

from helpers import customer, event, login, transfer

from nightwatch.features import MISSING, FactContext, parse_ts


def prep(*evs):
    for e in evs:
        e["_t"] = parse_ts(e["ts"]).timestamp()
    return list(evs)


class FakeSession:
    balances = {"A-1": 100000}
    fraud_payees = set()


def fact(name, history, cur):
    *history, cur = prep(*history, cur)
    return FactContext(cur, history, FakeSession()).get(name)


class FeatureTest(unittest.TestCase):
    def test_window_includes_both_ends(self):
        hist = [login(2, "22:35", False), login(3, "22:34", False)]
        cur = transfer(4, "23:20", 100)
        self.assertEqual(fact("f.failed_logins_45m", hist, cur), 1)  # 22:35 is exactly 45 min before

    def test_failed_logins_count_only_failures_of_the_customer(self):
        hist = [login(2, "23:00", False), login(3, "23:01", True), login(4, "23:02", False, cust="C-2")]
        self.assertEqual(fact("f.failed_logins_45m", hist, transfer(5, "23:10", 100)), 1)

    def test_out_count_is_earlier_payments_of_the_account(self):
        hist = [transfer(2, "23:00", 10), transfer(3, "23:05", 10, account="A-2")]
        self.assertEqual(fact("f.out_count_10m", hist, transfer(4, "23:08", 10)), 1)
        self.assertEqual(fact("f.out_count_10m", [], transfer(4, "23:08", 10)), 0)

    def test_inc_features_count_the_current_event(self):
        hist = [transfer(2, "23:00", 10, account="A-2", payee="X-1")]
        cur = transfer(3, "23:05", 10, account="A-1", payee="X-1")
        self.assertEqual(fact("f.senders_15m", hist, cur), 2)   # current counts
        self.assertEqual(fact("f.payers_60m", hist, cur), 1)    # current does not

    def test_mins_since_is_whole_minutes(self):
        hist = [event("SIM_SWAP", 2, "23:05", customer=customer())]
        self.assertEqual(fact("f.mins_since_sim_swap", hist, transfer(3, "23:20", 100)), 15)
        self.assertIs(fact("f.mins_since_sim_swap", [], transfer(3, "23:20", 100)), MISSING)

    def test_max_with_nothing_is_missing(self):
        self.assertIs(fact("f.tr_max_60m", [], transfer(2, "23:00", 10)), MISSING)

    def test_counterparty_builtins(self):
        cur = transfer(2, "23:00", 10, first_seen="2026-12-01")
        self.assertEqual(fact("counterparty.is_new", [], cur), False)
        cur = transfer(2, "23:00", 10, first_seen="2026-12-01")
        self.assertEqual(fact("counterparty.first_seen_days", [], cur), 9)
        cur = transfer(2, "23:00", 10)
        self.assertEqual(fact("counterparty.is_new", [], cur), True)

    def test_unknown_fact_is_missing(self):
        self.assertIs(fact("undefined.risk_score", [], transfer(2, "23:00", 10)), MISSING)
        self.assertIs(fact("event._t", [], transfer(2, "23:00", 10)), MISSING)


if __name__ == "__main__":
    unittest.main()
