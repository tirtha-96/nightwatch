"""Turns the desk's spoken English rule texts into compiled rules (Rule Language §1-2), using an LLM.

- The system prompt is nightwatch/prompt.md. LLM access and rate limits are in llm.py.
- One LLM call per ruleset: all uncached texts in one batch (chunks of LLM_BATCH_MAX, default 4);
  items the batch gets wrong or cuts off fall back to one call per text.
- Cached by exact text, in memory and in rules_cache.json (project root, or RULES_CACHE).
- compile_ruleset never raises: a rule that cannot be compiled is logged and left out.

Try one text:  python -m nightwatch.compiler "If the customer's SIM was swapped ..."
"""
import asyncio
import hashlib
import json
import os
import threading
import time

from . import llm
from .engine import validate_compiled

HERE = os.path.dirname(os.path.abspath(__file__))

with open(os.path.join(HERE, "prompt.md"), encoding="utf-8", newline="") as _fh:
    SYSTEM_PROMPT = _fh.read()

CACHE_FILE = os.environ.get("RULES_CACHE", os.path.join(llm.ROOT, "rules_cache.json"))
# Rules per batch call. Groq free tier: ~3.7k prompt tokens + ~0.6k reasoning/output per rule must
# stay under 8000 tokens/min and its 3072-token default output cap, so 4 is the safe default.
BATCH_MAX = max(1, int(os.environ.get("LLM_BATCH_MAX", "4")))

_lock = threading.Lock()
try:
    with open(CACHE_FILE, encoding="utf-8") as fh:
        _CACHE = json.load(fh)
except Exception:
    _CACHE = {}
_inflight = {}  # text key -> future, so the same text is never asked twice at once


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


def _store(text, rule):
    _CACHE[_key(text)] = {"text": text, "rule": rule}


def _call_llm(text, timeout, cfg=None):
    user = f"Text: {json.dumps(text, ensure_ascii=False)}\nOutput:"
    return llm.request(cfg or llm.providers()[0], SYSTEM_PROMPT, user, timeout)


def _call_llm_batch(texts, timeout, cfg=None):
    user = json.dumps([{"i": i, "text": t} for i, t in enumerate(texts)], ensure_ascii=False)
    return llm.request(cfg or llm.providers()[0], SYSTEM_PROMPT, user, timeout,
                       max_tokens=1500 + 600 * len(texts))


def compile_text_sync(text, deadline=None):
    k = _key(text)
    if k in _CACHE:
        return _CACHE[k]["rule"]
    timeout = float(os.environ.get("LLM_TIMEOUT", "6.0"))
    deadline = deadline or time.monotonic() + llm.RETRY_BUDGET
    rule = llm.with_retry(lambda cfg: _call_llm(text, timeout, cfg),
                          lambda raw: validate_compiled(llm.extract_json(raw)),
                          deadline, f"rule {text[:40]!r}...", max_errors=3)
    _store(text, rule)
    _save_cache()
    return rule


def compile_batch_sync(texts, deadline=None):
    """One LLM call for several texts. Returns a list (same order) of compiled rules, with None
    for every item that is missing or invalid. Valid items are cached. Raises if the call fails."""
    timeout = float(os.environ.get("LLM_TIMEOUT", "6.0")) + 3.0 * len(texts)
    deadline = deadline or time.monotonic() + llm.RETRY_BUDGET
    arr, complete = llm.with_retry(lambda cfg: _call_llm_batch(texts, timeout, cfg), llm.extract_json_array,
                                   deadline, f"batch of {len(texts)}", max_errors=1)
    if complete and len(arr) != len(texts):
        print(f"[compile] batch returned {len(arr)} rules for {len(texts)} texts, ignoring it", flush=True)
        arr = []
    elif not complete:
        print(f"[compile] batch reply cut off after {len(arr)} of {len(texts)} rules", flush=True)
    out = []
    for i, text in enumerate(texts):
        try:
            if i >= len(arr):
                raise ValueError("missing from batch reply")
            item = arr[i]
            if isinstance(item, dict) and "rule" in item and "when" not in item:
                item = item["rule"]  # tolerate [{"i":..,"rule":..}]
            rule = validate_compiled(item)
            _store(text, rule)
            out.append(rule)
        except Exception as e:
            print(f"[compile] batch item {i} invalid ({e}), will compile it alone", flush=True)
            out.append(None)
    _save_cache()
    return out


async def compile_text(text, deadline=None):
    k = _key(text)
    if k in _CACHE:
        return _CACHE[k]["rule"]
    fut = _inflight.get(k)
    if fut is None:
        fut = asyncio.ensure_future(asyncio.to_thread(compile_text_sync, text, deadline))
        _inflight[k] = fut
        fut.add_done_callback(lambda _f: _inflight.pop(k, None))
    return await asyncio.shield(fut)


def _claim(texts):
    """Register a placeholder future per text in _inflight (synchronously, before any await),
    so compile_text calls and concurrent sessions wait for the batch instead of re-asking."""
    loop = asyncio.get_running_loop()
    futs = {}
    for t in texts:
        futs[t] = loop.create_future()
        futs[t].add_done_callback(lambda f: f.cancelled() or f.exception())  # mark retrieved
        _inflight[_key(t)] = futs[t]
    return futs


async def _compile_chunk(texts, futs, deadline):
    """Batch-compile `texts`; items the batch does not deliver fall back to single calls."""
    try:
        results = await asyncio.to_thread(compile_batch_sync, texts, deadline)
    except Exception as e:
        print(f"[compile] batch of {len(texts)} failed ({e}), compiling one by one", flush=True)
        results = [None] * len(texts)

    async def single(t):
        try:
            futs[t].set_result(await asyncio.to_thread(compile_text_sync, t, deadline))
        except Exception as e:
            futs[t].set_exception(e)

    pending = []
    for t, r in zip(texts, results):
        if r is not None:
            futs[t].set_result(r)
        else:
            pending.append(single(t))
    try:
        await asyncio.gather(*pending)
    finally:
        for t in texts:
            if _inflight.get(_key(t)) is futs[t]:
                _inflight.pop(_key(t), None)


async def compile_ruleset(raw):
    """Returns {rule_id: compiled} for every rule that compiled. Never raises.
    All uncached texts go to the LLM in one batch call (chunks of LLM_BATCH_MAX); rate limits
    are retried for up to LLM_RETRY_BUDGET seconds before a rule is given up (and logged)."""
    rules = raw.get("rules", []) or []
    todo = [r for r in rules if r.get("enabled", True)]
    deadline = time.monotonic() + llm.RETRY_BUDGET
    fresh = []
    for r in todo:
        t = r["text"]
        if _key(t) not in _CACHE and _key(t) not in _inflight and t not in fresh:
            fresh.append(t)
    if len(fresh) > 1:
        chunks = [fresh[i:i + BATCH_MAX] for i in range(0, len(fresh), BATCH_MAX)]
        batch_job = asyncio.gather(*(_compile_chunk(c, _claim(c), deadline) for c in chunks))
    else:
        batch_job = None  # 0 or 1 new text: the plain single-rule path below handles it
    results = await asyncio.gather(*(compile_text(r["text"], deadline) for r in todo),
                                   return_exceptions=True)
    if batch_job is not None:
        await batch_job
    out = {}
    for r, res in zip(todo, results):
        if isinstance(res, Exception):
            print(f"[compile] rule {r.get('id')} FAILED: {res}", flush=True)
        else:
            out[r["id"]] = res
    return out


if __name__ == "__main__":
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(compile_text_sync(sys.argv[1]), indent=1, ensure_ascii=False))
