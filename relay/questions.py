"""Interview question templates (module 3, question writer). No AI: every question is assembled from
the code, the work graph and what the gap detector checked.

Each gap gets:
  headline      one specific question naming the file, the column/variable and the value
  context       what the leaver needs to answer without opening the code: where the line lives, what it
                does in plain words, what Relay already searched, what depends on it, where else the
                same value appears, and what the code's own docstring/markdown says
  subquestions  2-4 questions picked by the KIND of decision (exclusion, allowlist, numeric cut-off,
                CASE bucket, date cut-off, branch, job parameter, analysis filter), plus extras that only
                appear when the evidence calls for them (value repeated elsewhere, downstream users)

Every builder falls back to plain wording when a piece cannot be parsed, so a strange line never
produces a broken or empty question.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from relay.ingest import Chunk, IngestResult

_NUM = r"-?\d+(?:\.\d+)?"
_STR = r"'[^']*'|\"[^\"]*\""
_LIT = rf"(?:{_STR}|(?<![\w.]){_NUM}(?![\w]))"
_OPS = r"(?:<>|!=|==|>=|<=|=|>|<)"
_LHS = r"[A-Za-z_][\w.]*(?:\([^()]*\)|\[\s*['\"][^'\"]+['\"]\s*\])?(?:\.\w+)*"
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")

_TO_BE = {"<>": "not to be", "!=": "not to be", "=": "to be", "==": "to be", ">": "to be above",
          ">=": "to be at least", "<": "to be below", "<=": "to be at most"}
_OP_WORDS = {"<>": "is not", "!=": "is not", "=": "is", "==": "is", ">": "is above", ">=": "is at least",
             "<": "is below", "<=": "is at most"}
_FLIP = {">": "<", "<": ">", ">=": "<=", "<=": ">=", "=": "=", "==": "==", "<>": "<>", "!=": "!="}
# names that pin a specific thing (a model version, an id, a year) rather than a tunable amount
_ID_NAME = re.compile(r"(?i)version|(?:^|_)id$|^id_|index|idx|year|stage")
_TRIVIAL = {"0", "1", "2", "-1", "0.0", "1.0", "''", '""', "100"}


@dataclass
class Decision:
    kind: str                     # exclusion | allowlist | range | bucket | date | branch | cli | analysis
    subject: str = ""             # the column / variable the line tests, e.g. "origin"
    op: str = ""
    values: list[str] = field(default_factory=list)
    label: str = ""               # CASE ... THEN 'label'
    flag: str = ""                # --lookback-weeks
    bounds: list[tuple[str, str]] = field(default_factory=list)   # every (op, value) on the subject

    def condition(self) -> str:
        """Plain-English condition, e.g. '`duration` is between `1` and `60`'."""
        subj = f"`{self.subject}`" if self.subject else "the value"
        lows = [v for o, v in self.bounds if o in (">", ">=")]
        highs = [v for o, v in self.bounds if o in ("<", "<=")]
        if lows and highs:
            return f"{subj} is between `{lows[0]}` and `{highs[0]}`"
        if self.op:
            return f"{subj} {_OP_WORDS.get(self.op, 'matches')} {_fmt(self.values)}"
        return f"{subj} matches {_fmt(self.values)}"


def strip_format_fields(code: str) -> str:
    """Remove {...} replacement fields INSIDE string literals (f"{x:>5}" has no comparison in it) while
    keeping dict and set literals in the code itself."""
    return re.sub(r"""(['"])(.*?)\1""",
                  lambda m: m.group(1) + re.sub(r"\{[^{}]*\}", "", m.group(2)) + m.group(1), code)


_RATE = re.compile(r"np\.(?:mean|sum|average|count_nonzero)\(|\)\s*\.(?:mean|sum)\(\s*\)")


def _with_arithmetic(code: str, start: int, lhs: str) -> str:
    """'gross_amount - discount_amount > 5' compares the difference, not just discount_amount."""
    while True:
        pre = code[:start].rstrip()
        if not pre or pre[-1] not in "+-*/" or pre.endswith("**"):
            return lhs
        left = _expr_before(pre, len(pre) - 1)
        if not left or len(left) + len(lhs) > 60:
            return lhs
        lhs, start = f"{left} {pre[-1]} {lhs}", pre.rfind(left, 0, len(pre) - 1)


def _expr_before(code: str, end: int) -> str:
    """The expression that ends right before position `end`, with balanced brackets:
    'if all(abs((start - p).days) > 182' -> 'abs((start - p).days)'."""
    i = end - 1
    while i >= 0 and code[i] == " ":
        i -= 1
    stop = i + 1
    while i >= 0:
        ch = code[i]
        if ch in ")]":
            depth, open_ = 0, "(" if ch == ")" else "["
            while i >= 0:
                if code[i] in ")]":
                    depth += 1
                elif code[i] in "([":
                    depth -= 1
                    if depth == 0:
                        break
                i -= 1
            i -= 1
        elif ch.isalnum() or ch in "_.":
            i -= 1
        else:
            break
    expr = code[i + 1:stop].strip()
    return expr if len(expr) <= 60 else expr[:57] + "…"


def _clean_subject(s: str) -> str:
    s = s.strip()
    if "(" in s:
        return s
    parts = re.split(r"\s([-+*/])\s", s)   # 'oc.gross - oc.discount' -> 'gross - discount'
    if len(parts) > 1:
        return " ".join(p if i % 2 else _clean_subject(p) for i, p in enumerate(parts))
    m = re.search(r"\[\s*['\"]([^'\"]+)['\"]\s*\]$", s)
    if m:
        return m.group(1)
    return s.split(".")[-1] if "." in s else s


def _fmt(values: list[str], conj: str = "and") -> str:
    vals = [f"`{v}`" for v in values]
    if len(vals) <= 1:
        return "".join(vals) or "this value"
    return ", ".join(vals[:-1]) + f" {conj} " + vals[-1]


def classify(snippet: str, pattern: str, literals: list[str], meta: dict | None = None) -> Decision:
    """Work out what kind of decision a flagged line encodes, and its subject and values."""
    code = strip_format_fields(snippet)
    lits = literals or re.findall(_LIT, code)
    meta = meta or {}

    if pattern in ("constant", "default", "setting"):
        entry = re.match(r"""\s*["']([^"']+)["']\s*:""", snippet)
        return Decision(pattern, subject=meta.get("name", ""), values=lits, flag=meta.get("func", ""),
                        label=entry.group(1) if entry and pattern == "setting" else "")

    if pattern == "cli_flag":
        m = re.search(r"(--[\w-]+)[ =](\d+(?:\.\d+)?)", code)
        return Decision("cli", flag=m.group(1) if m else "", values=lits)

    if pattern == "threshold":
        m = re.search(rf"(?i)WHEN\s+(.+?)\s*({_OPS})\s*({_NUM})", code)
        lab = re.search(r"(?i)THEN\s+'([^']*)'", code)
        subj = ""
        if m:
            subj = m.group(1).strip()
            subj = re.sub(r"(?i)\bNULLIF\(\s*([\w.]+)\s*,\s*0\s*\)", r"\1", subj)   # readable ratios
            subj = re.sub(r"\b\w+\.", "", subj)
        return Decision("bucket", subject=subj, op=m.group(2) if m else "", values=lits,
                        label=lab.group(1) if lab else "")

    # IN (...) / NOT IN (...) / .isin([...]) / ~x.isin([...])
    m = re.search(rf"(?i)({_LHS})\s+(NOT\s+)?IN\s*\(", code)
    if m:
        return Decision("exclusion" if m.group(2) else "allowlist", subject=_clean_subject(m.group(1)),
                        values=lits)
    m = re.search(rf"(~\s*)?\(?\s*({_LHS})\.isin\(", code)
    if m:
        return Decision("exclusion" if m.group(1) else "allowlist", subject=_clean_subject(m.group(2)),
                        values=lits)

    # subject OP literal   or   literal OP subject; also look inside strings (query="rmse < 7")
    comps = []
    for scope in (code, " ".join(re.findall(r"'([^']*)'|\"([^\"]*)\"", code) and
                                 [a or b for a, b in re.findall(r"'([^']*)'|\"([^\"]*)\"", code)])):
        for m in re.finditer(rf"({_LHS})\s*({_OPS})\s*({_LIT})", scope):
            comps.append((_with_arithmetic(scope, m.start(1), m.group(1)), m.group(2), m.group(3)))
        for m in re.finditer(rf"({_LIT})\s*({_OPS})\s*({_LHS})", scope):
            comps.append((m.group(3), _FLIP.get(m.group(2), m.group(2)), m.group(1)))
    flagged = [c for c in comps if c[2] in lits] or comps
    if not [c for c in comps if c[2] in lits]:
        # left side is an expression, e.g. abs((start - p).days) > 182: take the whole expression
        for m in re.finditer(rf"({_OPS})\s*({_LIT})", code):
            if m.group(2) in lits:
                expr = _expr_before(code, m.start())
                if expr:
                    flagged = [(expr, m.group(1), m.group(2))]
                    break
    first = flagged[0] if flagged else None
    subj, op, val = (_clean_subject(first[0]), first[1], first[2]) if first else ("", "", "")
    bounds = [(o, v) for sj, o, v in flagged if _clean_subject(sj) == subj]
    bare = val.strip("'\"")

    if bare and _DATE.match(bare):
        return Decision("date", subject=subj, op=op, values=lits, bounds=bounds)
    # a comparison inside mean()/sum() measures how often something happens: (r < -0.02).mean()
    if op and _RATE.search(code):
        key = re.match(r"""\s*["']([^"']+)["']\s*:""", code)
        return Decision("rate", subject=subj, op=op, values=lits, bounds=bounds, label=key.group(1) if key else "")
    if pattern == "notebook_filter":
        return Decision("analysis", subject=subj, op=op, values=lits, bounds=bounds)
    if re.match(r"\s*(?:el)?if\b|\s*while\b", code) or re.search(r"\bif\b.+\belse\b", code):
        return Decision("branch", subject=subj, op=op, values=lits, bounds=bounds)
    if op in ("<>", "!="):
        return Decision("exclusion", subject=subj, op=op, values=lits, bounds=bounds)
    if op in ("=", "=="):
        return Decision("allowlist", subject=subj, op=op, values=lits, bounds=bounds)
    return Decision("range", subject=subj, op=op, values=lits, bounds=bounds)


_PART_STOP = {"self", "the", "mean", "sum", "min", "max", "std", "len", "abs", "int", "float", "str", "list", "dict",
              "def", "return", "for", "and", "not", "with", "print", "np", "pd", "df", "data", "value", "values",
              "result", "results", "out", "tmp", "true", "false", "none", "get", "set", "if", "else", "in", "is"}


def name_parts(text: str) -> set[str]:
    """Words a line is about, from identifiers and string keys: 'prob_miss_2pct' -> {'prob', 'miss', '2pct'}."""
    parts = set()
    for ident in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text):
        for p in re.split(r"_|(?<=[a-z])(?=[A-Z])", ident):
            p = p.lower()
            if len(p) >= 3 and p not in _PART_STOP:
                parts.add(p)
    return parts



