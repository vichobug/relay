"""Module 1 — Ingest & parse.

Turns a corpus folder into:
  out/chunks.jsonl   every citable unit (SQL file, DAG task, function, notebook cell, ticket, message)
  out/graph.json     the work graph: tables, files, tasks, cells, tickets and how they connect
  out/skipped.json   every file not ingested, with the reason (never silently dropped)

Rules enforced here: R-PRIV-01 (secrets redacted before anything is stored),
R-PRIV-04 (only Slack channels listed in handover.json are read).
Redaction never changes line counts, so citations stay valid.

Usage:  python -m relay.ingest corpus --out out
"""
from __future__ import annotations

import argparse
import ast
import csv
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import nbformat
import networkx as nx
import sqlglot
from sqlglot import exp

MAX_BYTES = 1_000_000
MAX_NOTEBOOK_BYTES = 25_000_000   # notebooks are big because of stored outputs; only the cell sources are kept
# Accepted inputs: code (.sql, .py, .ipynb) plus tickets/ and slack/ exports. Everything else is skipped and listed.
CODE_SUFFIXES = {".sql", ".py", ".ipynb"}
NOISE_DIRS = {"node_modules", "venv", "env", "site-packages", "__pycache__", "build", "dist", "target",
              "dbt_packages", "dbt_modules", "logs"}
SQL_DIALECT = "snowflake"

# --------------------------------------------------------------------------- data types


@dataclass
class Chunk:
    id: str            # the citation string, e.g. "repo/models/fct_capacity.sql:1-5" or "ticket:DATA-201"
    path: str          # file path relative to corpus root
    kind: str          # sql_model | dag_task | python | notebook_cell | ticket | message
    start_line: int
    end_line: int
    text: str
    meta: dict = field(default_factory=dict)


@dataclass
class IngestResult:
    chunks: list[Chunk]
    graph: nx.DiGraph
    skipped: list[dict]


# --------------------------------------------------------------------------- secrets (R-PRIV-01)

_SECRET_PATTERNS = [
    # credentials inside a URL: scheme://user:PASSWORD@host
    (re.compile(r"(\b[a-z][a-z0-9+.-]*://[^:/\s@]+:)[^@\s]+(@)", re.I), r"\1[REDACTED]\2"),
    # provider-style keys
    (re.compile(r"\bsk-[A-Za-z0-9_-]{12,}"), "[REDACTED]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED]"),
    (re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}"), "[REDACTED]"),
    # NAME = "value" where NAME looks secret
    (re.compile(r"(?i)\b(\w*(?:password|passwd|secret|api_?key|token)\w*\s*[:=]\s*)([\"']?)[^\s\"',]+\2"),
     r'\1"[REDACTED]"'),
]


def redact(text: str) -> tuple[str, int]:
    count = 0
    for pattern, repl in _SECRET_PATTERNS:
        text, n = pattern.subn(repl, text)
        count += n
    return text, count


# --------------------------------------------------------------------------- SQL

_REF = re.compile(r"\{\{\s*ref\(\s*['\"](\w+)['\"]\s*\)\s*\}\}")
_SOURCE = re.compile(r"\{\{\s*source\(\s*['\"](\w+)['\"]\s*,\s*['\"](\w+)['\"]\s*\)\s*\}\}")
_JINJA_BLOCK = re.compile(r"\{%.*?%\}", re.S)


_JINJA_EXPR = re.compile(r"\{\{.*?\}\}", re.S)
_JINJA_COMMENT = re.compile(r"\{#.*?#\}", re.S)


def _render_jinja(sql: str) -> str:
    sql = _JINJA_COMMENT.sub("", sql)
    sql = _REF.sub(lambda m: m.group(1), sql)
    sql = _SOURCE.sub(lambda m: f"{m.group(1)}.{m.group(2)}", sql)
    sql = _JINJA_BLOCK.sub("", sql)
    return _JINJA_EXPR.sub("jinja_expr", sql)   # any other {{ ... }} becomes a plain identifier


def parse_sql(sql: str) -> list[str]:
    """Return the tables a SQL file reads (CTE names excluded).
    Real dbt code often uses Jinja that cannot be rendered without dbt; if parsing still fails, fall back
    to the ref()/source() calls, which is what dbt itself uses for lineage."""
    rendered = _render_jinja(sql)
    try:
        statements = sqlglot.parse(rendered, read=SQL_DIALECT)
    except sqlglot.errors.ParseError:
        try:
            statements = sqlglot.parse(rendered)
        except sqlglot.errors.ParseError:
            return sorted({m.group(1) for m in _REF.finditer(sql)} |
                          {f"{m.group(1)}.{m.group(2)}" for m in _SOURCE.finditer(sql)})
    reads: set[str] = set()
    for stmt in statements:
        if stmt is None:
            continue
        ctes = {c.alias_or_name for c in stmt.find_all(exp.CTE)}
        for t in stmt.find_all(exp.Table):
            name = ".".join(p for p in (t.db, t.name) if p)
            if name and t.name not in ctes:
                reads.add(name)
    return sorted(reads)


