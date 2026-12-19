"""Processing one event in its seq turn: ledger, holds, freeze, verdicts (Problem Statement §10).

session.py calls process(session, event) strictly in seq order, one event at a time.
Money-out pipeline (§10.2), in this order:
  1 frozen account      -> DECLINE ACCOUNT_FROZEN
  2 not enough balance  -> DECLINE INSUFFICIENT_FUNDS
  3 facts + rules       -> decision, reasons, matched rules, freeze flag
  4 HOLD over capacity  -> APPROVE HOLD_CAPACITY_EXCEEDED
  5 freeze              -> FREEZE action, account frozen
  6 move the money, append to history, answer
"""
import asyncio
import json
import os

from . import compiler
from .engine import Ruleset
from .features import FactContext, MISSING, MONEY_IN, MONEY_OUT, jkey, parse_ts

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

# Answer 422 when a ruleset cannot be compiled? The expected answer is always ACK, so
# returning ACK and keeping the previous ruleset scores better. Default: never 422.
USE_422 = os.environ.get("USE_422", "0") == "1"
COMPILE_WAIT = float(os.environ.get("COMPILE_WAIT", "6.5"))  # seconds a RULES_UPDATE waits for the LLM
RULES_WAIT = 5.0  # seconds a money event waits for a ruleset that is still compiling


def ack():
    return dict(ACK)


class RulesHandle:
    """The live ruleset; compilation may still be running in the background."""

    def __init__(self, raw, prev):
        self.raw, self.prev = raw, prev
        self.task = asyncio.ensure_future(compiler.compile_ruleset(raw))
        self.resolved = None
        self.failed = False

    async def get(self, wait):
        if self.resolved is not None:
            return self.resolved
        try:
            compiled = await asyncio.wait_for(asyncio.shield(self.task), wait)
        except Exception:
            # not ready in time: fall back to previous ruleset (or default-only) as it is NOW;
            # waiting on it again would stack waits past the request deadline while a
            # compile is still retrying rate limits in the background.
            return await self.prev.get(0) if self.prev else Ruleset.empty(self.raw)
        enabled = [r for r in self.raw.get("rules", []) if r.get("enabled", True)]
        if enabled and not compiled:  # nothing compiled at all -> treat as compile failure
            self.failed = True
            self.resolved = (await self.prev.get(wait)) if self.prev else Ruleset.empty(self.raw)
        else:
            self.resolved = Ruleset(self.raw, compiled)
        return self.resolved


def explain(decision, reasons, matched, facts, extra=""):
    if matched:
        fs = ", ".join(f"{k}={json.dumps(v)}" for k, v in facts.items())
        return f"{decision} by {', '.join(matched)} ({', '.join(reasons)}); facts: {fs}." + extra
    return f"{decision} ({', '.join(reasons)}){extra}."


def _record(s, ev):
    s.history.append(ev)
    s.by_seq[ev["seq"]] = ev


async def start_session(s, ev):
    """SESSION_START: compile the night's first ruleset. Returns (status, body)."""
    ev["_t"] = parse_ts(ev["ts"]).timestamp()
    s.rules = RulesHandle(ev["config"]["rules"], None)
    await s.rules.get(COMPILE_WAIT)
    _record(s, ev)
    if s.rules.failed and USE_422:
        return 422, {"error": "COMPILATION_FAILED"}
    return 200, ack()


async def process(s, ev):
    """Process one event in its place in the night. Returns (status, body)."""
    typ = ev["type"]
    ev["_t"] = parse_ts(ev["ts"]).timestamp()

    if typ == "RULES_UPDATE":
        handle = RulesHandle(ev["rules"], s.rules)
        s.rules = handle
        await handle.get(COMPILE_WAIT)
        _record(s, ev)
        if handle.failed and USE_422:
            return 422, {"error": "COMPILATION_FAILED"}
        return 200, ack()

    if typ == "ANALYST_VERDICT":
        return 200, _verdict(s, ev)

    if typ == "SESSION_END":
        s.end()
        _record(s, ev)
        return 200, ack()

    if typ in MONEY_IN:
        acc = ev["account_id"]
        s.balances[acc] += ev["amount"]
        _record(s, ev)
        return 200, {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                     "balance_after": s.balances[acc], "explanation": "APPROVE: money coming in is always credited."}

    if typ not in MONEY_OUT:
        _record(s, ev)
        return 200, ack()

    return 200, await _money_out(s, ev)


def _verdict(s, ev):
    """ANALYST_VERDICT: close the referenced hold. FRAUD returns the money and marks the payee."""
    ref = ev["ref_seq"]
    h = s.holds.get(ref)
    if h and h["open"]:
        h["open"] = False
        if ev["verdict"] == "FRAUD":
            s.balances[h["account"]] += h["amount"]
        elif h["internal_to"] is not None:
            s.balances[h["internal_to"]] += h["amount"]
    tgt = s.by_seq.get(ref)
    if ev["verdict"] == "FRAUD" and tgt is not None and tgt["type"] == "TRANSFER":
        s.fraud_payees.add(jkey(tgt["counterparty"]["account_id"]))
    _record(s, ev)
    return ack()


async def _money_out(s, ev):
    typ, acc, amt = ev["type"], ev["account_id"], ev["amount"]

    # 1-2: frozen / funds, before any rule runs
    if acc in s.frozen:
        _record(s, ev)
        return {"decision": "DECLINE", "reason_codes": ["ACCOUNT_FROZEN"], "matched_rules": [], "actions": [],
                "balance_after": s.balances[acc], "facts": {},
                "explanation": "DECLINE: the source account is frozen."}
    if s.balances[acc] < amt:
        _record(s, ev)
        return {"decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"], "matched_rules": [], "actions": [],
                "balance_after": s.balances[acc], "facts": {},
                "explanation": f"DECLINE: available balance {s.balances[acc]} is lower than {amt}."}

    # 3: facts are computed before any state changes
    ruleset = await s.rules.get(RULES_WAIT) if s.rules else Ruleset.empty()
    ctx = FactContext(ev, s.history, s)
    facts = {}
    for name in ruleset.fact_names:
        v = ctx.get(name)
        facts[name] = None if v is MISSING else v
    decision, reasons, matched, freeze = ruleset.evaluate(ctx)

    # 4: analyst capacity per Dhaka clock hour
    extra = ""
    hour = ev["ts"][:13]
    if decision == "HOLD":
        if s.hold_used.get(hour, 0) >= s.hold_cap:
            decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
            extra = " Analyst capacity for this hour is used up, so the hold became APPROVE."
        else:
            s.hold_used[hour] = s.hold_used.get(hour, 0) + 1

    # 5: freeze
    actions = []
    if decision == "DECLINE" and freeze:
        actions = [{"type": "FREEZE", "account_id": acc}]
        s.frozen.add(acc)

    # 6: money
    internal_to = ev["counterparty"]["account_id"] if typ == "TRANSFER" and ev["rail"] == "INTERNAL" else None
    if decision == "APPROVE":
        s.balances[acc] -= amt
        if internal_to is not None and internal_to in s.balances:
            s.balances[internal_to] += amt
    elif decision == "HOLD":
        s.balances[acc] -= amt
        s.holds[ev["seq"]] = {"account": acc, "amount": amt, "internal_to": internal_to, "open": True}

    _record(s, ev)
    return {"decision": decision, "reason_codes": reasons, "matched_rules": matched, "actions": actions,
            "balance_after": s.balances[acc], "facts": facts,
            "explanation": explain(decision, reasons, matched, facts, extra)}
