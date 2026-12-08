"""Modules 2-8 (fully rule-based). Each test names the spec rule it guards."""
from pathlib import Path

import pytest

from relay.gaps import INTERVIEW_BUDGET_MIN, Gap, plan_interview
from relay.handover import Handover

CORPORA = Path(__file__).parent.parent / "corpora"


@pytest.fixture
def h(tmp_path):
    ho = Handover(tmp_path)
    ho.setup(CORPORA / "airline")
    return ho


def test_documented_logic_is_not_flagged(h):
    flagged = {g["citation"] for g in h.state["gaps"]}
    assert "repo/models/stg_bookings.sql:13" not in flagged        # cancelled: inline comment
    assert "repo/models/fct_loyalty_segments.sql:7" not in flagged  # >= 2500: ticket COM-210
    assert "notebooks/campaign_roi.ipynb:cell4" not in flagged      # Easter week: markdown cell above
    assert "repo/models/fct_route_revenue.sql:16" in flagged        # 'MIA': nothing explains it


def test_both_corpora_run_end_to_end(tmp_path):  # Goal 1
    for name in ("streaming", "airline"):
        ho = Handover(tmp_path / name)
        st = ho.setup(CORPORA / name)
        assert st["gaps"] and st["plan"] and len(ho.package()) >= 4
        assert sum(1 for k in ho.package() if k.startswith("runbook:")) == len(st["context"]["workstreams"])


def test_every_gap_has_one_question_and_a_citation(h):  # R-BURD-02
    for g in h.state["gaps"]:
        name = g["artifact"].split("/")[-1]
        assert g["question"].endswith("?")
        assert name in g["question"] or g["kind"] == "cli"
        for lit in g["literals"]:
            assert lit in g["question"] or lit in g["context"][1]
        assert [c.split(":**")[0] for c in g["context"][:3]] == ["**Where", "**What it does", "**What Relay checked"]
        assert 2 <= len(g["subquestions"]) <= 4
        assert g["citation"].startswith(g["artifact"] + ":")


def test_interview_fits_budget_and_overflow_goes_to_open_gaps():  # R-BURD-01
    gaps = [Gap(f"G-{i}", "f.sql", str(i), "x", "filter", ["1"], "", score=1 - i / 100) for i in range(30)]
    asked, overflow = plan_interview(gaps)
    assert sum(g.minutes for g in asked) <= INTERVIEW_BUDGET_MIN
    assert len(asked) + len(overflow) == 30 and overflow


def test_short_answers_with_a_reason_are_complete():
    from relay.handover import is_vague
    for ok in ["Those are award tickets and staff travel; loyalty reports them.",
               "Agents enter their own email, so we can't reach the passenger.",
               "Marketing's definition of frequent.", "Finance's break-even is 65%.", "See ticket COM-210."]:
        assert not is_vague(ok), ok
    for bad in ["it's just how it works", "not sure", "legacy", "no idea why", "ask Sam", "it was there already"]:
        assert is_vague(bad), bad


def test_demo_interview_is_three_questions(tmp_path):
    st = Handover(tmp_path).setup(CORPORA / "airline", demo=True)
    assert len(st["plan"]) == 3 and st["interview_mode"] == "demo"
    assert st["plan"] == [g["gap_id"] for g in st["gaps"][:3]]


def test_vague_answer_gets_one_follow_up_then_partial(h):
    gid = h.state["plan"][0]
    assert h.record_answer(gid, "it's just how it works") == "follow_up"
    assert h.record_answer(gid, "not sure") == "partial"


def test_answer_cites_leaver_and_labels_it(h):  # R-GRND-01, R-GRND-04
    gid = next(g["gap_id"] for g in h.state["gaps"] if "'MIA'" in g["snippet"])
    h.record_answer(gid, "Miami flights are run by our codeshare partner, so revenue is reported in the partner report.")
    ans = h.qa().ask("Why is Miami missing from route revenue?")
    assert not ans.escalated
    assert f"interview:{gid}" in ans.sources and "repo/models/fct_route_revenue.sql:16" in ans.sources
    assert "leaver's account" in ans.answer


def test_unanswerable_question_escalates_instead_of_guessing(h):  # R-GRND-02
    ans = h.qa().ask("What is the checked baggage fee?")
    assert ans.escalated and ans.answer is None and not ans.sources


