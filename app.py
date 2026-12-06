"""Relay prototype UI.  Run:  streamlit run app.py

One page per person in the handover:
  Setup       manager picks a demo team, pastes a GitHub link or uploads a zip; ingest + gaps + plan (steps 1-3)
  Interview   leaver answers gap questions (step 4)
  Package     runbooks, decision log, open gaps; leaver review + manager sign-off (steps 5-6)
  Ask Relay   successor Q&A with citations; unanswerable questions escalate (steps 7-8)
  Escalations owner answers open questions; answers join the vault (step 8)
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import streamlit as st

import re

import nbformat

from relay import fetch
from relay.handover import Handover
from relay.ingest import redact

ROOT = Path(__file__).parent
OUT = ROOT / "out"
REPOS = OUT / "repos"

st.set_page_config(page_title="Relay", page_icon="🔁", layout="wide")


def handover() -> Handover:
    return Handover(OUT)


h = handover()
ready = "gaps" in h.state

# --------------------------------------------------------------------------- sidebar
with st.sidebar:
    st.title("Relay")
    st.caption("Handover agent and memory vault for data teams")
    st.caption("Fully rule-based: no AI calls. Gaps come from code rules, questions from templates, "
               "answers are quotes from the vault.")
    page = st.radio("Page", ["Setup", "Interview", "Package & sign-off", "Ask Relay", "Escalations"])
    if ready:
        ctx = h.state["context"]
        st.divider()
        st.markdown(f"**{ctx.get('company', '')}**  \n{ctx.get('team', '')}")
        st.markdown(f"**Leaver:** {ctx['leaver']}  \n**Successor:** {ctx['successor']}  \n"
                    f"**Manager:** {ctx['manager']}  \n**Last day:** {ctx['last_day']}")
        st.markdown("**Workstreams:** " + ", ".join(ctx["workstreams"]))


def source_view(citation: str, chunks: list[dict], context: int = 2) -> str | None:
    """Return the cited lines (plus a little context) from the vault, numbered."""
    if ":" not in citation:
        return None
    path, ref = citation.rsplit(":", 1)
    for c in chunks:
        if c["path"] != path:
            continue
        if ref.startswith("cell") and c["id"] == citation:
            return c["text"]
        if ref.replace("-", "").isdigit() and c["start_line"]:
            lo = int(ref.split("-")[0])
            hi = int(ref.split("-")[-1])
            lines = c["text"].splitlines()
            if c["start_line"] <= lo < c["start_line"] + len(lines):
                a = max(c["start_line"], lo - context)
                b = min(c["start_line"] + len(lines) - 1, hi + context)
                return "\n".join(f"{n:>3}{'▶' if lo <= n <= hi else ' '} {lines[n - c['start_line']]}"
                                 for n in range(a, b + 1))
    return None


def code_window(corpus: str, citation: str, radius: int | None) -> tuple[str, str, int]:
    """Code around a citation, read from the corpus on disk and redacted (R-PRIV-01).
    radius = lines (or notebook cells) each side; None = whole file. Returns (text, language, total units)."""
    path, ref = citation.rsplit(":", 1)
    f = Path(corpus) / path
    lang = "sql" if path.endswith(".sql") else "python"
    if not f.exists():
        return "", lang, 0
    if ref.startswith("cell"):
        target = int(ref[4:])
        cells = nbformat.read(f, as_version=4).cells
        lo, hi = (1, len(cells)) if radius is None else (max(1, target - radius), min(len(cells), target + radius))
        parts = []
        for i in range(lo, hi + 1):
            c = cells[i - 1]
            tag = "▶ " if i == target else ""
            src = c.source if c.cell_type == "code" else "\n".join("# " + l for l in c.source.splitlines())
            parts.append(f"# ── {tag}cell {i} ({c.cell_type}) ──\n{src}")
        return redact("\n\n".join(parts))[0], lang, len(cells)
    lines = redact(f.read_text(errors="replace"))[0].splitlines()
    a, b = (int(x) for x in (ref.split("-") + ref.split("-"))[:2]) if "-" in ref else (int(ref), int(ref))
    lo, hi = (1, len(lines)) if radius is None else (max(1, a - radius), min(len(lines), b + radius))
    width = len(str(hi))
    return "\n".join(f"{n:>{width}}{'▶' if a <= n <= b else ' '} {lines[n - 1]}" for n in range(lo, hi + 1)), \
        lang, len(lines)


_CITE = re.compile(r"`((?:repo|notebooks)/[^`\s]+:(?:\d+|cell\d+))`")


def related_citations(g: dict) -> list[str]:
    """Other places the context points at: merged repeats and same-value matches."""
    found = list(g.get("meta", {}).get("also_at", []))
    for line in g.get("context", []):
        found += _CITE.findall(line)
    return [c for c in dict.fromkeys(found) if c != g["citation"]]


# --------------------------------------------------------------------------- Setup
if page == "Setup":
    st.header("1 · Setup: ingest and find the gaps")
    source = st.radio("Where is the leaver's work?", ["Demo team", "GitHub link", "Upload a .zip"], horizontal=True)

    if source == "Demo team":
        corpora = sorted(d for d in (ROOT / "corpora").iterdir() if (d / "handover.json").exists())
        corpora += sorted(d for d in REPOS.glob("*") if (d / "handover.json").exists())
        meta = {d: json.loads((d / "handover.json").read_text()) for d in corpora}
        current = h.state.get("corpus", "")
        corpus = st.selectbox("Which team is handing over? (imported repos appear here too)", corpora,
                              index=next((i for i, d in enumerate(corpora) if str(d) == current), 0),
                              format_func=lambda d: f"{meta[d].get('team', d.name)} · {meta[d].get('company', '')}")
        m = meta[corpus]
        chans = ", ".join("#" + c for c in m.get("slack_channels", []))
        st.caption(f"{m['leaver']} is leaving on {m['last_day']}; {m['successor']} takes over "
                   f"{', '.join(m['workstreams'])}. Relay reads their SQL, scheduled jobs, notebooks, docs"
                   + (f", tickets and team chat ({chans})." if chans else "."))
        if st.button("Run ingest + gap detection", type="primary"):
            if ready and h.state.get("answers"):
                st.info("Starting a new handover replaces the current interview answers and reviews.")
            with st.spinner("Parsing artifacts, building the work graph, checking coverage…"):
                h.setup(Path(corpus))
            st.session_state.pop("chat", None)
            st.rerun()

    else:
        if source == "GitHub link":
            url = st.text_input("Public GitHub link (a whole repo, or a folder: open the folder on GitHub and copy its link)",
                                placeholder="https://github.com/owner/repo/tree/main/folder")
            if st.button("Fetch repo", disabled=not url.strip()):
                try:
                    with st.spinner("Downloading from GitHub…"):
                        st.session_state.fetched = str(fetch.from_github(url, REPOS))
                except fetch.FetchError as e:
                    st.error(str(e))
        else:
            up = st.file_uploader("Zip of the repo", type=["zip"])
            if st.button("Unpack", disabled=up is None):
                try:
                    st.session_state.fetched = str(fetch.from_zip(up.getvalue(), up.name, REPOS))
                except fetch.FetchError as e:
                    st.error(str(e))

        fetched = st.session_state.get("fetched")
        if fetched and Path(fetched).exists():
            d = Path(fetched)
            files = [p for p in (d / "repo").rglob("*") if p.is_file()]
            n = {k: sum(p.suffix == k for p in files) for k in (".py", ".ipynb", ".sql")}
            st.success(f"Got `{d.name}`: {len(files)} files ({n['.py']} Python, {n['.ipynb']} notebooks, "
                       f"{n['.sql']} SQL).")
            suggestions = fetch.suggest_workstreams(d)
            with st.form("handover-form"):
                st.markdown("**Who is handing over what?**")
                c1, c2 = st.columns(2)
                team = c1.text_input("Team", "Data science team")
                company = c2.text_input("Company / project", d.name.replace("__", " / "))
                c1, c2, c3, c4 = st.columns(4)
                leaver = c1.text_input("Leaver")
                successor = c2.text_input("Successor")
                manager = c3.text_input("Manager")
                last_day = c4.date_input("Leaver's last day", date.today() + timedelta(days=14))
                ws = st.multiselect("Workstreams (folders the leaver owns; '.' = whole repo). One runbook each.",
                                    suggestions, default=suggestions[:5])
                go = st.form_submit_button("Run ingest + gap detection", type="primary")
            if go:
                missing = [k for k, v in (("leaver", leaver), ("successor", successor), ("manager", manager)) if not v.strip()]
                if missing or not ws:
                    st.error("Fill in " + ", ".join(missing + ([] if ws else ["at least one workstream"])) + ".")
                else:
                    fetch.write_context(d, team=team, company=company, leaver=leaver.strip(),
                                        successor=successor.strip(), manager=manager.strip(),
                                        last_day=last_day.isoformat(), workstreams=ws)
                    with st.spinner("Parsing artifacts, building the work graph, checking coverage…"):
                        h.setup(d)
                    st.session_state.pop("chat", None)
                    st.session_state.pop("fetched", None)
                    st.rerun()

    if ready:
        s = h.state
        st.divider()
        st.markdown(f"**Current handover:** {s['context'].get('team', '')} · {s['context'].get('company', '')}")
        c1, c2, c3, c4, c5 = st.columns(5)
        c1.metric("Citable units", len(h.chunks))
        c2.metric("Gaps found", len(s["gaps"]))
        c3.metric("Interview", f"{len(s['plan']) * 3} min")
        c4.metric("Overflow → open gaps", len(s["overflow"]))
        c5.metric("Secrets redacted", s["redactions"])

        st.subheader("Gaps, ranked by risk")
        if not s["gaps"]:
            st.write("No unexplained logic found by the current rules.")
        for g in s["gaps"]:
            tag = "in interview" if g["gap_id"] in s["plan"] else "overflow"
            with st.expander(f"{g['gap_id']} · `{g['citation']}` · score {g['score']} · {tag}"):
                st.code(g["snippet"], language="sql" if g["artifact"].endswith(".sql") else "python")
                st.markdown(f"**Question:** {g['question']}")
                for line in g.get("context", []):
                    st.markdown(f"- {line}")
                for i, q in enumerate(g.get("subquestions", []), 1):
                    st.markdown(f"{i}. {q}")
                st.caption(f"Why flagged: {g['why_flagged']}")

        expl = s.get("explained", [])
        if expl:
            with st.expander(f"Checked and already explained ({len(expl)}): not asked in the interview"):
                st.dataframe([{"line": x["citation"], "code": x["snippet"], "explained by": x["explained_by"]}
                              for x in expl], width="stretch")

        st.subheader("Skipped files")
        if s["skipped"]:
            reasons = Counter(x["reason"].split(":")[0] for x in s["skipped"])
            st.table([{"reason": r, "files": n} for r, n in reasons.most_common()])
            with st.expander(f"All {len(s['skipped'])} skipped files"):
                st.dataframe([{"file": x["path"], "reason": x["reason"]} for x in s["skipped"]], width="stretch")
        else:
            st.write("None.")
    elif source == "Demo team":
        st.info("No handover yet. Run ingest to start.")

# --------------------------------------------------------------------------- Interview
elif page == "Interview":
    st.header("2 · Gap interview (leaver)")
    if not ready:
        st.info("Run Setup first.")
        st.stop()
    s = h.state
    plan = s["plan"]
    answers = s["answers"]
    done = [g for g in plan if answers.get(g, {}).get("status") in ("complete", "partial", "skipped")]
    st.progress(len(done) / max(1, len(plan)), text=f"{len(done)} of {len(plan)} questions · "
                f"~{(len(plan) - len(done)) * 3} min left (budget 45 min)")

    pending = [g for g in plan if g not in done]
    if not pending:
        st.success("Interview complete. Go to Package & sign-off.")
    else:
        gid = pending[0]
        g = h.gap(gid)
        st.subheader(f"{gid} · `{g['citation']}`")
        nb = g["lines"].startswith("cell")
        step, start = (1, 1) if nb else (10, 6)
        rkey = f"radius-{gid}"
        radius = st.session_state.get(rkey, start)
        text, lang, total = code_window(s["corpus"], g["citation"], radius)
        st.code(text or g["snippet"], language=lang, line_numbers=False)
        unit = "cell" if nb else "lines"
        c1, c2, c3, c4 = st.columns([1.3, 1.3, 1.2, 4])
        whole = radius is None
        if c1.button(f"Show more (+{step} {unit if not nb else 'cell'} each side)", key=f"more-{gid}",
                     disabled=whole or (total and radius * 2 >= total)):
            st.session_state[rkey] = (radius or start) + step
            st.rerun()
        if c2.button("Show less", key=f"less-{gid}", disabled=not whole and radius <= start):
            st.session_state[rkey] = start
            st.rerun()
        if c3.button("Whole file" if not nb else "Whole notebook", key=f"all-{gid}", disabled=whole):
            st.session_state[rkey] = None
            st.rerun()
        c4.caption(f"Showing {'the whole file' if whole else f'{radius} {unit} each side'} · "
                   f"{total} {'cells' if nb else 'lines'} in `{g['artifact'].split('/')[-1]}` · ▶ marks the flagged line")
        others = related_citations(g)
        if others:
            with st.expander(f"Other places this value appears ({len(others)})"):
                for cite in others:
                    t, l, _ = code_window(s["corpus"], cite, 1 if cite.rsplit(":", 1)[1].startswith("cell") else 4)
                    st.markdown(f"`{cite}`")
                    st.code(t or "(file not found)", language=l)
        st.markdown(f"### {g['question']}")
        if g.get("context"):
            with st.container(border=True):
                st.markdown("\n".join(f"- {line}" for line in g["context"]))
        subs = g.get("subquestions", [])
        if subs:
            st.markdown("**Please cover:**\n" + "\n".join(f"{i}. {q}" for i, q in enumerate(subs, 1)))
        follow = answers.get(gid, {}).get("status") == "follow_up"
        if follow:
            st.warning("That answer is a bit thin for your successor. Could you add more on: "
                       + (" / ".join(subs[:2]) if subs else "what would break, and who asked for it?"))
        with st.form(key=f"ans-{gid}-{len(answers.get(gid, {}).get('attempts', []))}", clear_on_submit=True):
            text = st.text_area("Your answer", height=120)
            c1, c2 = st.columns([1, 5])
            submitted = c1.form_submit_button("Submit", type="primary")
            skipped = c2.form_submit_button("I don't know — leave as open gap")
        if submitted and text.strip():
            h.record_answer(gid, text)
            st.rerun()
        if skipped:
            h.skip(gid)
            st.rerun()

    if done:
        st.divider()
        st.subheader("Answered")
        for gid in done:
            a = answers[gid]
            st.markdown(f"- **{gid}** ({a['status']}) {a['answer']}")

# --------------------------------------------------------------------------- Package
elif page == "Package & sign-off":
    st.header("3 · Handover package")
    if not ready:
        st.info("Run Setup first.")
        st.stop()
    s = h.state
    pkg = h.package()
    ctx = s["context"]

    if h.handed_over():
        st.success(f"Handed over. Leaver reviewed; {ctx['manager']} approved every section.")
    else:
        approved = sum(1 for k in pkg if s["review"].get(k, {}).get("status") == "approved")
        st.info(f"Not handed over yet: leaver review {'✅' if s.get('leaver_reviewed') else '⬜'} · "
                f"manager approval {approved}/{len(pkg)} sections (R-HUM-01).")

    lr = st.checkbox(f"{ctx['leaver']}: I have checked these facts", value=s.get("leaver_reviewed", False))
    if lr != s.get("leaver_reviewed", False):
        s["leaver_reviewed"] = lr
        h.save()
        st.rerun()

    md_all = "\n\n".join(pkg.values())
    st.download_button("Download package (Markdown)", md_all, file_name="handover_package.md")

    for key, md in pkg.items():
        rev = s["review"].get(key, {})
        badge = {"approved": "✅", "rejected": "❌"}.get(rev.get("status"), "⬜")
        with st.expander(f"{badge} {key}", expanded=rev.get("status") != "approved"):
            st.markdown(md)
            if rev.get("notes"):
                st.caption(f"Reviewer notes: {rev['notes']}")
            notes = st.text_input("Notes (required to reject)", key=f"notes-{key}")
            c1, c2, _ = st.columns([1, 1, 4])
            if c1.button("Approve", key=f"ok-{key}"):
                h.review(key, "approved", ctx["manager"], notes)
                st.rerun()
            if c2.button("Reject", key=f"no-{key}", disabled=not notes):
                h.review(key, "rejected", ctx["manager"], notes)
                st.rerun()

# --------------------------------------------------------------------------- Ask Relay
elif page == "Ask Relay":
    st.header("4 · Ask Relay (successor)")
    if not ready:
        st.info("Run Setup first.")
        st.stop()
    st.caption("Answers come only from the vault and cite their sources. "
               "If nothing relevant is found, Relay says so and routes the question to an owner.")
    if "chat" not in st.session_state:
        st.session_state.chat = []
    for turn in st.session_state.chat:
        with st.chat_message(turn["role"]):
            st.markdown(turn["md"], unsafe_allow_html=True)

    q = st.chat_input("Ask about any pipeline, report or number the leaver owned")
    if q:
        st.session_state.chat.append({"role": "user", "md": q})
        ans = h.qa().ask(q)
        if ans.escalated:
            rec = h.escalate(ans.q_id, q)
            md = (f"**I don't know.** Nothing in the vault answers this, so I haven't guessed.  \n"
                  f"Escalated as `{ans.q_id}` to the **{rec['routed_to']}**. Their answer will be added to the vault.")
        else:
            conf = {"high": "🟢 high", "medium": "🟡 medium", "low": "🔴 low"}.get(ans.confidence, "")
            md = f"{ans.answer}\n\n**Confidence:** {conf}  \n**Sources:** " + " · ".join(f"`{x}`" for x in ans.sources)
            for src in ans.sources:
                view = source_view(src, h.chunks)
                if view:
                    md += f"\n\n<details><summary>{src}</summary>\n\n```\n{view}\n```\n</details>"
        st.session_state.chat.append({"role": "assistant", "md": md})
        st.rerun()

# --------------------------------------------------------------------------- Escalations
elif page == "Escalations":
    st.header("5 · Escalations and log")
    if not ready:
        st.info("Run Setup first.")
        st.stop()
    esc = h.state.get("escalations", [])
    open_ = [e for e in esc if e["status"] == "open"]
    st.subheader(f"Open ({len(open_)})")
    for e in open_:
        with st.form(key=f"esc-{e['q_id']}"):
            st.markdown(f"**{e['q_id']}** → {e['routed_to']}: {e['question']}")
            a = st.text_area("Answer (added to the vault as a citable source)")
            if st.form_submit_button("Answer") and a.strip():
                h.answer_escalation(e["q_id"], a)
                st.rerun()
    answered = [e for e in esc if e["status"] == "answered"]
    if answered:
        st.subheader(f"Answered ({len(answered)})")
        for e in answered:
            st.markdown(f"- **{e['q_id']}** {e['question']} → {e['answer']}")

    log = OUT / "qa_log.jsonl"
    if log.exists():
        rows = [json.loads(l) for l in log.read_text().splitlines()]
        st.subheader("Q&A log")
        n = len(rows)
        esc_rate = sum(r["outcome"] == "escalated" for r in rows) / max(1, n)
        c1, c2, c3 = st.columns(3)
        c1.metric("Questions", n)
        c2.metric("Escalation rate", f"{esc_rate:.0%}")
        c3.metric("Median latency", f"{sorted(r['latency_ms'] for r in rows)[n // 2]} ms" if n else "–")
        st.dataframe([{k: r[k] for k in ("q_id", "question", "outcome", "confidence", "latency_ms")} for r in rows],
                     width="stretch")
