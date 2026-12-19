# Night Watch — Architecture

## 1. Overview
```
Grader ──HTTPS──► Render (1 instance, python app.py)
                    │
                    ├─ GET  /health ─► {"status":"ok"}
                    ├─ GET  /ui/...  ─► demo dashboard (frontend/, whitelisted static files)
                    ├─ GET  /demo/sessions/{id} ─► read-only night state for the dashboard
                    └─ POST /decide
                         │
                 [1] validate.py ──400──► {"error": CODE}      (not stored, does not take the seq's turn)
                         │
                 [2] session.py  (per night)
                         ├─ no session yet?  SESSION_START creates it, else 400 UNKNOWN_SESSION
                         ├─ seq answered?    same payload → stored answer; different → 409 PAYLOAD_MISMATCH
                         ├─ seq buffered?    same payload → wait for its answer; different → 409
                         ├─ seq given up?    → 409 STALE_SEQ
                         ├─ unknown account  → 400 UNKNOWN_ACCOUNT
                         └─ buffer by seq → drain in seq order; a missing seq waits gap_timeout_ms
                         │
                 [3] pipeline.py (strict seq order, one event at a time)
                         ├─ RULES_UPDATE    → compiler.py (LLM) → ACK
                         ├─ ANALYST_VERDICT → close hold: FRAUD returns money + marks payee; LEGIT pays INTERNAL receiver
                         ├─ money in        → credit, APPROVE
                         ├─ other non-money → ACK
                         └─ money out (§10.2)
                               1 frozen  → DECLINE ACCOUNT_FROZEN
                               2 funds   → DECLINE INSUFFICIENT_FUNDS
                               3 facts (features.py) → rules (engine.py)
                               4 HOLD over hourly capacity → APPROVE HOLD_CAPACITY_EXCEEDED
                               5 freeze
                               6 move money, append to history, answer
                         │
                 [4] history: every processed valid event, in seq order (features read it)

Keep-alive: in-app self-ping (keepalive.py) + GitHub Action cron ──► GET /health
```

## 2. Modules
| File | Responsibility |
|---|---|
| `app.py` | Entry point only: `python app.py` |
| `nightwatch/server.py` | Tiny asyncio HTTP/1.1 server, routing, keep-alive connections, never 500 |
| `nightwatch/validate.py` | Body parsing and every session-independent 400 code; `payload_key` for duplicates |
| `nightwatch/session.py` | `Session` state, seq buffer, gap timer, duplicates, `decide()` |
| `nightwatch/pipeline.py` | Processing one event: ledger, holds, capacity, freeze, verdicts; `RulesHandle` |
| `nightwatch/features.py` | Every keyword of the table (features + built-in facts), computed from history |
| `nightwatch/engine.py` | Rule evaluation with strict JSON typing; combining several matches |
| `nightwatch/compiler.py` | English rule text → compiled rule; batching, cache (`rules_cache.json`) |
| `nightwatch/llm.py` | Providers (Anthropic / OpenAI-compatible), 429 cooldowns, retries, JSON extraction |
| `nightwatch/prompt.md` | The compiler's system prompt |
| `nightwatch/keepalive.py` | Self-ping of `RENDER_EXTERNAL_URL/health` |
| `frontend/` | Demo dashboard: `index.html`, `app.js`, `app.css`, `scenarios/*.json`. Never on the grading path |

## 3. State (all in memory, one process)
`SESSIONS[session_id] → Session`:
`balances`, `frozen`, `holds[seq]`, `hold_used[hour]`, `fraud_payees`, `history`, `by_seq`,
`responses[seq] = (status, body, payload_key)`, `buffer[seq] = (event, payload_key, future)`,
`next_seq`, `given_up`, `rules` (a `RulesHandle`). Ended nights are dropped an hour after SESSION_END.

## 4. Timing
- Every `/decide` answers within 8 s (`REQUEST_WAIT` = 7.6 s).
- A ruleset waits for the LLM up to `COMPILE_WAIT` (6.5 s); if it is not ready, the previous
  ruleset is used and compilation continues in the background (up to `LLM_RETRY_BUDGET`).
- Money events wait up to 5 s for a ruleset still compiling.

## 5. Decisions we made where the spec is silent
See [CLARIFICATIONS.md](CLARIFICATIONS.md). Each one has a test and, where useful, an env switch.
