"""Modules 2-8 in offline mode (dummy key). Each test names the spec rule it guards."""
from pathlib import Path

import pytest

from relay import llm
from relay.gaps import INTERVIEW_BUDGET_MIN, Gap, plan_interview
from relay.handover import Handover
from relay.qa import Source, check_citations

CORPORA = Path(__file__).parent.parent / "corpora"


@pytest.fixture
def h(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "available", lambda: False)  # tests never call the API
    ho = Handover(tmp_path)
    ho.setup(CORPORA / "airline")
    return ho


def test_documented_logic_is_not_flagged(h):
    flagged = {g["citation"] for g in h.state["gaps"]}
    assert "repo/models/stg_bookings.sql:13" not in flagged        # cancelled: inline comment
    assert "repo/models/fct_loyalty_segments.sql:7" not in flagged  # >= 2500: ticket COM-210
    assert "notebooks/campaign_roi.ipynb:cell4" not in flagged      # Easter week: markdown cell above
    assert "repo/models/fct_route_revenue.sql:16" in flagged        # 'MIA': nothing explains it


def test_both_corpora_run_end_to_end(tmp_path, monkeypatch):  # Goal 1, offline
    monkeypatch.setattr(llm, "available", lambda: False)
    for name in ("streaming", "airline"):
        ho = Handover(tmp_path / name)
        st = ho.setup(CORPORA / name)
        assert st["gaps"] and st["plan"] and len(ho.package()) >= 4
        assert sum(1 for k in ho.package() if k.startswith("runbook:")) == len(st["context"]["workstreams"])


def test_every_gap_has_one_question_and_a_citation(h):  # R-BURD-02
    for g in h.state["gaps"]:
        assert g["question"] and g["snippet"] in g["question"]
        assert g["citation"].startswith(g["artifact"] + ":")


def test_interview_fits_budget_and_overflow_goes_to_open_gaps():  # R-BURD-01
    gaps = [Gap(f"G-{i}", "f.sql", str(i), "x", "filter", ["1"], "", score=1 - i / 100) for i in range(30)]
    asked, overflow = plan_interview(gaps)
    assert sum(g.minutes for g in asked) <= INTERVIEW_BUDGET_MIN
    assert len(asked) + len(overflow) == 30 and overflow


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


def test_citation_checker_drops_unretrieved_ids():  # R-GRND-03
    src = Source("repo/a.sql:1-5", "sql_model", "a\nb\nc\nd\ne", "repo/a.sql", 1)
    assert check_citations(["repo/a.sql:3", "repo/a.sql:9", "ticket:FAKE", "repo/a.sql:1-5"], [src]) == \
        ["repo/a.sql:3", "repo/a.sql:1-5"]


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