def test_escalation_answer_becomes_a_source(h):  # step 8
    rec = h.escalate("Q-1", "What is the checked baggage fee?")
    h.answer_escalation(rec["q_id"], "The first checked bag is $35; pricing owns it, not analytics.")
    ans = h.qa().ask("What is the checked baggage fee?")
    assert not ans.escalated and "escalation:Q-1" in ans.sources


def test_every_package_bullet_is_cited(h):  # R-GRND-01
    for md in h.package().values():
        for line in md.splitlines():
            if line.startswith("- "):
                assert line.rstrip().endswith("]"), line


def test_runbooks_follow_template(h):  # R-UX-02
    for key, md in h.package().items():
        if key.startswith("runbook:") and "No artifact matched" not in md:
            for section in ("Purpose", "Schedule", "Inputs", "Steps to run", "How it fails", "Who to ask"):
                assert f"**{section}" in md, (key, section)


def test_not_handed_over_without_leaver_review_and_manager_signoff(h):  # R-HUM-01
    for key in h.package():
        h.review(key, "approved", "K. Brooks")
    assert not h.handed_over()
    h.state["leaver_reviewed"] = True
    assert h.handed_over()


# --------------------------------------------------------------------------- question templates

from relay.questions import classify  # noqa: E402


@pytest.mark.parametrize("snippet,pattern,lits,kind,subject,cond", [
    ("WHERE l.origin <> 'MIA'", "filter", ["'MIA'"], "exclusion", "origin", None),
    ("AND platform IN ('ios', 'web')", "filter", ["'ios'", "'web'"], "allowlist", "platform", None),
    ("HAVING COUNT(*) >= 3", "filter", ["3"], "range", "COUNT(*)", "`COUNT(*)` is at least `3`"),
    ("df = df[(df.duration >= 1) & (df.duration <= 60)]", "notebook_filter", ["1", "60"], "analysis", "duration",
     "`duration` is between `1` and `60`"),
    ("CASE WHEN x / NULLIF(c.seats, 0) < 0.65 THEN 'low' ELSE 'ok' END", "threshold", ["0.65"], "bucket", "x / seats", None),
    ("WHERE booked_at >= '2024-01-08'", "filter", ["'2024-01-08'"], "date", "booked_at", None),
    ("if percentile >= 100:", "filter", ["100"], "branch", "percentile", None),
    ('label = "max" if plan.percentile >= 100 else "pct"', "filter", ["100"], "branch", "percentile", None),
    ('filter_string="metrics.rmse < 7",', "notebook_filter", ["7"], "analysis", "rmse", None),
    ("~df['plan'].isin(['trial'])", "filter", ["'trial'"], "exclusion", "plan", None),
    ("python train.py --min-auc 0.72", "cli_flag", ["0.72"], "cli", "", None),
])
def test_classify_decisions(snippet, pattern, lits, kind, subject, cond):
    d = classify(snippet, pattern, lits)
    assert (d.kind, d.subject) == (kind, subject)
    if cond:
        assert d.condition() == cond


def test_question_context_is_specific(h):
    g = next(g for g in h.state["gaps"] if "'MIA'" in g["literals"])
    assert g["question"] == "Why does `fct_route_revenue.sql` line 16 drop every row where `origin` is `'MIA'`?"
    ctx = "\n".join(g["context"])
    assert "dbt model `fct_route_revenue`" in ctx and "0 7 * * 1" in ctx      # where + schedule
    assert "ticket:COM-215" in ctx                                           # what was searched
    assert any("'MIA'" in q for q in g["subquestions"])


def test_template_never_breaks_on_odd_lines():
    from relay.gaps import Gap
    from relay.ingest import Chunk, IngestResult
    import networkx as nx
    from relay import questions
    for snippet in ["x = (((", "WHERE", "if a in b:", "", "SELECT 5 > 4"]:
        g = Gap("G-01", "f.py", "3", snippet, "filter", ["5"], "")
        questions.build(g, Chunk("f.py:1-5", "f.py", "python", 1, 5, snippet), IngestResult([], nx.DiGraph(), []))
        assert g.question.endswith("?") and g.context and len(g.subquestions) >= 2


