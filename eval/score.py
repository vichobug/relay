"""Score Relay against a hand-written answer key (Goals 2, 3 and 4).

    .venv/bin/python -m eval.score                 # every repo in eval/test_set/repos.csv
    .venv/bin/python -m eval.score compas          # one repo by its slug

The key lives in eval/test_set/<slug>/:
  gaps.csv       decisions a successor would need explained      id, file, code, what, why
  questions.csv  questions a successor would ask                 id, question, answer, keywords, source_file,
                                                                 source_code, from_gap
Rows whose id starts with EXAMPLE are ignored. The person writing the key must not read Relay's rules or output.

What it measures, per repo:
  Gap recall      key decisions Relay flagged / key decisions                      (Goal 3, target >= 70%)
  Gap precision   Relay flags that match a key decision / Relay flags               (Goal 3, target >= 70%)
  Interview time  questions in Relay's plan x minutes each                          (Goal 4 estimate, <= 45)
  Answer accuracy questions answered with the right source AND the key's keywords   (Goal 2, target >= 80%)
                  for Relay (code + simulated interview) and for plain search over the code only;
                  Relay should beat plain search by 20+ points.

The leaver is simulated without AI: for every planned interview question that matches a key decision, the key's
`why` is recorded as the leaver's answer. Questions Relay asks that the key doesn't cover get no answer.

Matching a flag to a key decision: same file, and the key's code line is within 2 lines of the flag (or in the
same notebook cell). A merged flag counts at each place it lists ("Repeated in").

Output: a table on screen, and out/eval/<slug>/ with results.json, unmatched_flags.csv (for the key writer to
review: a flag the key missed may still be a fair question) and answers.csv (every answer, for a manual check).
"""
from __future__ import annotations

import csv
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from relay import fetch
from relay.handover import Handover
from relay.qa import QA, Vault

ROOT = Path(__file__).resolve().parent.parent
TEST_SET = ROOT / "eval" / "test_set"
OUT = ROOT / "out" / "eval"
LINE_TOLERANCE = 2
CITE = re.compile(r"^(?P<path>.+?):(?:cell(?P<cell>\d+)|(?P<a>\d+)(?:-(?P<b>\d+))?)$")


# --------------------------------------------------------------------------- reading the key


@dataclass
class Loc:
    path: str                 # relative to the corpus root, e.g. repo/src/a.py
    lines: tuple[int, int] = (0, 0)
    cell: int = 0

    def near(self, other: "Loc", tol: int = LINE_TOLERANCE) -> bool:
        if self.path != other.path:
            return False
        if self.cell or other.cell:
            return self.cell == other.cell
        return self.lines[0] - tol <= other.lines[1] and other.lines[0] - tol <= self.lines[1]


@dataclass
class KeyGap:
    id: str
    file: str
    code: str
    what: str
    why: str
    locs: list[Loc] = field(default_factory=list)


@dataclass
class KeyQuestion:
    id: str
    question: str
    answer: str
    keywords: list[str]
    source_file: str
    source_code: str
    from_gap: str
    locs: list[Loc] = field(default_factory=list)


