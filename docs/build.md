# Night Watch — Build, test and deploy

## 1. Stack
Python 3.10+ standard library only (no dependencies) · asyncio HTTP server · in-memory state · Render.

## 2. Repo layout
```
nightwatch/                 (repo root)
├─ app.py                   entry point: python app.py
├─ nightwatch/              the service (see docs/architecture.md)
│  ├─ server.py  validate.py  session.py  pipeline.py
│  ├─ features.py  engine.py
│  ├─ compiler.py  llm.py  prompt.md
│  └─ keepalive.py
├─ tests/                   unittest, no LLM needed (helpers.py stubs the compiler)
│  ├─ test_validate.py  test_session.py  test_pipeline.py
│  ├─ test_features.py  test_engine.py  test_night0.py  test_scenarios.py
│  ├─ test_compiler.py      real LLM, needs a key (slow, costs tokens)
│  ├─ night0.json  rule_texts.json
├─ frontend/                demo dashboard at /ui/ (no build step) + scenarios/*.json
├─ tools/                   replay.py (against a running server), check_llm.py
├─ docs/                    architecture.md  build.md  CLARIFICATIONS.md  (+ the problem PDFs)
├─ .github/workflows/keepalive.yml
├─ CLAUDE.md                rules Claude Code reads at the start of every session
├─ render.yaml  Procfile  requirements.txt  .env.example  rules_cache.json
```

## 3. Test
```bash
python -m unittest discover -s tests          # fast, offline: run after EVERY change
python tests/test_compiler.py                 # the LLM compiler on 25 tricky texts (needs a key)
python tools/check_llm.py                     # quick live check of the LLM config
```
Against a running server (also the deployed one):
```bash
python app.py                                 # PORT env, default 8000
python tools/replay.py tests/night0.json http://localhost:8000
```

## 4. Deploy (Render)
`render.yaml` describes the service: start `python app.py`, **1 instance**. Set `LLM_API_KEY`
(and `LLM_PROVIDER`, `LLM_MODEL`) in the Render dashboard. Never commit keys; `.env` is git-ignored.
Keep-alive: Render sets `RENDER_EXTERNAL_URL`, and `nightwatch/keepalive.py` pings it every 10 min.
For a second pinger, add the repo secret `NIGHTWATCH_URL` so `.github/workflows/keepalive.yml` runs.

## 5. Working with Claude Code (how to get good results)
What makes the difference is the input, not the model:
1. **Give it the spec.** Put the problem statement and rule language PDFs in `docs/`. CLAUDE.md
   tells Claude to read them; the PDFs win over anything else.
2. **One module per prompt, with its tests.** For example:
   *"Read docs/architecture.md and the PDFs. In nightwatch/pipeline.py, handle X per §10.2. Add a
   test in tests/test_pipeline.py first, then make it pass. Run the whole suite."*
3. **Every bug becomes a test.** When the grader or a replay shows a wrong answer, first add a
   failing test with that exact event, then fix.
4. **Write down organiser answers** in docs/CLARIFICATIONS.md, with a test.
5. **Small commits**, one feature or fix each, after the tests pass.
6. Before deploying: full test suite, then `tools/replay.py` against the deployed URL.
