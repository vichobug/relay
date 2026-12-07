"""Modules 2 and 3 — Gap detector and interview planner.

Gap detector: find logic units whose "why" is not written down anywhere.
  1. Candidate finder (rules): hardcoded filters/comparisons against literals, CASE thresholds and
     multipliers, numeric CLI flags in scheduled commands, literal filters in notebook code.
  2. Coverage check: a candidate counts as explained if a nearby comment, the preceding markdown cell,
     or a ticket/message linked to the same table contains its key literal values.
  3. Risk score: pattern weight + downstream fan-out from the work graph.
  4. Question templates (relay/questions.py) turn each gap into a headline, context and sub-questions.

Interview planner: greedy fill by score into a 45-minute budget (R-BURD-01), ~3 min per question
(R-BURD-02); everything that does not fit goes to the open-gaps list.
"""
from __future__ import annotations

import ast
import keyword
import re
from dataclasses import asdict, dataclass, field

import networkx as nx

from relay import questions
from relay.ingest import Chunk, IngestResult
from relay.questions import strip_format_fields

MINUTES_PER_QUESTION = 3
INTERVIEW_BUDGET_MIN = 45

_NUM = r"-?\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?"   # 5_000_000 and 5e6 count too
_STR = r"'[^']*'|\"[^\"]*\""
_LIT = rf"(?:{_STR}|(?<![\w.]){_NUM}(?![\w]))"
_SQL_OP = r"(?:<>|!=|>=|<=|=|>|<)"
_PY_OP = r"(?:==|!=|>=|<=|>|<)"
# comparisons every Python script has; never a business decision
_BOILERPLATE = re.compile(r"""__name__\s*==|len\(\s*sys\.argv\s*\)""")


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
    question: str = ""     # headline question (short; also what the vault indexes)
    minutes: int = MINUTES_PER_QUESTION
    kind: str = ""         # decision kind from relay.questions (exclusion, allowlist, range, bucket, ...)
    context: list[str] = field(default_factory=list)       # what the leaver needs to know to answer
    subquestions: list[str] = field(default_factory=list)  # 2-4 specific follow-ups
    checked: list[str] = field(default_factory=list)       # sources the coverage check searched
    meta: dict = field(default_factory=dict)               # e.g. {"name": "N_TRIALS"} or {"func": "fit", "param": "max_depth"}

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


def _literals_in_comparisons(code: str, op: str, sql: bool = True) -> list[str]:
    found = re.findall(rf"{op}\s*({_LIT})", code) + re.findall(rf"({_LIT})\s*{op}", code)
    # SQL `IN (...)` is a filter; Python `in (...)` is usually a loop or membership test, so only .isin counts
    member = r"(?i)\bIN\s*\(([^)]*)\)|\.isin\(\s*\[([^\]]*)\]" if sql else r"()\.isin\(\s*\[([^\]]*)\]"
    for group in re.findall(member, code):
        for g in group:
            found += re.findall(_LIT, g)
    return [f for f in found if "{{" not in f and "{%" not in f]   # template placeholders are not values


_DATAFRAME_FILTER = re.compile(r"\w\[[^\]]*(?:==|!=|>=|<=|>|<)|\.query\(|\.loc\[|\.where\(")
_TEST_PATH = re.compile(r"(?:^|/)(?:tests?|testing)/|(?:^|/)test_[^/]*\.py$|_test\.py$|(?:^|/)conftest\.py$")


# values that mark missing or placeholder data; comparing against them is cleaning, not a judgment call
_SENTINELS = {"", "-", "--", "---", "na", "n/a", "nan", "null", "none", "nil", "missing", "exempt", "?", ".",
              "unknown", "not available", "not applicable"}


