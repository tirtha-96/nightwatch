# Night Watch — instructions for Claude Code

Backend for Night Watch (RUET CSE Fest 2K27 AI Hackathon, Mission 01). Grading is automated and
exact: every HTTP status, error code, `decision`, `reason_codes`, `matched_rules`, `actions`,
`balance_after` and every value in `facts` is compared field by field with a reference service.
**Correctness beats everything.** Do not add features, fraud logic or "improvements" the spec does not define.

## Before changing anything
- Read `docs/architecture.md` and `docs/CLARIFICATIONS.md`. If the problem PDFs are in `docs/`,
  they are the source of truth: when anything here conflicts with them, the PDFs win; tell the user.
- If the spec is unclear, ask, and record the answer in `docs/CLARIFICATIONS.md`. Do not guess silently.

## Hard rules
- Standard library only (no pip dependencies) unless the user agrees otherwise.
- All state in memory; one process, one instance.
- Every `/decide` answers within 8 s. Never answer 500.
- No authentication on any endpoint.
- JSON types are strict: `true` is not `1`, `"7000"` is not `7000`.

## How to work
- One module at a time. Write or update the test first, then the code.
- After every change run: `python -m unittest discover -s tests` (offline, ~2 s). It must stay green.
- A wrong answer from the grader or a replay becomes a failing test before it is fixed.
- Do not change `nightwatch/prompt.md` without running `python tests/test_compiler.py` before and after.
- Do not commit `.env` or any key. Do not push unless the user asks.

## Map
`app.py` entry · `nightwatch/server.py` HTTP · `validate.py` 400 codes · `session.py` ordering,
duplicates, gaps · `pipeline.py` ledger and decisions · `features.py` keyword table · `engine.py`
rule evaluation · `compiler.py` + `llm.py` + `prompt.md` English → rule · `tests/` · `tools/replay.py` ·
`frontend/` demo dashboard at `/ui/` (plain JS, no build; it must never change `/health` or `/decide`).