# --------------------------------------------------------------------------- Airflow DAGs

_DBT_SELECT = re.compile(r"--select\s+([\w.+]+)")


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _const(node: ast.AST | None):
    return node.value if isinstance(node, ast.Constant) else None


def parse_dag(source: str) -> dict | None:
    """Extract dag_id, schedule, tasks (with line ranges) and task dependencies. None if not a DAG file."""
    tree = ast.parse(source)
    dag: dict = {"dag_id": None, "schedule": None, "tasks": {}, "edges": []}
    var_to_task: dict[str, str] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _call_name(node.func)
            kwargs = {k.arg: k.value for k in node.keywords if k.arg}
            if name == "DAG":
                dag["dag_id"] = _const(kwargs.get("dag_id")) or _const(node.args[0] if node.args else None)
                dag["schedule"] = _const(kwargs.get("schedule")) or _const(kwargs.get("schedule_interval"))
                dag["schedule_line"] = (kwargs.get("schedule") or kwargs.get("schedule_interval") or node).lineno
            elif "task_id" in kwargs and (name.endswith("Operator") or name.endswith("Sensor")):
                task_id = _const(kwargs["task_id"])
                command = _const(kwargs.get("bash_command")) or ""
                builds = _DBT_SELECT.findall(command)
                dag["tasks"][task_id] = {"operator": name, "command": command, "builds": builds,
                                         "start_line": node.lineno, "end_line": node.end_lineno}
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            task_id = _const({k.arg: k.value for k in node.value.keywords if k.arg}.get("task_id"))
            if task_id:
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        var_to_task[target.id] = task_id

    if dag["dag_id"] is None:
        return None

    def ends(node: ast.AST, side: str) -> list[str]:
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.RShift, ast.LShift)):
            return ends(node.left if side == "left" else node.right, side)
        if isinstance(node, (ast.List, ast.Tuple)):
            return [t for el in node.elts for t in ends(el, side)]
        if isinstance(node, ast.Name) and node.id in var_to_task:
            return [var_to_task[node.id]]
        return []

    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.RShift, ast.LShift)):
            up, down = ends(node.left, "right"), ends(node.right, "left")
            if isinstance(node.op, ast.LShift):
                up, down = down, up
            dag["edges"].extend((u, d) for u in up for d in down)
    dag["edges"] = sorted(set(dag["edges"]))
    return dag


def python_units(source: str) -> list[tuple[str, int, int]]:
    """Top-level functions and classes as (name, start, end). Used for non-DAG Python files."""
    tree = ast.parse(source)
    return [(n.name, n.lineno, n.end_lineno) for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]


def module_level_blocks(lines: list[str], units: list[tuple[str, int, int]]) -> list[tuple[int, int]]:
    """Runs of lines outside every function/class: constants, config, `if __name__ == "__main__":` code.
    Real scripts keep many decisions here (THRESHOLD = 0.35), so they must be citable too."""
    inside = {n for _, s, e in units for n in range(s, e + 1)}
    blocks, start = [], None
    for n in range(1, len(lines) + 2):
        out = n <= len(lines) and n not in inside
        if out and start is None:
            start = n
        elif not out and start is not None:
            blocks.append((start, n - 1))
            start = None
    keep = []
    for s, e in blocks:
        body = [i for i in range(s, e + 1) if lines[i - 1].strip() and not lines[i - 1].strip().startswith("#")]
        if body:   # trim blank edges, keep comments above code (they explain it)
            while not lines[s - 1].strip():
                s += 1
            while not lines[e - 1].strip():
                e -= 1
            keep.append((s, e))
    return keep


# --------------------------------------------------------------------------- tickets and chat


def load_tickets(path: Path) -> list[dict]:
    """Normalize Jira/Linear CSV or JSON exports to {id, author, date, text}."""
    if path.suffix == ".csv":
        with path.open(newline="") as f:
            rows = list(csv.DictReader(f))
    else:
        rows = json.loads(path.read_text())
    out = []
    for r in rows:
        lower = {k.lower(): v for k, v in r.items()}
        out.append({
            "id": str(lower.get("id") or lower.get("key") or lower.get("issue key")),
            "author": lower.get("author") or lower.get("reporter") or "",
            "date": lower.get("created") or lower.get("date") or "",
            "text": "\n".join(x for x in (lower.get("title") or lower.get("summary"), lower.get("body")
                                          or lower.get("description")) if x),
        })
    return out


