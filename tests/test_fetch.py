"""Importing a real repo (GitHub link or zip). No network: zips are built in memory."""
import io
import json
import zipfile
from pathlib import Path

import nbformat
import pytest

from relay import fetch
from relay.gaps import _candidates_for_lines
from relay.handover import Handover
from relay.ingest import ingest, parse_sql


def make_zip(files: dict[str, str], top: str = "proj-main/") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(top + name, text)
    return buf.getvalue()


def notebook(*cells: tuple[str, str]) -> str:
    nb = nbformat.v4.new_notebook()
    nb.cells = [nbformat.v4.new_markdown_cell(src) if kind == "md" else nbformat.v4.new_code_cell(src)
                for kind, src in cells]
    return nbformat.writes(nb)


DS_REPO = {
    "README.md": "# Churn\n\nPredicts which subscribers cancel next month.\n\n## Run\n\n    python src/train.py\n",
    "src/train.py": (
        '"""Train the churn model."""\n'
        "import pandas as pd\n"
        "\n"
        "THRESHOLD = 0.35\n"
        "\n"
        "def load():\n"
        "    df = pd.read_parquet('data/subs.parquet')\n"
        "    return df[df.tenure_days >= 14]\n"
        "\n"
        'if __name__ == "__main__":\n'
        "    df = load()\n"
        "    df = df[df.plan != 'trial']\n"
    ),
    "notebooks/eda.ipynb": notebook(("md", "Look at churn by plan."), ("code", "df = df[df.age > 17]")),
    "node_modules/junk.py": "x == 5\n",
    ".github/workflows/ci.yml": "on: push\n",
}


def test_parse_github_url():
    assert fetch.parse_github_url("https://github.com/a/b") == ("a", "b", "HEAD", "")
    assert fetch.parse_github_url("https://github.com/a/b.git") == ("a", "b", "HEAD", "")
    assert fetch.parse_github_url("https://github.com/a/b/tree/dev/src/x/") == ("a", "b", "dev", "src/x")
    with pytest.raises(fetch.FetchError):
        fetch.parse_github_url("https://gitlab.com/a/b")


def test_unpack_strips_top_folder_and_noise(tmp_path):
    d = fetch.from_zip(make_zip(DS_REPO), "churn.zip", tmp_path)
    got = sorted(p.relative_to(d / "repo").as_posix() for p in (d / "repo").rglob("*") if p.is_file())
    assert got == ["README.md", "notebooks/eda.ipynb", "src/train.py"]


def test_unpack_subfolder_only(tmp_path):
    d = fetch._unpack(make_zip(DS_REPO), tmp_path / "x", "src")
    assert [p.name for p in (d / "repo").iterdir()] == ["train.py"]


def test_zip_slip_is_ignored(tmp_path):
    data = make_zip({"ok.py": "x = 1\n", "../../evil.py": "boom\n"}, top="")
    d = fetch.from_zip(data, "x.zip", tmp_path)
    assert not (tmp_path.parent / "evil.py").exists()
    assert (d / "repo" / "ok.py").exists()


def test_rejects_repo_without_code(tmp_path):
    with pytest.raises(fetch.FetchError, match="nothing for Relay"):
        fetch.from_zip(make_zip({"README.md": "hi"}), "docs.zip", tmp_path)


def test_suggest_workstreams(tmp_path):
    d = fetch.from_zip(make_zip(DS_REPO), "churn.zip", tmp_path)
    assert fetch.suggest_workstreams(d) == ["notebooks", "src"]


