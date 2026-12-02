"""Module 7 (cited Q&A) and module 8 (escalation).

Vault = ingested chunks + the leaver's interview answers + answers to past escalations.
Retrieval: BM25 over the vault, then 1-hop graph expansion (an artifact pulls in the interview answers
about it, and vice versa). Answering:
  online  - the LLM answers ONLY from retrieved sources, returns cited ids; the citation checker drops any
            id that was not retrieved (R-GRND-03). No valid citation left -> escalate.
  offline - extractive: leaver's account if one was retrieved, otherwise the best-matching source line.
No source above the relevance threshold -> no answer, escalation record (R-GRND-02).
Every question is logged to out/qa_log.jsonl (R-LOG-01).
"""
from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from rank_bm25 import BM25Okapi

from relay import llm

_STOP = set("""a an the is are was were be been of to in on for and or but with at by from as it its this that
these those what why how when where who which does do did can could should would will not no any there here
i we you they he she me my our your their about into than then so if""".split())

MIN_COVERAGE = 0.4         # offline: share of the question's content words a source must contain
MIN_COVERAGE_ONLINE = 0.2  # online: looser gate; the LLM decides answerability and the citation checker verifies
TOP_K = 5


# tiny query expansion so offline retrieval finds the obvious target; the online LLM does not need it
_EXPAND = {"when": ["schedule"], "often": ["schedule"], "time": ["schedule"], "fail": ["retries"],
           "fails": ["retries"], "retry": ["retries"], "source": ["from"], "comes": ["from"]}


def _stem(t: str) -> str:
    """Very light stemming so 'fails'/'fail' and 'plays'/'play' match. Embeddings will replace this."""
    if len(t) > 4 and t.endswith("ing"):
        return t[:-3]
    if len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
        return t[:-1]
    return t


