"""Handover state and modules 4 (interview), 5 (package writer), 6 (sign-off), 8 (escalation queue).

One JSON file (out/state.json) holds everything the app needs, so the pipeline can be run from the CLI and
picked up in the UI. SQLite can replace it once there are several handovers.

Usage:  python -m relay.handover corpus --out out     # ingest + detect gaps + plan interview
"""
from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path

from relay.gaps import detect_gaps, plan_interview, to_dict
from relay.ingest import ingest, write_outputs
from relay.qa import QA, Vault

# a short answer is fine if it carries a reason, an owner, a source or a number
_REASON = re.compile(r"(?i)\b(because|since|so|so that|per|due|avoid|keep|prevent|only|instead|otherwise|means?|"
                     r"defin\w*|polic\w*|rules?|law|legal|contract\w*|requir\w*|asked|request\w*|wanted|decid\w*|"
                     r"agreed|team|finance|marketing|sales|leadership|partner\w*|vendor|client|customer\w*|"
                     r"regulat\w*|break-?even|limit|cap|budget|standard|convention|industry|benchmark|test(ed)?|"
                     r"backtest\w*|tuned|validat\w*)\b|\d|\b[A-Z]{2,}-\d+\b")
DEMO_QUESTIONS = 3          # the 2-minute demo interview
_VAGUE = re.compile(r"(?i)just how it works|always been|not sure|no idea|don'?t (know|remember)|\bidk\b|ask (someone|\w+ else)")
SECTIONS = ["purpose", "schedule", "inputs", "steps to run", "how it fails", "how to fix", "who to ask"]


def is_vague(answer: str) -> bool:
    """Needs a follow-up: a dodge ("not sure", "always been like that"), or too short to carry a reason.
    Short is fine when it names a reason, an owner, a source or a number ("Finance's break-even is 65%")."""
    words = answer.split()
    if _VAGUE.search(answer) or len(words) < 3:
        return True
    return len(words) < 8 and not _REASON.search(answer)


# --------------------------------------------------------------------------- state