def _display_only_lines(lines: list[str]) -> set[int]:
    """Line numbers of notebook statements that only display a value (a bare expression such as
    `df[df.x == '5']['id'].nunique()`): exploring the data, not changing it."""
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return set()
    out: set[int] = set()
    for node in tree.body:
        if isinstance(node, ast.Expr) and not isinstance(node.value, ast.Constant):
            out.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    return out


def _candidates_for_lines(lines: list[str], kind: str) -> list[tuple[int, str, str, list[str]]]:
    """(line_no, snippet, pattern, key literals) for every suspicious line."""
    out = []
    display_only = _display_only_lines(lines) if kind == "notebook" else set()
    for n, raw in enumerate(lines, start=1):
        code, _ = _strip_comment(raw, kind)
        if not code.strip() or _BOILERPLATE.search(code):
            continue
        if kind == "sql":
            if re.search(r"(?i)\bCASE\b|\bWHEN\b", code) and re.search(_NUM, code):
                lits = set(re.findall(rf"(?<![\w.]){_NUM}(?![\w])", code)) - {"0", "1"}
                if lits:   # only 0/1 (e.g. `else 0`) are flag or default values, not thresholds
                    out.append((n, raw.strip(), "threshold", sorted(lits)))
                    continue
            lits = _literals_in_comparisons(code, _SQL_OP)
            if lits:
                out.append((n, raw.strip(), "filter", sorted(set(lits))))
        else:  # python / notebook code
            if n in display_only:
                continue
            if re.match(r"\s*(?:print|log(?:ger|ging)?\.\w+|st\.\w+)\(", code):
                continue          # output/logging lines report values, they don't decide anything
            if re.match(r"\s*assert\b", code):
                continue          # assertions check behaviour; they are not decisions to hand over
            # drop {...} replacement fields: in f"{x:>5}" the ">5" is formatting, not a comparison
            code = strip_format_fields(code)
            code = re.sub(r"<<|>>", " ", code)          # bit shifts, not comparisons
            flags = re.findall(r"(--[\w-]+)[ =](\d+(?:\.\d+)?)", code)
            if flags:
                out.append((n, raw.strip(), "cli_flag", sorted({v for _, v in flags})))
                continue
            lits = _literals_in_comparisons(code, _PY_OP, sql=False)
            # 0/1/-1 in Python are emptiness and sign checks (len(x) == 0, n < 1), not business rules
            lits = [l for l in lits if l not in ("0", "1", "-1", "0.0", "1.0")
                    and l.strip("'\"").strip().lower() not in _SENTINELS]
            # comparing to a string is a data filter only on a DataFrame (df[df.col == 'x'], .query, .loc);
            # in plain code (if mode == "build":) it is control flow
            if kind == "python" and not _DATAFRAME_FILTER.search(code):
                lits = [l for l in lits if not l.startswith(("'", '"'))]
            if lits:
                out.append((n, raw.strip(), "notebook_filter" if kind == "notebook" else "filter",
                            sorted(set(lits))))
    return out


# --------------------------------------------------------------------------- constants, defaults, settings (Python AST)

# keyword arguments that style output or fix randomness; never a modelling decision worth an interview slot
_COSMETIC_KW = {"dpi", "figsize", "alpha", "linewidth", "lw", "linestyle", "ls", "fontsize", "size", "s", "pad",
                "labelpad", "rotation", "zorder", "ncol", "markersize", "ms", "width", "height", "indent", "bins",
                "edgecolor", "color", "marker", "loc", "verbose", "n_jobs", "seed", "random_state", "random_seed",
                "nrows", "ncols", "axis", "decimals", "ndigits", "precision", "line_width", "font_size", "aspect",
                "wspace", "hspace", "top", "bottom", "left", "right", "shrink", "fraction", "maxsplit", "level",
                "stacklevel", "timeout", "port", "workers", "max_workers", "batch_size", "chunksize", "skiprows",
                "header", "index_col", "protocol", "compresslevel", "sep", "ddof"}
