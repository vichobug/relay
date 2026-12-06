# Relay test set: instructions for the key writer

You are writing the **answer key** Relay will be graded against. Relay reads a data-science repo, flags the
decisions nobody explained, interviews the person leaving, and then answers a successor's questions.
Your key says what it *should* find and what the right answers are.

**Rule #1: don't look at Relay's code, rules or output before you finish.** If you know what Relay looks
for, the key stops being a fair test. Work only from the repo and the methodology article.

## The three repos

Use exactly these versions (the links are pinned to a commit, so line numbers won't move):

| Folder | Repo (pinned) | Read for the "why" |
|---|---|---|
| `redlining/` | https://github.com/the-markup/investigation-redlining/tree/4e6b03ff246e3743e9b9c88ef85509cfaefcb718 | The Markup, "How We Investigated Racial Disparities in Federal Mortgage Data" |
| `compas/` | https://github.com/propublica/compas-analysis/tree/bafff5da3f2e45eca6c2d5055faad269defd135a | ProPublica, "How We Analyzed the COMPAS Recidivism Algorithm" |
| `nfl_elo/` | https://github.com/fivethirtyeight/nfl-elo-game/tree/fbec1afa38ece5befe24fb21be8ddba8eb160fe6 | FiveThirtyEight, "How Our NFL Predictions Work" |

Only `.py`, `.ipynb` and `.sql` files count. Ignore everything else (R scripts, CSVs, READMEs).

Pretend you are inheriting the repo from its author on their last day. Each folder has two spreadsheets.
Open them in Excel or Google Sheets and save as CSV. **Delete or keep the EXAMPLE rows; they are ignored either way.**

## Sheet 1: `gaps.csv`, decisions you would need the author to explain

One row per line of code where you'd think "why did they do it this way?" and **the code and its comments
don't say why.** Typical ones:
- a filter that drops rows (`df[df.days_b_screening_arrest <= 30]`)
- a cut-off, threshold or bucket boundary
- a hard-coded number that changes results (a window, a weight, a K-factor)
- a date range, an allowlist of categories, a setting passed to a model

Not gaps: things a competent successor understands without help (`df.dropna()` on an ID column, unit
conversions, plotting styles, random seeds), or anything a nearby comment already explains.

| Column | What to write |
|---|---|
| `id` | `R-01`, `R-02`… (`C-` for compas, `N-` for nfl_elo) |
| `file` | path inside the repo, e.g. `Compas Analysis.ipynb` or `src/forecast.py` |
| `code` | **copy-paste the line exactly** (or a unique part of it). The script finds it by this text, so no line numbers needed. For a notebook, copy from the cell. |
| `what` | the decision in plain words: "drops cases where the arrest is more than 30 days from the screening" |
| `why` | the real reason, **at least one full sentence**, from the article. This is used as the author's interview answer. If the article doesn't say, write your best understanding and start with `GUESS:` |

Expect roughly 8–20 rows for redlining and compas, fewer for nfl_elo. Be thorough: a decision you forget
makes Relay look wrong when it flags it.

## Sheet 2: `questions.csv`, what a successor would ask

About 10 questions per repo, phrased the way a new analyst would ask them in Slack. Mix:
- **6–7 "why" questions** whose answer is in your `why` column ("Why do we drop people with a screening
  more than 30 days from arrest?")
- **3–4 "what/where" questions** answered by the code itself ("Which file has the two-year recidivism data?")

| Column | What to write |
|---|---|
| `id` | `RQ-01`… |
| `question` | the question, in your own words (don't copy the code's variable names) |
| `answer` | the correct answer, one or two sentences |
| `keywords` | 1–3 words or numbers a correct answer **must** contain, separated by `;` e.g. `30;arrest`. Leave empty only if no exact words fit (it then gets checked by hand). |
| `source_file` + `source_code` | where the answer is in the code (same as `file`/`code` above). Leave empty for "why" questions. |
| `from_gap` | for "why" questions: the `gaps.csv` id whose `why` answers it, e.g. `C-03` |

## When you're done

Tell the team. Running `.venv/bin/python -m eval.score` grades Relay and prints the scores. It also writes
`out/eval/<repo>/unmatched_flags.csv`: things Relay flagged that aren't in your key. **Then** (and only then)
look through it and mark `fair_question?` yes/no. A "yes" means your key missed it; add it to `gaps.csv` and
re-run, and note how many you added in the report.
