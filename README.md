# Relay

An AI handover agent and memory vault for data teams (MKTG 4604 prototype).
When someone leaves, Relay reads their work (SQL, DAGs, notebooks, tickets, Slack), finds the logic nobody
explained, interviews the leaver only about those gaps, and builds runbooks plus a Q&A vault where every
answer cites its source.

## Run it

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env            # then put a real ANTHROPIC_API_KEY in .env (optional, see below)
.venv/bin/streamlit run app.py  # opens http://localhost:8501
```

In the app: **Setup** → pick a team → *Run ingest + gap detection*, then **Interview** (leaver), **Package & sign-off**
(leaver + manager), **Ask Relay** (successor), **Escalations** (owner).

CLI only: `.venv/bin/python -m relay.handover corpora/airline` · Tests: `.venv/bin/python -m pytest -q`

## Offline vs online

| | Offline (dummy key, the default) | Online (real key in `.env`) |
|---|---|---|
| Gap detection | rules + coverage check | rules + coverage check + LLM judge and phrasing |
| Q&A | extractive: quotes the leaver's answer or the best source line | LLM answers only from retrieved sources; citation checker drops invalid ids |
| Cost | free | API usage, logged per call in `out/llm_calls.jsonl` |

Both modes escalate when nothing relevant is found, and never answer from general knowledge.

## Layout

```
app.py              Streamlit UI (one page per role)
relay/ingest.py     1  ingest & parse -> work graph, citable chunks, skipped list
relay/gaps.py       2  gap detector, 3 interview planner
relay/handover.py   4  interview, 5 package writer, 6 sign-off, 8 escalation queue, state
relay/qa.py         7  cited Q&A (BM25 + graph expansion + citation checker), Q&A log
relay/llm.py        every LLM call, logged; offline when the key is a dummy
corpora/streaming/  Tempo, a music-streaming app's data science team (churn model, listener features)
corpora/airline/    Bluefin Airways' commercial analytics team (bookings report, route revenue, loyalty)
eval/<team>/        demo answer keys + demo questions (Relay code must never read eval/)
out/                generated (gitignored)
```

## Demo data

Both teams are fictional and use plain business logic, so a non-technical audience can follow along.
Each has 8-9 unexplained decisions for Relay to find, 3 decisions that *are* documented (so it should skip them),
fake secrets to redact, and a private DM it must not read. To demo: run Setup, paste the `why` answers from
`eval/<team>/demo_key.json` in the Interview, then ask the `demo_questions` on Ask Relay.

The demo keys were written by the same person who wrote the gap rules, so they are **not** a valid test.
Goal 2/3 scores need a separate test set written by a teammate (see PLAN.md).