def slack_channel(path: Path, root: Path) -> str:
    """Slack exports are either channel/<date>.json or <channel>.json."""
    rel = path.relative_to(root)
    return rel.parts[-2] if len(rel.parts) >= 3 else path.stem


def load_slack(path: Path, channel: str) -> list[dict]:
    out = []
    for m in json.loads(path.read_text()):
        ts = m.get("ts", "")
        try:
            date = datetime.fromtimestamp(float(ts), tz=timezone.utc).date().isoformat()
        except ValueError:
            date = ""
        out.append({"id": f"slack:{channel}:{ts}", "author": m.get("user_name") or m.get("user", ""),
                    "date": date, "text": m.get("text", "")})
    return out


# --------------------------------------------------------------------------- main ingest


def _is_binary(path: Path) -> bool:
    with path.open("rb") as f:
        return b"\x00" in f.read(8192)


def ingest(root: Path) -> IngestResult:
    root = Path(root)
    context = json.loads((root / "handover.json").read_text())
    allowed_channels = set(context.get("slack_channels", []))

    chunks: list[Chunk] = []
    skipped: list[dict] = []
    g = nx.DiGraph()
    sql_reads: dict[str, list[str]] = {}   # model name -> tables read
    redactions = 0

    def add_chunk(c: Chunk) -> None:
        nonlocal redactions
        c.text, n = redact(c.text)
        redactions += n
        chunks.append(c)
        g.add_node(c.id, type=c.kind, path=c.path)

    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        rel = path.relative_to(root).as_posix()
        parts = path.relative_to(root).parts
        if rel in ("handover.json", "source.json") or any(p.startswith(".") or p in NOISE_DIRS for p in parts):
            continue
        limit = MAX_NOTEBOOK_BYTES if path.suffix == ".ipynb" else MAX_BYTES
        if path.stat().st_size > limit:
            skipped.append({"path": rel, "reason": f"larger than {limit // 1000} KB"})
            continue
        if _is_binary(path):
            skipped.append({"path": rel, "reason": "binary file"})
            continue
        try:
            if path.suffix == ".sql":
                text = path.read_text()
                model = path.stem
                reads = parse_sql(text)
                sql_reads[model] = reads
                n_lines = text.count("\n") + (0 if text.endswith("\n") else 1)
                add_chunk(Chunk(f"{rel}:1-{n_lines}", rel, "sql_model", 1, n_lines, text,
                                {"model": model, "reads": reads}))
                g.add_node(f"table:{model}", type="table")
                g.add_edge(f"{rel}:1-{n_lines}", f"table:{model}", rel_type="defines")
                for t in reads:
                    g.add_node(f"table:{t}", type="table")
                    g.add_edge(f"table:{t}", f"table:{model}", rel_type="feeds")
                    g.add_edge(f"{rel}:1-{n_lines}", f"table:{t}", rel_type="reads")

            elif path.suffix == ".py":
                text = path.read_text()
                lines = text.splitlines()
                dag = parse_dag(text)
                if dag:
                    for task_id, t in dag["tasks"].items():
                        cid = f"{rel}:{t['start_line']}-{t['end_line']}"
                        body = "\n".join(lines[t["start_line"] - 1:t["end_line"]])
                        add_chunk(Chunk(cid, rel, "dag_task", t["start_line"], t["end_line"], body,
                                        {"dag_id": dag["dag_id"], "task_id": task_id, "schedule": dag["schedule"],
                                         "builds": t["builds"]}))
                        g.add_node(f"task:{dag['dag_id']}.{task_id}", type="task", dag=dag["dag_id"],
                                   schedule=dag["schedule"], chunk=cid)
                        g.add_edge(cid, f"task:{dag['dag_id']}.{task_id}", rel_type="defines")
                        for model in t["builds"]:
                            g.add_node(f"table:{model}", type="table")
                            g.add_edge(f"task:{dag['dag_id']}.{task_id}", f"table:{model}", rel_type="builds")
                    for up, down in dag["edges"]:
                        g.add_edge(f"task:{dag['dag_id']}.{up}", f"task:{dag['dag_id']}.{down}",
                                   rel_type="upstream_of")
                    # the DAG header (schedule, retries, start date) is citable on its own
                    first_task = min((t["start_line"] for t in dag["tasks"].values()), default=len(lines) + 1)
                    add_chunk(Chunk(f"{rel}:1-{first_task - 1}", rel, "dag_header", 1, first_task - 1,
                                    "\n".join(lines[:first_task - 1]),
                                    {"dag_id": dag["dag_id"], "schedule": dag["schedule"]}))
                else:
                    units = python_units(text)
                    for name, s, e in units:
                        add_chunk(Chunk(f"{rel}:{s}-{e}", rel, "python", s, e, "\n".join(lines[s - 1:e]),
                                        {"name": name}))
                    for s, e in module_level_blocks(lines, units):
                        add_chunk(Chunk(f"{rel}:{s}-{e}", rel, "python", s, e, "\n".join(lines[s - 1:e]),
                                        {"name": "(module level)"}))

            elif path.suffix == ".ipynb":
                nb = nbformat.read(path, as_version=4)
                for i, cell in enumerate(nb.cells, start=1):
                    add_chunk(Chunk(f"{rel}:cell{i}", rel, "notebook_cell", i, i, cell.source,
                                    {"cell_type": cell.cell_type}))

            elif path.suffix in (".csv", ".json") and path.relative_to(root).parts[0] == "tickets":
                for t in load_tickets(path):
                    add_chunk(Chunk(f"ticket:{t['id']}", rel, "ticket", 0, 0, t["text"],
                                    {"author": t["author"], "date": t["date"]}))

            elif path.suffix == ".json" and path.relative_to(root).parts[0] == "slack":
                channel = slack_channel(path, root)
                if channel not in allowed_channels:
                    skipped.append({"path": rel, "reason": f"channel '{channel}' not listed at setup (R-PRIV-04)"})
                    continue
                for m in load_slack(path, channel):
                    add_chunk(Chunk(m["id"], rel, "message", 0, 0, m["text"],
                                    {"author": m["author"], "date": m["date"], "channel": channel}))
            else:
                skipped.append({"path": rel, "reason": f"not accepted ('{path.suffix or 'no extension'}'): "
                                                       "only .sql, .py, .ipynb, tickets/ and slack/"})
        except (SyntaxError, sqlglot.errors.ParseError, json.JSONDecodeError, nbformat.reader.NotJSONError,
                UnicodeDecodeError, csv.Error) as e:
            skipped.append({"path": rel, "reason": f"could not parse: {type(e).__name__}: {str(e)[:200]}"})

    _link_mentions(chunks, g)
    g.graph.update(handover=context, redactions=redactions)
    return IngestResult(chunks, g, skipped)