class Handover:
    def __init__(self, out: Path):
        self.out = Path(out)
        self.path = self.out / "state.json"
        self.state = json.loads(self.path.read_text()) if self.path.exists() else {}

    def save(self) -> None:
        self.out.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.state, indent=1))

    # ---- step 1-3
    def setup(self, corpus: Path, demo: bool = False) -> dict:
        """demo=True plans the short interview: the top DEMO_QUESTIONS gaps, short answers welcome."""
        result = ingest(corpus)
        write_outputs(result, self.out)
        explained: list[dict] = []
        gaps = detect_gaps(result, explained=explained)
        asked, overflow = plan_interview(gaps, max_questions=DEMO_QUESTIONS if demo else None)
        self.state = {
            "corpus": str(corpus),
            "interview_mode": "demo" if demo else "full",
            "context": result.graph.graph["handover"],
            "skipped": result.skipped,
            "redactions": result.graph.graph["redactions"],
            "gaps": [to_dict(g) for g in gaps],
            "explained": explained,
            "plan": [g.gap_id for g in asked],
            "overflow": [g.gap_id for g in overflow],
            "answers": {},
            "review": {},
            "leaver_reviewed": False,
            "escalations": [],
        }
        self.save()
        return self.state

    @property
    def chunks(self) -> list[dict]:
        p = self.out / "chunks.jsonl"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    @property
    def graph(self) -> dict:
        return json.loads((self.out / "graph.json").read_text())

    def gap(self, gap_id: str) -> dict:
        return next(g for g in self.state["gaps"] if g["gap_id"] == gap_id)

    def _reopen_changed(self, before: dict[str, str] | None) -> None:
        """Sign-off covers the text people saw (R-HUM-01). Sections that changed since then need approval again,
        and the leaver has to check the facts again."""
        if before is None:
            return
        after = self.package()
        changed = [k for k in {**before, **after} if before.get(k) != after.get(k)]
        for k in changed:
            self.state["review"].pop(k, None)
        if changed:
            self.state["leaver_reviewed"] = False
        self.save()

    def _signed_text(self) -> dict[str, str] | None:
        """The package as it stands, if anyone has signed any of it yet."""
        return self.package() if self.state.get("review") or self.state.get("leaver_reviewed") else None

    # ---- step 4: interview
    def edit_answer(self, gap_id: str, answer: str) -> str:
        """Replace a saved (or skipped) answer. Returns 'complete', or 'partial' if it still gives no reason."""
        before = self._signed_text()
        status = "partial" if is_vague(answer) else "complete"
        self.state["answers"][gap_id] = {"attempts": [answer.strip()], "status": status, "answer": answer.strip(),
                                         "ts": time.time()}
        self.save()
        self._reopen_changed(before)
        return status

    def record_answer(self, gap_id: str, answer: str) -> str:
        """Store an answer. Returns 'complete', 'follow_up' (ask once more) or 'partial' (R-BURD: max 1 follow-up)."""
        before = self._signed_text()
        entry = self.state["answers"].get(gap_id, {"attempts": []})
        entry["attempts"].append(answer.strip())
        vague = is_vague(answer)
        if vague and len(entry["attempts"]) == 1:
            status = "follow_up"
        else:
            status = "partial" if vague else "complete"
        # complete -> keep the answer that worked; partial -> keep everything that was said
        text = entry["attempts"][-1] if status == "complete" else " / ".join(entry["attempts"])
        entry.update(status=status, answer=text, ts=time.time())
        self.state["answers"][gap_id] = entry
        self.save()
        self._reopen_changed(before)
        return status

    def skip(self, gap_id: str) -> None:
        """Leaver doesn't know: no answer stored, the gap stays on the open-gaps list."""
        self.state["answers"][gap_id] = {"attempts": [], "status": "skipped", "answer": "", "ts": time.time()}
        self.save()

    def interview_answers(self) -> list[dict]:
        out = []
        for gid, a in self.state["answers"].items():
            if a["status"] in ("complete", "partial"):
                g = self.gap(gid)
                what = next((c.split(":**", 1)[1].strip() for c in g.get("context", [])
                             if c.startswith("**What it does:**")), "")
                out.append({"gap_id": gid, "question": g["question"], "answer": a["answer"],
                            "citation": g["citation"], "status": a["status"], "what": what.replace("`", "")})
        return out

    def open_gaps(self) -> list[dict]:
        done = {a["gap_id"] for a in self.interview_answers() if a["status"] == "complete"}
        return [g for g in self.state["gaps"] if g["gap_id"] not in done]

    # ---- step 5: package
    def package(self) -> dict[str, str]:
        """Markdown sections keyed by section id. Every bullet carries a citation (R-GRND-01)."""
        return write_package(self.state, self.chunks, self.graph, self.interview_answers(), self.open_gaps())

    # ---- step 6: sign-off
    def review(self, section: str, status: str, by: str, notes: str = "") -> None:
        self.state["review"][section] = {"status": status, "by": by, "notes": notes, "ts": time.time()}
        self.save()

    def handed_over(self) -> bool:
        """R-HUM-01: leaver reviewed AND manager approved every section."""
        sections = self.package().keys()
        return self.state.get("leaver_reviewed", False) and all(
            self.state["review"].get(s, {}).get("status") == "approved" for s in sections)

    # ---- step 7-8: Q&A and escalation
    def qa(self) -> QA:
        vault = Vault.build(self.chunks, self.interview_answers(), self.state.get("escalations", []))
        return QA(vault, self.out / "qa_log.jsonl")

    def escalate(self, q_id: str, question: str) -> dict:
        rec = {"q_id": q_id, "question": question, "routed_to": "leaver" if not self._past_last_day() else "manager",
               "status": "open", "answer": None, "ts": time.time()}
        self.state["escalations"].append(rec)
        self.save()
        return rec

    def answer_escalation(self, q_id: str, answer: str) -> None:
        for e in self.state["escalations"]:
            if e["q_id"] == q_id:
                e.update(status="answered", answer=answer)
        self.save()

    def _past_last_day(self) -> bool:
        return time.strftime("%Y-%m-%d") > self.state["context"].get("last_day", "9999")


# --------------------------------------------------------------------------- module 5: package writer


def _find_line(chunk: dict, pattern: str) -> int | None:
    for i, line in enumerate(chunk["text"].splitlines()):
        if re.search(pattern, line):
            return chunk["start_line"] + i
    return None


