# Relay

A rule-based handover agent and memory vault for data teams (MKTG 4604 prototype).
When someone leaves, Relay reads their work (SQL, DAGs, notebooks, tickets, Slack), finds the logic nobody
explained, interviews the leaver only about those gaps, and builds runbooks plus a Q&A vault where every
answer cites its source.

## Run it

Relay is a website. Its Python runs **inside the browser** (Pyodide), so there is no server: the code you
analyze never leaves your computer.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python web/build.py                       # builds web/site/ (~19 MB, works offline after)
python3 -m http.server -d web/site 8000             # open http://localhost:8000
```

The steps are in the left sidebar, each labelled with the person who does it: **Setup** (manager: pick a demo team,
paste code or one of three unseen samples from `web/src/samples/`, link a public GitHub repo, or drop a .zip; choose a
2-minute or an up-to-45-minute interview) → **Interview** (leaver) → **Sign-off** (leaver checks, manager approves) →
**Ask Relay** (successor) → **Escalations** (leaver, then manager). Progress is saved in the browser (IndexedDB).

Every step can show **who decides what** ("How decisions are made here"): each decision is made by a fixed rule or by a person. Relay has no AI model.
Input it can't read (e.g. an `.R` file, or a `.py` that isn't Python) gets "Relay can't help with this input" and the
reason, never a guessed result.

Published to GitHub Pages by `.github/workflows/pages.yml` on every push to main (tests must pass first):
https://vichobug.github.io/relay/

CLI: `.venv/bin/python -m relay.handover corpora/airline` · Tests: `.venv/bin/python -m pytest -q` ·
Scores: `.venv/bin/python -m eval.score` (see `eval/test_set/README.md`)

## Fully rule-based

Relay makes no AI or API calls. Everything is deterministic and free to run:

| Step | How |
|---|---|
| Gap detection | regex + AST rules, then a coverage check (comments, docstrings, linked tickets/Slack) |
| Interview questions | templates in `relay/questions.py` (headline, context, sub-questions) |
| Q&A | BM25 search + graph links; quotes the leaver's answer or the best source line, always cited |

When nothing relevant is found, Relay says "I don't know" and escalates instead of guessing.

## Layout

```
web/src/            the website (index.html, app.js, style.css); web/build.py bundles it into web/site/
relay/web.py        JSON API the website calls (runs in the browser)
relay/notebook.py   reads .ipynb files
relay/ingest.py     1  ingest & parse -> work graph, citable chunks, skipped list
relay/gaps.py       2  gap detector, 3 interview planner
relay/handover.py   4  interview, 5 package writer, 6 sign-off, 8 escalation queue, state
relay/qa.py         7  cited Q&A (BM25 + graph expansion, extractive answers), Q&A log
relay/questions.py  interview question templates
relay/fetch.py      import a repo from a GitHub link or .zip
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
