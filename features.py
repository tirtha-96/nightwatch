"""Built-in facts and features of the Night Watch keyword table (Rule Language §1.5, §2).

Everything here is computed from a session's history (valid, non-duplicate events
already processed, in seq order) plus the current event.
"""
from datetime import datetime, timedelta, timezone, date

DHAKA = timezone(timedelta(hours=6))
MISSING = object()  # sentinel: fact missing / not applicable

OUT4 = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
MONEY_OUT = set(OUT4)
MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}


def parse_ts(s):
    return datetime.fromisoformat(s)


def ts_epoch(ev):
    return ev["_t"]


def get_path(obj, path):
    """Dotted path into the event. Absent or null -> MISSING."""
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return MISSING
    if cur is None:
        return MISSING
    return cur


def jkey(v):
    """Value identity where values of different JSON types differ (True != 1)."""
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float)):
        return ("n", v)
    if isinstance(v, str):
        return ("s", v)
    return ("o", repr(v))


# ---- key extractors -------------------------------------------------------
KEYS = {
    "account": "account_id",
    "customer": "customer.id",
    "card": "card_id",
    "device": "device_id",
    "payee": "counterparty.account_id",
}


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


# ---- feature specs --------------------------------------------------------
# agg: count | distinct:<path> | sum | max | last:<path> | mins_since
# filt: optional predicate on a past event
def _f(agg, types, key, window=None, inc=False, filt=None):
    return {"agg": agg, "types": tuple(types), "key": key, "window": window, "inc": inc, "filt": filt}


def _fail(e):
    v = e.get("success", MISSING)
    return isinstance(v, bool) and v is False


def _succ(e):
    v = e.get("success", MISSING)
    return isinstance(v, bool) and v is True


def _big(e):
    a = e.get("amount")
    return _is_int(a) and a >= 10000


def _small(e):
    a = e.get("amount")
    return _is_int(a) and a <= 100


def _new_payee(e):
    return get_path(e, "counterparty.first_seen") is MISSING


FEATURES = {
    "f.agents_90m": _f("distinct:agent_id", ["MFS_CASHOUT"], "account", 90, True),
    "f.bills_20m": _f("count", ["BILL_PAY"], "account", 20),
    "f.card_30m": _f("count", ["CARD_TXN"], "card", 30),
    "f.card_cnt_5m": _f("count", ["CARD_TXN"], "card", 5),
    "f.card_count_10m": _f("count", ["CARD_TXN"], "card", 10),
    "f.card_max_120m": _f("max", ["CARD_TXN"], "card", 120, True),
    "f.card_max_30m": _f("max", ["CARD_TXN"], "card", 30),
    "f.card_txn_15m": _f("count", ["CARD_TXN"], "card", 15),
    "f.cash_count_60m": _f("count", ["MFS_CASHOUT"], "customer", 60),
    "f.cash_max_45m": _f("max", ["MFS_CASHOUT"], "account", 45),
    "f.cashouts_10m": _f("count", ["MFS_CASHOUT"], "account", 10),
    "f.cp_senders_30m": _f("distinct:account_id", ["TRANSFER"], "payee", 30, True),
    "f.cust_amt_60m": _f("sum", ["TRANSFER", "LOGIN"], "customer", 60),
    "f.dev_big_60m": _f("count", ["TRANSFER", "MFS_CASHOUT"], "device", 60, filt=_big),
    "f.dev_fail_30m": _f("count", ["LOGIN"], "device", 30, filt=_fail),
    "f.dev_people_60m": _f("distinct:customer.id", ["LOGIN", "TRANSFER"], "device", 60),
    "f.devices_60m": _f("distinct:device_id", ["LOGIN"], "customer", 60),
    "f.failed_25m": _f("count", ["LOGIN"], "customer", 25, filt=_fail),
    "f.last_memo": _f("last:memo", ["TRANSFER"], "account"),
    "f.last_out_memo": _f("last:memo", ["TRANSFER", "MFS_CASHOUT"], "account"),
    "f.last_reset_method": _f("last:method", ["PASSWORD_RESET"], "customer"),
    "f.mins_since_device_change": _f("mins_since", ["DEVICE_CHANGE"], "customer"),
    "f.mins_since_fail": _f("mins_since", ["LOGIN"], "customer", filt=_fail),
    "f.mins_since_login": _f("mins_since", ["LOGIN"], "customer", filt=_succ),
    "f.mins_since_out": _f("mins_since", OUT4, "account"),
    "f.mins_since_reset": _f("mins_since", ["PASSWORD_RESET"], "customer"),
    "f.mins_since_sim_swap": _f("mins_since", ["SIM_SWAP"], "customer"),
    "f.new_device": _f("last:new_device_id", ["DEVICE_CHANGE"], "customer"),
    "f.out_cnt_60m": _f("count", OUT4, "account", 60),
    "f.out_new_sum_90m": _f("sum", ["TRANSFER"], "account", 90, filt=_new_payee),
    "f.out_sum_30m_inc": _f("sum", OUT4, "account", 30, True),
    "f.payers_60m": _f("distinct:account_id", ["TRANSFER"], "payee", 60),
    "f.senders_15m": _f("distinct:account_id", ["TRANSFER"], "payee", 15, True),
    "f.senders_to_cp_60m": _f("distinct:account_id", ["TRANSFER"], "payee", 60, True),
    "f.small_card_10m": _f("count", ["CARD_TXN"], "card", 10, filt=_small),
    "f.tr_max_60m": _f("max", ["TRANSFER"], "account", 60),
}
for _n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{_n}m"] = _f("count", ["LOGIN"], "customer", _n, filt=_fail)
for _n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{_n}m"] = _f("count", OUT4, "account", _n)
for _n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{_n}m"] = _f("sum", OUT4, "account", _n)

