"""The JSON API the website calls (relay/web.py), run in plain Python."""
import io
import json
import shutil
import zipfile
from pathlib import Path

from relay import web

CORPORA = Path(__file__).parent.parent / "corpora"


def _init(tmp_path):
    app = tmp_path / "app"
    shutil.copytree(CORPORA, app / "corpora")
    web.init(str(app), str(tmp_path / "data"))
    return app


def test_demo_flow_end_to_end(tmp_path):
    app = _init(tmp_path)
    teams = json.loads(web.teams())
    airline = next(t for t in teams if "Bluefin" in t["company"])
    st = json.loads(web.setup(airline["path"], True))
    assert st["ready"] and st["mode"] == "demo" and len(st["plan"]) == 3
    g1 = st["plan"][0]
    view = json.loads(web.code(st["gaps"][0]["citation"], 3))
    assert view["unit"] == "lines" and any(r["mark"] for r in view["blocks"][0]["rows"])
    assert json.loads(web.answer(g1, "not sure"))["status"] == "follow_up"
    assert json.loads(web.answer(g1, "Those are award tickets and staff travel; loyalty reports them."))["status"] \
        == "complete"
    for gid in st["plan"][1:]:
        web.answer(gid, "Marketing asked for it, because the campaign team needs it.")
    web.approve_all()
    web.set_leaver_reviewed(True)
    st = json.loads(web.state())
    assert st["handed_over"] and len(st["done"]) == 3
    ans = json.loads(web.ask("Why are zero-dollar fares left out of bookings?"))
    assert not ans["escalated"] and ans["views"]
    esc = json.loads(web.ask("What is the checked baggage fee?"))
    assert esc["escalated"]
    web.answer_escalation(esc["q_id"], "The first checked bag is $35; pricing owns it.")
    assert "$35" in json.loads(web.ask("What is the checked baggage fee?"))["answer"]
    assert json.loads(web.qa_log())


def test_import_files_from_browser(tmp_path):
    _init(tmp_path)
    files = {"src/train.py": "import pandas as pd\n\ndef load(df):\n    return df[df.tenure_days >= 14]\n"}
    info = json.loads(web.import_files("owner__churn", json.dumps(files), json.dumps(["README.md"])))
    assert info["counts"][".py"] == 1 and info["workstreams"]
    web.save_context(info["path"], json.dumps({"team": "DS", "company": "Churn", "leaver": "A", "successor": "B",
                                               "manager": "C", "last_day": "2099-01-01", "workstreams": ["src"]}))
    st = json.loads(web.setup(info["path"], False))
    assert any("tenure_days" in g["snippet"] for g in st["gaps"])
    assert any(f["path"] == "repo/README.md" for f in st["skipped"]["files"])
    assert any(t["kind"] == "imported" for t in json.loads(web.teams()))


def test_import_zip_and_notebook_code_view(tmp_path):
    _init(tmp_path)
    nb = {"cells": [{"cell_type": "markdown", "source": ["# Load"]},
                    {"cell_type": "code", "source": ["df = df[df.region != 'EU']\n"]}], "nbformat": 4}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("p-main/eda.ipynb", json.dumps(nb))
    info = json.loads(web.import_zip(buf.getvalue(), "p.zip"))
    web.save_context(info["path"], json.dumps({"team": "T", "company": "C", "leaver": "A", "successor": "B",
                                               "manager": "M", "last_day": "2099-01-01", "workstreams": ["."]}))
    st = json.loads(web.setup(info["path"], False))
    v = json.loads(web.code(st["gaps"][0]["citation"], 1))
    assert v["unit"] == "cells" and [b["mark"] for b in v["blocks"]] == [False, True]
    assert json.loads(web.import_zip(b"not a zip", "x.zip"))["error"]


SAMPLES = Path(__file__).parent.parent / "web" / "src" / "samples"


