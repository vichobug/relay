"""The API the website calls. Runs inside the browser (Pyodide) or plain Python; every function returns JSON.

Folders (set by init):
  app_dir/corpora/   demo teams shipped with the site (read-only)
  data_dir/out/      the current handover's state (the browser keeps it in IndexedDB between visits)
  data_dir/repos/    repos imported from a GitHub link or a .zip
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from relay import fetch
from relay.handover import Handover
from relay.ingest import redact
from relay.notebook import read_cells

APP = Path("/app")
DATA = Path("/data")


def init(app_dir: str, data_dir: str) -> str:
    global APP, DATA
    APP, DATA = Path(app_dir), Path(data_dir)
    (DATA / "out").mkdir(parents=True, exist_ok=True)
    (DATA / "repos").mkdir(parents=True, exist_ok=True)
    return "ok"


def _h() -> Handover:
    return Handover(DATA / "out")


def _j(x) -> str:
    return json.dumps(x)


# --------------------------------------------------------------------------- setup


def teams() -> str:
    """Demo teams and imported repos that are ready to run."""
    out = []
    for base, kind in ((APP / "corpora", "demo"), (DATA / "repos", "imported")):
        if not base.exists():
            continue
        for d in sorted(base.iterdir()):
            f = d / "handover.json"
            if f.exists():
                m = json.loads(f.read_text())
                out.append({"path": str(d), "kind": kind, "team": m.get("team", d.name),
                            "company": m.get("company", ""), "leaver": m.get("leaver", ""),
                            "successor": m.get("successor", ""), "last_day": m.get("last_day", ""),
                            "workstreams": m.get("workstreams", []),
                            "channels": m.get("slack_channels", [])})
    return _j(out)


def _imported(d: Path) -> str:
    files = [p for p in (d / "repo").rglob("*") if p.is_file()]
    n = {k: sum(p.suffix == k for p in files) for k in (".py", ".ipynb", ".sql")}
    return _j({"path": str(d), "name": d.name, "files": len(files), "counts": n,
               "workstreams": fetch.suggest_workstreams(d)})


def import_zip(data: bytes, filename: str) -> str:
    try:
        return _imported(fetch.from_zip(bytes(data), filename, DATA / "repos"))
    except fetch.FetchError as e:
        return _j({"error": str(e)})


def import_zip_file(path: str, filename: str) -> str:
    """The browser writes an uploaded .zip into its virtual disk first, then calls this."""
    try:
        return import_zip(Path(path).read_bytes(), filename)
    finally:
        Path(path).unlink(missing_ok=True)


def import_files(name: str, files_json: str, not_fetched_json: str = "[]") -> str:
    """Files fetched by the browser from GitHub: {"path/in/repo.py": "text", ...}."""
    files = json.loads(files_json)
    if not files:
        return _j({"error": "No Python, SQL or notebook files found, so there is nothing for Relay to analyze."})
    dest = DATA / "repos" / fetch._safe_name(name)
    import shutil
    if dest.exists():
        shutil.rmtree(dest)
    root = (dest / "repo").resolve()
    for rel, text in files.items():
        out = (dest / "repo" / rel).resolve()
        if root not in out.parents:
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text)
    (dest / "not_fetched.json").write_text(not_fetched_json)
    return _imported(dest)


CODE_EXT = (".py", ".sql", ".ipynb")
CANT_HELP = ("Relay can't help with this input. It only reads Python (.py), SQL (.sql) and Jupyter notebooks "
             "(.ipynb), plus tickets and Slack exports that go with them.")


def import_paste(name: str, files_json: str) -> str:
    """Code typed or pasted into the website: [{"name": "churn.py", "text": "..."}, ...]."""
    files = json.loads(files_json)
    out = {}
    for f in files:
        fn = Path(str(f.get("name", "")).strip()).name
        text = str(f.get("text", ""))
        if not fn or not text.strip():
            continue
        if Path(fn).suffix.lower() not in CODE_EXT:
            return _j({"error": f"{CANT_HELP} `{fn}` is not one of those, so Relay won't guess what it means.",
                       "cant_help": True})
        out[fn] = text
    if not out:
        return _j({"error": "Paste some code and give it a file name ending in .py, .sql or .ipynb."})
    return import_files(name or "pasted_code", json.dumps(out))


def save_context(path: str, form_json: str) -> str:
    f = json.loads(form_json)
    fetch.write_context(Path(path), team=f["team"], company=f["company"], leaver=f["leaver"],
                        successor=f["successor"], manager=f["manager"], last_day=f["last_day"],
                        workstreams=f["workstreams"])
    return "ok"


def setup(path: str, demo: bool) -> str:
    h = _h()
    h.setup(Path(path), demo=bool(demo))
    nf = Path(path) / "not_fetched.json"
    if nf.exists():
        h.state["skipped"] += [{"path": "repo/" + p, "reason": "not accepted: only .sql, .py, .ipynb, tickets/ "
                                "and slack/ (not downloaded)"} for p in json.loads(nf.read_text())]
        h.save()
    return state()


# --------------------------------------------------------------------------- state


def state() -> str:
    h = _h()
    s = h.state
    if "gaps" not in s:
        return _j({"ready": False})
    plan = s["plan"]
    answers = s["answers"]
    done = [g for g in plan if answers.get(g, {}).get("status") in ("complete", "partial", "skipped")]
    reasons = Counter(x["reason"].split(":")[0] for x in s["skipped"])
    code_units = sum(c["kind"] not in ("ticket", "message") for c in h.chunks)
    cant_help = None
    if not code_units:
        bad = [Path(x["path"]).name for x in s["skipped"] if x["reason"].startswith("could not parse")]
        if bad and len(bad) == len(s["skipped"]):
            names = ", ".join(f"`{n}`" for n in bad[:3]) + (" and others" if len(bad) > 3 else "")
            cant_help = (f"Relay can't help with this input. {names} {'is' if len(bad) == 1 else 'are'} named like code "
                         "but Relay couldn't read it as Python, SQL or a notebook, so it can't tell which lines are "
                         "decisions. It won't guess.")
        else:
            why = "; ".join(f"{n} file{'s' if n > 1 else ''}: {r}" for r, n in reasons.most_common(3))
            cant_help = CANT_HELP + (f" Nothing it could read was found ({why})." if why else
                                     " Nothing it could read was found.")
    return _j({
        "ready": True,
        "context": s["context"],
        "mode": s.get("interview_mode", "full"),
        "cant_help": cant_help,
        "metrics": {"units": len(h.chunks), "explained": len(s.get("explained", [])), "gaps": len(s["gaps"]),
                    "plan": len(plan), "overflow": len(s["overflow"]), "redactions": s["redactions"]},
        "gaps": [{**{k: g[k] for k in ("gap_id", "citation", "artifact", "lines", "snippet", "question", "context",
                                        "subquestions", "score", "why_flagged")},
                  "kind": g.get("kind") or g["pattern"], "in_plan": g["gap_id"] in plan,
                  "related": _related(g)} for g in s["gaps"]],
        "explained": s.get("explained", []),
        "skipped": {"total": len(s["skipped"]), "reasons": reasons.most_common(), "files": s["skipped"][:500]},
        "plan": plan,
        "done": done,
        "answers": {k: {"status": v["status"], "answer": v["answer"]} for k, v in answers.items()},
        "leaver_reviewed": s.get("leaver_reviewed", False),
        "review": s.get("review", {}),
        "handed_over": h.handed_over() if plan is not None else False,
        "escalations": s.get("escalations", []),
    })


_CITE = re.compile(r"`((?:repo|notebooks)/[^`\s]+:(?:\d+|cell\d+))`")


def _related(g: dict) -> list[str]:
    found = list(g.get("meta", {}).get("also_at", []))
    for line in g.get("context", []):
        found += _CITE.findall(line)
    return [c for c in dict.fromkeys(found) if c != g["citation"]]


# --------------------------------------------------------------------------- code view


def code(citation: str, radius: int | None) -> str:
    """Code around a citation, read from disk and redacted (R-PRIV-01). radius = lines (or cells) each side;
    None or negative = whole file."""
    h = _h()
    corpus = Path(h.state["corpus"])
    path, ref = citation.rsplit(":", 1)
    f = corpus / path
    lang = "sql" if path.endswith(".sql") else "python"
    if radius is not None and radius < 0:
        radius = None
    if not f.exists():
        return _j({"lang": lang, "total": 0, "unit": "lines", "blocks": []})
    if ref.startswith("cell"):
        target = int(ref[4:])
        cells = read_cells(f)
        lo, hi = (1, len(cells)) if radius is None else (max(1, target - radius), min(len(cells), target + radius))
        blocks = [{"cell": i, "type": cells[i - 1].cell_type, "mark": i == target,
                   "text": redact(cells[i - 1].source)[0]} for i in range(lo, hi + 1)]
        return _j({"lang": lang, "total": len(cells), "unit": "cells", "blocks": blocks})
    lines = redact(f.read_text(errors="replace"))[0].splitlines()
    a, b = (int(x) for x in ref.split("-")) if "-" in ref else (int(ref), int(ref))
    lo, hi = (1, len(lines)) if radius is None else (max(1, a - radius), min(len(lines), b + radius))
    rows = [{"n": n, "text": lines[n - 1], "mark": a <= n <= b} for n in range(lo, hi + 1)]
    return _j({"lang": lang, "total": len(lines), "unit": "lines", "blocks": [{"rows": rows}]})


def _source_view(citation: str, chunks: list[dict], context: int = 2) -> dict | None:
    if ":" not in citation:
        return None
    path, ref = citation.rsplit(":", 1)
    for c in chunks:
        if c["id"] == citation and not c["start_line"]:          # ticket or message
            return {"title": citation, "text": c["text"][:1200]}
        if c["path"] != path:
            continue
        if ref.startswith("cell") and c["id"] == citation:
            return {"title": citation, "text": c["text"][:2000]}
        if ref.replace("-", "").isdigit() and c["start_line"]:
            lo, hi = int(ref.split("-")[0]), int(ref.split("-")[-1])
            lines = c["text"].splitlines()
            if c["start_line"] <= lo < c["start_line"] + len(lines):
                a = max(c["start_line"], lo - context)
                b = min(c["start_line"] + len(lines) - 1, hi + context)
                return {"title": citation, "rows": [{"n": n, "text": lines[n - c["start_line"]],
                                                     "mark": lo <= n <= hi} for n in range(a, b + 1)]}
    return None


# --------------------------------------------------------------------------- interview, package, Q&A


def answer(gap_id: str, text: str) -> str:
    return _j({"status": _h().record_answer(gap_id, text)})


def edit_answer(gap_id: str, text: str) -> str:
    return _j({"status": _h().edit_answer(gap_id, text)})


def skip(gap_id: str) -> str:
    _h().skip(gap_id)
    return "ok"


def package() -> str:
    return _j(_h().package())


def review(section: str, status: str, notes: str = "") -> str:
    h = _h()
    h.review(section, status, h.state["context"]["manager"], notes)
    return "ok"


def approve_all() -> str:
    h = _h()
    for k in h.package():
        if h.state["review"].get(k, {}).get("status") != "approved":
            h.review(k, "approved", h.state["context"]["manager"])
    return "ok"


def set_leaver_reviewed(value: bool) -> str:
    h = _h()
    h.state["leaver_reviewed"] = bool(value)
    h.save()
    return "ok"


def _view(h: Handover, s: str, chunks: list[dict]) -> dict | None:
    """What a citation points to: an interview answer, an escalation answer, a ticket, a message or code."""
    if s.startswith("interview:"):
        a = next((x for x in h.interview_answers() if f"interview:{x['gap_id']}" == s), None)
        return a and {"title": s, "text": f"Q: {a['question']}\nA: {a['answer']}"}
    if s.startswith("escalation:"):
        e = next((x for x in h.state.get("escalations", []) if f"escalation:{x['q_id']}" == s), None)
        return e and {"title": s, "text": f"Q: {e['question']}\nA: {e['answer']}"}
    return _source_view(s, chunks)


def source(citation: str) -> str:
    """The ticket, message or answer behind a citation in the package (code citations use code())."""
    h = _h()
    return _j(_view(h, citation, h.chunks) or {"title": citation, "text": ""})


def ask(question: str) -> str:
    h = _h()
    ans = h.qa().ask(question)
    if ans.escalated:
        rec = h.escalate(ans.q_id, question)
        return _j({"escalated": True, "q_id": ans.q_id, "routed_to": rec["routed_to"]})
    chunks = h.chunks
    views = [v for v in (_view(h, s, chunks) for s in ans.sources) if v]
    return _j({"escalated": False, "answer": ans.answer, "confidence": ans.confidence, "sources": ans.sources,
               "views": views})


def answer_escalation(q_id: str, text: str) -> str:
    _h().answer_escalation(q_id, text)
    return "ok"


def qa_log() -> str:
    f = DATA / "out" / "qa_log.jsonl"
    rows = [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []
    return _j(rows[-200:])


def reset() -> str:
    """Forget everything: the handover, its answers and question log, and any code that was brought in."""
    import shutil
    for d in ("out", "repos"):
        shutil.rmtree(DATA / d, ignore_errors=True)
        (DATA / d).mkdir(parents=True, exist_ok=True)
    return "ok"