# Time conventions: the number is standard, the PERIOD is the decision (fix: ask "why a 1-year window?")
_CONVENTIONS = {252: ("trading days", "one year"), 126: ("trading days", "half a year"),
                63: ("trading days", "a quarter"), 21: ("trading days", "a month"),
                365: ("calendar days", "one year"), 182: ("calendar days", "half a year"),
                183: ("calendar days", "half a year"), 91: ("days", "a quarter"), 90: ("days", "a quarter"),
                30: ("days", "a month"), 52: ("weeks", "one year"), 12: ("months", "one year"),
                7: ("days", "a week"), 24: ("hours", "a day")}
_ALWAYS_TIME = {252, 126, 63, 365, 182, 183}
_TIME_HINT = re.compile(r"(?i)day|week|month|year|window|horizon|period|lookback|annual|trading|freq|hour|"
                        r"interval|lag|span|rolling|timedelta|datediff")


def convention(d: "Decision", gap) -> tuple[str, str, str] | None:
    """(value, unit, period) when the value is a standard time length, e.g. ('252', 'trading days', 'one year')."""
    for v in d.values:
        try:
            f = float(v.replace("_", ""))
        except ValueError:
            continue
        if f.is_integer() and int(f) in _CONVENTIONS and \
                (int(f) in _ALWAYS_TIME or _TIME_HINT.search(gap.snippet + " " + d.subject)):
            unit, period = _CONVENTIONS[int(f)]
            return v, unit, period
    return None


