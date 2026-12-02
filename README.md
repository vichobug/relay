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

In the app: **Setup** → *Run ingest + gap detection*, then **Interview** (leaver), **Package & sign-off**
(leaver + manager), **Ask Relay** (successor), **Escalations** (owner).

CLI only: `.venv/bin/python -m relay.handover corpus` · Tests: `.venv/bin/python -m pytest -q`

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
corpus/             synthetic energy-utility data team (what Relay reads)
eval/               hidden answer key + gold questions (Relay code must never read it)
out/                generated (gitignored)
```