def _paste_and_setup(files):
    info = json.loads(web.import_paste("pasted_code", json.dumps(files)))
    if "error" in info:
        return info
    web.save_context(info["path"], json.dumps({"team": "T", "company": "Live input", "leaver": "L", "successor": "S",
                                               "manager": "M", "last_day": "2030-01-01",
                                               "workstreams": info["workstreams"][:5]}))
    return json.loads(web.setup(info["path"], True))


def test_paste_each_sample_runs_end_to_end(tmp_path):
    _init(tmp_path)
    for f in sorted(SAMPLES.iterdir()):
        st = _paste_and_setup([{"name": f.name, "text": f.read_text()}])
        assert st["ready"] and not st["cant_help"], f.name
        assert st["metrics"]["units"] > 0
        for gid in st["plan"]:
            assert json.loads(web.answer(gid, "Finance asked for it because of the 2023 audit."))["status"] == "complete"
        assert json.loads(web.package())


def test_paste_unsupported_file_says_it_cannot_help(tmp_path):
    _init(tmp_path)
    out = _paste_and_setup([{"name": "model.R", "text": "x <- read.csv('a.csv')\nx[x$amt > 5, ]"}])
    assert out["cant_help"] and "can't help" in out["error"]


def test_code_that_does_not_parse_says_it_cannot_help(tmp_path):
    _init(tmp_path)
    st = _paste_and_setup([{"name": "notes.py", "text": "Dear team, here are my notes about the churn model.\n"}])
    assert st["ready"] and st["cant_help"] and "couldn't read it" in st["cant_help"]


def test_editing_an_answer_reopens_only_the_sections_it_changed(tmp_path):
    _init(tmp_path)
    airline = next(t for t in json.loads(web.teams()) if "Bluefin" in t["company"])
    st = json.loads(web.setup(airline["path"], True))
    gid = st["plan"][0]
    web.answer(gid, "Those are award tikets; loyalty reports them because they earn no revenue.")
    web.approve_all()
    web.set_leaver_reviewed(True)
    assert json.loads(web.state())["handed_over"]
    assert json.loads(web.edit_answer(gid, "Those are award tickets; loyalty reports them because they earn no revenue."))[
        "status"] == "complete"
    st = json.loads(web.state())
    assert not st["handed_over"] and not st["leaver_reviewed"]
    assert "decision log" not in st["review"] and "open gaps" in st["review"]     # the open gaps didn't change
    pkg = "\n".join(json.loads(web.package()).values())
    assert "award tickets" in pkg and "tikets" not in pkg
    assert "award tickets" in json.loads(web.source(f"interview:{gid}"))["text"]
    assert json.loads(web.edit_answer(gid, "not sure"))["status"] == "partial"


def test_a_skipped_question_can_be_answered_later(tmp_path):
    _init(tmp_path)
    st = json.loads(web.setup(json.loads(web.teams())[0]["path"], True))
    gid = st["plan"][0]
    web.skip(gid)
    web.edit_answer(gid, "Finance asked for it, because refunds are booked elsewhere.")
    assert json.loads(web.state())["answers"][gid]["status"] == "complete"


def test_package_ticket_citations_open(tmp_path):
    _init(tmp_path)
    airline = next(t for t in json.loads(web.teams()) if "Bluefin" in t["company"])
    web.setup(airline["path"], True)
    assert "Miami" in json.loads(web.source("ticket:COM-230"))["text"]
    assert json.loads(web.source("ticket:NOPE-1"))["text"] == ""


def test_reset_forgets_the_handover_and_added_code(tmp_path):
    _init(tmp_path)
    _paste_and_setup([{"name": "a.py", "text": "LIMIT = 45\n"}])
    web.ask("Why is the limit 45?")
    web.reset()
    assert json.loads(web.state()) == {"ready": False}
    assert json.loads(web.qa_log()) == []
    assert all(t["kind"] == "demo" for t in json.loads(web.teams()))