def _link_mentions(chunks: list[Chunk], g: nx.DiGraph) -> None:
    """Connect notebook cells, tickets and messages to the tables they name."""
    tables = [n.removeprefix("table:") for n, d in g.nodes(data=True) if d.get("type") == "table"]
    # Match the bare table name (last segment) too, e.g. "daily_snow" for weather.daily_snow.
    names = {}
    for t in tables:
        names[t] = t
        names.setdefault(t.split(".")[-1], t)
    patterns = {alias: re.compile(rf"(?<![\w.]){re.escape(alias)}(?!\w)", re.I)
                for alias in names if len(alias) >= 4}
    for c in chunks:
        if c.kind not in ("notebook_cell", "ticket", "message"):
            continue
        hits = sorted({names[a] for a, p in patterns.items() if p.search(c.text)})
        c.meta["mentions"] = hits
        for t in hits:
            g.add_edge(c.id, f"table:{t}", rel_type="reads" if c.kind == "notebook_cell" else "mentions")


def write_outputs(result: IngestResult, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with (out / "chunks.jsonl").open("w") as f:
        for c in result.chunks:
            f.write(json.dumps(asdict(c)) + "\n")
    (out / "graph.json").write_text(json.dumps(nx.node_link_data(result.graph, edges="edges"), indent=1))
    (out / "skipped.json").write_text(json.dumps(result.skipped, indent=1))


def main() -> None:
    ap = argparse.ArgumentParser(description="Relay module 1: ingest a corpus folder")
    ap.add_argument("corpus", type=Path)
    ap.add_argument("--out", type=Path, default=Path("out"))
    args = ap.parse_args()
    result = ingest(args.corpus)
    write_outputs(result, args.out)
    kinds: dict[str, int] = {}
    for c in result.chunks:
        kinds[c.kind] = kinds.get(c.kind, 0) + 1
    print(f"chunks: {len(result.chunks)}  " + ", ".join(f"{k}={v}" for k, v in sorted(kinds.items())))
    print(f"graph: {result.graph.number_of_nodes()} nodes, {result.graph.number_of_edges()} edges")
    print(f"secrets redacted: {result.graph.graph['redactions']}")
    print(f"skipped: {len(result.skipped)}")
    for s in result.skipped:
        print(f"  - {s['path']}: {s['reason']}")


if __name__ == "__main__":
    main()
