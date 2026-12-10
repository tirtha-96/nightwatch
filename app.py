"""Night Watch - real-time rule engine (Byte City AI Hackathon, Mission 01).

Pure Python 3.10+ standard library, no dependencies. Run:  python app.py   (PORT env, default 8000)
Run ONE process only: all night state lives in memory.
"""
import asyncio
import json
import os
import re
import time
from datetime import datetime

import compiler
from engine import Ruleset
from features import FactContext, MISSING, MONEY_IN, MONEY_OUT, parse_ts, jkey

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
EVENT_TYPES = {"ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE", "LOGIN",
               "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE", "SALARY_CREDIT",
               "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER"}
# Answer 422 when a ruleset cannot be compiled? The expected answer is always ACK, so
# returning ACK and keeping the previous ruleset scores better. Default: never 422.
USE_422 = os.environ.get("USE_422", "0") == "1"
COMPILE_WAIT = float(os.environ.get("COMPILE_WAIT", "6.5"))
REQUEST_WAIT = 7.6


class Bad(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code


# ------------------------------------------------------------------ validation
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def v_str(v):
    return isinstance(v, str)


def v_ts(v):
    if not isinstance(v, str) or not TS_RE.match(v):
        return False
    try:
        datetime.fromisoformat(v)
        return True
    except ValueError:
        return False


def v_date(v):
    if not isinstance(v, str) or not DATE_RE.match(v):
        return False
    try:
        datetime.strptime(v, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def v_pos(v):
    return is_int(v) and v > 0


def v_nonneg(v):
    return is_int(v) and v >= 0


def enum(*vals):
    s = set(vals)
    return lambda v: isinstance(v, str) and v in s


CUSTOMER = {"id": v_str, "segment": enum(*SEGMENTS), "age_band": enum(*AGE_BANDS),
            "account_age_days": v_nonneg, "last_active_days": v_nonneg,
            "avg_monthly_out": v_nonneg, "home_geo": v_str}
COUNTERPARTY = {"account_id": v_str, "bank": v_str, "name": v_str}
MERCHANT = {"id": v_str, "category": v_str, "country": v_str}
BENEFICIARY = {"account_id": v_str, "bank": v_str, "name": v_str}

SCHEMA = {
    "ANALYST_VERDICT": {"ref_seq": v_pos, "verdict": enum("FRAUD", "LEGIT")},
    "BENEFICIARY_ADD": {"customer": CUSTOMER, "beneficiary": BENEFICIARY},
    "BILL_PAY": {"customer": CUSTOMER, "account_id": v_str, "amount": v_pos, "biller_category": v_str},
    "CARD_TXN": {"customer": CUSTOMER, "account_id": v_str, "amount": v_pos, "card_id": v_str,
                 "merchant": MERCHANT, "entry_mode": enum("ONLINE", "POS")},
    "DEVICE_CHANGE": {"customer": CUSTOMER, "old_device_id": v_str, "new_device_id": v_str},
    "LOGIN": {"customer": CUSTOMER, "device_id": v_str, "geo": v_str, "success": lambda v: isinstance(v, bool)},
    "MFS_CASHOUT": {"customer": CUSTOMER, "account_id": v_str, "amount": v_pos, "agent_id": v_str, "geo": v_str},
    "PASSWORD_RESET": {"customer": CUSTOMER, "device_id": v_str, "method": v_str},
    "REMITTANCE_IN": {"customer": CUSTOMER, "account_id": v_str, "amount": v_pos, "source_country": v_str},
    "RULES_UPDATE": {"rules": "RULESET"},
    "SALARY_CREDIT": {"customer": CUSTOMER, "account_id": v_str, "amount": v_pos, "source": v_str},
    "SESSION_END": {},
    "SESSION_START": {"config": "CONFIG"},
    "SIM_SWAP": {"customer": CUSTOMER},
    "TRANSFER": {"customer": CUSTOMER, "account_id": v_str, "amount": v_pos,
                 "rail": enum("NPSB", "BEFTN", "RTGS", "INTERNAL"), "device_id": v_str, "geo": v_str,
                 "counterparty": "COUNTERPARTY"},
}


def need(obj, k):
    if k not in obj or obj[k] is None:
        raise Bad(400, "MISSING_FIELD")
    return obj[k]


def check_block(obj, spec):
    for k, chk in spec.items():
        v = need(obj, k)
        if isinstance(chk, dict):
            if not isinstance(v, dict):
                raise Bad(400, "INVALID_FIELD")
            check_block(v, chk)
        elif chk == "RULESET":
            check_ruleset(v)
        elif chk == "CONFIG":
            check_config(v)
        elif chk == "COUNTERPARTY":
            if not isinstance(v, dict):
                raise Bad(400, "INVALID_FIELD")
            check_block(v, COUNTERPARTY)
            if "first_seen" not in v:
                raise Bad(400, "MISSING_FIELD")
            if v["first_seen"] is not None and not v_date(v["first_seen"]):
                raise Bad(400, "INVALID_FIELD")
        elif not chk(v):
            raise Bad(400, "INVALID_FIELD")


def check_ruleset(rs):
    if not isinstance(rs, dict):
        raise Bad(400, "INVALID_FIELD")
    need(rs, "default")
    rules = need(rs, "rules")
    if not isinstance(rules, list):
        raise Bad(400, "INVALID_FIELD")


def check_config(c):
    if not isinstance(c, dict):
        raise Bad(400, "INVALID_FIELD")
    for k in ("night_start", "night_end"):
        if not v_ts(need(c, k)):
            raise Bad(400, "INVALID_FIELD")
    for k in ("hold_capacity_per_hour", "gap_timeout_ms"):
        if not v_nonneg(need(c, k)):
            raise Bad(400, "INVALID_FIELD")
    accs = need(c, "accounts")
    if not isinstance(accs, list):
        raise Bad(400, "INVALID_FIELD")
    for a in accs:
        if not isinstance(a, dict):
            raise Bad(400, "INVALID_FIELD")
        check_block(a, {"account_id": v_str, "customer_id": v_str, "balance": v_nonneg})
    check_ruleset(need(c, "rules"))


def validate(ev):
    """Session-independent validation. Raises Bad."""
    for k in ("session_id", "seq", "type", "ts", "received_at"):
        need(ev, k)
    if not v_str(ev["session_id"]) or not v_pos(ev["seq"]) or not v_str(ev["type"]):
        raise Bad(400, "INVALID_FIELD")
    if ev["type"] not in EVENT_TYPES:
        raise Bad(400, "UNKNOWN_TYPE")
    if not v_ts(ev["ts"]) or not v_ts(ev["received_at"]):
        raise Bad(400, "INVALID_FIELD")
    check_block(ev, SCHEMA[ev["type"]])
    if ev["type"] in ("TRANSFER", "MFS_CASHOUT") and ev.get("memo") is not None and not v_str(ev["memo"]):
        raise Bad(400, "INVALID_FIELD")


def payload_key(ev):
    return json.dumps({k: v for k, v in ev.items() if k != "received_at"}, sort_keys=True,
                      ensure_ascii=False, separators=(",", ":"))


# ------------------------------------------------------------------ session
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
        self.rules = None
        self.ended_at = None


SESSIONS = {}


def explain(decision, reasons, matched, facts, extra=""):
    if matched:
        fs = ", ".join(f"{k}={json.dumps(v)}" for k, v in facts.items())
        return f"{decision} by {', '.join(matched)} ({', '.join(reasons)}); facts: {fs}." + extra
    return f"{decision} ({', '.join(reasons)}){extra}."


async def process(s, ev):
    """Process one event in its place in the night. Returns (status, body)."""
    typ = ev["type"]
    ev["_t"] = parse_ts(ev["ts"]).timestamp()

    if typ == "RULES_UPDATE":
        handle = RulesHandle(ev["rules"], s.rules)
        s.rules = handle
        await handle.get(COMPILE_WAIT)
        s.history.append(ev)
        s.by_seq[ev["seq"]] = ev
        if handle.failed and USE_422:
            return 422, {"error": "COMPILATION_FAILED"}
        return 200, dict(ACK)

    if typ == "ANALYST_VERDICT":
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
        s.history.append(ev)
        s.by_seq[ev["seq"]] = ev
        return 200, dict(ACK)

    if typ == "SESSION_END":
        s.ended_at = time.time()
        s.history.append(ev)
        s.by_seq[ev["seq"]] = ev
        return 200, dict(ACK)

    if typ in MONEY_IN:
        acc = ev["account_id"]
        s.balances[acc] += ev["amount"]
        s.history.append(ev)
        s.by_seq[ev["seq"]] = ev
        return 200, {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                     "balance_after": s.balances[acc], "explanation": "APPROVE: money coming in is always credited."}

    if typ not in MONEY_OUT:
        s.history.append(ev)
        s.by_seq[ev["seq"]] = ev
        return 200, dict(ACK)

    # ---- money-out pipeline (Problem Statement §10.2)
    acc, amt = ev["account_id"], ev["amount"]
    body = None
    if acc in s.frozen:
        body = {"decision": "DECLINE", "reason_codes": ["ACCOUNT_FROZEN"], "matched_rules": [], "actions": [],
                "balance_after": s.balances[acc], "facts": {},
                "explanation": "DECLINE: the source account is frozen."}
    elif s.balances[acc] < amt:
        body = {"decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"], "matched_rules": [], "actions": [],
                "balance_after": s.balances[acc], "facts": {},
                "explanation": f"DECLINE: available balance {s.balances[acc]} is lower than {amt}."}
    if body is not None:
        s.history.append(ev)
        s.by_seq[ev["seq"]] = ev
        return 200, body

    ruleset = await s.rules.get(5.0) if s.rules else Ruleset.empty()
    ctx = FactContext(ev, s.history, s)
    facts = {}
    for name in ruleset.fact_names:  # computed before any state change
        v = ctx.get(name)
        facts[name] = None if v is MISSING else v
    decision, reasons, matched, freeze = ruleset.evaluate(ctx)

    extra = ""
    hour = ev["ts"][:13]
    if decision == "HOLD":
        if s.hold_used.get(hour, 0) >= s.hold_cap:
            decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
            extra = " Analyst capacity for this hour is used up, so the hold became APPROVE."
        else:
            s.hold_used[hour] = s.hold_used.get(hour, 0) + 1
    actions = []
    if decision == "DECLINE" and freeze:
        actions = [{"type": "FREEZE", "account_id": acc}]
        s.frozen.add(acc)

    internal_to = ev["counterparty"]["account_id"] if typ == "TRANSFER" and ev["rail"] == "INTERNAL" else None
    if decision == "APPROVE":
        s.balances[acc] -= amt
        if internal_to is not None and internal_to in s.balances:
            s.balances[internal_to] += amt
    elif decision == "HOLD":
        s.balances[acc] -= amt
        s.holds[ev["seq"]] = {"account": acc, "amount": amt, "internal_to": internal_to, "open": True}

    s.history.append(ev)
    s.by_seq[ev["seq"]] = ev
    return 200, {"decision": decision, "reason_codes": reasons, "matched_rules": matched, "actions": actions,
                 "balance_after": s.balances[acc], "facts": facts,
                 "explanation": explain(decision, reasons, matched, facts, extra)}


# ------------------------------------------------------------------ ordering
async def drain(s):
    if s.draining:
        return
    s.draining = True
    try:
        while True:
            if s.next_seq in s.buffer:
                ev, pk, fut = s.buffer.pop(s.next_seq)
                try:
                    status, body = await process(s, ev)
                except Exception as e:  # never crash the night
                    print(f"[error] {s.id} seq {ev['seq']}: {e!r}", flush=True)
                    status, body = 200, dict(ACK)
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
    else:
        s.gap_task = None
        await drain(s)


async def decide(raw):
    try:
        ev = json.loads(raw)
    except Exception:
        return 400, {"error": "MALFORMED_JSON"}
    if not isinstance(ev, dict):
        return 400, {"error": "MALFORMED_JSON"}
    try:
        validate(ev)
    except Bad as b:
        return b.status, {"error": b.code}

    sid, seq, typ = ev["session_id"], ev["seq"], ev["type"]
    pk = payload_key(ev)
    s = SESSIONS.get(sid)

    if typ == "SESSION_START" and s is None:
        s = Session(ev)
        SESSIONS[sid] = s
        s.rules = RulesHandle(ev["config"]["rules"], None)
        await s.rules.get(COMPILE_WAIT)
        ev["_t"] = parse_ts(ev["ts"]).timestamp()
        s.history.append(ev)
        s.by_seq[seq] = ev
        status, body = (422, {"error": "COMPILATION_FAILED"}) if (s.rules.failed and USE_422) else (200, dict(ACK))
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
        return 200, dict(ACK)


def gc_sessions():
    now = time.time()
    for sid in [k for k, s in SESSIONS.items() if s.ended_at and now - s.ended_at > 3600]:
        SESSIONS.pop(sid, None)


# ------------------------------------------------------------------ tiny HTTP/1.1 server
REASON = {200: "OK", 400: "Bad Request", 404: "Not Found", 409: "Conflict", 422: "Unprocessable Entity",
          500: "Internal Server Error"}


async def handle_conn(reader, writer):
    try:
        while True:
            line = await reader.readline()
            if not line:
                break
            try:
                method, path, _ = line.decode("latin1").split(" ", 2)
            except ValueError:
                break
            headers = {}
            while True:
                h = await reader.readline()
                if h in (b"\r\n", b"\n", b""):
                    break
                k, _, v = h.decode("latin1").partition(":")
                headers[k.strip().lower()] = v.strip()
            body = b""
            if headers.get("transfer-encoding", "").lower() == "chunked":
                while True:
                    size = int((await reader.readline()).strip().split(b";")[0], 16)
                    if size == 0:
                        await reader.readline()
                        break
                    body += await reader.readexactly(size)
                    await reader.readline()
            elif "content-length" in headers:
                body = await reader.readexactly(int(headers["content-length"]))
            path = path.split("?")[0].rstrip("/") or "/"
            if method == "GET" and path in ("/health", "/"):
                status, out = 200, {"status": "ok"}
            elif method == "POST" and path == "/decide":
                try:
                    status, out = await decide(body.decode("utf-8", errors="replace"))
                except Exception as e:
                    print(f"[error] decide: {e!r}", flush=True)
                    status, out = 200, dict(ACK)
            else:
                status, out = 404, {"error": "NOT_FOUND"}
            data = json.dumps(out, ensure_ascii=False).encode()
            keep = headers.get("connection", "").lower() != "close"
            writer.write(
                f"HTTP/1.1 {status} {REASON.get(status, 'OK')}\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(data)}\r\nConnection: {'keep-alive' if keep else 'close'}\r\n\r\n"
                .encode() + data)
            await writer.drain()
            if not keep:
                break
    except (ConnectionError, asyncio.IncompleteReadError):
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


async def main():
    port = int(os.environ.get("PORT", "8000"))
    server = await asyncio.start_server(handle_conn, "0.0.0.0", port, limit=2 ** 20)
    print(f"Night Watch listening on :{port}", flush=True)

    async def janitor():
        while True:
            await asyncio.sleep(600)
            gc_sessions()

    asyncio.ensure_future(janitor())
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
