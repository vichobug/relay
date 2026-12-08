"""Module 7 (cited Q&A) and module 8 (escalation).

Vault = ingested chunks + the leaver's interview answers + answers to past escalations.
Retrieval: BM25 over the vault, then 1-hop graph expansion (an artifact pulls in the interview answers
about it, and vice versa). Answering is rule-based and extractive: the leaver's account if one was
retrieved, otherwise the best-matching source line. Every citation is a retrieved source by construction.
No source above the relevance threshold -> no answer, escalation record (R-GRND-02).
Every question is logged to out/qa_log.jsonl (R-LOG-01).
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from rank_bm25 import BM25Okapi

_STOP = set("""a an the is are was were be been of to in on for and or but with at by from as it its this that
these those what why how when where who which does do did can could should would will not no any there here
i we you they he she me my our your their about into than then so if""".split())

MIN_COVERAGE = 0.4         # share of the question's content words a source must contain
TOP_K = 5
LEAVER_MARGIN = 0.15       # an interview answer may match a little worse than the top source and still win


# tiny query expansion so keyword retrieval finds the obvious target
_EXPAND = {"when": ["schedule"], "often": ["schedule"], "time": ["schedule"], "fail": ["retries"],
           "fails": ["retries"], "retry": ["retries"], "source": ["from"], "comes": ["from"]}


def _stem(t: str) -> str:
    """Very light stemming so 'fails'/'fail' and 'plays'/'play' match. Embeddings will replace this."""
    if len(t) > 4 and t.endswith("ing"):
        return t[:-3]
    if len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
        return t[:-1]
    return t


# plain-English words a successor uses for what the code does, mapped to one shared token
_PHRASES = [(re.compile(r"(?<=\d),(?=\d{3}\b)"), ""),                      # 5,000 -> 5000
            (re.compile(r"\b(\d+)\.0+\b"), r"\1"),                             # 20.0 -> 20
            (re.compile(r"\b(left|leave|leaves|leaving|taken|kept|keep|keeps|throw|throws|threw|thrown|"
                        r"toss|tossed|cut|cuts|filter|filtered|weed|weeded|kick|kicked) (out|off)\b"), " exclude "),
            (re.compile(r"\bkeeps? only\b"), " exclude "), (re.compile(r"\bnot (counted|included)\b"), " exclude ")]
_SYN = {w: "exclude" for w in """exclude excludes excluded excluding drop drops dropped dropping remove removes removed
removing filter filters filtered filtering skip skips skipped ignore ignores ignored omit omits omitted missing
leaves""".split()}
_SYN.update({"zero": "0", "dollar": "amount", "dollars": "amount", "threshold": "cutoff", "cut": "cutoff"})


# "which file / where does X come from" questions are answered by the line that loads the data
_DATA_Q = re.compile(r"(?i)\b(which|what) (file|csv|table|data\w*|input|spreadsheet)|come[s]? from|\bloaded\b|"
                     r"read (in|from)|\bstored\b|raw data|input file|data source")
_READ_LINE = re.compile(r"read_csv|read\.csv|read_parquet|read_excel|read_json|read_sql|read_table|DictReader|"
                        r"\bopen\(|np\.load|load_dataset|read_games|\bFROM\s+[\w{]", re.I)
_WHY_Q = re.compile(r"(?i)\bwhy\b|how come|what'?s the reason|what is the reason|reason for|\bpurpose\b")


def tokens(text: str) -> list[str]:
    text = text.lower()
    for rx, rep in _PHRASES:
        text = rx.sub(rep, text)
    return [_stem(_SYN.get(t, t)) for t in re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", text) if t not in _STOP]


def source_tokens(text: str) -> list[str]:
    """tokens() plus a `datasource` marker for every line that loads data."""
    return tokens(text) + ["datasource"] * sum(1 for l in text.splitlines() if _READ_LINE.search(l))


def query_tokens(question: str) -> list[str]:
    raw = re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", question.lower())
    # expansions count double: they encode what the question word is really asking for
    extra = ["datasource"] * 2 if _DATA_Q.search(question) else []
    return tokens(question) + [_stem(e) for t in raw for e in _EXPAND.get(t, []) for _ in range(2)] + extra


@dataclass
class Source:
    id: str                 # citation id, e.g. repo/models/fct_capacity.sql:1-5 or interview:G-02
    kind: str
    text: str
    path: str = ""
    start_line: int = 0
    about: str = ""         # for interview/escalation answers: the artifact they explain
    label: str = ""         # e.g. "leaver's account" (R-GRND-04)


@dataclass
class Answer:
    q_id: str
    question: str
    answer: str | None
    sources: list[str]
    confidence: str          # high | medium | low | ""
    escalated: bool
    retrieved: list[str] = field(default_factory=list)


class Vault:
    def __init__(self, sources: list[Source]):
        self.sources = sources
        self.by_id = {s.id: s for s in sources}
        self._index = {s.id: i for i, s in enumerate(sources)}
        self._toks = [set(source_tokens(s.text + " " + s.path + " " + s.about)) for s in sources]
        self._bm25 = BM25Okapi([sorted(t) or ["_"] for t in self._toks])
        self._df = Counter(t for ts in self._toks for t in ts)

    def idf(self, token: str) -> float:
        """How telling a word is: rare words count more, and a word found nowhere in the vault counts most
        ("pizza" in a question about an FX repo)."""
        n, df = len(self.sources), self._df.get(token, 0)
        return math.log(1 + (n - df + 0.5) / (df + 0.5))

    @classmethod
    def build(cls, chunks: list[dict], interview: list[dict], escalations: list[dict]) -> "Vault":
        srcs = [Source(c["id"], c["kind"], c["text"], c["path"], c["start_line"]) for c in chunks]
        for a in interview:
            what = f"\n{a['what']}" if a.get("what") else ""
            srcs.append(Source(f"interview:{a['gap_id']}", "interview",
                               f"Q: {a['question']}{what}\nA: {a['answer']}", about=a["citation"],
                               label="leaver's account"))
        for e in escalations:
            if e.get("status") == "answered":
                srcs.append(Source(f"escalation:{e['q_id']}", "escalation",
                                   f"Q: {e['question']}\nA: {e['answer']}", label=f"answer from {e['routed_to']}"))
        return cls(srcs)

    def retrieve(self, question: str, k: int = TOP_K) -> list[tuple[Source, float]]:
        q = query_tokens(question)
        if not q or not self.sources:
            return []
        scores = self._bm25.get_scores(q)
        qset = set(q)

        weight = {t: self.idf(t) for t in qset}
        total = sum(weight.values())

        def coverage(s: Source) -> float:
            """Share of the question's words a source contains (the 40% bar). It must also contain at least two
            of them, or all of them if the question has only one, so one shared word ("make") isn't enough."""
            hit = qset & self._toks[self._index[s.id]]
            if len(hit) < min(2, len(qset)):
                return 0.0
            return len(hit) / len(qset)

        def telling(s: Source) -> float:
            """Same, but rare words count more ("182" over "trading"): decides which passing source comes first."""
            return sum(weight[t] for t in qset & self._toks[self._index[s.id]]) / total

        ranked = sorted(range(len(self.sources)), key=lambda i: -scores[i])[:k]
        bm25 = {self.sources[i].id: scores[i] for i in range(len(self.sources))}
        hits = [(self.sources[i], coverage(self.sources[i])) for i in ranked if scores[i] > 0]
        # 1-hop expansion: artifact <-> interview answers about it
        ids = {s.id for s, _ in hits}
        for s, _ in list(hits):
            for other in self.sources:
                if other.id in ids:
                    continue
                linked = (other.kind == "interview" and s.path and other.about.startswith(s.path)) or \
                         (s.kind == "interview" and other.path and s.about.startswith(other.path + ":"))
                if linked:
                    hits.append((other, coverage(other)))
                    ids.add(other.id)
        return sorted(hits, key=lambda h: (-h[1], -telling(h[0]), -bm25.get(h[0].id, 0)))