def _rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8-sig") as f:
        rows = [{k.strip().lower(): (v or "").strip() for k, v in r.items() if k} for r in csv.DictReader(f)]
    return [r for r in rows if r.get("id") and not r["id"].upper().startswith("EXAMPLE")]


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def locate(corpus: Path, file: str, code: str) -> list[Loc]:
    """Where `code` (copied from the file) appears. Notebooks resolve to cells, counted like Relay counts them
    (every cell, markdown included, from 1). Raises if the file or the code can't be found, so key typos surface."""
    rel = "repo/" + file.strip().lstrip("/").removeprefix("repo/")
    p = corpus / rel
    if not p.exists():
        raise KeyError(f"file not found: {file}")
    want = _norm(code)
    if not want:
        raise KeyError(f"no code given for {file}")
    out = []
    if p.suffix == ".ipynb":
        import nbformat
        nb = nbformat.read(p, as_version=4)
        for i, cell in enumerate(nb.cells, start=1):
            if want in _norm(cell.source):
                out.append(Loc(rel, cell=i))
    else:
        text = p.read_text(errors="replace")
        lines = text.splitlines()
        for i, line in enumerate(lines, start=1):
            if want in _norm(line):
                out.append(Loc(rel, (i, i)))
        if not out and want in _norm(text):          # a snippet spanning several lines
            first = _norm(code.splitlines()[0])
            out = [Loc(rel, (i, i + len(code.splitlines()) - 1)) for i, l in enumerate(lines, 1) if first in _norm(l)]
    if not out:
        raise KeyError(f"code not found in {file}: {code[:60]!r}")
    return out


def parse_cite(c: str) -> Loc | None:
    m = CITE.match(c)
    if not m:
        return None
    if m["cell"]:
        return Loc(m["path"], cell=int(m["cell"]))
    a = int(m["a"])
    return Loc(m["path"], (a, int(m["b"] or a)))


# --------------------------------------------------------------------------- scoring


def gap_locs(g: dict) -> list[Loc]:
    return [l for l in (parse_cite(c) for c in [g["citation"], *g.get("meta", {}).get("also_at", [])]) if l]


def _distance(a: Loc, b: Loc) -> int:
    if a.cell or b.cell:
        return 0
    return max(0, a.lines[0] - b.lines[1], b.lines[0] - a.lines[1])


def match_gaps(flags: list[dict], key: list[KeyGap]) -> dict[str, list[str]]:
    """key id -> Relay gap ids that hit it. Each flag location goes to the closest key row only, so a flag on
    line 5 doesn't also count for decisions on lines 4 and 6."""
    hits: dict[str, list[str]] = {k.id: [] for k in key}
    for g in flags:
        for fl in gap_locs(g):
            near = [(_distance(fl, kl), i, k) for i, k in enumerate(key) for kl in k.locs if fl.near(kl)]
            if near:
                k = min(near, key=lambda x: (x[0], x[1]))[2]
                if g["gap_id"] not in hits[k.id]:
                    hits[k.id].append(g["gap_id"])
    return hits


def source_ok(ans_sources: list[str], q: KeyQuestion, gap_hits: dict[str, list[str]], key_by_id: dict) -> bool:
    good_interview = {f"interview:{gid}" for gid in gap_hits.get(q.from_gap, [])}
    targets = list(q.locs) + (key_by_id[q.from_gap].locs if q.from_gap in key_by_id else [])
    for s in ans_sources:
        if s in good_interview:
            return True
        loc = parse_cite(s)
        if loc and any(loc.near(t, tol=0) or t.near(loc, tol=0) for t in targets):
            return True
    return False


def facts_ok(answer: str | None, keywords: list[str]) -> bool | None:
    """None when the key gives no keywords: that answer needs a manual check."""
    if not keywords:
        return None
    a = (answer or "").lower()
    return all(k.lower() in a for k in keywords)


