# Clarifications and open questions

Write down every answer the organisers give, word for word, with the date, and add a test for it.
Where the spec is silent, write down what we chose and how to switch it.

## Official answers from the organisers
1. **reason_codes and NONE:** "When there are multiple reason codes including NONE, there is no need to include NONE."
   → `NONE` is dropped when another reason is present. Test: `tests/test_engine.py::test_none_is_dropped_when_other_reasons_exist`.

## Our choices (confirm with the organisers if possible)
| Question | What we do | Switch |
|---|---|---|
| Several matching rules: which decision? | Most severe: DECLINE > HOLD > APPROVE | `DECISION_MODE=first\|last\|severity` |
| Several matching rules: which reason_codes? | **OPEN.** The code lists only the reasons of the rules whose decision won (de-duplicated, in rule order). The other reading is: the reasons of *all* matched rules. Ask the organisers. | — |
| A ruleset cannot be compiled | Answer ACK and keep the previous ruleset | `USE_422=1` answers 422 COMPILATION_FAILED |
| Duplicate detection | Same seq and same body, ignoring `received_at` | — |
| `matched_rules` after HOLD_CAPACITY_EXCEEDED | Still lists the matched rules | — |
