"""Shared test helpers. Import this BEFORE anything from nightwatch.

- Points the rule cache at a temp file, so tests never touch rules_cache.json.
- Replaces the LLM compiler with a stub: a rule "text" that is a JSON object is used as the
  compiled rule itself; any other text is looked up in the real rules_cache.json (read-only).
  So tests are fast, free, deterministic and need no API key.
- Builders for events, and a Night that sends events through session.decide in-process.
"""
import asyncio
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["RULES_CACHE"] = os.path.join(tempfile.mkdtemp(prefix="nw_test_"), "cache.json")

from nightwatch import compiler, session  # noqa: E402
from nightwatch.engine import validate_compiled  # noqa: E402

with open(os.path.join(ROOT, "rules_cache.json"), encoding="utf-8") as _fh:
    _KNOWN = {v["text"]: v["rule"] for v in json.load(_fh).values()}


async def _stub_compile_ruleset(raw):
    out = {}
    for r in raw.get("rules", []) or []:
        if not r.get("enabled", True):
            continue
        t = r["text"]
        try:
            rule = json.loads(t)
        except ValueError:
            rule = _KNOWN.get(t)
        if isinstance(rule, dict):
            out[r["id"]] = validate_compiled(json.loads(json.dumps(rule)))
    return out


compiler.compile_ruleset = _stub_compile_ruleset



def ts(hhmm, day=10):
    return f"2026-12-{day}T{hhmm}:00+06:00"


def customer(cid="C-1", **kw):
    c = {"id": cid, "segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000,
         "home_geo": "Rajshahi", "account_age_days": 1000, "last_active_days": 1}
    c.update(kw)
    return c


def rule(rid, when, decision="HOLD", reason="MULE_ACTIVITY", freeze=False, stop=False, priority=10,
         enabled=True):
    """A ruleset entry whose text is the compiled JSON (the stub compiler reads it back)."""
    compiled = {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}
    return {"id": rid, "priority": priority, "enabled": enabled, "text": json.dumps(compiled)}


def ruleset(*rules, default=("APPROVE", "NONE"), version="R-1"):
    return {"version": version, "default": {"decision": default[0], "reason": default[1]}, "rules": list(rules)}


def start(sid="S-1", accounts=None, rules=None, hold_cap=5, gap_ms=1500, at="22:30"):
    accounts = accounts or {"A-1": ("C-1", 100000)}
    return {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": ts(at), "received_at": ts(at),
            "config": {"night_start": ts("22:30"), "night_end": ts("04:00", 11),
                       "hold_capacity_per_hour": hold_cap, "gap_timeout_ms": gap_ms,
                       "accounts": [{"account_id": a, "customer_id": c, "balance": b}
                                    for a, (c, b) in accounts.items()],
                       "rules": rules or ruleset()}}


def event(typ, seq, at, sid="S-1", **fields):
    ev = {"session_id": sid, "seq": seq, "type": typ, "ts": ts(at), "received_at": ts(at)}
    ev.update(fields)
    return ev


def transfer(seq, at, amount, account="A-1", cust="C-1", payee="X-1", first_seen=None, rail="NPSB",
             device="D-1", geo="Dhaka", sid="S-1", **kw):
    return event("TRANSFER", seq, at, sid=sid, customer=customer(cust), account_id=account, amount=amount,
                 rail=rail, device_id=device, geo=geo,
                 counterparty={"account_id": payee, "bank": "B", "name": "N", "first_seen": first_seen}, **kw)


def login(seq, at, success, cust="C-1", device="D-1", sid="S-1"):
    return event("LOGIN", seq, at, sid=sid, customer=customer(cust), device_id=device, geo="Dhaka",
                 success=success)


class Night:
    """Sends events to session.decide in-process and returns (status, body)."""

    def __init__(self):
        session.SESSIONS.clear()

    async def send(self, ev):
        return await session.decide(json.dumps(ev))

    async def send_raw(self, raw):
        return await session.decide(raw)

    async def send_all(self, *evs):
        """Send concurrently, in the given order, as a real out-of-order wave would arrive."""
        tasks = []
        for ev in evs:
            tasks.append(asyncio.ensure_future(self.send(ev)))
            await asyncio.sleep(0.01)
        return await asyncio.gather(*tasks)
