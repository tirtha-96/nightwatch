"""Compile every rule text in tests/rule_texts.json with the real LLM and compare to the expected JSON.

Run:   python tests/test_compiler.py [ID_SUBSTRING ...]     (needs the LLM_* env vars, see nightwatch/llm.py)
       set TEST_RPM=5 (env or .env) to stay under a requests-per-minute quota such as Gemini's free tier
  or:  pytest tests/test_compiler.py -s                     (skipped when LLM_API_KEY is not set)

- The cache is skipped: nightwatch/compiler.py is pointed at a fresh temp cache file, so rules_cache.json is
  neither read nor written.
- Comparison is strict about JSON types (true != 1, 7000 != "7000", 1 != 1.0) and list order.
- Facts named "undefined.<anything>" match any other "undefined.<anything>": the name is free-form
  and every undefined fact reads as missing at runtime. A different name is shown as a note.
"""
import difflib
import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

# Must happen before compiler is imported: it loads the cache file at import time.
os.environ["RULES_CACHE"] = os.path.join(tempfile.mkdtemp(prefix="nw_rules_"), "cache.json")
os.environ.setdefault("LLM_TIMEOUT", "60")

from nightwatch import compiler  # noqa: E402

CASES_FILE = os.path.join(HERE, "rule_texts.json")


def load_cases():
    with open(CASES_FILE, encoding="utf-8") as fh:
        return json.load(fh)


def align_undefined(expected, actual, notes, path="rule"):
    """Return a copy of `actual` where an undefined.* fact sitting where the expected one is
    takes the expected name, so the names alone never cause a mismatch."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        out = {}
        for k, v in actual.items():
            out[k] = align_undefined(expected.get(k), v, notes, f"{path}.{k}") if k in expected else v
        ef, af = expected.get("fact"), actual.get("fact")
        if (isinstance(ef, str) and isinstance(af, str) and ef != af
                and ef.startswith("undefined.") and af.startswith("undefined.")):
            notes.append(f"{path}: undefined fact named {af!r} (expected name {ef!r}), accepted")
            out["fact"] = ef
        return out
    if isinstance(expected, list) and isinstance(actual, list):
        return [align_undefined(expected[i], a, notes, f"{path}[{i}]") if i < len(expected) else a
                for i, a in enumerate(actual)]
    return actual


def canon(obj):
    # json.dumps keeps true/1, 1/1.0 and "1"/1 distinct, so string equality is type-strict.
    return json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True)


def _install_rate_limit():
    """Test-only: pace LLM calls to TEST_RPM requests/minute and wait out HTTP 429s
    (free tiers: Gemini 5/min, Groq limited by tokens/min). nightwatch/compiler.py itself is not changed."""
    rpm = float(os.environ.get("TEST_RPM", "0") or 0)
    raw_call = compiler._call_llm
    lock, state = threading.Lock(), {"next": 0.0}

    def paced(text, timeout, *args, **kw):
        for attempt in range(6):
            with lock:
                now = time.monotonic()
                slot = max(now, state["next"])
                if rpm > 0:
                    state["next"] = slot + 60.0 / rpm + 0.5
            time.sleep(max(0.0, slot - now))
            try:
                return raw_call(text, timeout, *args, **kw)
            except urllib.error.HTTPError as e:
                if e.code != 429:
                    raise
                msg = e.read().decode("utf-8", "replace")
                m = re.search(r'"message"\s*:\s*"((?:[^"\\]|\\.)*)"', msg)
                msg = (m.group(1) if m else msg).replace("\\n", " ")[:300]
                if re.search(r"per day|\bTPD\b|\bRPD\b|PerDay", msg) or attempt == 5:
                    raise RuntimeError(f"429 rate limit, giving up: {msg}") from None
                try:
                    wait = float(e.headers.get("retry-after") or 0)
                except ValueError:
                    wait = 0
                wait = max(wait, 5.0) + 2.0
                with lock:  # everyone backs off, not just this thread
                    state["next"] = max(state["next"], time.monotonic() + wait)
                print(f"     429: {msg}\n     waiting {wait:.0f}s", flush=True)

    compiler._call_llm = paced
    return rpm


_done = [0]


def compile_fresh(text, total=0):
    compiler._CACHE.pop(compiler._key(text), None)
    try:
        return compiler.compile_text_sync(text)
    finally:
        _done[0] += 1
        print(f"     compiled {_done[0]}/{total}", flush=True)


def run(cases):
    """Returns (passed, failures) and prints a report."""
    rpm = _install_rate_limit()
    with ThreadPoolExecutor(max_workers=2 if rpm else 8) as pool:
        futures = [pool.submit(compile_fresh, c["text"], len(cases)) for c in cases]
        results = []
        for f in futures:
            try:
                results.append((f.result(), None))
            except Exception as e:
                results.append((None, e))

    passed, failures = 0, []
    for case, (got, err) in zip(cases, results):
        cid, exp = case["id"], case["expected"]
        if err is not None:
            failures.append(cid)
            print(f"FAIL {cid}: compile error: {err}\n")
            continue
        notes = []
        got_cmp = align_undefined(exp, got, notes)
        e, g = canon(exp), canon(got_cmp)
        if e == g:
            passed += 1
            print(f"ok   {cid}")
            for n in notes:
                print(f"     note: {n}")
            continue
        failures.append(cid)
        print(f"FAIL {cid}\n  text: {case['text']}")
        for n in notes:
            print(f"  note: {n}")
        diff = difflib.unified_diff(e.splitlines(), g.splitlines(),
                                    "expected", "compiled", lineterm="", n=2)
        print("\n".join("  " + line for line in diff))
        print("  compiled (raw): " + json.dumps(got, ensure_ascii=False))
        print()

    print(f"\n{passed}/{len(cases)} passed"
          + (f"   failed: {', '.join(failures)}" if failures else ""))
    return passed, failures


def test_compiler_rules():
    import pytest
    if not os.environ.get("LLM_API_KEY"):
        pytest.skip("LLM_API_KEY not set")
    _, failures = run(load_cases())
    assert not failures, f"mismatches: {failures}"


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Bangla text on a Windows console
    cases = load_cases()
    if len(sys.argv) > 1:
        cases = [c for c in cases if any(s in c["id"] for s in sys.argv[1:])]
    if not os.environ.get("LLM_API_KEY"):
        sys.exit("LLM_API_KEY is not set (see nightwatch/llm.py for the LLM_* env vars)")
    _, failures = run(cases)
    sys.exit(1 if failures else 0)