# calls whose arguments are presentation, logging or I/O plumbing
_COSMETIC_CALL = re.compile(r"^(?:plt|ax|axes|fig|sns|st|px|go|logging|logger|log|print|np\.random|random|json|"
                            r"pickle|time|os|sys|argparse|parser|tqdm)\b|\.(?:set_\w+|plot|hist|scatter|bar|barh|"
                            r"savefig|figure|subplots?|legend|text|annotate|ax[vh]line|ax[vh]span|grid|tight_layout|"
                            r"imshow|colorbar|add_argument|round|sleep|default_rng|seed|head|tail|sample|to_csv|"
                            r"to_parquet|dump|dumps)$")
_TRIVIAL_NUM = {0, 1, -1}
# well-known unit conversion factors: self-explanatory, not a team decision
_UNIT_FACTORS = {1.94384, 0.514444, 1.852, 0.539957, 0.3048, 3.28084, 2.54, 0.393701, 1.60934, 0.621371,
                 0.453592, 2.20462, 9.81, 9.80665, 3.6, 3600, 86400, 1024, 3.14159, 3.141592653589793, 2.71828,
                 3440.065, 3440.1, 6371, 6371.0, 6371000, 6378137, 3958.8}   # + Earth radius in nm / km / m / mi
_ANGLE_NAME = re.compile(r"(?i)deg|angle|bearing|heading|twa|azimuth|lat|lon")
_CONVERSION_NAME = re.compile(r"(?i)(?:^|_)TO(?:_|$)|_PER_(?:SEC|MIN|HOUR|DAY|KM|M|NM|KG|LB)$|CONVERSION|^PI$|^E$")


def _num(node: ast.AST) -> float | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        v = _num(node.operand)
        return -v if v is not None else None
    return None


def _lit(v: float) -> str:
    return repr(v) if isinstance(v, float) else str(v)


def _is_unit_factor(name: str, v: float) -> bool:
    """Self-explanatory numbers: unit conversions, physical constants, compass points (90/180/270/360 degrees)."""
    if _ANGLE_NAME.search(name) and v in (90, 180, 270, 360, -90, -180):
        return True
    return bool(_CONVERSION_NAME.search(name)) or any(abs(v - f) < 1e-4 * max(1, abs(f)) for f in _UNIT_FACTORS)


_SEED_NAME = re.compile(r"(?i)seed|random_state")
# display scales: M = 1e6 to print "in millions" is formatting, not a decision
_SCALE_NAME = re.compile(r"(?i)^(?:k|m|mm|b|bn|mn)$|million|thousand|billion|scale|unit")
# defaults that only decide how many rows a function prints
_COUNT_PARAM = {"n", "k", "top", "top_n", "n_top", "limit", "rows", "n_rows", "max_rows", "n_show", "head", "show"}


def _is_noise_name(name: str, v: float) -> bool:
    if _SEED_NAME.search(name):
        return True
    return v in (1e3, 1e6, 1e9) and bool(_SCALE_NAME.search(name))


def _prints(fn: ast.AST) -> bool:
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            f = n.func
            name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
            if name in ("print", "display", "write", "markdown", "dataframe", "table"):
                return True
    return False