# --------------------------------------------------------------------------- context


def _code_kinds(c: Chunk) -> bool:
    return c.kind in ("sql_model", "python", "dag_task", "dag_header") or \
        (c.kind == "notebook_cell" and c.meta.get("cell_type") == "code")


def _line_ref(c: Chunk, i: int) -> str:
    if c.kind == "notebook_cell":
        return f"{c.path}:cell{c.start_line}"
    return f"{c.path}:{c.start_line + i}"


def location(gap) -> str:
    name = PurePosixPath(gap.artifact).name
    return f"`{name}` " + (f"cell {gap.lines[4:]}" if gap.lines.startswith("cell") else f"line {gap.lines}")


def where_it_lives(gap, chunk: Chunk, result: IngestResult) -> str:
    name = PurePosixPath(gap.artifact).name
    loc = location(gap)
    if chunk.kind == "sql_model":
        model = chunk.meta.get("model", "")
        task = next((c for c in result.chunks if c.kind == "dag_task" and model in c.meta.get("builds", [])), None)
        sched = (f", built by Airflow task `{task.meta['dag_id']}.{task.meta['task_id']}` on schedule "
                 f"`{task.meta['schedule']}`") if task else ", not scheduled by any DAG Relay found"
        return f"{loc}, in dbt model `{model}`{sched}."
    if chunk.kind == "dag_task":
        return (f"{loc}, in Airflow task `{chunk.meta.get('dag_id')}.{chunk.meta.get('task_id')}` "
                f"(schedule `{chunk.meta.get('schedule')}`).")
    if chunk.kind == "python":
        unit = chunk.meta.get("name", "")
        return f"{loc}, " + ("at module level (runs on import or as a script)." if unit in ("", "(module level)")
                             else f"inside `{unit}()`.")
    if chunk.kind == "notebook_cell":
        return f"{loc} of a Jupyter notebook."
    return f"{loc}."