def tokens(text: str) -> list[str]:
    return [_stem(t) for t in re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", text.lower()) if t not in _STOP]


def query_tokens(question: str) -> list[str]:
    raw = re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", question.lower())
    # expansions count double: they encode what the question word is really asking for
    return tokens(question) + [_stem(e) for t in raw for e in _EXPAND.get(t, []) for _ in range(2)]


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
    mode: str = "offline"


class Vault:
    def __init__(self, sources: list[Source]):
        self.sources = sources
        self.by_id = {s.id: s for s in sources}
        self._bm25 = BM25Okapi([tokens(s.text + " " + s.path + " " + s.about) or ["_"] for s in sources])

    @classmethod
    def build(cls, chunks: list[dict], interview: list[dict], escalations: list[dict]) -> "Vault":
        srcs = [Source(c["id"], c["kind"], c["text"], c["path"], c["start_line"]) for c in chunks]
        for a in interview:
            srcs.append(Source(f"interview:{a['gap_id']}", "interview",
                               f"Q: {a['question']}\nA: {a['answer']}", about=a["citation"],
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

        def coverage(s: Source) -> float:
            st = set(tokens(s.text + " " + s.path + " " + s.about))
            return len(qset & st) / len(qset)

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
        return sorted(hits, key=lambda h: (-h[1], -bm25.get(h[0].id, 0)))


def best_line(source: Source, question: str) -> str:
    """Narrow a multi-line artifact citation to the single line that best matches the question."""
    if source.kind not in ("sql_model", "dag_task", "dag_header", "python") or not source.start_line:
        return source.id
    # words from the file name match every line, so they cannot pick one
    path_words = set(tokens(source.path))
    q = [t for t in query_tokens(question) if t not in path_words] or query_tokens(question)
    lines = source.text.splitlines()
    best = max(range(len(lines)), key=lambda i: sum(q.count(t) for t in set(tokens(lines[i]))), default=0)
    if not lines or not set(q) & set(tokens(lines[best])):
        return source.id
    return f"{source.path}:{source.start_line + best}"


def check_citations(cited: list[str], retrieved: list[Source]) -> list[str]:
    """R-GRND-03: keep only citations that resolve to a retrieved source (a line inside it counts)."""
    ok = []
    for c in cited:
        for s in retrieved:
            if c == s.id:
                ok.append(c)
                break
            m = re.fullmatch(r"(.+):(\d+)", c)
            if m and s.path == m.group(1) and s.start_line and \
                    s.start_line <= int(m.group(2)) < s.start_line + len(s.text.splitlines()):
                ok.append(c)
                break
    return list(dict.fromkeys(ok))


_ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "answerable": {"type": "boolean"},
        "answer": {"type": "string"},
        "sources": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
    },
    "required": ["answerable", "answer", "sources", "confidence"],
    "additionalProperties": False,
}

_SYSTEM = (
    "You answer a successor's questions about a data team's pipelines using ONLY the numbered sources given. "
    "Never use general knowledge. Lead with the direct answer in at most 3 sentences. Cite source ids exactly "
    "as given (you may cite a single line as path:line inside a cited file). Anything from a source labeled "
    "\"leaver's account\" must be phrased as the leaver's account, not verified fact. If the sources do not "
    "answer the question, set answerable=false."
)


class QA:
    def __init__(self, vault: Vault, log_path: Path):
        self.vault = vault
        self.log_path = log_path

    def ask(self, question: str) -> Answer:
        start = time.monotonic()
        q_id = "Q-" + uuid.uuid4().hex[:6]
        hits = self.vault.retrieve(question)
        online = llm.available()
        relevant = [s for s, cov in hits if cov >= (MIN_COVERAGE_ONLINE if online else MIN_COVERAGE)]
        retrieved_ids = [s.id for s, _ in hits]

        if not relevant:
            ans = Answer(q_id, question, None, [], "", True, retrieved_ids)
        elif online:
            ans = self._llm_answer(q_id, question, relevant)
        else:
            ans = self._extractive_answer(q_id, question, relevant)
        ans.retrieved = retrieved_ids
        self._log(ans, int((time.monotonic() - start) * 1000))
        return ans

    def _extractive_answer(self, q_id: str, question: str, relevant: list[Source]) -> Answer:
        leaver = next((s for s in relevant if s.kind in ("interview", "escalation")), None)
        if leaver:
            text = leaver.text.split("\nA: ", 1)[-1].strip()
            srcs = [leaver.id]
            if leaver.about:
                srcs.append(leaver.about)
            return Answer(q_id, question, f"{text} ({leaver.label}.)", srcs, "high" if len(relevant) > 1 else "medium",
                          False)
        top = relevant[0]
        cite = best_line(top, question)
        line = top.text.splitlines()[int(cite.rsplit(":", 1)[1]) - top.start_line] if cite != top.id else " — ".join(top.text[:300].splitlines())
        return Answer(q_id, question, f"Best-matching source line: `{line.strip()}`. Offline mode quotes the source; "
                      "it does not interpret it.", [cite], "low", False)

    def _llm_answer(self, q_id: str, question: str, retrieved: list[Source]) -> Answer:
        blocks = []
        for s in retrieved:
            label = f" [{s.label}]" if s.label else ""
            numbered = s.text
            if s.start_line and s.kind != "notebook_cell":
                numbered = "\n".join(f"{s.start_line + i}: {l}" for i, l in enumerate(s.text.splitlines()))
            blocks.append(f"<source id=\"{s.id}\"{label}>\n{numbered}\n</source>")
        prompt = "\n\n".join(blocks) + f"\n\nQuestion: {question}"
        try:
            out = llm.complete(prompt, system=_SYSTEM, schema=_ANSWER_SCHEMA, effort="low", max_tokens=4000,
                               purpose="qa_answer")
        except (llm.LLMUnavailable, llm.LLMRefusal, RuntimeError):
            return self._extractive_answer(q_id, question, retrieved)
        valid = check_citations(out["sources"], retrieved)
        if not out["answerable"] or not valid:
            return Answer(q_id, question, None, [], "", True, mode="online")
        return Answer(q_id, question, out["answer"], valid, out["confidence"], False, mode="online")

    def _log(self, ans: Answer, latency_ms: int) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        rec = {"q_id": ans.q_id, "question": ans.question, "retrieved": ans.retrieved, "answer": ans.answer,
               "sources": ans.sources, "confidence": ans.confidence, "mode": ans.mode,
               "outcome": "escalated" if ans.escalated else "answered", "latency_ms": latency_ms,
               "ts": time.time()}
        with self.log_path.open("a") as f:
            f.write(json.dumps(rec) + "\n")