def _ast_candidates(text: str) -> list[tuple[int, str, list[str], dict]]:
    """(line, pattern, literals, meta) for hard-coded numbers that encode a decision:
         constant   NAME = 5000                      at module level
         default    def f(contingency_days=3.0)      numeric parameter defaults
         setting    fit(X, y, max_depth=6)           numeric keyword arguments (not plotting/IO/seeds)
    Literals are kept as written (1e6, 10_000). meta['stmt_start'] is the first line of the statement the
    number sits in, so a comment above a multi-line table or signature counts as explaining it.
    Uses Python's own parser, so line numbers are exact; unparseable code (e.g. notebook magics) is skipped."""
    src = "\n".join("" if l.lstrip().startswith(("%", "!")) else l for l in text.splitlines())
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    stmts = [n for n in ast.walk(tree) if isinstance(n, ast.stmt)]

    def stmt_start(line: int) -> int:
        inner = [n for n in stmts if n.lineno <= line <= (n.end_lineno or n.lineno)]
        return max(inner, key=lambda n: n.lineno).lineno if inner else line

    def written(node: ast.AST, v: float) -> str:
        seg = ast.get_source_segment(src, node)
        return seg.strip() if seg and re.fullmatch(r"-?[\d_.eE+-]+", seg.strip()) else _lit(v)

    out = []
    for node in tree.body:   # module-level constants
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            v = _num(node.value) if node.value is not None else None
            for t in targets:
                if isinstance(t, ast.Name) and v is not None and v not in _TRIVIAL_NUM \
                        and not t.id.startswith("_") and not _is_unit_factor(t.id, v) and not _is_noise_name(t.id, v):
                    out.append((node.lineno, "constant", [written(node.value, v)],
                                {"name": t.id, "stmt_start": node.lineno}))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = node.args
            pos = a.posonlyargs + a.args
            pairs = list(zip(pos[len(pos) - len(a.defaults):], a.defaults)) + \
                [(arg, d) for arg, d in zip(a.kwonlyargs, a.kw_defaults) if d is not None]
            for arg, d in pairs:
                v = _num(d)
                if v is None or v in _TRIVIAL_NUM or arg.arg in _COSMETIC_KW or _is_unit_factor(arg.arg, v) \
                        or _is_noise_name(arg.arg, v) or (arg.arg in _COUNT_PARAM and _prints(node)):
                    continue
                out.append((d.lineno, "default", [written(d, v)],
                            {"name": arg.arg, "func": node.name, "stmt_start": node.lineno}))
        elif isinstance(node, ast.Call):
            try:
                func = ast.unparse(node.func)
            except Exception:
                continue
            if _COSMETIC_CALL.search(func):
                continue
            for kw in node.keywords:
                v = _num(kw.value) if kw.arg else None
                if v is not None and v not in _TRIVIAL_NUM | {2} and kw.arg not in _COSMETIC_KW \
                        and not _is_unit_factor(kw.arg, v) and not _is_noise_name(kw.arg, v):
                    out.append((kw.value.lineno, "setting", [written(kw.value, v)],
                                {"name": kw.arg, "func": func, "stmt_start": stmt_start(kw.value.lineno)}))
    return out


# --------------------------------------------------------------------------- coverage check


def _mentions_all(text: str, literals: list[str]) -> bool:
    for lit in literals:
        bare = lit.strip("'\"")
        if not re.search(rf"(?<![\w.]){re.escape(bare)}(?![\w])", text, re.I):
            return False
    return True


_DOCSTRING = re.compile(r'"""(.*?)"""|\'\'\'(.*?)\'\'\'', re.S)
_NOT_NAMES = set(keyword.kwlist) | {"self", "print", "true", "false", "none", "null", "select", "from", "where",
                                    "case", "when", "then", "else", "end", "and", "not", "len", "int", "float",
                                    "str", "list", "dict", "range", "having", "group", "order"}


def docstrings(text: str) -> list[str]:
    return [(a or b) for a, b in _DOCSTRING.findall(text)]


def _names(snippet: str) -> set[str]:
    """Identifiers on the flagged line (string contents removed), e.g. {'plan', 'percentile', 'pct_label'}."""
    code = re.sub(r"'[^']*'|\"[^\"]*\"", " ", snippet)
    return {w.lower() for w in re.findall(r"[A-Za-z_]\w{3,}", code) if w.lower() not in _NOT_NAMES}


def _mentions_name(text: str, names: set[str]) -> bool:
    words = {w.lower() for w in re.findall(r"[A-Za-z_]\w*", text)}
    return bool(names & words)