def what_it_does(d: Decision, gap, chunk: Chunk) -> str:
    subj = f"`{d.subject}`" if d.subject else "the tested value"
    vals = _fmt(d.values)
    rows = "rows" if chunk.kind in ("sql_model", "notebook_cell") or "df" in gap.snippet else "cases"
    op = _OP_WORDS.get(d.op, "matches")
    if d.kind == "exclusion":
        return f"Removes every {rows[:-1]} where {subj} is {vals}."
    if d.kind == "allowlist":
        return f"Keeps only {rows} where {subj} is {vals}; everything else is dropped."
    if d.kind == "range":
        return f"Keeps only {rows} where {d.condition()}."
    if d.kind == "bucket":
        cond = f"{subj} {op} {vals}" if d.subject else f"the value crosses {vals}"
        if d.label:
            return f"Labels a row `'{d.label}'` when {cond}; this cut-off decides which rows get that label."
        return f"Outputs a different value when {cond}."
    if d.kind == "date":
        return f"Uses the fixed date {vals} as a cut-off on {subj}."
    if d.kind == "branch":
        return f"Takes a different code path when {d.condition()}."
    if d.kind == "cli":
        return f"Runs the scheduled command with `{d.flag or 'a flag'}` set to {vals}."
    if d.kind == "constant":
        scope = "the rest of the notebook" if chunk.kind == "notebook_cell" else "the whole file"
        if _ID_NAME.search(d.subject):
            return f"Pins `{d.subject}` to {vals} for {scope}; the code always uses that specific one."
        return (f"Sets `{d.subject}` to {vals} for {scope}; every calculation that uses `{d.subject}` "
                "gets this number.")
    if d.kind == "default":
        return (f"If a caller doesn't pass `{d.subject}`, `{d.flag}()` uses {vals}. Callers that rely on the "
                "default never see this choice.")
    if d.kind == "setting":
        if d.label:
            return f"In this table, the `{d.label}` entry sets `{d.subject}` to {vals}."
        return f"Calls `{d.flag}()` with `{d.subject}={' '.join(d.values)}` hard-coded."
    if d.kind == "rate":
        what = f" (reported as `{d.label}`)" if d.label else ""
        return f"Measures how often {d.condition()}{what}. It counts cases; it does not drop any."
    if d.kind == "analysis":
        return (f"Restricts the analysis to {rows} where {d.condition()}." if d.op
                else f"Restricts the analysis using {vals}.")
    return f"Hard-codes {vals}."


