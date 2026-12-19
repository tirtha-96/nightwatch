"""LLM access: provider config, HTTP calls, rate-limit cooldowns and retries.

Configure with env vars (or a git-ignored .env in the project root; real env vars win):
    LLM_PROVIDER = anthropic | openai        (openai = any OpenAI-compatible API:
                                              OpenAI, Groq, OpenRouter, Gemini's /openai endpoint...)
    LLM_API_KEY  = your key
    LLM_MODEL    = model name (e.g. claude-sonnet-5-5, gpt-4.1, gemini-2.5-flash, ...)
    LLM_BASE_URL = for openai-compatible providers (default https://api.openai.com/v1)
    LLM_TIMEOUT  = seconds per call (default 6.0; batch calls get +3s per rule)
    or just GROQ_API_KEY (+ GROQ_MODEL) / GEMINI_API_KEY (+ GEMINI_MODEL)

HTTP 429: that provider cools down for its retry-after (default 10s) and the next provider
(Gemini, when GEMINI_API_KEY is set) is tried at once. Waits happen only while every provider
is cooling down, and never past the caller's deadline. At most LLM_MAX_PARALLEL (default 2) at once.
"""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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


_load_dotenv(os.path.join(ROOT, ".env"))
_apply_key_aliases()

RETRY_BUDGET = float(os.environ.get("LLM_RETRY_BUDGET", "90"))  # seconds per compile, 429 waits included
DEFAULT_429_WAIT = 10.0
FALLBACK_ERROR_COOLDOWN = 60.0  # a fallback provider that fails (not 429) is skipped this long

# Per-provider cooldowns, shared by every LLM call of this process: after a 429 the provider is
# not used until its retry-after has passed (no retry stampede).
_sem = threading.BoundedSemaphore(max(1, int(os.environ.get("LLM_MAX_PARALLEL", "2"))))
_cool_lock = threading.Lock()
_cool_until = {}  # provider name -> time.monotonic() when it may be used again


def _cool_down(name, seconds):
    with _cool_lock:
        _cool_until[name] = max(_cool_until.get(name, 0.0), time.monotonic() + seconds)


def _ready_at(name):
    with _cool_lock:
        return _cool_until.get(name, 0.0)


