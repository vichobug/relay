"""Modules 2 and 3 — Gap detector and interview planner.

Gap detector: find logic units whose "why" is not written down anywhere.
  1. Candidate finder (rules): hardcoded filters/comparisons against literals, CASE thresholds and
     multipliers, numeric CLI flags in scheduled commands, literal filters in notebook code.
  2. Coverage check: a candidate counts as explained if a nearby comment, the preceding markdown cell,
     or a ticket/message linked to the same table contains its key literal values.
  3. Risk score: pattern weight + downstream fan-out from the work graph.
  4. Optional LLM judge (online only) re-scores and phrases the question; offline uses templates.

Interview planner: greedy fill by score into a 45-minute budget (R-BURD-01), ~3 min per question
(R-BURD-02); everything that does not fit goes to the open-gaps list.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

import networkx as nx

from relay import llm
from relay.ingest import Chunk, IngestResult

MINUTES_PER_QUESTION = 3
INTERVIEW_BUDGET_MIN = 45

_NUM = r"-?\d+(?:\.\d+)?"
_STR = r"'[^']*'|\"[^\"]*\""
_LIT = rf"(?:{_STR}|(?<![\w.]){_NUM}(?![\w]))"
_SQL_OP = r"(?:<>|!=|>=|<=|=|>|<)"
_PY_OP = r"(?:==|!=|>=|<=|>|<)"


@dataclass
class Gap:
    gap_id: str
    artifact: str          # path relative to corpus root
    lines: str             # "3-3" for files, "cell3" for notebooks
    snippet: str
    pattern: str           # filter | threshold | cli_flag | notebook_filter
    literals: list[str]
    why_flagged: str
    downstream: list[str] = field(default_factory=list)
    score: float = 0.0
    question: str = ""
    minutes: int = MINUTES_PER_QUESTION

    @property
    def citation(self) -> str:
        return f"{self.artifact}:{self.lines}"


# --------------------------------------------------------------------------- candidate finder


def _strip_comment(line: str, kind: str) -> tuple[str, str]:
    marker = "--" if kind == "sql" else "#"
    # good enough for the prototype: ignores markers inside string literals
    if marker in line:
        i = line.index(marker)
        return line[:i], line[i:]
    return line, ""


def _literals_in_comparisons(code: str, op: str) -> list[str]:
    found = re.findall(rf"{op}\s*({_LIT})", code) + re.findall(rf"({_LIT})\s*{op}", code)
    for group in re.findall(r"(?i)\bIN\s*\(([^)]*)\)|\.isin\(\s*\[([^\]]*)\]", code):
        for g in group:
            found += re.findall(_LIT, g)
    return found


def _candidates_for_lines(lines: list[str], kind: str) -> list[tuple[int, str, str, list[str]]]:
    """(line_no, snippet, pattern, key literals) for every suspicious line."""
    out = []
    for n, raw in enumerate(lines, start=1):
        code, _ = _strip_comment(raw, kind)
        if not code.strip():
            continue
        if kind == "sql":
            if re.search(r"(?i)\bCASE\b|\bWHEN\b", code) and re.search(_NUM, code):
                lits = set(re.findall(rf"(?<![\w.]){_NUM}(?![\w])", code))
                lits = (lits - {"0", "1"}) or lits   # 0/1 are flag values, not the thresholds to ask about
                out.append((n, raw.strip(), "threshold", sorted(lits)))
                continue
            lits = _literals_in_comparisons(code, _SQL_OP)
            if lits:
                out.append((n, raw.strip(), "filter", sorted(set(lits))))
        else:  # python / notebook code
            flags = re.findall(r"(--[\w-]+)[ =](\d+(?:\.\d+)?)", code)
            if flags:
                out.append((n, raw.strip(), "cli_flag", sorted({v for _, v in flags})))
                continue
            lits = _literals_in_comparisons(code, _PY_OP)
            if lits:
                out.append((n, raw.strip(), "notebook_filter" if kind == "notebook" else "filter",
                            sorted(set(lits))))
    return out


# --------------------------------------------------------------------------- coverage check


def _mentions_all(text: str, literals: list[str]) -> bool:
    for lit in literals:
        bare = lit.strip("'\"")
        if not re.search(rf"(?<![\w.]){re.escape(bare)}(?![\w])", text, re.I):
            return False
    return True


def _explanation(lines: list[str], n: int, kind: str, literals: list[str],
                 related_texts: list[tuple[str, str]]) -> str | None:
    """Return what explains this line, or None if nothing does."""
    _, inline = _strip_comment(lines[n - 1], kind)
    if inline.strip():
        return f"inline comment line {n}"
    marker = "--" if kind == "sql" else "#"
    for k in (n - 1, n - 2):
        if k >= 1 and lines[k - 1].strip().startswith(marker):
            return f"comment line {k}"
    for source_id, text in related_texts:
        if literals and _mentions_all(text, literals):
            return source_id
    return None


# --------------------------------------------------------------------------- risk


def _downstream(g: nx.DiGraph, chunk: Chunk) -> list[str]:
    """Tables and tasks that depend on what this chunk defines."""
    starts = [v for _, v, d in g.out_edges(chunk.id, data=True) if d.get("rel_type") == "defines"]
    found: set[str] = set()
    for s in starts:
        found |= nx.descendants(g, s)
    return sorted(n for n in found if n.startswith(("table:", "task:")))


_PATTERN_WEIGHT = {"filter": 0.55, "threshold": 0.55, "cli_flag": 0.5, "notebook_filter": 0.3}
_WHY = {
    "filter": "hardcoded filter value",
    "threshold": "hardcoded threshold or multiplier",
    "cli_flag": "magic number in a scheduled command",
    "notebook_filter": "hardcoded filter in analysis code",
}
_QUESTION = {
    "filter": "{loc} has `{snippet}`. Why is that value filtered, and when could the filter be removed?",
    "threshold": "{loc} has `{snippet}`. Where do the numbers {lits} come from?",
    "cli_flag": "{loc} runs `{snippet}`. Why is it set to {lits}?",
    "notebook_filter": "{loc} has `{snippet}`. Why does the analysis use {lits} here?",
}


# --------------------------------------------------------------------------- detector


def detect_gaps(result: IngestResult, use_llm: bool | None = None) -> list[Gap]:
    g = result.graph
    by_id = {c.id: c for c in result.chunks}
    use_llm = llm.available() if use_llm is None else use_llm

    def related_texts(chunk: Chunk) -> list[tuple[str, str]]:
        """Tickets and messages linked (via the graph) to any table this chunk defines or reads."""
        tables = {v for _, v in g.out_edges(chunk.id) if v.startswith("table:")}
        out = []
        for t in tables:
            for src, _, d in g.in_edges(t, data=True):
                if d.get("rel_type") == "mentions" and src in by_id:
                    out.append((src, by_id[src].text))
        return out

    raw: list[Gap] = []
    for c in result.chunks:
        if c.kind == "sql_model":
            lines, kind, offset = c.text.splitlines(), "sql", 0
        elif c.kind in ("dag_task", "python"):
            lines, kind, offset = c.text.splitlines(), "python", c.start_line - 1
        elif c.kind == "notebook_cell" and c.meta.get("cell_type") == "code":
            lines, kind, offset = c.text.splitlines(), "notebook", 0
        else:
            continue

        context = related_texts(c)
        if kind == "notebook":  # the markdown cell right above explains the code cell
            prev = by_id.get(f"{c.path}:cell{c.start_line - 1}")
            if prev and prev.meta.get("cell_type") == "markdown":
                context = [(prev.id, prev.text)] + context

        for n, snippet, pattern, lits in _candidates_for_lines(lines, kind):
            if _explanation(lines, n, kind, lits, context):
                continue
            line_ref = f"cell{c.start_line}" if kind == "notebook" else str(n + offset)
            down = _downstream(g, c)
            score = min(1.0, _PATTERN_WEIGHT[pattern] + 0.08 * len(down))
            raw.append(Gap("", c.path, line_ref, snippet, pattern, lits,
                           f"{_WHY[pattern]}; no comment, markdown or linked ticket explains it",
                           down, round(score, 2)))

    if use_llm:
        raw = _llm_judge(raw, by_id)

    raw.sort(key=lambda x: (-x.score, x.artifact, x.lines))
    for i, gap in enumerate(raw, start=1):
        gap.gap_id = f"G-{i:02d}"
        if not gap.question:
            where = gap.lines.replace("cell", "cell ") if gap.lines.startswith("cell") else f"line {gap.lines}"
            loc = f"`{gap.artifact.split('/')[-1]}` {where}"
            gap.question = _QUESTION[gap.pattern].format(loc=loc, snippet=gap.snippet,
                                                         lits=" and ".join(gap.literals))
    return raw


_JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "keep": {"type": "boolean"},
        "score": {"type": "number"},
        "question": {"type": "string"},
    },
    "required": ["keep", "score", "question"],
    "additionalProperties": False,
}


def _llm_judge(gaps: list[Gap], by_id: dict[str, Chunk]) -> list[Gap]:
    """Online only: drop obvious logic, re-score, and phrase one short question per gap."""
    kept = []
    for gap in gaps:
        prompt = (
            f"File: {gap.artifact} ({gap.lines})\nFlagged line: {gap.snippet}\n"
            f"Rule-based reason: {gap.why_flagged}\nDownstream dependents: {', '.join(gap.downstream) or 'none'}\n\n"
            "Would a competent successor need the original author to explain WHY this logic exists? "
            "Return keep=false for self-evident logic (null checks, unit conversions, standard idioms). "
            "score is 0-1 risk of misunderstanding. question asks the author ONE thing, quotes the snippet, "
            "and can be answered in under 3 minutes."
        )
        try:
            out = llm.complete(prompt, schema=_JUDGE_SCHEMA, effort="low", max_tokens=2000, purpose="gap_judge")
        except (llm.LLMUnavailable, llm.LLMRefusal, RuntimeError):
            kept.append(gap)
            continue
        if out["keep"]:
            gap.score = round(0.5 * gap.score + 0.5 * max(0.0, min(1.0, out["score"])), 2)
            gap.question = out["question"]
            kept.append(gap)
    return kept


# --------------------------------------------------------------------------- planner


def plan_interview(gaps: list[Gap], budget_min: int = INTERVIEW_BUDGET_MIN) -> tuple[list[Gap], list[Gap]]:
    """Greedy fill by score. Returns (asked, overflow). Overflow goes to the open-gaps list (R-BURD-01)."""
    asked, overflow, used = [], [], 0
    for gap in sorted(gaps, key=lambda x: -x.score):
        if used + gap.minutes <= budget_min:
            asked.append(gap)
            used += gap.minutes
        else:
            overflow.append(gap)
    return asked, overflow


def to_dict(gap: Gap) -> dict:
    d = asdict(gap)
    d["citation"] = gap.citation
    return d