def what_was_checked(gap) -> str:
    checked = getattr(gap, "checked", None) or []
    docs = [c for c in checked if not c.startswith("comment")]
    parts = ["no comment on or just above the line"]
    if docs:
        shown = ", ".join(f"`{c}`" for c in docs[:4]) + (f" and {len(docs) - 4} more" if len(docs) > 4 else "")
        parts.append(f"{shown} {'is' if len(docs) == 1 else 'are'} linked to this code but "
                     f"{'does' if len(docs) == 1 else 'do'} not mention {_fmt(gap.literals, 'or')}")
    else:
        parts.append("no ticket, chat message or markdown is linked to this code")
    return "Relay found " + "; ".join(parts) + "."


def depends_on_it(gap, chunk: Chunk, result: IngestResult) -> list[str]:
    out = [f"`{d.split(':', 1)[1]}` ({d.split(':', 1)[0]})" for d in gap.downstream]
    if out or chunk.kind not in ("python",):
        return out
    # Python: who calls the function, or who reads the variable assigned on the flagged line
    targets = []
    unit = chunk.meta.get("name", "")
    if unit and unit != "(module level)":
        targets.append((unit, rf"\b{re.escape(unit)}\s*\("))
    m = re.match(r"\s*([A-Za-z_]\w*)\s*(?::[^=]+)?=(?!=)", gap.snippet)
    if m and unit in ("", "(module level)"):   # a variable set inside a function is local: other files can't use it
        targets.append((m.group(1), rf"\b{re.escape(m.group(1))}\b"))
    seen = set()
    for name, pat in targets:
        rx = re.compile(pat)
        for c in result.chunks:
            if c.id == chunk.id or not _code_kinds(c) or c.path in seen:
                continue
            if rx.search(c.text):
                seen.add(c.path)
                out.append(f"`{PurePosixPath(c.path).name}` uses `{name}`")
            if len(out) >= 5:
                return out
    return out


