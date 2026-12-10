# Night Watch — real-time rule engine

Byte City AI Hackathon (RUET CSE Fest 2K27), Mission 01.

This is pure Python 3.10+ with **no dependencies**. One process holds every night in memory.

## Run locally
```bash
export LLM_PROVIDER=anthropic          # or: openai  (any OpenAI-compatible API)
export LLM_API_KEY=...                 # your key
export LLM_MODEL=claude-sonnet-5-5     # pick a strong model; accuracy > speed
# for OpenAI-compatible: export LLM_BASE_URL=https://api.groq.com/openai/v1   (or OpenRouter, Gemini /openai ...)
python app.py                          # PORT env, default 8000
python replay.py Night_Watch_Night_0.json http://localhost:8000
```
Locally you can instead put the `LLM_*` settings in a `.env` file next to `compiler.py` (git-ignored; real env vars override it).
A bare `GROQ_API_KEY` (optional `GROQ_MODEL`, default `openai/gpt-oss-120b`) or `GEMINI_API_KEY` also works; with both set, Gemini is the fallback on 429.
Quick live check (config + one 4-rule batch, cache skipped): `python check_llm.py`.
Compiler accuracy test: `python tests/test_compiler.py` (25 tricky rule texts in `tests/rule_texts.json`, cache skipped).
Test one rule text: `python compiler.py "If the customer's SIM was swapped ..."`

## Deploy (Render / Railway / Koyeb / Fly / any VPS)
* Start command: `python app.py`. The platform sets `PORT`.
* **1 instance, 1 worker.** State is in memory, so it must not be scaled out.
* Set the `LLM_*` env vars there.
* It must stay awake for 48 h. Render free tier sleeps when idle, so use a paid or always-on plan, or ping `/health` every 5 min.

## How it works
| Part | File | Notes |
|---|---|---|
| HTTP server (`GET /health`, `POST /decide`) | app.py | asyncio, keep-alive |
| Validation → 400 codes | app.py `validate` | MALFORMED_JSON, MISSING_FIELD, INVALID_FIELD, UNKNOWN_TYPE, UNKNOWN_SESSION, UNKNOWN_ACCOUNT |
| Ordering | app.py `decide/drain/gap_wait` | buffers by seq; waits `gap_timeout_ms` for a missing seq, then gives it up → later copy gets 409 STALE_SEQ |
| Idempotency | app.py | stored response per seq; same payload (ignoring received_at) → same answer, different → 409 PAYLOAD_MISMATCH |
| Ledger | app.py `process` | available balance, holds, capacity per Dhaka hour, freeze, verdicts, INTERNAL credits |
| Facts & features | features.py | every keyword of the table, computed generically from history |
| Rule engine | engine.py | strict JSON typing (true ≠ 1), missing → false, NFC + lower for contains_any |
| English → rule | compiler.py | LLM, one batch call per ruleset (chunks of `LLM_BATCH_MAX`=4, failed items retried alone), cached by text in `rules_cache.json`. On 429 the provider cools down for `retry-after` (else 10 s) and Gemini (if set) is tried at once; it waits only when every provider is cooling down and never past `LLM_RETRY_BUDGET`=90 s (a longer cooldown means give up now, logged); at most `LLM_MAX_PARALLEL`=2 calls at once |

## Assumptions to confirm
* **Several matching rules:** decision = most severe (DECLINE > HOLD > APPROVE), reason_codes = reasons of the matched rules in order, de-duplicated. Change with `DECISION_MODE=first|last`.
* **Compile failure:** answer ACK (the expected answer) and keep the previous ruleset. Set `USE_422=1` to answer 422 instead.
* **Duplicate detection** ignores `received_at`.
