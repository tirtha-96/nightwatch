"""Per-night state and delivery ordering (Problem Statement: ordering, duplicates, gaps).

decide(raw_body) is the whole /decide endpoint:
  validate -> find session -> duplicate / stale checks -> account checks
  -> buffer by seq -> drain the buffer in seq order through pipeline.process.

A seq that is missing waits gap_timeout_ms; after that it is given up (a late copy gets
409 STALE_SEQ) and the next buffered event goes on. All state is in memory: run ONE process.
"""
import asyncio
import time

from . import pipeline
from .features import MONEY_IN, MONEY_OUT
from .validate import Bad, parse_body, payload_key, validate

REQUEST_WAIT = 7.6  # every /decide must answer within 8 s


class Session:
    def __init__(self, ev):
        cfg = ev["config"]
        self.id = ev["session_id"]
        self.cfg = cfg
        self.gap = cfg["gap_timeout_ms"] / 1000.0
        self.hold_cap = cfg["hold_capacity_per_hour"]
        self.balances = {a["account_id"]: a["balance"] for a in cfg["accounts"]}
        self.frozen = set()
        self.holds = {}          # seq -> dict(account, amount, internal_to, open)
        self.hold_used = {}      # "YYYY-MM-DDTHH" -> count
        self.fraud_payees = set()
        self.history = []        # processed valid events, seq order
        self.by_seq = {}         # seq -> event (processed)
        self.responses = {}      # seq -> (status, body, payload_key)
        self.buffer = {}         # seq -> (event, payload_key, future)
        self.next_seq = 2
        self.given_up = set()
        self.draining = False
        self.gap_task = None
        self.rules = None        # pipeline.RulesHandle
        self.ended_at = None

    def end(self):
        self.ended_at = time.time()


SESSIONS = {}


async def drain(s):
    """Process buffered events while the next seq is there; start the gap timer otherwise."""
    if s.draining:
        return
    s.draining = True
    try:
        while True:
            if s.next_seq in s.buffer:
                ev, pk, fut = s.buffer.pop(s.next_seq)
                try:
                    status, body = await pipeline.process(s, ev)
                except Exception as e:  # never crash the night
                    print(f"[error] {s.id} seq {ev['seq']}: {e!r}", flush=True)
                    status, body = 200, pipeline.ack()
                s.responses[ev["seq"]] = (status, body, pk)
                if not fut.done():
                    fut.set_result((status, body))
                s.next_seq += 1
                if s.gap_task:
                    s.gap_task.cancel()
                    s.gap_task = None
            else:
                if s.buffer and s.gap_task is None:
                    s.gap_task = asyncio.ensure_future(gap_wait(s, s.next_seq))
                break
    finally:
        s.draining = False


async def gap_wait(s, seq):
    try:
        await asyncio.sleep(s.gap)
    except asyncio.CancelledError:
        return
    if s.next_seq == seq and seq not in s.buffer and not s.draining:
        s.given_up.add(seq)
        s.next_seq += 1
    s.gap_task = None
    await drain(s)


async def decide(raw):
    """One /decide request body -> (status, body). Never raises."""
    try:
        ev = parse_body(raw)
        validate(ev)
    except Bad as b:
        return b.status, {"error": b.code}

    sid, seq, typ = ev["session_id"], ev["seq"], ev["type"]
    pk = payload_key(ev)
    s = SESSIONS.get(sid)

    if typ == "SESSION_START" and s is None:
        s = Session(ev)
        SESSIONS[sid] = s
        status, body = await pipeline.start_session(s, ev)
        s.responses[seq] = (status, body, pk)
        s.next_seq = seq + 1
        return status, body
    if s is None:
        return 400, {"error": "UNKNOWN_SESSION"}

    # duplicates / mismatches
    if seq in s.responses:
        st, body, old = s.responses[seq]
        return (st, body) if old == pk else (409, {"error": "PAYLOAD_MISMATCH"})
    if seq in s.buffer:
        _, old, fut = s.buffer[seq]
        if old != pk:
            return 409, {"error": "PAYLOAD_MISMATCH"}
        return await asyncio.wait_for(asyncio.shield(fut), REQUEST_WAIT)
    if seq < s.next_seq:
        return 409, {"error": "STALE_SEQ"}

    # account checks (need config, change no state)
    if typ in MONEY_IN or typ in MONEY_OUT:
        if ev["account_id"] not in s.balances:
            return 400, {"error": "UNKNOWN_ACCOUNT"}
        if typ == "TRANSFER" and ev["rail"] == "INTERNAL" and ev["counterparty"]["account_id"] not in s.balances:
            return 400, {"error": "UNKNOWN_ACCOUNT"}

    fut = asyncio.get_running_loop().create_future()
    s.buffer[seq] = (ev, pk, fut)
    await drain(s)
    try:
        return await asyncio.wait_for(asyncio.shield(fut), REQUEST_WAIT)
    except asyncio.TimeoutError:
        # should not happen; answer something rather than time out
        return 200, pipeline.ack()


def snapshot(sid):
    """Read-only view of one night for the demo dashboard (GET /demo/sessions/{id}). None if unknown."""
    s = SESSIONS.get(sid)
    if s is None:
        return None
    handle = s.rules
    compiled, status = {}, "none"
    if handle is not None:
        if handle.resolved is not None:
            compiled = {meta["id"]: comp for meta, comp in handle.resolved.rules}
            status = "failed" if handle.failed else "ready"
        else:
            status = "compiling"
    raw = handle.raw if handle is not None else {}
    history = []
    for ev in s.history:
        st, body, _ = s.responses.get(ev["seq"], (None, {}, None))
        history.append({"seq": ev["seq"], "type": ev["type"], "status": st, "decision": body.get("decision"),
                        "balance_after": body.get("balance_after")})
    return {
        "session_id": s.id,
        "balances": dict(s.balances),
        "start_balances": {a["account_id"]: a["balance"] for a in s.cfg["accounts"]},
        "customers": {a["account_id"]: a["customer_id"] for a in s.cfg["accounts"]},
        "frozen": sorted(s.frozen),
        "open_holds": [{"seq": seq, "account_id": h["account"], "amount": h["amount"]}
                       for seq, h in sorted(s.holds.items()) if h["open"]],
        "hold_capacity_per_hour": s.hold_cap,
        "hold_used": dict(s.hold_used),
        "gap_timeout_ms": s.cfg["gap_timeout_ms"],
        "next_seq": s.next_seq,
        "given_up": sorted(s.given_up),
        "ended": s.ended_at is not None,
        "rules": {"status": status, "version": raw.get("version"), "default": raw.get("default"),
                  "rules": [{"id": r.get("id"), "priority": r.get("priority"), "enabled": r.get("enabled", True),
                             "text": r.get("text"), "compiled": compiled.get(r.get("id"))}
                            for r in raw.get("rules", []) or []]},
        "history": history,
    }


def gc_sessions(max_age=3600):
    """Drop nights that ended more than max_age seconds ago."""
    now = time.time()
    for sid in [k for k, s in SESSIONS.items() if s.ended_at and now - s.ended_at > max_age]:
        SESSIONS.pop(sid, None)
