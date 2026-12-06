"""Read .ipynb files without nbformat (so Relay also runs in the browser).

A notebook is JSON: {"cells": [{"cell_type": "code"|"markdown"|"raw", "source": str | [str]}]}.
Old v3 notebooks keep cells under worksheets[0] and code under "input"; both are handled.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


class NotebookError(ValueError):
    """The file is JSON but not a notebook."""


@dataclass
class Cell:
    cell_type: str
    source: str


def _text(v) -> str:
    return "".join(v) if isinstance(v, list) else (v or "")


def read_cells(path: Path | str) -> list[Cell]:
    data = json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
    if not isinstance(data, dict):
        raise NotebookError("not a notebook")
    if "cells" in data:
        raw = data["cells"]
    elif data.get("worksheets"):
        raw = data["worksheets"][0].get("cells", [])
    else:
        raise NotebookError("no cells")
    cells = []
    for c in raw:
        kind = c.get("cell_type", "code")
        src = c.get("source", c.get("input", ""))
        cells.append(Cell("markdown" if kind == "heading" else kind, _text(src)))
    return cells
