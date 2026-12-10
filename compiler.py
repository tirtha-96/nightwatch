"""Turns the desk's spoken English rule texts into compiled rules, using an LLM.

- One LLM call per rule text, run in parallel, cached by exact text (memory + rules_cache.json).
- Configure with env vars:
    LLM_PROVIDER = anthropic | openai        (openai = any OpenAI-compatible API:
                                              OpenAI, Groq, OpenRouter, Gemini's /openai endpoint...)
    LLM_API_KEY  = your key
    LLM_MODEL    = model name (e.g. claude-sonnet-5-5, gpt-4.1, gemini-2.5-flash, ...)
    LLM_BASE_URL = for openai-compatible providers (default https://api.openai.com/v1)
    LLM_TIMEOUT  = seconds per call (default 6.0)
"""
import asyncio
import hashlib
import json
import os
import re
import threading
import urllib.request

from engine import validate_compiled

HERE = os.path.dirname(os.path.abspath(__file__))


def _load_dotenv(path):
    """Read KEY=VALUE lines from a local .env (git-ignored). Real env vars always win."""
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                v = v.strip().strip('"').strip("'")
                if v:
                    os.environ.setdefault(k.strip(), v)
    except FileNotFoundError:
        pass


_load_dotenv(os.path.join(HERE, ".env"))


