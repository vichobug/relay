"""Build the Relay website into web/site/ (a folder of static files any web host can serve).

    python web/build.py            # then: python -m http.server -d web/site 8000

Everything the page needs is copied in, so it works offline once built (good for a live demo):
  vendor/pyodide/   Python 3.12 compiled to WebAssembly (Pyodide), plus numpy and networkx
  vendor/wheels/    sqlglot and rank_bm25 (pure-Python wheels)
  vendor/*.js|css   marked + DOMPurify (render the package's Markdown), highlight.js (code colors)
  app.zip           relay/ (the Python package) + corpora/ (demo teams)
Downloads are cached in web/.cache so rebuilding is fast.
"""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
SRC = WEB / "src"
SITE = WEB / "site"
CACHE = WEB / ".cache"

PYODIDE = "0.27.7"
PYODIDE_URL = f"https://cdn.jsdelivr.net/pyodide/v{PYODIDE}/full/"
PYODIDE_CORE = ["pyodide.js", "pyodide.asm.js", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json"]
PYODIDE_PACKAGES = ["numpy"]
# pure-Python packages from the Pyodide repo, loaded by URL so their optional extras (matplotlib…) are skipped
PYODIDE_WHEELS = ["networkx"]
WHEELS = ["sqlglot==30.35.0", "rank-bm25==0.2.2"]
ASSETS = {
    "marked.min.js": "https://cdn.jsdelivr.net/npm/marked@12.0.2/marked.min.js",
    "purify.min.js": "https://cdn.jsdelivr.net/npm/dompurify@3.1.6/dist/purify.min.js",
    "highlight.min.js": "https://cdn.jsdelivr.net/npm/@highlightjs/cdn-assets@11.9.0/highlight.min.js",
    "hl-light.css": "https://cdn.jsdelivr.net/npm/@highlightjs/cdn-assets@11.9.0/styles/github.min.css",
    "hl-dark.css": "https://cdn.jsdelivr.net/npm/@highlightjs/cdn-assets@11.9.0/styles/github-dark.min.css",
}


def fetch(url: str, dest: Path) -> Path:
    cached = CACHE / url.split("://", 1)[1].replace("/", "_")
    if not cached.exists():
        cached.parent.mkdir(parents=True, exist_ok=True)
        print(f"  downloading {url}")
        req = urllib.request.Request(url, headers={"User-Agent": "relay-build"})
        with urllib.request.urlopen(req, timeout=120) as r:
            cached.write_bytes(r.read())
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(cached, dest)
    return dest


def pyodide() -> None:
    out = SITE / "vendor" / "pyodide"
    for f in PYODIDE_CORE:
        fetch(PYODIDE_URL + f, out / f)
    lock = json.loads((out / "pyodide-lock.json").read_text())["packages"]
    need, todo = set(), list(PYODIDE_PACKAGES)
    while todo:                                       # the packages plus their dependencies
        name = todo.pop()
        if name in need:
            continue
        need.add(name)
        todo += lock[name].get("depends", [])
    for name in sorted(need):
        fetch(PYODIDE_URL + lock[name]["file_name"], out / lock[name]["file_name"])
    for name in PYODIDE_WHEELS:
        f = lock[name]["file_name"]
        fetch(PYODIDE_URL + f, CACHE / "wheels" / f)


def wheels() -> list[str]:
    out = SITE / "vendor" / "wheels"
    out.mkdir(parents=True, exist_ok=True)
    wcache = CACHE / "wheels"
    wcache.mkdir(parents=True, exist_ok=True)
    for spec in WHEELS:
        name = spec.split("==")[0].replace("-", "_")
        if not any(p.name.lower().startswith(name.lower()) for p in wcache.glob("*.whl")):
            subprocess.run([sys.executable, "-m", "pip", "download", "--quiet", "--no-deps", "--only-binary", ":all:",
                            "-d", str(wcache), spec], check=True)
    names = []
    for whl in sorted(wcache.glob("*.whl")):
        if not whl.name.endswith("-none-any.whl"):
            raise SystemExit(f"{whl.name} is not a pure-Python wheel; it can't run in the browser")
        shutil.copyfile(whl, out / whl.name)
        names.append(whl.name)
    return names


def app_zip() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted((ROOT / "relay").glob("*.py")):
            z.write(p, f"relay/{p.name}")
        for p in sorted((ROOT / "corpora").rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts:
                z.write(p, p.relative_to(ROOT).as_posix())
    (SITE / "app.zip").write_bytes(buf.getvalue())


def cache_bust() -> None:
    """Stamp style.css and app.js with a content hash in index.html, so a browser never reuses an old copy."""
    import hashlib
    index = SITE / "index.html"
    html = index.read_text()
    for name in ("style.css", "app.js"):
        h = hashlib.sha256((SITE / name).read_bytes()).hexdigest()[:10]
        html = html.replace(f'"{name}"', f'"{name}?v={h}"')
    index.write_text(html)


def main() -> None:
    if SITE.exists():
        shutil.rmtree(SITE)
    shutil.copytree(SRC, SITE)
    print("pyodide…")
    pyodide()
    print("wheels…")
    names = wheels()
    print("assets…")
    for name, url in ASSETS.items():
        fetch(url, SITE / "vendor" / name)
    app_zip()
    (SITE / "manifest.json").write_text(json.dumps({"pyodide": PYODIDE, "packages": PYODIDE_PACKAGES,
                                                    "wheels": names}, indent=1))
    cache_bust()
    size = sum(p.stat().st_size for p in SITE.rglob("*") if p.is_file()) / 1e6
    print(f"built {SITE} ({size:.1f} MB)")


if __name__ == "__main__":
    main()