def _model_for(workstream: str, models: list[str]) -> str | None:
    words = set(re.findall(r"\w+", workstream.lower()))
    # most shared words wins; on a tie, the name with fewer extra words (stg_bookings over rpt_weekly_bookings)
    scored = [(len(words & set(m.lower().split("_"))), -len(m.split("_")), m) for m in models]
    best = max(scored, default=(0, 0, None))
    return best[2] if best[0] else None


_ENTRY = re.compile(r"""if\s+__name__\s*==\s*['"]__main__['"]|argparse\.ArgumentParser|@click\.command|typer\.Typer""")
_READS = re.compile(r"""(?:read_(?:csv|parquet|json|excel|sql|table|feather|pickle)|load_dataset|np\.load|joblib\.load|"""
                    r"""pickle\.load|torch\.load|spark\.read|\bopen)\s*\(\s*(?:f?['"]([^'"]+)['"])?""")
_SCHEDULE = re.compile(r"(?i)\b(cron|schedule|airflow|prefect|dagster|every (?:day|week|month|monday|night)|nightly|weekly|daily)\b")
_RUN_HINT = re.compile(r"^\s*(?:\$\s*)?(?:python3?|make|dvc|bash|sh|jupyter|papermill|dbt|poetry run|uv run)\s+\S")


def _folder_runbook(ws: str, ctx: dict, chunks: list[dict], answers: list[dict], open_gaps: list[dict]) -> str:
    """Runbook for a workstream given as a folder of a real repo (Python, notebooks, SQL, docs)."""
    prefix = "repo" if ws in (".", "") else f"repo/{ws}"
    mine = [c for c in chunks if c["path"] == prefix or c["path"].startswith(prefix + "/")]
    files = sorted({c["path"] for c in mine})
    code_files = [f for f in files if f.endswith((".py", ".ipynb", ".sql"))]
    title = "the whole repo" if prefix == "repo" else f"`{ws}/`"
    out = [f"## Runbook: {ws}", f"Covers {title}: {len(code_files)} code files.", ""]

    def line_of(c: dict, i: int) -> str:
        return f"{c['path']}:cell{c['start_line']}" if c["kind"] == "notebook_cell" else f"{c['path']}:{c['start_line'] + i}"

    def scan(pattern: re.Pattern, kinds: tuple, limit: int) -> list[tuple[str, str]]:
        hits = []
        for c in mine:
            if c["kind"] not in kinds:
                continue
            for i, l in enumerate(c["text"].splitlines()):
                if pattern.search(l):
                    hits.append((l.strip(), line_of(c, i)))
                    if len(hits) >= limit:
                        return hits
        return hits

    # purpose: the folder's README, else a module docstring
    out.append("**Purpose**")
    readme = next((c for c in mine if c["kind"] == "doc" and Path(c["path"]).name.lower().startswith("readme")
                   and Path(c["path"]).parent.as_posix() == prefix), None) or \
        next((c for c in mine if c["kind"] == "doc" and Path(c["path"]).name.lower().startswith("readme")), None)
    para = None
    if readme:
        for i, l in enumerate(readme["text"].splitlines()):
            if l.strip() and not l.lstrip().startswith(("#", "[!", "![", "<", "=", "-", "*")):
                para = (l.strip(), f"{readme['path']}:{readme['start_line'] + i}")
                break
    doc = next(((c["text"].split('"""')[1].strip().splitlines()[0], f"{c['path']}:{c['start_line']}")
                for c in mine if c["kind"] == "python" and c["text"].lstrip().startswith('"""')
                and c["text"].split('"""')[1].strip()), None)
    if para or doc:
        text, cite = para or doc
        out.append(f"- {text[:300]} [{cite}]")
    else:
        out.append(f"- No README or docstring states the purpose. Ask {ctx['leaver']}. [searched {prefix}/]")

    out.append("\n**Key files**")
    for f in code_files[:10]:
        out.append(f"- `{f.removeprefix('repo/')}` [{f}]")
    if len(code_files) > 10:
        out.append(f"- …and {len(code_files) - 10} more [searched {prefix}/]")

    out.append("\n**Schedule**")
    sched = scan(_SCHEDULE, ("dag_task", "dag_header", "python", "doc"), 3)
    if sched:
        out += [f"- `{t[:160]}` [{c}]" for t, c in sched]
    else:
        out.append(f"- No scheduler or schedule mentioned. Probably run by hand; confirm with {ctx['leaver']}. "
                   f"[searched {prefix}/]")

    out.append("\n**Inputs (data it reads)**")
    writes = re.compile(r"""['"][wax]b?\+?['"]|\.to_(?:csv|parquet|pickle)|\.dump\(""")
    reads = [(t, c) for t, c in scan(_READS, ("python", "notebook_cell", "dag_task"), 60) if not writes.search(t)]
    seen, shown = set(), 0
    for t, c in reads:
        m = _READS.search(t)
        key = (m.group(1) if m and m.group(1) else t)
        if key in seen:
            continue
        seen.add(key)
        out.append(f"- `{t[:160]}` [{c}]")
        shown += 1
        if shown >= 8:
            break
    if not shown:
        out.append(f"- No file or table reads found in code. [searched {prefix}/]")

    out.append("\n**Steps to run**")
    runs = scan(_RUN_HINT, ("doc",), 4) + scan(_ENTRY, ("python",), 4)
    if runs:
        out += [f"- `{t[:160]}` [{c}]" for t, c in runs[:6]]
    else:
        nbs = [f for f in code_files if f.endswith(".ipynb")]
        if nbs:
            out += [f"- Run notebook `{f.removeprefix('repo/')}` top to bottom (no other entry point found). [{f}]" for f in nbs[:4]]
        else:
            out.append(f"- No entry point found. Ask {ctx['leaver']} how this is run. [searched {prefix}/]")

    out.append("\n**How to fix / logic to know**")
    in_folder = lambda path: path == prefix or path.startswith(prefix + "/")
    done = {a["gap_id"] for a in answers if a["status"] == "complete"}
    any_logic = False
    for a in answers:
        if in_folder(a["citation"].rsplit(":", 1)[0]):
            tag = "leaver's account" + (", partial" if a["status"] == "partial" else "")
            out.append(f"- `{a['citation']}`: {a['answer']} ({tag}) [interview:{a['gap_id']}] [{a['citation']}]")
            any_logic = True
    for g in open_gaps:
        if in_folder(g["artifact"]) and g["gap_id"] not in done:
            out.append(f"- OPEN GAP {g['gap_id']}: `{g['snippet']}` is unexplained [{g['citation']}]")
            any_logic = True
    if not any_logic:
        out.append(f"- No flagged logic in this folder. [searched {prefix}/]")

    out.append("\n**Who to ask**")
    out.append(f"- {ctx['leaver']} until {ctx['last_day']}, then {ctx['manager']} [handover context]")
    return "\n".join(out)


