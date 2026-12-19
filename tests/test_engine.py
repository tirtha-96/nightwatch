"""Rule evaluation (Rule Language §1.3-1.4): strict JSON typing, missing facts, combining matches."""
import unittest

import helpers  # noqa: F401  (sets up the test environment)

from nightwatch.engine import Ruleset, eval_cond, eval_leaf, validate_compiled
from nightwatch.features import MISSING


class Ctx:
    def __init__(self, **facts):
        self.facts = facts

    def get(self, name):
        return self.facts.get(name, MISSING)


def compiled(when, decision="HOLD", reason="MULE_ACTIVITY", freeze=False, stop=False):
    return {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}


def make(*rules, default=("APPROVE", "NONE")):
    """rules: (id, priority, compiled)."""
    raw = {"default": {"decision": default[0], "reason": default[1]},
           "rules": [{"id": i, "priority": p, "enabled": True, "text": i} for i, p, _ in rules]}
    return Ruleset(raw, {i: c for i, _, c in rules})


T = {"fact": "x", "op": "eq", "value": 1}  # true when x == 1


class LeafTest(unittest.TestCase):
    def test_types_are_strict(self):
        self.assertFalse(eval_leaf(True, "eq", 1))
        self.assertFalse(eval_leaf(1, "eq", True))
        self.assertFalse(eval_leaf("7000", "eq", 7000))
        self.assertTrue(eval_leaf(7000, "eq", 7000))
        self.assertFalse(eval_leaf("5", "gt", 1))
        self.assertFalse(eval_leaf(True, "in", [1, 2]))
        self.assertTrue(eval_leaf(1, "in", [True, 1]))

    def test_missing_is_false_except_is_missing(self):
        for op, v in (("eq", 1), ("neq", 1), ("gt", 0), ("lt", 9), ("in", [1]), ("not_in", [1]),
                      ("contains_any", ["a"])):
            self.assertFalse(eval_leaf(MISSING, op, v), op)
            self.assertFalse(eval_leaf(None, op, v), op)
        self.assertTrue(eval_leaf(MISSING, "is_missing", None))
        self.assertTrue(eval_leaf(None, "is_missing", None))
        self.assertFalse(eval_leaf(0, "is_missing", None))

    def test_neq_needs_same_type(self):
        self.assertFalse(eval_leaf("1", "neq", 1))
        self.assertTrue(eval_leaf(2, "neq", 1))

    def test_empty_lists(self):
        self.assertFalse(eval_leaf(1, "in", []))
        self.assertTrue(eval_leaf(1, "not_in", []))

    def test_contains_any_ignores_case_and_normalises(self):
        self.assertTrue(eval_leaf("Invest BONUS now", "contains_any", ["bonus"]))
        self.assertFalse(eval_leaf("salary", "contains_any", ["bonus"]))
        decomposed = "café"  # e + combining accent
        self.assertTrue(eval_leaf(decomposed, "contains_any", ["CAFÉ"]))

    def test_groups(self):
        ctx = Ctx(x=1)
        self.assertTrue(eval_cond({"all": []}, ctx))
        self.assertFalse(eval_cond({"any": []}, ctx))
        self.assertTrue(eval_cond({"all": [T, {"not": {"any": []}}]}, ctx))
        self.assertFalse(eval_cond({"not": T}, ctx))


class RulesetTest(unittest.TestCase):
    def test_no_match_gives_default(self):
        rs = make(("R1", 10, compiled(T)), default=("HOLD", "NONE"))
        self.assertEqual(rs.evaluate(Ctx(x=2)), ("HOLD", ["NONE"], [], False))

    def test_priority_then_id_order_and_stop(self):
        rs = make(("R-b", 10, compiled(T, "HOLD", "MULE_ACTIVITY", stop=True)),
                  ("R-a", 10, compiled(T, "DECLINE", "CARD_TESTING")),
                  ("R-z", 5, compiled(T, "APPROVE", "NONE")))
        decision, reasons, matched, _ = rs.evaluate(Ctx(x=1))
        self.assertEqual(matched, ["R-z", "R-a", "R-b"])
        self.assertEqual(decision, "DECLINE")

    def test_stop_ends_evaluation(self):
        rs = make(("R1", 1, compiled(T, "HOLD", stop=True)), ("R2", 2, compiled(T, "DECLINE")))
        self.assertEqual(rs.evaluate(Ctx(x=1))[2], ["R1"])

    def test_most_severe_decision_wins(self):
        rs = make(("R1", 1, compiled(T, "APPROVE", "NONE")), ("R2", 2, compiled(T, "HOLD", "MULE_ACTIVITY")))
        self.assertEqual(rs.evaluate(Ctx(x=1))[0], "HOLD")

    def test_none_is_dropped_when_other_reasons_exist(self):
        rs = make(("R1", 1, compiled(T, "HOLD", "NONE")), ("R2", 2, compiled(T, "HOLD", "MULE_ACTIVITY")))
        self.assertEqual(rs.evaluate(Ctx(x=1))[1], ["MULE_ACTIVITY"])

    def test_duplicate_reasons_once_in_order(self):
        rs = make(("R1", 1, compiled(T, "HOLD", "CARD_TESTING")), ("R2", 2, compiled(T, "HOLD", "MULE_ACTIVITY")),
                  ("R3", 3, compiled(T, "HOLD", "CARD_TESTING")))
        self.assertEqual(rs.evaluate(Ctx(x=1))[1], ["CARD_TESTING", "MULE_ACTIVITY"])

    def test_freeze_only_from_a_decline_rule(self):
        rs = make(("R1", 1, compiled(T, "DECLINE", "ACCOUNT_TAKEOVER", freeze=True)))
        self.assertTrue(rs.evaluate(Ctx(x=1))[3])
        self.assertFalse(validate_compiled(compiled(T, "HOLD", freeze=True))["then"]["freeze"])

    def test_disabled_rules_are_skipped(self):
        raw = {"default": {"decision": "APPROVE", "reason": "NONE"},
               "rules": [{"id": "R1", "priority": 1, "enabled": False, "text": "R1"}]}
        rs = Ruleset(raw, {"R1": compiled(T)})
        self.assertEqual(rs.evaluate(Ctx(x=1))[2], [])

    def test_fact_names_only_table_facts_in_read_order(self):
        when = {"all": [{"fact": "f.out_count_10m", "op": "gte", "value": 1},
                        {"fact": "event.amount", "op": "gt", "value": 5},
                        {"fact": "undefined.score", "op": "gt", "value": 5},
                        {"fact": "counterparty.is_new", "op": "eq", "value": True},
                        {"fact": "f.out_count_10m", "op": "lt", "value": 9}]}
        rs = make(("R1", 1, compiled(when)))
        self.assertEqual(rs.fact_names, ["f.out_count_10m", "counterparty.is_new"])

    def test_validate_rejects_bad_rules(self):
        for bad in (compiled({"fact": "x", "op": "like", "value": 1}),
                    compiled({"fact": "x", "op": "in", "value": 1}),
                    compiled(T, decision="MAYBE"),
                    compiled(T, reason="BORED"),
                    {"when": T, "then": {"decision": "HOLD", "reason": "NONE"}, "stop": "no"}):
            with self.assertRaises(ValueError):
                validate_compiled(bad)


if __name__ == "__main__":
    unittest.main()