# A nearby comment explains a decision only if it says why: a reason, a source, an owner, or what the number
# equals ("~1 trading month"). "HFA = 65  # home field advantage is worth 65 points" only restates it.
_GIVES_REASON = re.compile(
    r"(?i)\b(because|since|so|due to|in order|to (avoid|keep|prevent|match|ensure|make|get|"
    r"reduce|limit|exclude|include|account|stay|catch|remove|handle|align|comply)|otherwise|per\b|based on|"
    r"according|derived|from (the|our|a|an)\b|source|see\b|ref\b|cf\.|ticket|issue|requested|asked|decided|agreed|"
    r"required|requirement|policy|rule|regulat\w*|guidance|definition|defined|standard|convention|industry|"
    r"recommend\w*|tuned|chosen|picked|calibrat\w*|empiric\w*|backtest\w*|validat\w*|optimal|best|worst|"
    r"safety|safe|guard|sanity|cap|ceiling|floor|break-?even|budget|equals?|equivalent|i\.e\.|e\.g\.|roughly|"
    r"approx\w*|about|trading|calendar|business days?|one (year|month|week|quarter|day)|annual\w*|monthly|weekly)\b"
    r"|[~≈]|=|https?://|\b[A-Z]{2,}-\d+\b")
_ADMITS_UNKNOWN = re.compile(r"(?i)\b(unknown|unclear|not sure|no idea|todo|fixme|xxx|hack|magic number|why\b)|\?\s*$")


def _says_why(comment: str) -> bool:
    c = comment.strip().lstrip("#-").strip()
    return bool(c) and not _ADMITS_UNKNOWN.search(c) and bool(_GIVES_REASON.search(c))


def _explanation(lines: list[str], n: int, kind: str, literals: list[str],
                 related_texts: list[tuple[str, str]], own_label: str = "",
                 same_file_docs: list[tuple[str, str]] = (), stmt_start: int | None = None) -> str | None:
    """Return what explains this line, or None if nothing does.

    Counts as an explanation:
      - a comment on the line or on one of the two lines above, if it says why (see _says_why)
      - any comment or docstring in the same function/model/cell that mentions all the line's values
      - a docstring elsewhere in the same file that mentions all the values AND a name used on the line
        (e.g. `percentile=100 ... sizes to the worst passage` explains `if plan.percentile >= 100`)
      - a linked ticket, chat message or markdown cell that mentions all the values
    """
    _, inline = _strip_comment(lines[n - 1], kind)
    if _says_why(inline):
        return f"inline comment line {n}"
    marker = "--" if kind == "sql" else "#"
    for k in (n - 1, n - 2):
        if k >= 1 and lines[k - 1].strip().startswith(marker) and _says_why(lines[k - 1]):
            return f"comment line {k}"
    if stmt_start and stmt_start < n:   # inside a multi-line table/signature: comment above where it starts
        for k in (stmt_start - 1, stmt_start - 2):
            # a comment heading a whole table/signature counts unless it admits it doesn't know
            if k >= 1 and lines[k - 1].strip().startswith(marker) and not _ADMITS_UNKNOWN.search(lines[k - 1]):
                return f"comment line {k} (above the statement starting line {stmt_start})"
    if literals:
        unit_text = "\n".join(lines)
        # a comment elsewhere in the unit must also say why; "# use the last 90 days" only restates the code
        own_comments = [c for i, l in enumerate(lines, 1) if i != n
                        for c in [_strip_comment(l, kind)[1]] if _says_why(c)]
        for text in own_comments + (docstrings(unit_text) if kind != "sql" else []):
            if text.strip() and _mentions_all(text, literals):
                return f"comment or docstring in {own_label or 'the same unit'}"
        names = _names(lines[n - 1])
        for label, doc in same_file_docs:
            if _mentions_all(doc, literals) and _mentions_name(doc, names):
                return f"docstring of {label}"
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