def write_package(state: dict, chunks: list[dict], graph: dict, answers: list[dict], open_gaps: list[dict]) -> dict:
    ctx = state["context"]
    by_model = {c["meta"]["model"]: c for c in chunks if c["kind"] == "sql_model"}
    tasks = [c for c in chunks if c["kind"] == "dag_task"]
    headers = {c["meta"]["dag_id"]: c for c in chunks if c["kind"] == "dag_header"}
    tickets = [c for c in chunks if c["kind"] in ("ticket", "message")]
    answers_by_file: dict[str, list[dict]] = {}
    for a in answers:
        answers_by_file.setdefault(a["citation"].rsplit(":", 1)[0], []).append(a)
    open_by_file: dict[str, list[dict]] = {}
    for g in open_gaps:
        open_by_file.setdefault(g["artifact"], []).append(g)

    sections: dict[str, str] = {}
    for ws in ctx.get("workstreams", []):
        if ctx.get("workstream_paths"):
            sections[f"runbook: {ws}"] = _folder_runbook(ws, ctx, chunks, answers, open_gaps)
            continue
        model = _model_for(ws, list(by_model))
        if not model:
            sections[f"runbook: {ws}"] = f"## Runbook: {ws}\n\n_No artifact matched this workstream; ask {ctx['leaver']}._"
            continue
        c = by_model[model]
        path = c["path"]
        task = next((t for t in tasks if model in t["meta"].get("builds", [])), None)
        lines = [f"## Runbook: {ws}", f"Builds table `{model}` from `{path}`.", ""]

        # purpose
        header = [l.lstrip("- ").strip() for l in c["text"].splitlines() if l.strip().startswith("--")]
        # a ticket that created the model states its purpose; incident tickets go under "how it fails"
        mention = next((t for t in tickets if t["kind"] == "ticket" and model in t["meta"].get("mentions", [])
                        and re.match(r"(?i)(add|build|create|new)\b", t["text"])), None)
        lines.append("**Purpose**")
        if header:
            lines.append(f"- {' '.join(header)} [{path}:1]")
        elif mention:
            lines.append(f"- {mention['text'].splitlines()[0]} [{mention['id']}]")
        else:
            lines.append(f"- Builds `{model}`. No written purpose found. [{c['id']}]")

        # schedule
        lines.append("\n**Schedule**")
        if task:
            h = headers.get(task["meta"]["dag_id"])
            sl = _find_line(h, r"schedule") if h else None
            cite = f"{h['path']}:{sl}" if sl else task["id"]
            lines.append(f"- DAG `{task['meta']['dag_id']}`, cron `{task['meta']['schedule']}` (UTC) [{cite}]")
        else:
            lines.append(f"- Not scheduled by any DAG we found. [{c['id']}]")

        # inputs
        lines.append("\n**Inputs**")
        for t in c["meta"]["reads"]:
            ln = _find_line(c, re.escape(t.split(".")[-1])) or 1
            lines.append(f"- `{t}` [{path}:{ln}]")

        # steps to run
        lines.append("\n**Steps to run**")
        if task:
            lines.append(f"- `dbt run --select {model}` (Airflow task `{task['meta']['task_id']}`) [{task['id']}]")
        else:
            lines.append(f"- `dbt run --select {model}` [{c['id']}]")

        # how it fails
        lines.append("\n**How it fails**")
        if task and task["meta"]["dag_id"] in headers:
            h = headers[task["meta"]["dag_id"]]
            rl = _find_line(h, r"retries")
            if rl:
                lines.append(f"- Airflow retries the task before failing: `{h['text'].splitlines()[rl - h['start_line']].strip()}` "
                             f"[{h['path']}:{rl}]")
        for t in tickets:
            if model in t["meta"].get("mentions", []) and t["kind"] == "ticket":
                lines.append(f"- Past issue: {t['text'].splitlines()[0]} [{t['id']}]")

        # how to fix: explained logic + open gaps
        lines.append("\n**How to fix / logic to know**")
        for a in answers_by_file.get(path, []):
            tag = "leaver's account" + (", partial" if a["status"] == "partial" else "")
            lines.append(f"- `{a['citation']}`: {a['answer']} ({tag}) [interview:{a['gap_id']}] [{a['citation']}]")
        for g in open_by_file.get(path, []):
            if not any(a["gap_id"] == g["gap_id"] and a["status"] == "complete" for a in answers):
                lines.append(f"- OPEN GAP {g['gap_id']}: `{g['snippet']}` is unexplained [{g['citation']}]")

        # who to ask
        lines.append("\n**Who to ask**")
        lines.append(f"- {ctx['leaver']} until {ctx['last_day']}, then {ctx['manager']} [handover context]")
        sections[f"runbook: {ws}"] = "\n".join(lines)

    # decision log
    dl = ["## Decision log", "Why the non-obvious logic exists. Interview answers are the leaver's account, not verified fact.", ""]
    for a in answers:
        dl.append(f"- `{a['citation']}`: {a['answer']} [interview:{a['gap_id']}]")
    if not answers:
        dl.append("_No interview answers yet._")
    sections["decision log"] = "\n".join(dl)

    og = ["## Open gaps", "Logic nobody has explained yet. Ask before changing it.", ""]
    for g in open_gaps:
        og.append(f"- {g['gap_id']} `{g['snippet']}` ({g['why_flagged']}) [{g['citation']}]")
    if not open_gaps:
        og.append("_None._")
    sections["open gaps"] = "\n".join(og)
    return sections


def main() -> None:
    ap = argparse.ArgumentParser(description="Relay: ingest, detect gaps and plan the interview")
    ap.add_argument("corpus", type=Path)
    ap.add_argument("--out", type=Path, default=Path("out"))
    args = ap.parse_args()
    st = Handover(args.out).setup(args.corpus)
    print(f"gaps: {len(st['gaps'])}  interview: {len(st['plan'])} questions "
          f"({len(st['plan']) * 3} min)  overflow: {len(st['overflow'])}  skipped files: {len(st['skipped'])}")
    print("next: python web/build.py, then python -m http.server -d web/site 8000")


if __name__ == "__main__":
    main()
