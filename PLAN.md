# Relay build plan (Route B: thin end-to-end first, then deepen)

Dates are owned by the team; this file tracks order and gates only.

## Status

| Step | What | Status |
|---|---|---|
| B1 | Thin end-to-end: modules 1-8 + Streamlit app, offline mode | **Done.** 24 tests pass, every page smoke-tested |
| B1b | Two demo teams (music-streaming data science, airline commercial analytics) replace the energy corpus; team picker in Setup | **Done** |
| B2 | Real API key in `.env` (and Streamlit Cloud secrets); check online gap judge + LLM answers on both demo teams | Waiting on key |
| B3 | Test corpus in the same style as `corpora/airline` (~15 SQL models, 1-2 DAGs, 4 notebooks, ~30 tickets, Slack) + 15-20 seeded gaps + 30 gold questions, written by someone who does not build modules 2/7 | **Next, needs a teammate** |
| B4 | Eval harness: gap recall/precision (Goal 3), answer accuracy vs plain RAG and RAG+interview baselines (Goal 2); add embeddings to retrieval (offline matching misses paraphrases) | Not started |
| B5 | Iterate on weak spots from B4; timed human interview (Goal 4) | Not started |
| B6 | Learning loop (module 9: per-pattern weights from Q&A outcomes), demo polish, slides | Not started |

Cut order if behind (from the spec): escalation is a plain list → learning loop is logging only →
sign-off is one approve button → the interview leaver is an LLM reading the answer key, with one human run timed for Goal 4.

## Keeping the eval honest

- `corpora/` holds only what Relay may see. The answer key lives in `eval/`; no module may read it
  (`tests/test_eval_isolation.py` enforces this).
- **Known contamination:** the demo keys in `eval/streaming` and `eval/airline` were written by the builder of the
  gap rules, and two demo questions were reworded after seeing retrieval fail on paraphrases.
  Do not report scores on them. Report Goal 2/3 numbers only on the B3 corpus written by a teammate.

## Decisions taken (change if the team disagrees)

- **LLM:** Claude Opus 5.5 (`claude-opus-5-5`) through `relay/llm.py`, which logs every call (R-LOG-01).
  A dummy key (`sk-ant-dummy...`) switches Relay to offline mode instead of failing.
- **Python 3.12.** **Storage:** one JSON state file + JSONL logs in `out/`; SQLite if multiple handovers are needed.
- **One question per gap** (R-BURD-02): two literals on one line become one question; separate lines are separate gaps.
- **Workstream → model** mapping is by name overlap (e.g. "capacity" → `fct_capacity`); unmatched workstreams
  show a placeholder runbook.