_PATTERN_WEIGHT = {"filter": 0.55, "threshold": 0.55, "cli_flag": 0.5, "notebook_filter": 0.3,
                   "constant": 0.45, "default": 0.4, "setting": 0.35}
_WHY = {
    "filter": "hardcoded filter value",
    "threshold": "hardcoded threshold or multiplier",
    "cli_flag": "magic number in a scheduled command",
    "notebook_filter": "hardcoded filter in analysis code",
    "constant": "hard-coded constant",
    "default": "hard-coded default value",
    "setting": "hard-coded setting passed to a function",
}


# --------------------------------------------------------------------------- detector


def detect_gaps(result: IngestResult, explained: list[dict] | None = None) -> list[Gap]:
    """Unexplained logic, ranked. If `explained` is a list, lines that were flagged by the rules but found
    explained are appended to it as {citation, snippet, explained_by}, so the UI can show what was checked."""
    g = result.graph
    by_id = {c.id: c for c in result.chunks}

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
    seen_explained: list[dict] = []
    chunk_of: dict[int, Chunk] = {}
    docs_by_path: dict[str, list[Chunk]] = {}
    for c in result.chunks:
        if c.kind in ("python", "dag_task", "dag_header"):
            docs_by_path.setdefault(c.path, []).append(c)
    for c in result.chunks:
        if _TEST_PATH.search(c.path.removeprefix("repo/")):
            continue          # test code checks behaviour; the decisions live in the code it tests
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

        own = c.meta.get("name") or c.meta.get("model") or c.meta.get("task_id") or \
            (f"cell {c.start_line}" if c.kind == "notebook_cell" else "this unit")
        own_label = f"`{own}`" if own != "(module level)" else "module-level code"
        file_docs = [(f"`{o.meta.get('name')}`" if o.meta.get("name") not in (None, "(module level)") else "the module",
                      d) for o in docs_by_path.get(c.path, []) if o.id != c.id for d in docstrings(o.text)]
        found = [(n, snip, pat, lits, {}) for n, snip, pat, lits in _candidates_for_lines(lines, kind)]
        if c.kind == "python" or kind == "notebook":
            taken = {n for n, *_ in found}
            for n, pat, lits, meta in _ast_candidates(c.text):
                if n not in taken and 1 <= n <= len(lines):
                    found.append((n, lines[n - 1].strip(), pat, lits, meta))
                    taken.add(n)
        for n, snippet, pattern, lits, meta in found:
            line_ref = f"cell{c.start_line}" if kind == "notebook" else str(n + offset)
            why = _explanation(lines, n, kind, lits, context, own_label, file_docs, meta.get("stmt_start"))
            if why:
                seen_explained.append({"citation": f"{c.path}:{line_ref}", "snippet": snippet, "explained_by": why,
                                       "name": meta.get("name", ""), "literals": lits})
                continue
            down = _downstream(g, c)
            score = min(1.0, _PATTERN_WEIGHT[pattern] + 0.08 * len(down))
            raw.append(Gap("", c.path, line_ref, snippet, pattern, lits,
                           f"{_WHY[pattern]}; no comment, markdown or linked ticket explains it",
                           down, round(score, 2), checked=[sid for sid, _ in context], meta=meta))
            chunk_of[id(raw[-1])] = c

    raw = _explained_by_name(raw, seen_explained)
    raw = _merge_repeats(raw)
    if explained is not None:
        explained.extend({k: v for k, v in e.items() if k in ("citation", "snippet", "explained_by")}
                         for e in seen_explained)

    raw.sort(key=lambda x: (-x.score, x.artifact, x.lines))
    for i, gap in enumerate(raw, start=1):
        gap.gap_id = f"G-{i:02d}"
        questions.build(gap, chunk_of[id(gap)], result)
    return raw


def _same_value(a: list[str], b: list[str]) -> bool:
    try:
        return sorted(float(x) for x in a) == sorted(float(x) for x in b)
    except ValueError:
        return sorted(a) == sorted(b)