def test_docstring_counts_as_explanation():
    from relay.gaps import _explanation
    fn = ['def plan(percentile=95):', '    """percentile=100 sizes to the single worst passage."""',
          '    x = 1', '    y = 2', '    if percentile >= 100:', '        return 0']
    assert _explanation(fn, 5, "python", ["100"], [], "`plan`") == "comment or docstring in `plan`"
    other = ['def fmt(plan):', '    a = 1', '    b = 2', '    return "max" if plan.percentile >= 100 else "pct"']
    docs = [("`plan_for_percentile`", "percentile=100 sizes to the single worst passage.")]
    assert _explanation(other, 4, "python", ["100"], [], "`fmt`", docs) == "docstring of `plan_for_percentile`"
    # a docstring that mentions the value but none of the names on the line does not count
    assert _explanation(other, 4, "python", ["100"], [], "`fmt`", [("`x`", "retries up to 100 times")]) is None


def test_python_control_flow_and_tests_are_not_gaps():
    from relay.gaps import _candidates_for_lines
    noise = ['if level == "FAIL":', "if args.reps < 1:", "for order in (3, 4, 8, 16):", "chunk = f.read(1 << 20)",
             "assert len(keys) == 5000", "new = self.path.stat().st_size == 0"]
    assert _candidates_for_lines(noise, "python") == []
    real = ["if order < 3:", "df = df[df.plan == 'trial']"]
    assert [c[0] for c in _candidates_for_lines(real, "python")] == [1, 2]


def test_plain_english_question_finds_the_interview_answer(h):
    """The demo moment: the successor's words differ from the code's (zero-dollar vs `> 0`, left out vs drops)."""
    gid = next(g["gap_id"] for g in h.state["gaps"] if "fare_amount > 0" in g["snippet"])
    h.record_answer(gid, "Those are award tickets and staff travel; loyalty reports them.")
    ans = h.qa().ask("Why are zero-dollar fares left out of bookings?")
    assert not ans.escalated and f"interview:{gid}" in ans.sources and "award tickets" in ans.answer


def test_number_formats_and_phrasings_match():
    from relay.qa import tokens
    assert "20" in tokens("K = 20.0") and "5000" in tokens("at least 5,000 applications")
    assert "exclude" in tokens("why do we throw out people") and "exclude" in tokens("keeps only rows where")


def test_subject_keeps_arithmetic_on_the_left_side():
    from relay import questions
    d = questions.classify("WHERE oc.gross_amount - oc.discount_amount > 5", "filter", ["5"])
    assert d.subject == "gross_amount - discount_amount"


def test_comment_that_only_restates_the_value_is_not_an_explanation():
    from relay.gaps import _explanation
    lines = ["# use the last 90 days of demand", "x = 1", "cutoff = today - timedelta(days=90)"]
    assert _explanation(lines, 3, "python", ["90"], []) is None
    lines[0] = "# 90 days because finance restates anything older"
    assert _explanation(lines, 3, "python", ["90"], [])


def _qa(tmp_path, chunks):
    from relay.qa import QA, Vault
    return QA(Vault.build(chunks, [], []), tmp_path / "log.jsonl")


def test_off_topic_question_sharing_one_word_is_not_answered(tmp_path):
    qa = _qa(tmp_path, [
        {"id": "repo/a.py:1-2", "kind": "python", "text": "# would make options look cheap\nx = 1", "path": "repo/a.py", "start_line": 1},
        {"id": "repo/b.py:1-2", "kind": "python", "text": "y = 2\nz = 3", "path": "repo/b.py", "start_line": 1}])
    assert qa.ask("How to make pizza").escalated


def test_rare_word_picks_the_line_and_file(tmp_path):
    qa = _qa(tmp_path, [
        {"id": "repo/src/bt.py:1-3", "kind": "python", "path": "repo/src/bt.py", "start_line": 1,
         "text": '"""First trading day of each month."""\nidx = spot.index'},
        {"id": "repo/nb/bt.py:10-11", "kind": "python", "path": "repo/nb/bt.py", "start_line": 10,
         "text": "for start in days:\n    if all(abs((start - p).days) > 182 for p in picked):"},
        {"id": "repo/c.py:1-1", "kind": "python", "text": "calendar = 'trading'", "path": "repo/c.py", "start_line": 1}])
    ans = qa.ask("Why does trading days under 182")
    assert ans.sources == ["repo/nb/bt.py:11"]