def same_value_elsewhere(gap, chunk: Chunk, result: IngestResult) -> list[str]:
    """Other lines that hard-code the same value FOR THE SAME THING. A bare number match is not enough
    (0.5 in a pricing formula is not the 0.5 forward ratio), so the other line must either assign the value
    to the same name (BLOCK_LENGTH = 20 / block_length=20) or, for comparisons, share a word with this line
    (miss_2pct / prob_miss_2pct). Lines that use this constant by name are users, listed under 'Depends on it'."""
    name = getattr(gap, "meta", {}).get("name", "")
    parts = name_parts(gap.snippet)
    hits = []
    for lit in gap.literals:
        if lit in _TRIVIAL or (not lit.startswith(("'", '"')) and len(lit.lstrip("-")) < 2):
            continue
        val = rf"(?<![\w.]){re.escape(lit)}(?![\w])"
        if name:
            rx = re.compile(rf"(?i)\b{re.escape(name)}\b\s*(?::[^=\n]*)?=\s*{val}")
        else:
            rx = re.compile(val)
        uses = re.compile(rf"\b{re.escape(name)}\b") if name else None
        for c in result.chunks:
            if not _code_kinds(c):
                continue
            for i, line in enumerate(c.text.splitlines()):
                ref = _line_ref(c, i)
                if ref == gap.citation or line.strip() == gap.snippet or ref in gap.meta.get("also_at", []):
                    continue
                if not rx.search(line):
                    continue
                if not name and not (name_parts(line) & parts):
                    continue
                if name and uses.search(line) and not re.search(rf"(?i)\b{re.escape(name)}\b\s*(?::[^=\n]*)?=", line):
                    continue
                hits.append((lit, ref))
                break
            if len(hits) >= 4:
                break
    return [f"`{lit}` also appears at `{ref}`" for lit, ref in hits]


def own_words(gap, chunk: Chunk, result: IngestResult) -> str:
    """What the code says about itself nearby: function docstring or the markdown cell above."""
    if chunk.kind == "python":
        m = re.search(r'"""(.+?)"""|\'\'\'(.+?)\'\'\'', chunk.text, re.S)
        if m:
            doc = " ".join((m.group(1) or m.group(2)).split())
            unit = chunk.meta.get("name", "")
            whose = "The file's docstring" if unit in ("", "(module level)") else f"The docstring of `{unit}`"
            return f"{whose} says: \"{doc[:240]}{'…' if len(doc) > 240 else ''}\""
    if chunk.kind == "notebook_cell":
        prev = next((c for c in result.chunks if c.id == f"{chunk.path}:cell{chunk.start_line - 1}"), None)
        if prev and prev.meta.get("cell_type") == "markdown" and prev.text.strip():
            txt = " ".join(prev.text.split())
            return f"The markdown cell above says: \"{txt[:240]}{'…' if len(txt) > 240 else ''}\""
    return ""


# --------------------------------------------------------------------------- questions


def headline(d: Decision, gap, where: str) -> str:
    unit = location(gap)
    subj = f"`{d.subject}`" if d.subject else "this value"
    vals = _fmt(d.values)
    if d.kind == "exclusion":
        return f"Why does {unit} drop every row where {subj} is {vals}?"
    if d.kind == "allowlist":
        return f"Why does {unit} keep only {subj} = {vals}?"
    if d.kind == "range":
        cond = d.condition()
        if " between " in cond:
            return f"Why does {unit} require {cond.replace(' is between', ' to be between')}?"
        return f"Why does {unit} require {subj} {_TO_BE.get(d.op, 'to match')} {vals}?"
    if d.kind == "bucket":
        lab = f" `'{d.label}'`" if d.label else ""
        return f"Where does the {vals} cut-off for{lab or ' this label'} in {unit} come from?"
    if d.kind == "date":
        return f"What does the date {vals} in {unit} mark?"
    if d.kind == "branch":
        return f"Why does {unit} switch behaviour when {d.condition()}?"
    if d.kind == "cli":
        return f"Why does the scheduled job run with `{d.flag} {' '.join(d.values)}`?"
    conv = convention(d, gap)
    if conv and d.kind in ("constant", "default", "setting") and d.subject:
        v, u, period = conv
        return f"Why is `{d.subject}` in {unit} set to {period} (`{v}` {u})?"
    if d.kind == "constant":
        return f"Where does `{d.subject} = {' '.join(d.values)}` in {unit} come from?"
    if d.kind == "default":
        return f"Why does `{d.flag}()` default `{d.subject}` to {vals}?"
    if d.kind == "setting":
        if d.label:
            return f"Why does the `{d.label}` entry in {unit} set `{d.subject}={' '.join(d.values)}`?"
        return f"Why does {unit} call `{d.flag}()` with `{d.subject}={' '.join(d.values)}`?"
    if d.kind == "rate":
        if d.label:
            return f"Why does `{d.label}` in {unit} count cases where {d.condition()}?"
        return f"Why does {unit} measure how often {d.condition()}?"
    if d.kind == "analysis":
        if d.op:
            return f"Why does the analysis in {unit} only look at rows where {d.condition()}?"
        return f"Why does the analysis in {unit} use `{gap.snippet[:80]}`?"
    return f"Why is {vals} hard-coded in {unit}?"


