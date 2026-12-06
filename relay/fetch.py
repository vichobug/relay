"""Bring a real repo in as a handover corpus.

Two ways in:
  from_github(url)      public GitHub link, optionally pointing at a branch/folder
                        (https://github.com/owner/repo  or  .../tree/<branch>/<folder>)
  from_zip(data, name)  an uploaded .zip of a repo

Both unpack into out/repos/<name>/repo/ . The setup form then writes out/repos/<name>/handover.json
(people, last day, workstreams), which is what ingest needs. No git install required: GitHub serves
every repo as a zip.
"""
from __future__ import annotations

import io
import json
import re
import shutil
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

MAX_DOWNLOAD_MB = 150
MAX_CODE_FILES = 1500           # bigger than this: ask for a folder link instead
CODE_SUFFIXES = {".py", ".sql", ".ipynb"}
# folders that are never the team's own work
NOISE_DIRS = {"node_modules", "venv", "env", "site-packages", "__pycache__", "build", "dist", "target",
              "dbt_packages", "dbt_modules", "logs"}
NOT_WORKSTREAMS = {"tests", "test", "docs", "doc", "examples", "scripts", "assets", "images", "img", "data",
                   "config", "configs", "references", "reports"}

_GH = re.compile(r"^https?://(?:www\.)?github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?"
                 r"(?:/tree/([^/]+)(?:/(.+?))?)?/?$")


class FetchError(ValueError):
    """Shown to the user as-is, so the message says what to do."""


def parse_github_url(url: str) -> tuple[str, str, str, str]:
    """(owner, repo, ref, subfolder). ref defaults to HEAD (the default branch)."""
    m = _GH.match(url.strip())
    if not m:
        raise FetchError("That doesn't look like a GitHub repo link. Expected something like "
                         "https://github.com/owner/repo or https://github.com/owner/repo/tree/main/folder")
    owner, repo, ref, sub = m.groups()
    return owner, repo, ref or "HEAD", (sub or "").strip("/")


def _safe_name(s: str) -> str:
    return re.sub(r"[^\w.-]+", "_", s).strip("._") or "repo"


def _download(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "relay-prototype"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read(MAX_DOWNLOAD_MB * 1_000_000 + 1)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise FetchError("GitHub says not found. The repo may be private, or the branch name is wrong. "
                             "Only public repos work for now.") from e
        raise FetchError(f"GitHub download failed (HTTP {e.code}).") from e
    except urllib.error.URLError as e:
        raise FetchError(f"Couldn't reach GitHub: {e.reason}") from e
    if len(data) > MAX_DOWNLOAD_MB * 1_000_000:
        raise FetchError(f"Repo download is over {MAX_DOWNLOAD_MB} MB. Link to one folder instead "
                         "(open the folder on GitHub and copy that link).")
    return data


def _unpack(data: bytes, dest: Path, subfolder: str = "") -> Path:
    """Extract a zip into dest/repo, dropping the single top folder GitHub adds and keeping only `subfolder`."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise FetchError("That file isn't a valid .zip.") from e
    names = [n for n in zf.namelist() if not n.endswith("/") and not n.startswith("__MACOSX/")]
    if not names:
        raise FetchError("The zip is empty.")
    tops = {n.split("/", 1)[0] for n in names}
    strip = (tops.pop() + "/") if len(tops) == 1 and all("/" in n for n in names) else ""
    prefix = strip + (subfolder + "/" if subfolder else "")

    target = dest / "repo"
    if dest.exists():
        shutil.rmtree(dest)
    target.mkdir(parents=True)
    root = target.resolve()
    count = 0
    for n in names:
        if not n.startswith(prefix):
            continue
        rel = n[len(prefix):]
        parts = Path(rel).parts
        if not rel or any(p.startswith(".") or p in NOISE_DIRS for p in parts):
            continue
        out = (target / rel).resolve()
        if root not in out.parents:          # zip-slip guard: never write outside the target
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(n) as src, out.open("wb") as dst:
            shutil.copyfileobj(src, dst)
        count += 1
    if count == 0:
        shutil.rmtree(dest)
        raise FetchError(f"No files found{' under folder ' + subfolder if subfolder else ''}.")
    n_code = sum(1 for p in target.rglob("*") if p.suffix in CODE_SUFFIXES)
    if n_code == 0:
        shutil.rmtree(dest)
        raise FetchError("No Python, SQL or notebook files found, so there is nothing for Relay to analyze.")
    if n_code > MAX_CODE_FILES:
        shutil.rmtree(dest)
        raise FetchError(f"{n_code} code files is more than one person's handover (limit {MAX_CODE_FILES}). "
                         "Link to the folder the leaver owns instead.")
    return dest


def from_github(url: str, repos_dir: Path) -> Path:
    owner, repo, ref, sub = parse_github_url(url)
    data = _download(f"https://github.com/{owner}/{repo}/archive/{ref}.zip")
    name = _safe_name(f"{owner}__{repo}" + (f"__{sub}" if sub else ""))
    dest = _unpack(data, repos_dir / name, sub)
    (dest / "source.json").write_text(json.dumps({"github": url.strip(), "ref": ref, "folder": sub}, indent=1))
    return dest


def from_zip(data: bytes, filename: str, repos_dir: Path) -> Path:
    return _unpack(data, repos_dir / _safe_name(Path(filename).stem))


def suggest_workstreams(corpus: Path) -> list[str]:
    """Folders that hold code, as candidate workstreams. Goes one level deeper when everything sits in one
    folder (e.g. src/<package>/...). Falls back to the repo itself."""
    repo = corpus / "repo"
    base = repo
    while True:
        dirs = [d for d in base.iterdir() if d.is_dir() and _has_code(d)]
        loose = [f for f in base.iterdir() if f.is_file() and f.suffix in CODE_SUFFIXES]
        if len(dirs) == 1 and not loose and dirs[0].name not in NOT_WORKSTREAMS:
            base = dirs[0]
            continue
        break
    found = [d.relative_to(repo).as_posix() for d in sorted(dirs) if d.name.lower() not in NOT_WORKSTREAMS]
    if loose or not found:
        found.insert(0, base.relative_to(repo).as_posix() if base != repo else ".")
    return found


def _has_code(d: Path) -> bool:
    return any(p.suffix in CODE_SUFFIXES for p in d.rglob("*"))


def write_context(corpus: Path, *, team: str, company: str, leaver: str, successor: str, manager: str,
                  last_day: str, workstreams: list[str]) -> None:
    """The handover.json ingest reads. Workstreams that are folder paths get folder runbooks."""
    ctx = {"team": team, "company": company, "leaver": leaver, "successor": successor, "manager": manager,
           "last_day": last_day, "workstreams": workstreams, "workstream_paths": True, "slack_channels": []}
    (corpus / "handover.json").write_text(json.dumps(ctx, indent=1))