def test_end_to_end_on_imported_repo(tmp_path):
    d = fetch.from_zip(make_zip(DS_REPO), "churn.zip", tmp_path / "repos")
    fetch.write_context(d, team="DS", company="Churn Co", leaver="A", successor="B", manager="C",
                        last_day="2026-12-31", workstreams=["src", "notebooks"])
    h = Handover(tmp_path / "out")
    s = h.setup(d)
    ids = {c["id"]: c for c in h.chunks}
    # module-level code (constants, __main__ block) is citable; README and other non-code files are not read
    assert not any(c["path"].endswith("README.md") for c in h.chunks)
    assert any(x["path"] == "repo/README.md" and x["reason"].startswith("not accepted") for x in s["skipped"])
    assert any(c["kind"] == "python" and "THRESHOLD" in c["text"] for c in ids.values())
    snippets = {g["snippet"] for g in s["gaps"]}
    assert "return df[df.tenure_days >= 14]" in snippets
    assert "df = df[df.plan != 'trial']" in snippets
    assert "df = df[df.age > 17]" in snippets
    assert not any("__name__" in x for x in snippets)
    pkg = h.package()
    rb = pkg["runbook: src"]
    assert "Train the churn model." in rb          # purpose from the module docstring
    assert "read_parquet('data/subs.parquet')" in rb
    assert "OPEN GAP" in rb
    assert "runbook: notebooks" in pkg
    ans = h.qa().ask("Which parquet file does the churn training load?")
    assert not ans.escalated and ans.sources[0].startswith("repo/src/train.py")


def test_dbt_jinja_falls_back_to_refs():
    sql = ("{% set ms = ['a', 'b'] %}\nselect {% for m in ms %} sum(case when x = '{{ m }}' then 1 end) "
           "as {{ m }}_n, {% endfor %} 1 from {{ ref('stg_orders') }} join {{ source('raw', 'pay') }} using (id)")
    assert parse_sql(sql) == ["raw.pay", "stg_orders"]


def test_template_literals_and_boilerplate_not_flagged():
    lines = ["sum(case when payment_method = '{{ payment_method }}' then amount end)"]
    assert _candidates_for_lines(lines, "sql") == []
    assert _candidates_for_lines(['if __name__ == "__main__":', "if len(sys.argv) > 1:"], "python") == []


# --------------------------------------------------------------------------- constants, defaults, settings

from relay.gaps import _ast_candidates  # noqa: E402


def test_ast_rules_find_decisions_and_skip_the_obvious():
    src = '''N_TRIALS = 5000
MS_TO_KNOTS = 1.94384
EARTH_RADIUS_NM = 3440.065
DEBUG = 1
_PRIVATE = 7


def plan(crew, percentile=95, contingency_days: float = 3.0, verbose=0):
    model = fit(X, y, max_depth=6, random_state=42)
    plt.figure(figsize=(8, 4), dpi=150)
    twa = wind_to_twa(w, course_bearing_deg=180.0)
    return model
'''
    got = {(p, m["name"], lits[0]) for _, p, lits, m in _ast_candidates(src)}
    assert got == {("constant", "N_TRIALS", "5000"), ("default", "percentile", "95"),
                   ("default", "contingency_days", "3.0"), ("setting", "max_depth", "6")}


def test_repeated_constant_becomes_one_question(tmp_path):
    files = {"a.py": "PERCENTILE = 95\nprint(PERCENTILE)\n", "b.py": "PERCENTILE = 95\nprint(PERCENTILE)\n",
             "lib.py": "def plan(percentile=95):\n    return percentile\n"}
    d = fetch.from_zip(make_zip(files), "rep.zip", tmp_path / "repos")
    fetch.write_context(d, team="T", company="C", leaver="A", successor="B", manager="M",
                        last_day="2026-12-31", workstreams=["."])
    s = Handover(tmp_path / "out").setup(d)
    pct = [g for g in s["gaps"] if g["literals"] == ["95"]]
    assert len(pct) == 1 and len(pct[0]["meta"]["also_at"]) == 2
    assert any(c.startswith("**Repeated in:**") for c in pct[0]["context"])


def test_comment_explains_a_constant(tmp_path):
    d = fetch.from_zip(make_zip({"a.py": "MAX_DAYS = 200  # safety cap against all-calm draws\n"}), "c.zip",
                       tmp_path / "repos")
    fetch.write_context(d, team="T", company="C", leaver="A", successor="B", manager="M",
                        last_day="2026-12-31", workstreams=["."])
    s = Handover(tmp_path / "out").setup(d)
    assert s["gaps"] == [] and s["explained"][0]["explained_by"] == "inline comment line 1"