def best_line(source: Source, question: str, idf=None) -> tuple[str, str]:
    """The single line of a source that best matches the question: (citation, line text).
    Notebook cells are cited as a whole cell, but the answer still quotes the best line in it."""
    lines = source.text.splitlines()
    if not lines:
        return source.id, ""
    if source.kind not in ("sql_model", "dag_task", "dag_header", "python", "notebook_cell"):
        return source.id, " — ".join(source.text[:300].splitlines())
    path_words = set(tokens(source.path))            # file-name words match every line, so they can't pick one
    q = [t for t in query_tokens(question) if t not in path_words] or query_tokens(question)
    w = idf or (lambda t: 1.0)      # rare words ("182") pick the line over common ones ("trading", "day")
    best = max(range(len(lines)), key=lambda i: sum(q.count(t) * w(t) for t in set(source_tokens(lines[i]))), default=0)
    if not set(q) & set(source_tokens(lines[best])):
        return source.id, " — ".join(source.text[:300].splitlines())
    if source.kind == "notebook_cell" or not source.start_line:
        return source.id, lines[best]
    return f"{source.path}:{source.start_line + best}", lines[best]


class QA:
    def __init__(self, vault: Vault, log_path: Path):
        self.vault = vault
        self.log_path = log_path

    def ask(self, question: str) -> Answer:
        start = time.monotonic()
        q_id = "Q-" + uuid.uuid4().hex[:6]
        hits = self.vault.retrieve(question)
        scored = [(s, cov) for s, cov in hits if cov >= MIN_COVERAGE]
        relevant = [s for s, _ in scored]
        retrieved_ids = [s.id for s, _ in hits]

        if not relevant:
            ans = Answer(q_id, question, None, [], "", True, retrieved_ids)
        else:
            ans = self._extractive_answer(q_id, question, scored)
        ans.retrieved = retrieved_ids
        self._log(ans, int((time.monotonic() - start) * 1000))
        return ans

    def _extractive_answer(self, q_id: str, question: str, scored: list[tuple[Source, float]]) -> Answer:
        """The leaver's account if one matches the question about as well as the best source does (an answer
        pulled in only because it is about the same file is not enough); otherwise the best source line."""
        relevant = [s for s, _ in scored]
        best = scored[0][1]
        # a "why" question is what the interview is for; for "where/what" the code itself answers
        margin = LEAVER_MARGIN if _WHY_Q.search(question) else 0.0
        leaver = next((s for s, cov in scored if s.kind in ("interview", "escalation") and cov >= best - margin),
                      None)
        if leaver:
            text = leaver.text.split("\nA: ", 1)[-1].strip()
            srcs = [leaver.id]
            if leaver.about:
                srcs.append(leaver.about)
            return Answer(q_id, question, f"{text} ({leaver.label}.)", srcs, "high" if len(relevant) > 1 else "medium",
                          False)
        top = relevant[0]
        cite, line = best_line(top, question, self.vault.idf)
        where = cite.split("/", 1)[-1] if "/" in cite else cite
        quote = f"“{line.strip()}”" if top.kind in ("ticket", "message") else f"`{line.strip()}`"
        return Answer(q_id, question, f"Closest match, in `{where}`: {quote}. Relay quotes the source; "
                      "it does not interpret it.", [cite], "low", False)

    def _log(self, ans: Answer, latency_ms: int) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        rec = {"q_id": ans.q_id, "question": ans.question, "retrieved": ans.retrieved, "answer": ans.answer,
               "sources": ans.sources, "confidence": ans.confidence,
               "outcome": "escalated" if ans.escalated else "answered", "latency_ms": latency_ms,
               "ts": time.time()}
        with self.log_path.open("a") as f:
            f.write(json.dumps(rec) + "\n")