def _http_json(url, headers, body, timeout):
    req_headers = {"User-Agent": "nightwatch/1.0", **headers}
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=req_headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def providers():
    """Primary LLM from LLM_*; plus Gemini as a fallback for 429s when GEMINI_API_KEY is set."""
    primary = {"name": "primary", "provider": os.environ.get("LLM_PROVIDER", "anthropic").lower(),
               "key": os.environ.get("LLM_API_KEY", ""), "model": os.environ.get("LLM_MODEL"),
               "base": os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")}
    out = [primary]
    gkey = os.environ.get("GEMINI_API_KEY", "")
    if gkey and gkey != primary["key"]:
        out.append({"name": "gemini", "provider": "openai", "key": gkey,
                    "model": os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite",
                    "base": "https://generativelanguage.googleapis.com/v1beta/openai"})
    return out


def request(cfg, system, user, timeout, max_tokens=1500):
    """One chat call. Returns the reply text. Raises urllib.error.HTTPError and others."""
    key = cfg["key"]
    if not key:
        raise RuntimeError("no API key: set LLM_API_KEY, GROQ_API_KEY or GEMINI_API_KEY (env or .env)")
    if cfg["provider"] == "anthropic":
        out = _http_json(
            "https://api.anthropic.com/v1/messages",
            {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            {"model": cfg["model"] or "claude-sonnet-5-5", "max_tokens": max_tokens, "temperature": 0,
             "system": system, "messages": [{"role": "user", "content": user}]},
            timeout)
        return "".join(b.get("text", "") for b in out.get("content", []))
    out = _http_json(
        cfg["base"].rstrip("/") + "/chat/completions",
        {"Authorization": f"Bearer {key}", "content-type": "application/json"},
        {"model": cfg["model"] or "gpt-4.1", "temperature": 0,
         "messages": [{"role": "system", "content": system},
                      {"role": "user", "content": user}]},
        timeout)
    return out["choices"][0]["message"]["content"]


def _retry_after(err):
    try:
        return max(1.0, float(err.headers.get("retry-after")))
    except (TypeError, ValueError, AttributeError):
        return DEFAULT_429_WAIT


def with_retry(call, parse, deadline, what, max_errors=2):
    """call(cfg) -> raw text, parse(raw) -> result.
    HTTP 429: that provider cools down for its retry-after (default 10s) and the next provider
    that is not cooling down (Gemini, if GEMINI_API_KEY is set) is tried at once. We only wait
    when every provider is cooling down, and never past `deadline`: if none will be ready by
    then, give up now. Other errors from the primary: at most `max_errors` attempts; a failing
    fallback is skipped for a while. Every failure is logged."""
    errors, last = 0, None
    while True:
        provs = providers()
        now = time.monotonic()
        ready = [p for p in provs if _ready_at(p["name"]) <= now]
        if not ready:
            until = min(_ready_at(p["name"]) for p in provs)
            if until > deadline:
                raise RuntimeError(
                    f"{what}: every provider is rate-limited for {until - now:.0f}s more, past the "
                    f"{RETRY_BUDGET:.0f}s budget ({max(0.0, deadline - now):.0f}s left); "
                    f"{'last error: ' + str(last) if last else 'cooling down after an earlier 429'}")
            print(f"[compile] {what}: all providers cooling down, waiting {until - now:.0f}s", flush=True)
            time.sleep(until - now)
            continue
        cfg = ready[0]
        primary = cfg is provs[0]
        try:
            with _sem:
                raw = call(cfg)
            res = parse(raw)
            if not primary:
                print(f"[compile] {what}: served by {cfg['name']} fallback", flush=True)
            return res
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 429:
                wait = _retry_after(e)
                _cool_down(cfg["name"], wait)
                print(f"[compile] {what}: 429 from {cfg['name']}, it cools down {wait:.0f}s", flush=True)
                continue
            err = e
        except Exception as e:
            last = err = e
        if not primary:
            _cool_down(cfg["name"], FALLBACK_ERROR_COOLDOWN)
            print(f"[compile] {what}: {cfg['name']} fallback failed ({err}), skipping it "
                  f"for {FALLBACK_ERROR_COOLDOWN:.0f}s", flush=True)
            continue
        errors += 1
        if errors >= max_errors:
            raise RuntimeError(f"{what}: {last}")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(f"{what}: retry budget of {RETRY_BUDGET:.0f}s used up, last error: {last}")
        print(f"[compile] {what}: error ({last}), retrying", flush=True)
        time.sleep(min(1.0, remaining))


def extract_json(s):
    s = s.strip()
    s = re.sub(r"^```(?:json)?|```$", "", s, flags=re.M).strip()
    i, j = s.find("{"), s.rfind("}")
    return json.loads(s[i:j + 1])


def extract_json_array(s):
    """Parse a batch reply. Returns (items, complete). A reply cut off mid-array (output token
    limit) still yields every item that was finished; complete=False tells the caller."""
    s = re.sub(r"^```(?:json)?|```$", "", s.strip(), flags=re.M).strip()
    i = s.find("[")
    if i < 0:
        raise ValueError("batch output has no JSON array")
    dec, pos, items = json.JSONDecoder(), i + 1, []
    while True:
        while pos < len(s) and s[pos] in " \t\r\n,":
            pos += 1
        if pos >= len(s):
            break  # cut off
        if s[pos] == "]":
            return items, True
        try:
            obj, pos = dec.raw_decode(s, pos)
        except ValueError:
            break  # cut off inside an item
        items.append(obj)
    if not items:
        raise ValueError("batch output cut off before the first rule")
    return items, False
