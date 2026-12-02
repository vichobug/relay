"""Modules 2-8 in offline mode (dummy key). Each test names the spec rule it guards."""
from pathlib import Path

import pytest

from relay import llm
from relay.gaps import INTERVIEW_BUDGET_MIN, Gap, plan_interview
from relay.handover import Handover
from relay.qa import Source, check_citations

CORPUS = Path(__file__).parent.parent / "corpus"


@pytest.fixture
def h(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "available", lambda: False)  # tests never call the API
    ho = Handover(tmp_path)
    ho.setup(CORPUS)
    return ho


def test_documented_logic_is_not_flagged(h):
    flagged = {g["citation"] for g in h.state["gaps"]}
    assert "repo/models/stg_meter_reads.sql:9" not in flagged      # kwh >= 0, explained by ticket DATA-201
    assert "notebooks/snow_loss_eda.ipynb:cell5" not in flagged    # sites 3 and 9, explained by markdown above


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
    gid = next(g["gap_id"] for g in h.state["gaps"] if "17" in g["snippet"])
    h.record_answer(gid, "Site 17's meter double-counts; finance asked us to drop it until the meter is replaced.")
    ans = h.qa().ask("Why are capacity numbers missing site 17?")
    assert not ans.escalated
    assert f"interview:{gid}" in ans.sources and "repo/models/fct_capacity.sql:3" in ans.sources
    assert "leaver's account" in ans.answer


def test_unanswerable_question_escalates_instead_of_guessing(h):  # R-GRND-02
    ans = h.qa().ask("What is the weather API rate limit?")
    assert ans.escalated and ans.answer is None and not ans.sources


def test_escalation_answer_becomes_a_source(h):  # step 8
    rec = h.escalate("Q-1", "What is the weather API rate limit?")
    h.answer_escalation(rec["q_id"], "The weather API allows 500 requests per day per key.")
    ans = h.qa().ask("What is the weather API rate limit?")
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
        h.review(key, "approved", "A. Rivera")
    assert not h.handed_over()
    h.state["leaver_reviewed"] = True
    assert h.handed_over()