def _apply_key_aliases():
    """If LLM_API_KEY is not set, accept GROQ_API_KEY (+ GROQ_MODEL) or GEMINI_API_KEY (+ GEMINI_MODEL)."""
    if os.environ.get("LLM_API_KEY"):
        return
    if os.environ.get("GROQ_API_KEY"):
        os.environ.update(LLM_PROVIDER="openai", LLM_BASE_URL="https://api.groq.com/openai/v1",
                          LLM_API_KEY=os.environ["GROQ_API_KEY"],
                          LLM_MODEL=os.environ.get("GROQ_MODEL") or "openai/gpt-oss-120b")
    elif os.environ.get("GEMINI_API_KEY"):
        os.environ.update(LLM_PROVIDER="openai",
                          LLM_BASE_URL="https://generativelanguage.googleapis.com/v1beta/openai",
                          LLM_API_KEY=os.environ["GEMINI_API_KEY"],
                          LLM_MODEL=os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite")


_apply_key_aliases()

CACHE_FILE = os.environ.get("RULES_CACHE", os.path.join(HERE, "rules_cache.json"))
_lock = threading.Lock()

try:
    with open(CACHE_FILE, encoding="utf-8") as fh:
        _CACHE = json.load(fh)
except Exception:
    _CACHE = {}

_inflight = {}


def _key(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _save_cache():
    try:
        with _lock:
            tmp = CACHE_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(_CACHE, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, CACHE_FILE)
    except Exception:
        pass


SYSTEM_PROMPT = r"""You compile ONE fraud rule, spoken in English by a bank risk desk, into an exact JSON rule.

OUTPUT: only a JSON object, no prose, no markdown:
{"when": <condition>, "then": {"decision": "APPROVE|HOLD|DECLINE", "reason": "<REASON>", "freeze": true|false}, "stop": true|false}
condition := {"fact": <keyword>, "op": <op>, "value": <json>} | {"all": [condition,...]} | {"any": [condition,...]} | {"not": condition}

OPERATORS: eq, neq, gt, gte, lt, lte, in, not_in, contains_any, is_missing
WORDING -> OPERATOR (the desk always uses these exactly):
- "X or more", "at least X" -> gte ; "X or less", "no more than X" -> lte ; "more than X" -> gt ; "less than X" -> lt
- "is not equal to", "is something other than" -> neq ; "it is not the case that ..." -> {"not": ...} over that whole group
- "is missing or null" -> is_missing (value null)
- "is one of ..." -> in (list, every element in order, even a list of one) ; "is none of ..." -> not_in
- "contains any of these, ignoring case: ..." -> contains_any
- "one of an empty list of values, which is never true" -> in [] ; "none of an empty list" -> not_in []
- "all of an empty list of conditions are met, which is always true" -> {"all": []} ; "any of an empty list..., which is never true" -> {"any": []}
- "both A and B", "all of these", "N things: ..." -> all ; "either A or B", "any one of these" -> any
- Booleans: true/false (JSON booleans). null -> null.
- Numbers are given in digits, copy exactly as JSON integers (can be negative or huge).
- If the text names the type ("the number 1", "the string \"7000\""), use that JSON type exactly: "the string \"7000\"" -> "7000"; "the number 1" -> 1. Never "fix" a type mismatch.
- Quoted values ("Cash", "GROCERY", Bangla text) are copied EXACTLY, keeping case, spaces and script.
- Plain-word enums map to the exact value: "sent by RTGS" -> event.rail eq "RTGS"; "elderly customers" -> event.customer.segment eq "ELDERLY"; "aged 60 or more" -> event.customer.age_band eq "60+"; "expat family" -> "EXPAT_FAMILY"; "online" -> event.entry_mode eq "ONLINE"; "at a point of sale" -> "POS".

OUTCOME:
- decision: "approve it" -> APPROVE, "hold it (for the analysts)" -> HOLD, "decline it" -> DECLINE
- reason: "as an account takeover" -> ACCOUNT_TAKEOVER, "as mule activity" -> MULE_ACTIVITY, "as a social engineering scam" -> SOCIAL_ENGINEERING_SCAM, "as card testing" -> CARD_TESTING, "as a dormant reactivation" -> DORMANT_REACTIVATION, "with no fraud reason" -> NONE
- freeze: true only if it says "freeze the account" (only on DECLINE), else false
- stop: "don't check any further rules" -> true ; "keep checking the rest" -> false

Translate EVERY part of the condition and NOTHING extra. Never add your own checks. Never "correct" a rule that looks odd.

FACT KEYWORDS (use exactly these names):
Event fields: event.<path> of the current event, e.g. event.type (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY, LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, SALARY_CREDIT, REMITTANCE_IN, ANALYST_VERDICT), event.amount, event.account_id, event.customer.id, event.customer.segment (STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL), event.customer.age_band (18-25, 26-35, 36-45, 46-59, 60+), event.customer.account_age_days, event.customer.last_active_days, event.customer.avg_monthly_out, event.customer.home_geo, event.geo, event.device_id, event.rail (NPSB, BEFTN, RTGS, INTERNAL), event.memo, event.counterparty.account_id, event.counterparty.bank, event.counterparty.name, event.counterparty.first_seen, event.agent_id, event.card_id, event.merchant.id, event.merchant.category, event.merchant.country, event.entry_mode (ONLINE, POS), event.biller_category, event.source, event.source_country, event.success, event.old_device_id, event.new_device_id, event.method, event.beneficiary.account_id, event.beneficiary.bank, event.beneficiary.name, event.ref_seq, event.verdict (FRAUD, LEGIT).
  ("it's a transfer" -> event.type eq "TRANSFER"; "the amount" -> event.amount)

Built-in facts:
- account.balance: what the customer could still spend from the account just before this event
- txn.hour: hour on a Dhaka clock when the event happened (0-23)
- txn.geo_is_home: whether the place of the event is exactly the customer's home city/district (boolean)
- txn.amount_pct_of_monthly_avg: amount as a whole percentage of the customer's average monthly outgoing
- counterparty.is_new: transfer to a payee this customer has never paid before (boolean)
- counterparty.first_seen_days: how many days ago the customer first paid this payee
- counterparty.confirmed_fraud: analysts have confirmed this payee as a fraudster (boolean)
- counterparty.mins_since_beneficiary_add: full minutes since this customer last added this payee as a beneficiary

Features ("earlier" = before this event; window "in the N minutes before" includes both ends; "outgoing payments" = transfers, MFS cash-outs, card payments or bill payments). Pay close attention to WHAT is counted, the KEY (same account / same customer / same card / same device / same payee account), the WINDOW and whether the CURRENT event counts:
- f.agents_90m: number of different MFS agents among MFS cash-outs of the same account, 90 min, current counts
- f.bills_20m: number of earlier bill payments of the same account, 20 min
- f.card_30m / f.card_cnt_5m / f.card_count_10m / f.card_txn_15m: number of earlier card payments of the same card in 30 / 5 / 10 / 15 min
- f.card_max_120m: largest amount among card payments of the same card, 120 min, current counts
- f.card_max_30m: largest amount among earlier card payments of the same card, 30 min, current does not count
- f.cash_count_60m: number of earlier MFS cash-outs of the same CUSTOMER, 60 min
- f.cash_max_45m: largest amount among earlier MFS cash-outs of the same account, 45 min
- f.cashouts_10m: number of earlier MFS cash-outs of the same ACCOUNT, 10 min
- f.cp_senders_30m: number of different sending accounts among transfers to the same payee account, 30 min, current counts
- f.cust_amt_60m: sum of amounts over earlier transfers or logins of the same customer, 60 min
- f.dev_big_60m: number of earlier transfers or MFS cash-outs from the same device with amount at least 10000, 60 min
- f.dev_fail_30m: number of earlier failed logins on the same DEVICE, 30 min
- f.dev_people_60m: number of different customers among earlier logins or transfers on the same device, 60 min
- f.devices_60m: number of different devices among earlier logins of the same customer, 60 min
- f.failed_25m: number of earlier failed logins of the same customer, 25 min
- f.failed_logins_20m / f.failed_logins_30m / f.failed_logins_45m / f.failed_logins_60m: number of earlier failed logins of the same customer in 20/30/45/60 min (ONLY these windows exist; 25 min is f.failed_25m)
- f.last_memo: memo of the latest earlier transfer of the same account
- f.last_out_memo: memo of the latest earlier transfer or MFS cash-out of the same account
- f.last_reset_method: method of the latest earlier password reset of the same customer
- f.mins_since_device_change: minutes since the latest earlier device change of the same customer
- f.mins_since_fail: minutes since the latest earlier failed login of the same customer
- f.mins_since_login: minutes since the latest earlier successful login of the same customer
- f.mins_since_out: minutes since the latest earlier outgoing payment of the same account
- f.mins_since_reset: minutes since the latest earlier password reset of the same customer
- f.mins_since_sim_swap: minutes since the latest earlier SIM swap of the same customer ("SIM swapped 60 minutes ago or less" -> f.mins_since_sim_swap lte 60)
- f.new_device: the new device of the latest earlier device change of the same customer
- f.out_cnt_60m: number of earlier outgoing payments of the same account, 60 min
- f.out_count_10m / f.out_count_15m / f.out_count_20m / f.out_count_25m / f.out_count_30m: number of earlier outgoing payments of the same account in 10/15/20/25/30 min (ONLY these windows; 60 is f.out_cnt_60m)
- f.out_new_sum_90m: sum of amounts of earlier transfers of the same account to payees never paid before (first_seen null), 90 min
- f.out_sum_30m_inc: sum of amounts of outgoing payments of the same account, 30 min, current counts
- f.out_sum_15m / f.out_sum_30m / f.out_sum_60m / f.out_sum_90m: sum of amounts of earlier outgoing payments of the same account (current does not count), 15/30/60/90 min
- f.payers_60m: number of different sending accounts among earlier transfers to the same payee account, 60 min, current does NOT count
- f.senders_15m: number of different sending accounts among transfers to the same payee account, 15 min, current counts
- f.senders_to_cp_60m: number of different sending accounts among transfers to the same payee account, 60 min, current counts
- f.small_card_10m: number of earlier card payments of the same card with amount at most 100, 10 min
- f.tr_max_60m: largest amount among earlier transfers of the same account, 60 min

If the text refers to something NOT defined above (a risk score, a window the table does not have such as failed logins in 50 minutes, a count over a key the table lacks), still translate it as a leaf with fact "undefined.<short_name>" and the stated op/value. It will read as missing at runtime. Do not substitute the nearest defined feature.

EXAMPLE
Text: "Decline it as an account takeover and freeze the account when three things come together: the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, and either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once that matches, don't check any further rules."
Output: {"when":{"all":[{"fact":"f.mins_since_sim_swap","op":"lte","value":60},{"fact":"counterparty.is_new","op":"eq","value":true},{"any":[{"fact":"event.amount","op":"gte","value":50000},{"fact":"f.out_count_10m","op":"gte","value":1}]}]},"then":{"decision":"DECLINE","reason":"ACCOUNT_TAKEOVER","freeze":true},"stop":true}

Text: "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."
Output: {"when":{"all":[{"fact":"f.failed_logins_45m","op":"gte","value":2},{"fact":"f.mins_since_sim_swap","op":"lte","value":60}]},"then":{"decision":"HOLD","reason":"ACCOUNT_TAKEOVER","freeze":false},"stop":false}
"""


def _http_json(url, headers, body, timeout):
    req_headers = {"User-Agent": "nightwatch/1.0", **headers}
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=req_headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _call_llm(text, timeout):
    provider = os.environ.get("LLM_PROVIDER", "anthropic").lower()
    key = os.environ.get("LLM_API_KEY", "")
    if not key:
        raise RuntimeError("no API key: set LLM_API_KEY, GROQ_API_KEY or GEMINI_API_KEY (env or .env)")
    user = f"Text: {json.dumps(text, ensure_ascii=False)}\nOutput:"
    if provider == "anthropic":
        model = os.environ.get("LLM_MODEL", "claude-sonnet-5-5")
        out = _http_json(
            "https://api.anthropic.com/v1/messages",
            {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            {"model": model, "max_tokens": 1500, "temperature": 0, "system": SYSTEM_PROMPT,
             "messages": [{"role": "user", "content": user}]},
            timeout)
        content = "".join(b.get("text", "") for b in out.get("content", []))
    else:
        base = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        model = os.environ.get("LLM_MODEL", "gpt-4.1")
        out = _http_json(
            base + "/chat/completions",
            {"Authorization": f"Bearer {key}", "content-type": "application/json"},
            {"model": model, "temperature": 0,
             "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                          {"role": "user", "content": user}]},
            timeout)
        content = out["choices"][0]["message"]["content"]
    return content


def _extract_json(s):
    s = s.strip()
    s = re.sub(r"^```(?:json)?|```$", "", s, flags=re.M).strip()
    i, j = s.find("{"), s.rfind("}")
    return json.loads(s[i:j + 1])


def compile_text_sync(text):
    k = _key(text)
    if k in _CACHE:
        return _CACHE[k]["rule"]
    timeout = float(os.environ.get("LLM_TIMEOUT", "6.0"))
    last_err = None
    for _ in range(2):
        try:
            rule = validate_compiled(_extract_json(_call_llm(text, timeout)))
            _CACHE[k] = {"text": text, "rule": rule}
            _save_cache()
            return rule
        except Exception as e:  # retry once
            last_err = e
    raise RuntimeError(f"compile failed: {last_err}")


async def compile_text(text):
    k = _key(text)
    if k in _CACHE:
        return _CACHE[k]["rule"]
    fut = _inflight.get(k)
    if fut is None:
        fut = asyncio.ensure_future(asyncio.to_thread(compile_text_sync, text))
        _inflight[k] = fut
        fut.add_done_callback(lambda _f: _inflight.pop(k, None))
    return await asyncio.shield(fut)


async def compile_ruleset(raw):
    """Returns {rule_id: compiled} for every rule that compiled. Never raises."""
    rules = raw.get("rules", []) or []
    todo = [r for r in rules if r.get("enabled", True)]
    results = await asyncio.gather(*(compile_text(r["text"]) for r in todo), return_exceptions=True)
    out = {}
    for r, res in zip(todo, results):
        if isinstance(res, Exception):
            print(f"[compile] rule {r.get('id')} FAILED: {res}", flush=True)
        else:
            out[r["id"]] = res
    return out


if __name__ == "__main__":
    import sys
    print(json.dumps(compile_text_sync(sys.argv[1]), indent=1, ensure_ascii=False))