def _setup(tmp_path, files):
    d = fetch.from_zip(make_zip(files), "x.zip", tmp_path / "repos")
    fetch.write_context(d, team="T", company="C", leaver="A", successor="B", manager="M",
                        last_day="2026-12-31", workstreams=["."])
    return Handover(tmp_path / "out").setup(d)


def test_fx_style_noise_is_skipped_and_explained(tmp_path):
    s = _setup(tmp_path, {
        "config.py": ("SEED = 42\nM = 1e6\nN_PATHS = 10_000\nBLOCK_LENGTH = 20  # ~1 trading month\n\n"
                      "# Each strategy hedges a fraction with forwards and a fraction with puts.\n"
                      "STRATEGIES = {\n    'ATM': dict(ratio=1.0, moneyness=1.00),\n"
                      "    '95% OTM': dict(ratio=1.0, moneyness=0.95),\n}\n"),
        "sim.py": "def simulate(x, block_length: int = 20):\n    return x\n",
        "report.py": "def worst(bt, n=6):\n    print(bt[:n])\n",
    })
    flagged = {g["snippet"] for g in s["gaps"]}
    assert flagged == {"N_PATHS = 10_000"}                       # SEED, M, n=6 skipped; rest explained
    expl = {x["snippet"].split("#")[0].strip(): x["explained_by"] for x in s["explained"]}
    assert expl["def simulate(x, block_length: int = 20):"].startswith("same name and value at repo/config.py:4")
    assert "above the statement" in expl["'95% OTM': dict(ratio=1.0, moneyness=0.95),"]


def test_same_threshold_in_two_files_is_one_rate_question(tmp_path):
    s = _setup(tmp_path, {
        "backtest.py": "def summary(r):\n    return {\n        'miss_2pct': (r < -0.02).mean(),\n    }\n",
        "risk.py": "import numpy as np\ndef stats(pnl, budget):\n    return {'prob_miss_2pct': np.mean(pnl < -0.02 * budget)}\n",
        "pricing.py": "def price(s):\n    return s * 0.5 if s < -0.02 else s\n",
    })
    rates = [g for g in s["gaps"] if g["literals"] == ["-0.02"] and g["kind"] == "rate"]
    assert len(rates) == 1 and len(rates[0]["meta"]["also_at"]) == 1
    assert "Measures how often" in rates[0]["context"][1]


def test_time_convention_and_expression_subject():
    from relay.questions import classify, convention
    from relay.gaps import Gap
    d = classify("if all(abs((start - p).days) > 182 for p in picked):", "filter", ["182"])
    assert d.subject == "abs((start - p).days)" and d.kind == "branch"
    g = Gap("G-01", "b.py", "30", "VOL_WINDOW = 252", "constant", ["252"], "", meta={"name": "VOL_WINDOW"})
    assert convention(classify(g.snippet, "constant", ["252"], g.meta), g) == ("252", "trading days", "one year")


def test_comment_must_say_why():
    from relay.gaps import _says_why
    assert _says_why("# cancelled bookings are refunded, so they are not revenue")
    assert _says_why("# ~1 trading month") and _says_why("# per finance, see FIN-12")
    assert not _says_why("# Home field advantage is worth 65 Elo points")
    assert not _says_why("# The speed at which Elo ratings change")
    assert not _says_why("# Some between-season reversions of unknown origin")
    assert not _says_why("# why 0.3?")


def test_notebook_display_and_missing_markers_are_not_decisions():
    cell = ["df2 = df[df.state != '--']", "df[df.flag == '5']['id'].nunique()",
            "df.loc[(df.value != 'Exempt'), 'v'] = 1", "df3 = df[df.term != '360']"]
    got = [c[1] for c in _candidates_for_lines(cell, "notebook")]
    assert got == ["df3 = df[df.term != '360']"]