def _explained_by_name(gaps: list[Gap], explained: list[dict]) -> list[Gap]:
    """`block_length = 20` is explained if `BLOCK_LENGTH = 20  # ~1 trading month` is explained elsewhere:
    same name (ignoring case) and same value means the same decision."""
    out = []
    for g in gaps:
        name = g.meta.get("name", "").lower()
        hit = next((e for e in explained if name and e["name"].lower() == name
                    and _same_value(e["literals"], g.literals)), None) \
            if g.pattern in ("constant", "default", "setting") else None
        if hit:
            explained.append({"citation": g.citation, "snippet": g.snippet, "name": g.meta.get("name", ""),
                              "literals": g.literals,
                              "explained_by": f"same name and value at {hit['citation']} ({hit['explained_by']})"})
            continue
        out.append(g)
    return out


def _merge_repeats(gaps: list[Gap]) -> list[Gap]:
    """One decision copied into several files (PERCENTILE = 95 in two notebooks plus a `percentile=95` default)
    is one question, not three. Same name (case-insensitive) and same value -> keep the highest-scoring one and
    record where else it lives in meta['also_at']."""
    keep: dict[tuple, Gap] = {}
    out = []
    # several filters in one notebook cell are one analysis choice: ask about the cell once
    by_cell: dict[str, Gap] = {}
    merged = []
    for g in gaps:
        if g.pattern == "notebook_filter" and g.citation in by_cell:
            first = by_cell[g.citation]
            first.meta.setdefault("same_cell", []).append(g.snippet)
            first.literals = sorted(set(first.literals) | set(g.literals))
            continue
        if g.pattern == "notebook_filter":
            by_cell[g.citation] = g
        merged.append(g)
    gaps = merged
    thresholds: list[Gap] = []
    for g in sorted(gaps, key=lambda x: -x.score):
        name = g.meta.get("name", "").lower()
        if g.pattern in ("filter", "threshold", "notebook_filter"):
            # the same threshold in two files, on lines about the same thing (miss_2pct / prob_miss_2pct)
            twin = next((t for t in thresholds if _same_value(t.literals, g.literals)
                         and not set(t.literals) <= {"0", "1"}
                         and questions.name_parts(t.snippet) & questions.name_parts(g.snippet)), None)
            if twin:
                twin.meta.setdefault("also_at", []).append(g.citation)
                continue
            thresholds.append(g)
            out.append(g)
            continue
        if g.pattern not in ("constant", "default", "setting") or not name:
            out.append(g)
            continue
        try:
            key = (name, tuple(float(l) for l in g.literals))
        except ValueError:
            key = (name, tuple(g.literals))
        if key in keep:
            keep[key].meta.setdefault("also_at", []).append(g.citation)
            continue
        keep[key] = g
        out.append(g)
    for g in list(keep.values()) + thresholds:
        if g.meta.get("also_at"):
            g.why_flagged += f"; the same value is repeated in {len(g.meta['also_at'])} other place(s)"
    return out


# --------------------------------------------------------------------------- planner


def plan_interview(gaps: list[Gap], budget_min: int = INTERVIEW_BUDGET_MIN,
                   max_questions: int | None = None) -> tuple[list[Gap], list[Gap]]:
    """Greedy fill by score. Returns (asked, overflow). Overflow goes to the open-gaps list (R-BURD-01).
    max_questions caps the plan (the 2-minute demo interview asks the top 3)."""
    asked, overflow, used = [], [], 0
    for gap in sorted(gaps, key=lambda x: -x.score):
        if used + gap.minutes <= budget_min and (max_questions is None or len(asked) < max_questions):
            asked.append(gap)
            used += gap.minutes
        else:
            overflow.append(gap)
    return asked, overflow


def to_dict(gap: Gap) -> dict:
    d = asdict(gap)
    d["citation"] = gap.citation
    return d