BUILTINS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}


def is_table_fact(name):
    """Names that are graded inside `facts` (features + built-ins)."""
    return name in FEATURES or name in BUILTINS


def compute_feature(name, ev, history):
    spec = FEATURES[name]
    keypath = KEYS[spec["key"]]
    kval = get_path(ev, keypath)
    if kval is MISSING:
        return MISSING
    kk = jkey(kval)
    t = ts_epoch(ev)
    w = spec["window"]
    lo = t - w * 60 if w is not None else None
    types, filt, agg = spec["types"], spec["filt"], spec["agg"]

    def qualifies(e):
        if e["type"] not in types:
            return False
        v = get_path(e, keypath)
        if v is MISSING or jkey(v) != kk:
            return False
        if lo is not None and not (lo <= ts_epoch(e) <= t):
            return False
        if filt is not None and not filt(e):
            return False
        return True

    if agg.startswith("last:") or agg == "mins_since":
        for e in reversed(history):
            if qualifies(e):
                if agg == "mins_since":
                    return int((t - ts_epoch(e)) // 60)
                v = get_path(e, agg[5:])
                return v  # MISSING if absent/null
        return MISSING

    pool = [e for e in history if qualifies(e)]
    if spec["inc"] and qualifies(ev):
        pool.append(ev)
    if agg == "count":
        return len(pool)
    if agg == "sum":
        return sum(e["amount"] for e in pool if _is_int(e.get("amount")))
    if agg == "max":
        vals = [e["amount"] for e in pool if _is_int(e.get("amount"))]
        return max(vals) if vals else MISSING
    if agg.startswith("distinct:"):
        p = agg[9:]
        s = set()
        for e in pool:
            v = get_path(e, p)
            if v is not MISSING:
                s.add(jkey(v))
        return len(s)
    raise ValueError(agg)


def compute_builtin(name, ev, history, session):
    typ = ev["type"]
    if typ not in MONEY_OUT:
        return MISSING
    if name == "account.balance":
        return session.balances.get(ev["account_id"], MISSING)
    if name == "txn.hour":
        return parse_ts(ev["ts"]).astimezone(DHAKA).hour
    if name == "txn.geo_is_home":
        g = get_path(ev, "geo")
        if g is MISSING:
            return MISSING
        return g == ev["customer"]["home_geo"]
    if name == "txn.amount_pct_of_monthly_avg":
        return (ev["amount"] * 100) // max(1, ev["customer"]["avg_monthly_out"])
    if typ != "TRANSFER":
        return MISSING
    cp = ev["counterparty"]
    if name == "counterparty.is_new":
        return cp.get("first_seen") is None
    if name == "counterparty.first_seen_days":
        fs = cp.get("first_seen")
        if fs is None:
            return MISSING
        d0 = date.fromisoformat(fs)
        d1 = parse_ts(ev["ts"]).astimezone(DHAKA).date()
        return (d1 - d0).days
    if name == "counterparty.confirmed_fraud":
        return jkey(cp["account_id"]) in session.fraud_payees
    if name == "counterparty.mins_since_beneficiary_add":
        cid = ev["customer"]["id"]
        target = cp["account_id"]
        for e in reversed(history):
            if (e["type"] == "BENEFICIARY_ADD" and e["customer"]["id"] == cid
                    and e["beneficiary"]["account_id"] == target):
                return int((ts_epoch(ev) - ts_epoch(e)) // 60)
        return MISSING
    return MISSING


class FactContext:
    """Lazy, cached fact lookup for one event."""

    def __init__(self, ev, history, session):
        self.ev, self.history, self.session = ev, history, session
        self.cache = {}

    def get(self, name):
        if name in self.cache:
            return self.cache[name]
        if name.startswith("event."):
            v = get_path(self.ev, name[6:])
            # internal helper keys never exposed
            if name[6:].startswith("_"):
                v = MISSING
        elif name in FEATURES:
            v = compute_feature(name, self.ev, self.history)
        elif name in BUILTINS:
            v = compute_builtin(name, self.ev, self.history, self.session)
        else:
            v = MISSING  # anything the table does not define
        self.cache[name] = v
        return v
