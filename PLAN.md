# Relay build plan

Working assumption: final presentation around **Dec 9, 2026** (confirm). Today is Nov 27, so about 12 days.
Order follows the spec: the graded goals (2: answer quality, 3: gap detection) are built and measured first.

## Phases

| # | Dates | Build | Gate before moving on |
|---|-------|-------|-----------------------|
| 0 | Nov 27–28 | Repo, LLM wrapper with logging, starter corpus, **module 1 ingest & parse** | `python -m relay.ingest corpus` builds a graph with zero unexpected skips; tests pass |
| 1 | Nov 29–Dec 1 | Full test corpus (≈15 SQL models, 1–2 DAGs, 4 notebooks, ~30 tickets, Slack) + **hidden answer key** + 30 gold questions | Answer key written and frozen *before* modules 2 and 7 exist |
| 2 | Nov 30–Dec 2 | **Module 2 gap detector** + **module 3 interview planner** | Recall/precision measured against answer key (target ≥70/70) |
| 3 | Dec 1–4 | **Module 7 cited Q&A** + citation checker + plain RAG baseline (+ RAG-with-interview baseline) | Score on 30 gold questions (target ≥80%, +20 pts over baseline) |
| 4 | Dec 3–6 | **Modules 4, 5, 6** interview, package writer, sign-off, in one Streamlit app | One full end-to-end run on the corpus (Goal 1) |
| 5 | Dec 6–7 | Module 8 escalation (simple queue), module 9 logging, timed human interview (Goal 4) | All four class metrics have numbers |
| 6 | Dec 8–9 | Demo script, slides, rehearsal | — |

Cut order if behind (from the spec): escalation becomes a plain list → learning loop is logging only → sign-off is one approve button → the leaver in the interview is an LLM reading the answer key, with one human run timed for Goal 4.

## Keeping the eval honest

The spec says whoever writes the gold questions and seeds the gaps must not build modules 2 or 7. With the group not up to speed:
- `corpus/` holds only what Relay is allowed to see. The answer key lives in `eval/` and **no module may import or read it**. `tests/test_eval_isolation.py` enforces this.
- **Ask one teammate to write the 30 gold questions** (in `eval/gold_questions.jsonl`) without looking at module code. That's the easiest way for someone to get involved, and it keeps Goal 2 honest.

## Decisions taken (change if the team disagrees)

- **LLM:** Claude Opus 5.5 (`claude-opus-5-5`) via the Anthropic Python SDK, all calls through `relay/llm.py`, which logs every call (R-LOG-01).
- **Python 3.12** (the spec says 3.11; 3.12 is fine for every dependency).
- **Storage:** JSON/JSONL files in `out/` for now; SQLite once the vault and escalation queue exist.
- **Spec fixes applied in the corpus:** the site 17 exclusion and the 2024-03-01 start date are two separate gaps, so each question asks one thing (R-BURD-02).

## Layout

```
relay/          the product (one file per module as it gets built)
corpus/         synthetic energy-utility data team (what Relay reads)
eval/           answer key + gold questions (Relay never reads this)
tests/
out/            generated artifacts (graph, chunks, skipped list) — gitignored
```
