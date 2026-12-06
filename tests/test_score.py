"""The scoring harness (eval/score.py) on a tiny made-up repo and key. No network."""
import csv
import io
import zipfile

import nbformat

from eval import score
from relay import fetch


def _zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, t in files.items():
            z.writestr("proj-main/" + n, t)
    return buf.getvalue()


def _csv(path, header, rows):
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def test_scores_a_small_repo(tmp_path):
    nb = nbformat.v4.new_notebook()
    nb.cells = [nbformat.v4.new_markdown_cell("Load"), nbformat.v4.new_code_cell("df = df[df.region != 'EU']")]
    corpus = fetch.from_zip(_zip({
        "src/clean.py": "import pandas as pd\n\n"
                        "def load():\n    df = pd.read_csv('data/loans.csv')\n"
                        "    df = df[df.loan_amount < 5_000_000]\n    return df\n",
        "src/model.py": "def score(x):\n    return x * 2\n",
        "eda.ipynb": nbformat.writes(nb),
    }), "proj.zip", tmp_path / "repos")
    fetch.write_context(corpus, team="T", company="C", leaver="L", successor="S", manager="M",
                        last_day="2099-12-31", workstreams=["."])

    key = tmp_path / "key"
    key.mkdir()
    why = "Loans of five million or more are commercial deals, which the methodology leaves out on purpose."
    _csv(key / "gaps.csv", ["id", "file", "code", "what", "why"], [
        ["EXAMPLE-1", "x.py", "nothing", "ignored", "ignored"],
        ["K-1", "src/clean.py", "df[df.loan_amount < 5_000_000]", "drops big loans", why],
        ["K-2", "eda.ipynb", "df.region != 'EU'", "drops EU", "EU data is covered by another team's report."],
        ["K-3", "src/model.py", "return x * 2", "doubles the score", "GUESS: scaling to match the old system."],
    ])
    _csv(key / "questions.csv", ["id", "question", "answer", "keywords", "source_file", "source_code", "from_gap"], [
        ["Q-1", "Why are loans above five million dropped?", "commercial", "commercial", "", "", "K-1"],
        ["Q-2", "Which csv file do the loans come from?", "data/loans.csv", "loans.csv", "src/clean.py",
         "pd.read_csv('data/loans.csv')", ""],
    ])

    res = score.score_repo("t", corpus, key, tmp_path / "out")
    assert res["key_problems"] == [] and res["key_decisions"] == 3
    assert {m["id"] for m in res["missed_decisions"]} == {"K-3"}          # `x * 2` is not something Relay flags
    assert round(res["gap_recall"], 2) == 0.67 and res["gap_precision"] == 1.0
    # the interview answer (key `why`) answers Q-1; plain search over code alone cannot
    assert res["relay_accuracy"] == 1.0 and res["plain_accuracy"] == 0.5
    assert (tmp_path / "out" / "answers.csv").exists() and (tmp_path / "out" / "unmatched_flags.csv").exists()


def test_key_typos_are_reported(tmp_path):
    corpus = fetch.from_zip(_zip({"a.py": "X = 5\n"}), "p.zip", tmp_path / "repos")
    fetch.write_context(corpus, team="T", company="C", leaver="L", successor="S", manager="M",
                        last_day="2099-12-31", workstreams=["."])
    key = tmp_path / "key"
    key.mkdir()
    _csv(key / "gaps.csv", ["id", "file", "code", "what", "why"],
         [["K-1", "a.py", "Y = 6", "", ""], ["K-2", "b.py", "X = 5", "", ""]])
    res = score.score_repo("t", corpus, key, tmp_path / "out")
    assert len(res["key_problems"]) == 2 and res["key_decisions"] == 0