_SUBQ = {
    "exclusion": [
        "What is different about {vals}: bad data, a business rule, or a one-off request? Who asked for it, and is it written down anywhere (ticket, email, meeting)?",
        "What would someone see in the numbers if this line were deleted tomorrow?",
        "Is the exclusion permanent? If not, what event or date should trigger removing it, and who would know?",
    ],
    "allowlist": [
        "Why exactly {vals}? What other values exist in {subj}, and why are they left out?",
        "If a new value shows up in {subj} (a new platform, segment, region…), should it be added here? Who decides?",
        "What breaks, or quietly changes, if this list is widened or removed?",
    ],
    "range": [
        "Where does {vals} come from: an analysis, a stakeholder's rule, an industry convention, or a guess?",
        "Is the boundary value itself meant to be included or excluded, and does that matter?",
        "Has this number changed before? What would make it need to change again, and who should approve it?",
    ],
    "bucket": [
        "Who chose {vals}, and based on what (benchmark, analysis, target, contract)?",
        "Who reads {label}, and what do they do differently because of it?",
        "Should the cut-off be reviewed on a schedule (e.g. yearly, after a pricing change)? Who owns that review?",
    ],
    "date": [
        "Is {vals} a fixed event (migration, launch, data fix, policy change) or a cut-off that should move over time?",
        "What happens to data before that date: is it wrong, incomplete, or just out of scope?",
        "Should the date ever be updated, and who would know when?",
    ],
    "branch": [
        "What real-world case does this branch handle? Is {vals} a sentinel or special value, a convention, or a tuned number?",
        "What would go wrong if the condition were removed or {vals} were changed?",
        "Is any other code relying on this exact behaviour?",
    ],
    "cli": [
        "How was {vals} chosen: tested, a tool default, or a request from someone?",
        "What happens if the job is run by hand with a different value (e.g. for a backfill)?",
        "Do other jobs, reports or people assume this value?",
    ],
    "constant": [
        "Where does {vals} come from: measured, a published source, a rule of thumb, or a guess? If there is a source, what is it?",
        "How sensitive are the results to it? What happens if it is halved or doubled, and has anyone tested that?",
        "When should it be revisited (new data, new season, new requirements), and who decides?",
    ],
    "identifier": [
        "Why this specific one ({vals})? What makes it the right version/ID/year to use?",
        "What should happen when a newer one exists: update it here by hand, or should the code look it up?",
        "Who else (people, reports, deployed models) depends on it staying {vals}?",
    ],
    "rate": [
        "Why {vals}? Who defined this threshold (a budget rule, a risk limit, a stakeholder request)?",
        "What is it relative to (budget, notional, last year), and is that the right base?",
        "Who reads this number, and what decision does it feed?",
    ],
    "default": [
        "Why {vals} as the default? Where does it come from: a source, a standard, a past decision?",
        "Which callers rely on the default instead of passing their own value, and would they break if it changed?",
        "Is there a sensible range for {subj}, and what goes wrong outside it?",
    ],
    "setting": [
        "How was {vals} chosen: tuned on data, the library's default, a convention, or copied from an example?",
        "Were other values tried? Where are those results (notebook, experiment tracker, slides)?",
        "Should this be a configurable setting rather than hard-coded, and what range is safe?",
    ],
    "analysis": [
        "Is this an analysis choice (scoping the question) or a fix for bad data?",
        "Did any published result, slide or decision depend on this filter? Which one?",
        "Should the production pipeline apply the same rule, or is it only for this analysis?",
    ],
}


