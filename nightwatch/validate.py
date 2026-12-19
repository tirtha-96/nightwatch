"""Request validation -> HTTP 400 codes (Problem Statement, validation section).

Only checks that need no session state live here (MALFORMED_JSON, MISSING_FIELD,
UNKNOWN_TYPE, INVALID_FIELD). UNKNOWN_SESSION and UNKNOWN_ACCOUNT need the session,
so session.py checks them. A rejected event is not stored and does not take its seq's turn.
"""
import json
import re
from datetime import datetime

EVENT_TYPES = {"ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE", "LOGIN",
               "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE", "SALARY_CREDIT",
               "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER"}

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}


class Bad(Exception):
    """A request we answer with an error body: Bad(400, "MISSING_FIELD") -> 400 {"error": ...}."""

    def __init__(self, status, code):
        super().__init__(code)
        self.status, self.code = status, code


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)  # JSON true is not the number 1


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

# Required fields per event type. A dict is a nested block; the strings name special checks.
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
            if "first_seen" not in v:  # may be null, but the key must exist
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


def parse_body(raw):
    """Body text -> event dict. Raises Bad(400, MALFORMED_JSON)."""
    try:
        ev = json.loads(raw)
    except Exception:
        raise Bad(400, "MALFORMED_JSON") from None
    if not isinstance(ev, dict):
        raise Bad(400, "MALFORMED_JSON")
    return ev


def validate(ev):
    """Session-independent validation, in the order the spec lists the codes. Raises Bad."""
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
    """Identity of a delivery for duplicate detection. received_at is ignored (a resend differs there)."""
    return json.dumps({k: v for k, v in ev.items() if k != "received_at"}, sort_keys=True,
                      ensure_ascii=False, separators=(",", ":"))
