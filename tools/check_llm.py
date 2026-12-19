"""Quick live check of the LLM setup: shows the config (key masked), then compiles a small
ruleset through the real batch path and compares it with tests/rule_texts.json.

Usage:  python tools/check_llm.py [CASE_ID_SUBSTRING ...]     (default: 4 mixed cases, one batch call)
Uses a temporary cache, so rules_cache.json is not touched. The full suite is tests/test_compiler.py.
"""
import asyncio
import json
import os
import sys
import tempfile
import time

os.environ["RULES_CACHE"] = os.path.join(tempfile.mkdtemp(prefix="nw_check_"), "cache.json")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from nightwatch import compiler, llm  # noqa: E402
from test_compiler import align_undefined, canon, load_cases  # noqa: E402

DEFAULT_IDS = ["T01", "T10", "T17", "T20"]


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    provs = llm.providers()
    for p in provs:
        k = p["key"]
        print(f"{p['name']:8} provider={p['provider']} model={p['model']} base={p['base']} "
              f"key={(k[:4] + '…') if k else 'NOT SET'}")
    print(f"retry budget {llm.RETRY_BUDGET:.0f}s, batch max {compiler.BATCH_MAX}, "
          f"gemini fallback {'on' if len(provs) > 1 else 'off'}")
    if not provs[0]["key"]:
        sys.exit("no API key: set GROQ_API_KEY (or LLM_API_KEY / GEMINI_API_KEY) in .env")

    ids = sys.argv[1:] or DEFAULT_IDS
    cases = [c for c in load_cases() if any(c["id"].startswith(i) or i in c["id"] for i in ids)]
    calls = []
    raw_request = llm.request

    def counted(cfg, system, user, *a, **kw):
        calls.append(f"{cfg['name']}:{'batch' if user.startswith('[') else 'single'}")
        return raw_request(cfg, system, user, *a, **kw)

    llm.request = counted
    raw = {"rules": [{"id": c["id"], "text": c["text"]} for c in cases]}
    t0 = time.monotonic()
    got = asyncio.run(compiler.compile_ruleset(raw))
    print(f"\ncompiled {len(got)}/{len(cases)} in {time.monotonic() - t0:.1f}s "
          f"with {len(calls)} LLM call(s): {', '.join(calls)}")

    passed = 0
    for c in cases:
        if c["id"] not in got:
            print(f"FAIL {c['id']}: not compiled (see [compile] log above)")
            continue
        notes = []
        if canon(c["expected"]) == canon(align_undefined(c["expected"], got[c["id"]], notes)):
            passed += 1
            print(f"ok   {c['id']}" + "".join(f"\n     note: {n}" for n in notes))
        else:
            print(f"FAIL {c['id']}\n  expected: {json.dumps(c['expected'], ensure_ascii=False)}"
                  f"\n  compiled: {json.dumps(got[c['id']], ensure_ascii=False)}")
    print(f"\n{passed}/{len(cases)} correct")
    sys.exit(0 if passed == len(cases) else 1)


if __name__ == "__main__":
    main()