def subquestions(d: Decision, gap, elsewhere: list[str], depends: list[str]) -> list[str]:
    subj = f"`{d.subject}`" if d.subject else "that field"
    label = f"the `'{d.label}'` label" if d.label else "this label"
    key = "identifier" if d.kind == "constant" and _ID_NAME.search(d.subject) else d.kind
    qs = [q.format(vals=_fmt(d.values), subj=subj, label=label) for q in _SUBQ.get(key, _SUBQ["range"])]
    conv = convention(d, gap)
    if conv:
        qs[0] = (f"Why {conv[2]} and not a shorter or longer period? What does that choice trade off "
                 "(e.g. reacting quickly vs. being stable, more history vs. more relevant history)?")
    also = getattr(gap, "meta", {}).get("also_at", [])
    if also:
        qs.append(f"The same value is hard-coded in {len(also) + 1} places. Should they all stay equal, and "
                  "should one of them be the single source the others read from?")
    elif elsewhere:
        qs.append(f"The same value appears elsewhere ({len(elsewhere)} place{'s' if len(elsewhere) > 1 else ''} "
                  "listed above). Must those stay in sync with this line, or are they independent?")
    elif depends and len(depends) >= 2:
        qs.append(f"{len(depends)} things downstream depend on this. If it changes, who needs to be told?")
    return qs[:4]


def build(gap, chunk: Chunk, result: IngestResult) -> None:
    """Fill gap.question (headline), gap.context and gap.subquestions in place. Never raises."""
    try:
        d = classify(gap.snippet, gap.pattern, gap.literals, getattr(gap, "meta", {}))
        where = where_it_lives(gap, chunk, result)
        depends = depends_on_it(gap, chunk, result)
        elsewhere = same_value_elsewhere(gap, chunk, result)
        ctx = [f"**Where:** {where}", f"**What it does:** {what_it_does(d, gap, chunk)}",
               f"**What Relay checked:** {what_was_checked(gap)}"]
        conv = convention(d, gap)
        if conv:
            ctx.append(f"**Convention:** `{conv[0]}` is the usual number of {conv[1]} in {conv[2]}, so the number "
                       f"itself is standard; what needs explaining is why the period is {conv[2]}.")
        if depends:
            ctx.append("**Depends on it:** " + "; ".join(depends))
        also = getattr(gap, "meta", {}).get("also_at", [])
        if also:
            ctx.append("**Repeated in:** " + "; ".join(f"`{a}`" for a in also)
                       + " (merged into this one question)")
        elif elsewhere:
            ctx.append("**Same value elsewhere:** " + "; ".join(elsewhere))
        same_cell = getattr(gap, "meta", {}).get("same_cell", [])
        if same_cell:
            ctx.append("**Also filtered in this cell:** " + "; ".join(f"`{x[:90]}`" for x in same_cell[:4])
                       + (f" and {len(same_cell) - 4} more" if len(same_cell) > 4 else ""))
        words = own_words(gap, chunk, result)
        if words:
            mentions = all(re.search(rf"(?<![\w.]){re.escape(l.strip(chr(39) + chr(34)))}(?![\w])", words)
                           for l in gap.literals)
            note = ("it mentions the value; check whether that is the whole story" if mentions
                    else f"it doesn't mention {_fmt(gap.literals, 'or')}")
            ctx.append(f"**Nearby documentation:** {words} ({note}.)")
        gap.kind = d.kind
        gap.question = headline(d, gap, where)
        gap.context = ctx
        gap.subquestions = subquestions(d, gap, elsewhere, depends)
    except Exception as e:   # a template must never break setup; keep a plain question instead
        gap.question = gap.question or f"Why does `{gap.snippet[:100]}` use {_fmt(gap.literals)}?"
        gap.context = [f"**Where:** `{gap.citation}`", f"(Context could not be built: {type(e).__name__}.)"]
        gap.subquestions = ["Where does this value come from, and who decided it?",
                            "What would break if it changed?"]
