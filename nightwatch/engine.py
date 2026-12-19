"""Rule evaluation (Rule Language §1.3-1.4) and decision combination."""
import os
import unicodedata

from .features import MISSING, is_table_fact

DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
           "DORMANT_REACTIVATION", "NONE"}
OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}

# How several matching rules combine into one decision. The problem statement does not
# spell this out; "severity" (DECLINE > HOLD > APPROVE) is the usual convention.
# Switch with env DECISION_MODE=first|last|severity if organisers clarify.
DECISION_MODE = os.environ.get("DECISION_MODE", "severity")


def jtype(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "num"
    if isinstance(v, str):
        return "str"
    if isinstance(v, list):
        return "list"
    return "obj"


def _norm(s):
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(f, op, v):
    if op == "is_missing":
        return f is MISSING or f is None
    if f is MISSING or f is None:
        return False
    tf = jtype(f)
    if op in ("eq", "neq"):
        if jtype(v) != tf:
            return False
        return (f == v) if op == "eq" else (f != v)
    if op in ("gt", "gte", "lt", "lte"):
        if tf != "num" or jtype(v) != "num":
            return False
        return {"gt": f > v, "gte": f >= v, "lt": f < v, "lte": f <= v}[op]
    if op in ("in", "not_in"):
        if not isinstance(v, list):
            return False
        hit = any(jtype(e) == tf and e == f for e in v)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if tf != "str" or not isinstance(v, list):
            return False
        nf = _norm(f)
        return any(isinstance(e, str) and _norm(e) in nf for e in v)
    return False


def eval_cond(c, ctx):
    if "all" in c:
        return all(eval_cond(x, ctx) for x in c["all"])
    if "any" in c:
        return any(eval_cond(x, ctx) for x in c["any"])
    if "not" in c:
        return not eval_cond(c["not"], ctx)
    return eval_leaf(ctx.get(c["fact"]), c["op"], c.get("value"))


def facts_read(c, out):
    if "all" in c:
        for x in c["all"]:
            facts_read(x, out)
    elif "any" in c:
        for x in c["any"]:
            facts_read(x, out)
    elif "not" in c:
        facts_read(c["not"], out)
    else:
        out.append(c["fact"])
    return out


def validate_condition(c, depth=0):
    if not isinstance(c, dict) or depth > 12:
        raise ValueError("bad condition")
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        if not isinstance(c[k], list):
            raise ValueError("all/any must be list")
        for x in c[k]:
            validate_condition(x, depth + 1)
    elif "not" in c:
        validate_condition(c["not"], depth + 1)
    else:
        if not isinstance(c.get("fact"), str) or c.get("op") not in OPS:
            raise ValueError(f"bad leaf {c}")
        if c["op"] in ("in", "not_in", "contains_any") and not isinstance(c.get("value"), list):
            raise ValueError("list op needs list value")


def validate_compiled(r):
    validate_condition(r["when"])
    th = r["then"]
    if th.get("decision") not in DECISIONS or th.get("reason") not in REASONS:
        raise ValueError("bad then")
    th["freeze"] = bool(th.get("freeze", False)) and th["decision"] == "DECLINE"
    if not isinstance(r.get("stop"), bool):
        raise ValueError("stop must be bool")
    return r


class Ruleset:
    """A compiled ruleset: list of (meta, compiled) sorted by (priority, id)."""

    def __init__(self, raw, compiled_by_id):
        self.version = raw.get("version")
        self.default = raw.get("default") or {"decision": "APPROVE", "reason": "NONE"}
        rules = []
        for r in raw.get("rules", []):
            if not r.get("enabled", True):
                continue
            comp = compiled_by_id.get(r["id"])
            if comp is None:
                continue  # rule we could not compile: skip it, best effort
            rules.append((r, comp))
        rules.sort(key=lambda x: (x[0]["priority"], x[0]["id"]))
        self.rules = rules
        names = []
        for _, comp in rules:
            facts_read(comp["when"], names)
        seen, self.fact_names = set(), []
        for n in names:
            if n not in seen and is_table_fact(n):
                seen.add(n)
                self.fact_names.append(n)

    @classmethod
    def empty(cls, raw=None):
        raw = dict(raw or {})
        raw["rules"] = []
        return cls(raw, {})

    def evaluate(self, ctx):
        matched = []
        for meta, comp in self.rules:
            if eval_cond(comp["when"], ctx):
                matched.append((meta["id"], comp))
                if comp["stop"]:
                    break
        if not matched:
            d = self.default
            return d["decision"], [d["reason"]], [], False
        thens = [c["then"] for _, c in matched]
        if DECISION_MODE == "first":
            decision = thens[0]["decision"]
        elif DECISION_MODE == "last":
            decision = thens[-1]["decision"]
        else:
            decision = max((t["decision"] for t in thens), key=lambda d: SEVERITY[d])
        reasons = []
        for t in thens:
            if t["decision"] == decision and t["reason"] not in reasons:
                reasons.append(t["reason"])
        if len(reasons) > 1 and "NONE" in reasons:
            reasons.remove("NONE")
        freeze = decision == "DECLINE" and any(
            t["decision"] == "DECLINE" and t.get("freeze") for t in thens)
        return decision, reasons, [i for i, _ in matched], freeze
