# Night Watch — real-time rule engine

Byte City AI Hackathon (RUET CSE Fest 2K27), Mission 01.

A real-time fraud rule engine: it takes a night of bank events, compiles the risk desk's English
rules into exact JSON rules with an LLM, and answers every event with a decision, reasons, the
facts it used and the balance after. Pure Python 3.10+ standard library, **no dependencies**.
One process holds every night in memory.

## Run locally
```bash
cp .env.example .env                   # then put your LLM key in .env
python app.py                          # PORT env, default 8000
python tools/replay.py tests/night0.json http://localhost:8000
```

## Demo dashboard
Open **http://localhost:8000/ui/** (or `/ui/` on the deployed URL). Pick a scenario and press
**Play**: every event goes to the real `/decide`, and the page shows the answers live:
- balances, frozen accounts, open holds and the analyst-hold meter for the hour;
- a timeline of decisions in arrival order (out-of-order waves and resends are tagged);
- **Why?**: for any event, each rule's conditions checked one by one against the facts, the money
  that moved, and, for Night 0, a field-by-field check against the reference answer;
- **Rules**: the desk's English text next to the JSON the LLM compiled;
- **Send your own transfer** in the middle of a night.

Scenarios live in `frontend/scenarios/` (same format as `tests/night0.json`; a `note` per delivery
is shown as narration). Plain HTML/CSS/JS, no build step; the server serves it from `frontend/`.

## Test
```bash
python -m unittest discover -s tests   # 63 offline tests, ~2 s, no LLM key needed
python tests/test_compiler.py          # LLM compiler on 25 tricky rule texts (needs a key)
python tools/check_llm.py              # quick live check of the LLM config
python -m nightwatch.compiler "If the customer's SIM was swapped ..."   # compile one text
```

## How it works
```
POST /decide → validate (400) → session: order by seq, duplicates (409), gaps
             → pipeline: frozen → funds → facts + rules → hold capacity → freeze → ledger
```
| Part | File |
|---|---|
| HTTP server (`GET /health`, `POST /decide`) | `nightwatch/server.py` |
| Validation → 400 codes | `nightwatch/validate.py` |
| Ordering, duplicates, gap timeout, STALE_SEQ | `nightwatch/session.py` |
| Ledger, holds, capacity, freeze, verdicts | `nightwatch/pipeline.py` |
| Facts and features (keyword table) | `nightwatch/features.py` |
| Rule evaluation (strict JSON typing) | `nightwatch/engine.py` |
| English → rule (LLM, batched, cached) | `nightwatch/compiler.py`, `llm.py`, `prompt.md` |
| Demo dashboard (`/ui/`) and read-only `GET /demo/sessions/{id}` | `frontend/`, `nightwatch/server.py`, `session.snapshot` |

Details: [docs/architecture.md](docs/architecture.md). Build, test, deploy and how we work with
Claude Code: [docs/build.md](docs/build.md). Spec questions and our choices:
[docs/CLARIFICATIONS.md](docs/CLARIFICATIONS.md).

## LLM configuration
| Env var | Meaning |
|---|---|
| `LLM_PROVIDER` | `anthropic` or `openai` (any OpenAI-compatible API) |
| `LLM_API_KEY`, `LLM_MODEL`, `LLM_BASE_URL` | key, model, base URL for OpenAI-compatible APIs |
| `GROQ_API_KEY` / `GEMINI_API_KEY` | shortcut instead of `LLM_*`; Gemini is also the fallback on 429 |
| `LLM_BATCH_MAX` (4), `LLM_MAX_PARALLEL` (2), `LLM_RETRY_BUDGET` (90 s), `LLM_TIMEOUT` (6 s) | batching and rate limits |

Compiled rules are cached by exact text in `rules_cache.json`.

## Deploy (Render)
`render.yaml`: start `python app.py`, **1 instance, 1 process** (state is in memory). Set the
`LLM_*` env vars in the dashboard. The service pings its own `/health` every 10 min
(`RENDER_EXTERNAL_URL`), and `.github/workflows/keepalive.yml` pings it from outside once the
`NIGHTWATCH_URL` repository secret is set.

## Built with AI
Built with Claude Code. At runtime an LLM compiles the English rule texts (see `nightwatch/prompt.md`).