def score_repo(slug: str, corpus: Path, key_dir: Path, out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    key: list[KeyGap] = []
    for r in _rows(key_dir / "gaps.csv"):
        k = KeyGap(r["id"], r.get("file", ""), r.get("code", ""), r.get("what", ""), r.get("why", ""))
        try:
            k.locs = locate(corpus, k.file, k.code)
            key.append(k)
        except KeyError as e:
            problems.append(f"gaps.csv {k.id}: {e}")
    key_by_id = {k.id: k for k in key}
    qs: list[KeyQuestion] = []
    for r in _rows(key_dir / "questions.csv"):
        q = KeyQuestion(r["id"], r.get("question", ""), r.get("answer", ""),
                        [k.strip() for k in r.get("keywords", "").split(";") if k.strip()],
                        r.get("source_file", ""), r.get("source_code", ""), r.get("from_gap", ""))
        if q.source_file:
            try:
                q.locs = locate(corpus, q.source_file, q.source_code)
            except KeyError as e:
                problems.append(f"questions.csv {q.id}: {e}")
        if q.from_gap and q.from_gap not in key_by_id:
            problems.append(f"questions.csv {q.id}: from_gap {q.from_gap} is not a row in gaps.csv")
        qs.append(q)

    # ---- Relay: detect gaps and plan the interview
    h = Handover(out / "relay")
    st = h.setup(corpus)
    flags = st["gaps"]
    hits = match_gaps(flags, key)
    matched_flags = {gid for ids in hits.values() for gid in ids}
    found = [k for k in key if hits[k.id]]
    planned = set(st["plan"])
    found_in_plan = [k for k in key if set(hits[k.id]) & planned]

    # ---- simulated leaver: answer planned questions that match the key with the key's `why`
    gap_to_key = {gid: k for k in key for gid in hits[k.id]}
    for gid in st["plan"]:
        k = gap_to_key.get(gid)
        if k and k.why:
            if h.record_answer(gid, k.why) == "follow_up":
                h.record_answer(gid, k.why)

    # ---- answers: Relay (code + interview) vs plain search (code only)
    relay_qa = h.qa()
    plain_qa = QA(Vault.build(h.chunks, [], []), out / "plain_qa_log.jsonl")
    rows, tally = [], {"relay": [0, 0, 0], "plain": [0, 0, 0]}    # correct, said "I don't know", wrong
    for q in qs:
        rec = {"id": q.id, "question": q.question, "key_answer": q.answer}
        for name, qa in (("relay", relay_qa), ("plain", plain_qa)):
            a = qa.ask(q.question)
            src = source_ok(a.sources, q, hits, key_by_id) if not a.escalated else False
            fact = facts_ok(a.answer, q.keywords) if not a.escalated else False
            ok = src and (fact if fact is not None else True)
            tally[name][0 if ok else (1 if a.escalated else 2)] += 1
            rec.update({f"{name}_answer": a.answer or "(I don't know: escalated)", f"{name}_sources": " ".join(a.sources),
                        f"{name}_source_ok": src, f"{name}_keywords_ok": "check by hand" if fact is None else fact,
                        f"{name}_correct": ok})
        rows.append(rec)

    n_q = len(qs)
    res = {
        "repo": slug,
        "key_decisions": len(key),
        "relay_flags": len(flags),
        "gap_recall": len(found) / len(key) if key else None,
        "gap_recall_in_interview": len(found_in_plan) / len(key) if key else None,
        "gap_precision": len(matched_flags) / len(flags) if flags else None,
        "interview_minutes": sum(g["minutes"] for g in flags if g["gap_id"] in planned),
        "questions": n_q,
        "relay_accuracy": tally["relay"][0] / n_q if n_q else None,
        "plain_accuracy": tally["plain"][0] / n_q if n_q else None,
        "relay_dont_know": tally["relay"][1], "relay_wrong": tally["relay"][2],
        "plain_dont_know": tally["plain"][1], "plain_wrong": tally["plain"][2],
        "missed_decisions": [{"id": k.id, "file": k.file, "code": k.code, "what": k.what} for k in key if not hits[k.id]],
        "key_problems": problems,
        "manual_checks": sum(1 for r in rows if r.get("relay_keywords_ok") == "check by hand"),
    }
    (out / "results.json").write_text(json.dumps(res, indent=1))
    with (out / "unmatched_flags.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["gap_id", "citation", "snippet", "question", "fair_question? (yes/no)"])
        for g in flags:
            if g["gap_id"] not in matched_flags:
                w.writerow([g["gap_id"], g["citation"], g["snippet"], g["question"], ""])
    if rows:
        with (out / "answers.csv").open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    return res


# --------------------------------------------------------------------------- CLI


def _pct(x: float | None) -> str:
    return "  n/a" if x is None else f"{x * 100:4.0f}%"


def main(argv: list[str]) -> int:
    repos = _rows(TEST_SET / "repos.csv")
    if argv:
        repos = [r for r in repos if r["id"] in argv]
    results = []
    for r in repos:
        key_dir = TEST_SET / r["id"]
        if not _rows(key_dir / "gaps.csv") and not _rows(key_dir / "questions.csv"):
            print(f"{r['id']}: answer key is still empty, skipped")
            continue
        corpus = OUT / "repos" / r["id"]
        if not (corpus / "repo").exists():
            print(f"{r['id']}: downloading {r['github']} @ {r['commit'][:7]}")
            owner_repo = fetch.parse_github_url(r["github"])
            data = fetch._download(f"https://github.com/{owner_repo[0]}/{owner_repo[1]}/archive/{r['commit']}.zip")
            fetch._unpack(data, corpus)
        fetch.write_context(corpus, team="Test", company=r["id"], leaver="Leaver", successor="Successor",
                            manager="Manager", last_day="2099-12-31", workstreams=["."])
        results.append(score_repo(r["id"], corpus, key_dir, OUT / r["id"]))

    if not results:
        print("Nothing scored yet. Fill in eval/test_set/<repo>/gaps.csv and questions.csv first.")
        return 1
    print()
    print(f"{'repo':<12} {'key':>4} {'flags':>5} {'recall':>7} {'in 45m':>7} {'precis.':>7} {'min':>4} "
          f"{'Qs':>3} {'Relay':>6} {'plain':>6} {'lift':>6}")
    for x in results:
        lift = (x["relay_accuracy"] - x["plain_accuracy"]) * 100 if x["questions"] else None
        print(f"{x['repo']:<12} {x['key_decisions']:>4} {x['relay_flags']:>5} {_pct(x['gap_recall']):>7} "
              f"{_pct(x['gap_recall_in_interview']):>7} {_pct(x['gap_precision']):>7} {x['interview_minutes']:>4} "
              f"{x['questions']:>3} {_pct(x['relay_accuracy']):>6} {_pct(x['plain_accuracy']):>6} "
              f"{'' if lift is None else f'{lift:+.0f}':>6}")
    tot_key = sum(x["key_decisions"] for x in results)
    tot_flags = sum(x["relay_flags"] for x in results)
    tot_q = sum(x["questions"] for x in results)
    found = sum((x["gap_recall"] or 0) * x["key_decisions"] for x in results)
    prec = sum((x["gap_precision"] or 0) * x["relay_flags"] for x in results)
    ra = sum((x["relay_accuracy"] or 0) * x["questions"] for x in results)
    pa = sum((x["plain_accuracy"] or 0) * x["questions"] for x in results)
    print(f"{'ALL':<12} {tot_key:>4} {tot_flags:>5} {_pct(found / tot_key if tot_key else None):>7} {'':>7} "
          f"{_pct(prec / tot_flags if tot_flags else None):>7} {'':>4} {tot_q:>3} "
          f"{_pct(ra / tot_q if tot_q else None):>6} {_pct(pa / tot_q if tot_q else None):>6} "
          f"{'' if not tot_q else f'{(ra - pa) / tot_q * 100:+.0f}':>6}")
    print("\nTargets: recall >= 70%, precision >= 70%, interview <= 45 min, Relay accuracy >= 80% and >= plain + 20.")
    for x in results:
        for p in x["key_problems"]:
            print(f"KEY PROBLEM {x['repo']}: {p}")
        if x["manual_checks"]:
            print(f"{x['repo']}: {x['manual_checks']} answers have no keywords in the key; check them in "
                  f"out/eval/{x['repo']}/answers.csv")
    print("Details: out/eval/<repo>/ (results.json, unmatched_flags.csv, answers.csv)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
