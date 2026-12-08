/* Relay website. Relay's Python (relay/web.py) runs in the browser via Pyodide; this file is the UI. */
"use strict";

const S = {
  py: null, web: null, state: { ready: false }, teams: [],
  setup: { source: "demo", team: null, length: "demo", imported: null, ghStatus: "", ghBusy: false, form: null },
  radius: {}, chat: [], busy: false,
};
try { S.chat = JSON.parse(sessionStorage.getItem("relay-chat") || "[]"); } catch { S.chat = []; }

// ---------------------------------------------------------------- helpers
const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const md = (s) => DOMPurify.sanitize(marked.parse(s || ""));
const mdi = (s) => DOMPurify.sanitize(marked.parseInline(s || ""));
const tick = () => new Promise((r) => setTimeout(r, 20));
const fname = (p) => String(p).split("/").pop();

function call(name, ...args) {
  const r = S.web[name](...args);
  if (typeof r === "string" && (r[0] === "{" || r[0] === "[")) return JSON.parse(r);
  return r;
}
function persist() { return new Promise((res) => S.py.FS.syncfs(false, () => res())); }
async function act(fn) {           // run a Python call that changes state, save to IndexedDB, refresh
  S.busy = true;
  await tick();
  try { const r = fn(); await persist(); refresh(); return r; }
  catch (e) { console.error(e); toast("Something went wrong: " + String(e.message || e).split("\n").slice(-2).join(" ")); }
  finally { S.busy = false; }
}
function refresh() { S.state = call("state"); S.teams = call("teams"); renderChrome(); }
function toast(msg) {
  const t = $("#toast"); t.textContent = msg; t.classList.add("show");
  clearTimeout(toast.t); toast.t = setTimeout(() => t.classList.remove("show"), 2600);
}
function highlight(text, lang) {
  try { return hljs.highlight(text, { language: lang, ignoreIllegals: true }).value; } catch { return esc(text); }
}
function saveChat() { try { sessionStorage.setItem("relay-chat", JSON.stringify(S.chat.slice(-60))); } catch {} }

// ---------------------------------------------------------------- boot
async function boot() {
  const status = (t) => { const el = $("#boot-status"); if (el) el.textContent = t; };
  try {
    status("Loading Python (first visit takes a few seconds)…");
    const base = new URL(".", location.href).href;
    const py = await loadPyodide({ indexURL: base + "vendor/pyodide/" });
    const man = await (await fetch("manifest.json")).json();
    status("Loading libraries…");
    await py.loadPackage(man.packages);
    await py.loadPackage(man.wheels.map((w) => base + "vendor/wheels/" + w));
    status("Loading Relay's rules…");
    const buf = await (await fetch("app.zip", { cache: "no-cache" })).arrayBuffer();
    py.unpackArchive(buf, "zip", { extractDir: "/app" });
    py.FS.mkdirTree("/data");
    py.FS.mount(py.FS.filesystems.IDBFS, {}, "/data");
    await new Promise((r) => py.FS.syncfs(true, r));
    py.runPython("import sys; sys.path.insert(0, '/app')");
    S.py = py;
    S.web = py.pyimport("relay.web");
    call("init", "/app", "/data");
    refresh();
    if (S.state.ready) S.setup.length = S.state.mode === "demo" ? "demo" : "full";
    window.addEventListener("hashchange", route);
    route();
  } catch (e) {
    console.error(e);
    status("Relay couldn't start: " + (e.message || e) + ". Try reloading the page.");
  }
}

// ---------------------------------------------------------------- chrome (top bar)
const STEPS = [
  ["setup", "Setup"], ["interview", "Interview"], ["package", "Package"], ["ask", "Ask Relay"], ["escalations", "Escalations"],
];
function currentRoute() { const r = location.hash.replace("#", ""); return STEPS.some(([k]) => k === r) ? r : "setup"; }
function renderChrome() {
  const st = S.state, r = currentRoute();
  const left = st.ready ? st.plan.length - st.done.length : 0;
  const openEsc = st.ready ? st.escalations.filter((e) => e.status === "open").length : 0;
  const done = { setup: st.ready, interview: st.ready && st.plan.length && !left, package: st.ready && st.handed_over };
  const count = { interview: st.ready && left ? `${left} left` : "", escalations: openEsc ? String(openEsc) : "" };
  $("#steps").innerHTML = STEPS.map(([k, label], i) => `
    <a class="step ${k === r ? "active" : ""} ${done[k] ? "done" : ""}" href="#${k}">
      <span class="num">${done[k] && k !== r ? "✓" : "0" + (i + 1)}</span><span class="label">${label}</span>
      ${count[k] ? `<span class="count">${count[k]}</span>` : ""}
    </a>`).join("");
  $("#who").title = st.ready ? `${st.context.company} · ${st.context.leaver} → ${st.context.successor} · leaves ${st.context.last_day}` : "";
  $("#who").innerHTML = st.ready
    ? `<b>${esc(st.context.company.replace(/\s*\(.*\)$/, ""))}</b><span>${esc(st.context.leaver)} → ${esc(st.context.successor)} · leaves ${esc(st.context.last_day)}</span>`
    : "";
}
function route() {
  renderChrome();
  const r = currentRoute();
  const view = $("#view");
  view.classList.remove("fade-in"); void view.offsetWidth; view.classList.add("fade-in");
  ({ setup: renderSetup, interview: renderInterview, package: renderPackage, ask: renderAsk, escalations: renderEscalations })[r]();
  window.scrollTo({ top: 0 });
}
function hero(eyebrow, title, sub) {
  setTimeout(wireDecides);
  const m = /^Step (\d+) · (.*)$/.exec(eyebrow);
  const eb = m ? `<span class="n">0${m[1]}</span>${m[2]}` : eyebrow;
  return `<div class="hero"><div class="eyebrow">${eb}</div><h1>${title}</h1><p>${sub}</p></div>` + decidesHtml(currentRoute());
}
function needSetup() {
  return `<div class="card empty"><div class="big">No handover yet</div><p>Pick a team on the Setup step first.</p>
    <a class="btn primary" href="#setup">Go to Setup</a></div>`;
}

// ---------------------------------------------------------------- who decides
// Relay has no AI model. Every decision is made by a fixed rule or by a person; each step says which.
const DECIDES = {
  setup: [
    ["person", "Whose work is handed over", "Whose work", "The manager picks the repo or folder and names the leaver, successor and workstreams."],
    ["rule", "Which files are read", "Files read", "Only .py, .sql and .ipynb, plus tickets/ and slack/. Every other file is listed under Skipped files with the reason."],
    ["rule", "Whether a line is a business decision", "Is it a decision?", "Patterns: a hard-coded filter, threshold, constant, default or setting compared against a literal value."],
    ["rule", "Whether it is already explained", "Already explained?", "A nearby comment, docstring, markdown cell or linked ticket must give a reason (\u201cbecause\u201d, an owner, a ticket), not just restate the code."],
    ["rule", "How risky it is", "Risk", "A weight per kind of decision plus how many tables and jobs depend on it downstream."],
    ["rule", "Which ones the leaver is asked", "What to ask", "Highest risk first, about 3 minutes each, up to 45 minutes (demo mode: the top 3)."],
  ],
  interview: [
    ["rule", "How the question is worded", "Question wording", "A template per kind of decision, filled in with the file, line and value."],
    ["person", "The actual reason", "The reason", "Only the leaver knows it. Relay never guesses a reason."],
    ["rule", "Whether the answer is good enough", "Good enough?", "Relay asks once more if the answer dodges (\u201cnot sure\u201d), is under 3 words, or is under 8 words without a reason, owner, ticket or number."],
    ["person", "Leaving it open", "Leave it open", "The leaver can say \u201cI don't know\u201d; it goes to the package as an open gap."],
  ],
  package: [
    ["rule", "What each section says", "Section text", "Filled from cited code lines and the leaver's own words. Nothing is reworded or generated."],
    ["person", "Whether the facts are right", "Facts right?", "The leaver checks them."],
    ["person", "Whether it ships", "Ship it?", "The manager approves each section, or rejects it with a note."],
  ],
  ask: [
    ["rule", "Which source answers", "Which source", "Keyword search (BM25) over the code, tickets and interview answers. A source must contain at least 40% of the question's words."],
    ["rule", "What the answer says", "Answer text", "The leaver's interview answer word for word, or a quote of the matching code line. Never a paraphrase."],
    ["rule", "The confidence label", "Confidence", "High: the leaver's answer plus a second source. Medium: the leaver's answer. Low: only a code quote."],
    ["rule", "When to say \u201cI don't know\u201d", "\u201cI don't know\u201d", "No source clears the 40% bar, so Relay escalates instead of guessing."],
  ],
  escalations: [
    ["rule", "Who gets the question", "Who gets it", "The leaver until their last day, then the manager."],
    ["person", "The answer", "The answer", "Written by that person. From then on it is a citable source like any other."],
  ],
};
function decidesHtml(step) {
  const rows = DECIDES[step];
  return `<details class="decides" ${S.decidesOpen ? "open" : ""}>
    <summary><span class="d-label">Who decides</span>
      <span class="d-chips">${rows.map(([who, what, short]) => `<span class="d-chip ${who}" title="${esc(what)}">${short}</span>`).join("")}</span>
      <span class="d-legend"><i class="dot rule"></i>Rule <i class="dot person"></i>Person <span class="nomodel">No AI model</span></span>
      <span class="d-more">Details</span></summary>
    <table>${rows.map(([who, what, , how]) => `<tr><td><span class="who-tag ${who}">${who === "rule" ? "Rule" : "Person"}</span></td>
      <td><b>${what}</b><div class="muted small">${how}</div></td></tr>`).join("")}</table></details>`;
}
function wireDecides() {
  const d = $(".decides");
  if (d) d.ontoggle = () => { S.decidesOpen = d.open; };
}

// ---------------------------------------------------------------- code view
function codeHtml(v) {
  if (!v.blocks.length) return `<div class="code"><div class="cellhead">File not found</div></div>`;
  if (v.unit === "cells") {
    return `<div class="code">${v.blocks.map((b) => `
      <div class="cell ${b.mark ? "mark" : ""} ${b.type !== "code" ? "md" : ""}">
        <div class="cellhead">${b.mark ? "▶ " : ""}cell ${b.cell} · ${esc(b.type)}</div>
        <pre>${b.type === "code" ? highlight(b.text, "python") : esc(b.text)}</pre>
      </div>`).join("")}</div>`;
  }
  return rowsHtml(v.blocks[0].rows, v.lang);
}
function rowsHtml(rows, lang) {
  return `<div class="code"><table>${rows.map((r) => `
    <tr class="${r.mark ? "mark" : ""}"><td class="n">${r.n}</td><td>${highlight(r.text, lang)}</td></tr>`).join("")}</table></div>`;
}

// ---------------------------------------------------------------- setup
function renderSetup() {
  const st = S.state, su = S.setup;
  if (!su.team) su.team = st.ready ? st.context && S.teams.find((t) => t.company === st.context.company)?.path : null;
  if (!su.team && S.teams.length) su.team = S.teams[0].path;
  const v = $("#view");
  v.innerHTML = hero("Step 1 · Setup", "Find what nobody wrote down",
    "Relay reads the leaver's SQL, Python and notebooks, checks every hard-coded decision against comments, docstrings and tickets, and lists the ones nobody explained.") + `
    <ol class="flow">
      <li><b>Code in</b><span>SQL, Python, notebooks, tickets</span></li>
      <li><b>Unexplained decisions</b><span>found and ranked by rules</span></li>
      <li><b>Short interview</b><span>the leaver explains only those</span></li>
      <li><b>Cited answers</b><span>for the successor, or \u201cI don't know\u201d</span></li>
    </ol>
    <div class="card">
      <h2>Where is the leaver's work?</h2>
      <div class="seg" id="src">${[["demo", "Demo team"], ["paste", "Type or paste code"], ["github", "GitHub link"], ["zip", "Upload a .zip"]]
        .map(([k, l]) => `<button data-k="${k}" class="${su.source === k ? "on" : ""}">${l}</button>`).join("")}</div>
      <div id="src-body" style="margin-top:16px"></div>
    </div>
    <div class="card">
      <h2>Interview length</h2>
      <div class="row">
        <div class="seg" id="len">
          <button data-k="demo" class="${su.length === "demo" ? "on" : ""}">Demo · 2 min (top 3)</button>
          <button data-k="full" class="${su.length === "full" ? "on" : ""}">Full · up to 45 min</button>
        </div>
        <span class="muted small">${su.length === "demo" ? "Asks only the three riskiest decisions; everything else goes to the package as open gaps."
          : "Fills a 45-minute interview with the riskiest decisions, about 3 minutes each."}</span>
      </div>
    </div>
    <div class="row" style="margin: 6px 0 26px">
      <button class="btn primary big" id="go" ${su.team && (su.source === "demo" || (su.source === "paste" ? su.pasteSaved === su.team : su.imported?.saved)) ? "" : "disabled"}>Find the unexplained decisions</button>
      <span class="muted small" id="go-note"></span>
    </div>
    <div id="results"></div>`;
  $$("#src button").forEach((b) => b.onclick = () => { su.source = b.dataset.k; renderSetup(); });
  $$("#len button").forEach((b) => b.onclick = () => { su.length = b.dataset.k; renderSetup(); });
  renderSource();
  $("#go").onclick = runSetup;
  renderResults();
}

function renderSource() {
  const su = S.setup, body = $("#src-body");
  if (su.source === "demo") {
    const teams = S.teams;
    body.innerHTML = `<div class="grid teams">${teams.map((t) => `
      <button class="team ${su.team === t.path ? "on" : ""}" data-p="${esc(t.path)}">
        <div class="co">${esc(t.company)}${t.kind === "imported" ? '<span class="tag">imported</span>' : ""}</div>
        <div class="tm">${esc(t.team)}</div>
        <div class="pp"><span>${esc(t.leaver)} → ${esc(t.successor)}</span> <span>· leaves ${esc(t.last_day)}</span></div>
      </button>`).join("")}</div>`;
    $$(".team", body).forEach((b) => b.onclick = () => { su.team = b.dataset.p; renderSetup(); });
    return;
  }
  if (su.source === "paste") return renderPaste(body);
  if (su.imported && !su.imported.error) return renderImportForm(body);
  if (su.source === "github") {
    body.innerHTML = `
      <div class="row">
        <input type="url" id="gh" placeholder="https://github.com/owner/repo  or  …/tree/main/folder" style="flex:1; min-width:240px" value="${esc(su.ghUrl || "")}">
        <button class="btn primary" id="ghgo" ${su.ghBusy ? "disabled" : ""}>${su.ghBusy ? '<span class="spinner"></span> Fetching' : "Fetch repo"}</button>
      </div>
      <p class="muted small" id="ghs">${esc(su.ghStatus || "Public repos only. Relay downloads just the .py, .sql and .ipynb files (plus tickets/ and slack/).")}</p>`;
    $("#ghgo").onclick = () => fetchGithub($("#gh").value.trim());
    $("#gh").onkeydown = (e) => { if (e.key === "Enter") fetchGithub(e.target.value.trim()); };
  } else {
    body.innerHTML = `<label class="drop" id="drop"><input type="file" accept=".zip" id="zipf" hidden>
      <b>Drop a .zip of the repo here</b><br><span class="small">or click to choose a file</span></label>
      <p class="muted small" id="zips">${esc(su.zipStatus || "")}</p>`;
    const drop = $("#drop");
    const take = (f) => f && uploadZip(f);
    $("#zipf").onchange = (e) => take(e.target.files[0]);
    drop.ondragover = (e) => { e.preventDefault(); drop.classList.add("over"); };
    drop.ondragleave = () => drop.classList.remove("over");
    drop.ondrop = (e) => { e.preventDefault(); drop.classList.remove("over"); take(e.dataTransfer.files[0]); };
  }
}

const SAMPLES = [["churn_scoring.py", "Churn scoring (Python)"], ["weekly_revenue.sql", "Weekly revenue (SQL)"],
  ["inventory_reorder.py", "Inventory reorder (Python)"]];
function renderPaste(body) {
  const su = S.setup;
  if (!su.paste) su.paste = [{ name: "analysis.py", text: "" }];
  const ready = su.pasteSaved && su.team === su.pasteSaved;
  body.innerHTML = `
    <div class="row small"><span class="muted">Start from a sample and change it, or write your own:</span>
      ${SAMPLES.map(([f, l]) => `<button class="btn small" data-sample="${f}">${l}</button>`).join("")}</div>
    ${su.paste.map((f, i) => `<div class="paste">
      <div class="row"><input type="text" class="mono" data-pn="${i}" value="${esc(f.name)}" placeholder="file name, e.g. churn.py" style="flex:1; min-width:180px">
        ${su.paste.length > 1 ? `<button class="btn ghost small" data-drop="${i}">Remove file</button>` : ""}</div>
      <textarea class="mono" data-pt="${i}" spellcheck="false" placeholder="Paste or type Python, SQL or notebook JSON here">${esc(f.text)}</textarea>
    </div>`).join("")}
    <div class="row" style="margin-top:10px">
      <button class="btn" id="addf">+ Add another file</button><span class="spacer"></span>
      ${ready ? '<span class="pill ok">saved ✓</span>' : ""}
      <button class="btn primary" id="usepaste">${ready ? "Save changes" : "Use this code"}</button></div>
    ${su.pasteStatus ? `<div class="callout ${su.pasteCant ? "bad" : "warn"}">${mdi(su.pasteStatus)}</div>`
      : '<p class="muted small">Relay reads .py, .sql and .ipynb files. The file name\'s ending tells it which.</p>'}`;
  const dirty = () => { if (su.pasteSaved) { su.pasteSaved = null; su.team = null; const g = $("#go"); if (g) g.disabled = true; } };
  $$("[data-pn]", body).forEach((i) => i.oninput = () => { su.paste[+i.dataset.pn].name = i.value; dirty(); });
  $$("[data-pt]", body).forEach((t) => t.oninput = () => { su.paste[+t.dataset.pt].text = t.value; dirty(); });
  $$("[data-drop]", body).forEach((b) => b.onclick = () => { su.paste.splice(+b.dataset.drop, 1); dirty(); renderSetup(); });
  $("#addf").onclick = () => { su.paste.push({ name: "", text: "" }); renderSource(); };
  $$("[data-sample]", body).forEach((b) => b.onclick = async () => {
    const f = b.dataset.sample, text = await (await fetch("samples/" + f, { cache: "no-cache" })).text();
    const blank = su.paste.findIndex((x) => !x.text.trim());
    if (blank >= 0) su.paste[blank] = { name: f, text }; else su.paste.push({ name: f, text });
    su.pasteStatus = ""; dirty(); renderSetup();
  });
  $("#usepaste").onclick = async () => {
    const info = await act(() => call("import_paste", "pasted_code", JSON.stringify(su.paste)));
    if (!info || info.error) {
      su.pasteStatus = info ? info.error : "Couldn't read that."; su.pasteCant = !!info?.cant_help; renderSetup(); return;
    }
    su.pasteStatus = "";
    const form = { team: "Data science team", company: "Live input", leaver: "The leaver", successor: "The successor",
      manager: "The manager", last_day: new Date(Date.now() + 14 * 864e5).toISOString().slice(0, 10), workstreams: info.workstreams.slice(0, 5) };
    await act(() => call("save_context", info.path, JSON.stringify(form)));
    su.team = su.pasteSaved = info.path; renderSetup();
    toast("Code saved. Now click “Find the unexplained decisions”.");
  };
}

function renderImportForm(body) {
  const su = S.setup, info = su.imported;
  const f = su.form || (su.form = { team: "Data science team", company: info.name.replace(/__/g, " / "), leaver: "", successor: "",
    manager: "", last_day: new Date(Date.now() + 14 * 864e5).toISOString().slice(0, 10), workstreams: info.workstreams.slice(0, 5) });
  body.innerHTML = `
    <div class="callout ok">Got <b>${esc(info.name)}</b>: ${info.counts[".py"]} Python, ${info.counts[".ipynb"]} notebooks, ${info.counts[".sql"]} SQL files.
      <button class="btn ghost small" id="another">Use a different repo</button></div>
    <h3 style="margin:14px 0 10px">Who is handing over what?</h3>
    <div class="form-grid">
      ${[["team", "Team"], ["company", "Company / project"], ["leaver", "Leaver"], ["successor", "Successor"], ["manager", "Manager"]]
        .map(([k, l]) => `<label class="field">${l}<input type="text" data-f="${k}" value="${esc(f[k])}"></label>`).join("")}
      <label class="field">Leaver's last day<input type="date" data-f="last_day" value="${esc(f.last_day)}"></label>
    </div>
    <h3 style="margin:16px 0 8px">Workstreams <span class="muted small">(folders the leaver owns; one runbook each)</span></h3>
    <div class="chips">${info.workstreams.map((w) => `<button class="chip-toggle ${f.workstreams.includes(w) ? "on" : ""}" data-w="${esc(w)}">${esc(w === "." ? "whole repo" : w)}</button>`).join("")}</div>
    <div class="row" style="margin-top:16px"><button class="btn primary" id="savef">${info.saved ? "Saved ✓ Update" : "Save details"}</button>
      <span class="muted small" id="fmsg"></span></div>`;
  $$("[data-f]", body).forEach((i) => i.oninput = () => { f[i.dataset.f] = i.value; });
  $$("[data-w]", body).forEach((b) => b.onclick = () => {
    const w = b.dataset.w; f.workstreams = f.workstreams.includes(w) ? f.workstreams.filter((x) => x !== w) : [...f.workstreams, w];
    b.classList.toggle("on");
  });
  $("#another").onclick = () => { su.imported = null; su.form = null; renderSetup(); };
  $("#savef").onclick = async () => {
    const missing = ["leaver", "successor", "manager"].filter((k) => !f[k].trim());
    if (missing.length || !f.workstreams.length) {
      $("#fmsg").textContent = "Fill in " + [...missing, ...(f.workstreams.length ? [] : ["at least one workstream"])].join(", ") + ".";
      return;
    }
    await act(() => call("save_context", info.path, JSON.stringify(f)));
    info.saved = true; su.team = info.path; renderSetup();
    toast("Saved. Now click “Find the unexplained decisions”.");
  };
}

async function uploadZip(file) {
  const su = S.setup;
  su.zipStatus = "Unpacking…"; renderSource();
  const buf = new Uint8Array(await file.arrayBuffer());
  S.py.FS.writeFile("/tmp/upload.zip", buf);
  const info = await act(() => call("import_zip_file", "/tmp/upload.zip", file.name));
  if (!info || info.error) { su.zipStatus = info ? info.error : "Couldn't read that file."; su.imported = null; }
  else { su.imported = info; su.form = null; su.zipStatus = ""; }
  renderSetup();
}

const GH = /^https?:\/\/(?:www\.)?github\.com\/([\w.-]+)\/([\w.-]+?)(?:\.git)?(?:\/tree\/([^/]+)(?:\/(.+?))?)?\/?$/;
const NOISE = new Set(["node_modules", "venv", "env", "site-packages", "__pycache__", "build", "dist", "target", "dbt_packages", "dbt_modules", "logs"]);
async function fetchGithub(url) {
  const su = S.setup;
  su.ghUrl = url;
  const m = GH.exec(url || "");
  const say = (t) => { su.ghStatus = t; const el = $("#ghs"); if (el) el.textContent = t; };
  if (!m) { say("That doesn't look like a GitHub repo link, e.g. https://github.com/owner/repo"); return; }
  const [, owner, repo, refIn, subIn] = m;
  const sub = (subIn || "").replace(/\/$/, "");
  su.ghBusy = true; renderSource();
  try {
    say("Looking up the repo…");
    let ref = refIn;
    if (!ref) {
      const r = await fetch(`https://api.github.com/repos/${owner}/${repo}`);
      if (r.status === 404) throw new Error("GitHub says not found. The repo may be private; only public repos work.");
      if (!r.ok) throw new Error(`GitHub answered ${r.status}${r.status === 403 ? " (rate limit: try again in a few minutes)" : ""}.`);
      ref = (await r.json()).default_branch;
    }
    const t = await fetch(`https://api.github.com/repos/${owner}/${repo}/git/trees/${encodeURIComponent(ref)}?recursive=1`);
    if (!t.ok) throw new Error(`Couldn't list the repo's files (GitHub answered ${t.status}).`);
    const tree = (await t.json()).tree.filter((x) => x.type === "blob");
    const take = [], skip = [];
    for (const x of tree) {
      if (sub && !x.path.startsWith(sub + "/")) continue;
      const rel = sub ? x.path.slice(sub.length + 1) : x.path;
      const parts = rel.split("/");
      if (parts.some((p) => p.startsWith(".") || NOISE.has(p))) continue;
      const ext = rel.includes(".") ? rel.slice(rel.lastIndexOf(".")) : "";
      const ok = [".py", ".sql", ".ipynb"].includes(ext) ||
        (parts[0] === "tickets" && [".csv", ".json"].includes(ext)) || (parts[0] === "slack" && ext === ".json");
      (ok ? take : skip).push({ rel, path: x.path, size: x.size || 0 });
    }
    if (!take.length) throw new Error("No Python, SQL or notebook files found, so there is nothing for Relay to analyze.");
    if (take.length > 600) throw new Error(`${take.length} code files is more than one person's handover. Link to the folder the leaver owns instead.`);
    const files = {};
    let n = 0;
    const queue = [...take];
    const worker = async () => {
      while (queue.length) {
        const x = queue.shift();
        const r = await fetch(`https://raw.githubusercontent.com/${owner}/${repo}/${ref}/${x.path.split("/").map(encodeURIComponent).join("/")}`);
        if (r.ok) files[x.rel] = await r.text();
        say(`Downloading ${++n} of ${take.length} files…`);
      }
    };
    await Promise.all(Array.from({ length: 8 }, worker));
    say("Reading the files…");
    const name = `${owner}__${repo}${sub ? "__" + sub.replace(/\//g, "_") : ""}`;
    const info = await act(() => call("import_files", name, JSON.stringify(files), JSON.stringify(skip.slice(0, 3000).map((x) => x.rel))));
    if (info.error) throw new Error(info.error);
    su.imported = info; su.form = null; su.ghStatus = "";
  } catch (e) {
    say(String(e.message || e));
  } finally {
    su.ghBusy = false; renderSetup();
  }
}

async function runSetup() {
  const su = S.setup, btn = $("#go");
  btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> Reading the code…';
  const st = await act(() => call("setup", su.team, su.length === "demo"));
  S.chat = []; saveChat(); S.radius = {};
  if (st) toast(st.cant_help ? "Relay can't help with this input" : `${st.metrics.gaps} unexplained decisions found · ${st.metrics.plan} go to the interview`);
  renderSetup();
  $("#results")?.scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderResults() {
  const st = S.state, el = $("#results");
  if (!st.ready || !el) return;
  const m = st.metrics, demo = st.mode === "demo";
  if (st.cant_help) {
    el.innerHTML = `<hr><div class="callout bad"><b>Relay can't help with this input.</b> ${mdi(st.cant_help.replace(/^Relay can't help with this input\. /, ""))}
      <br>There is nothing to interview anyone about, so Relay stops here instead of guessing.</div>
      <div class="card"><details class="plain" open><summary>What Relay did with each file (${st.skipped.total})</summary>
      <table class="list"><tr><th>File</th><th>Reason</th></tr>${st.skipped.files.map((f) => `<tr><td class="mono">${esc(f.path)}</td><td>${esc(f.reason)}</td></tr>`).join("")}</table>
      </details></div>`;
    return;
  }
  el.innerHTML = `
    <hr>
    <div class="row" style="margin-bottom:12px"><h2 style="font-size:1.25rem">${esc(st.context.company)}</h2><span class="muted">${esc(st.context.team)}</span></div>
    <div class="grid metrics" style="margin-bottom:14px">
      <div class="metric"><div class="l">Code units read</div><div class="v">${m.units}</div></div>
      <div class="metric"><div class="l">Already explained</div><div class="v">${m.explained}</div><div class="s">a comment, docstring or ticket says why</div></div>
      <div class="metric accent"><div class="l">Unexplained decisions</div><div class="v">${m.gaps}</div></div>
      <div class="metric"><div class="l">Interview</div><div class="v">${m.plan} <span style="font-size:1rem">questions</span></div><div class="s">${demo ? "~2 min demo" : `~${m.plan * 3} min`}</div></div>
      <div class="metric"><div class="l">Secrets redacted</div><div class="v">${m.redactions}</div></div>
    </div>
    ${m.overflow ? `<p class="muted small">${m.overflow} lower-risk decisions don't fit the interview; they go to the package as open gaps for the successor.</p>` : ""}
    <div class="row" style="margin:6px 0 14px"><a class="btn primary" href="#interview">Start the interview →</a></div>
    <div class="card">
      <h2>Unexplained decisions, ranked by risk</h2>
      ${st.gaps.length ? st.gaps.map(gapHtml).join("") : '<p class="muted">No unexplained logic found by the current rules.</p>'}
    </div>
    ${st.explained.length ? `<div class="card"><details class="plain"><summary>Already explained (${st.explained.length}): not asked in the interview</summary>
      <div class="tablewrap"><table class="list"><tr><th>Line</th><th>Code</th><th>Explained by</th></tr>
      ${st.explained.map((x) => `<tr><td class="mono">${esc(x.citation)}</td><td class="mono">${esc(x.snippet)}</td><td>${esc(x.explained_by)}</td></tr>`).join("")}
      </table></div></details></div>` : ""}
    <div class="card"><details class="plain"><summary>Skipped files (${st.skipped.total})</summary>
      ${st.skipped.total ? `<table class="list"><tr><th>Reason</th><th>Files</th></tr>${st.skipped.reasons.map(([r, n]) => `<tr><td>${esc(r)}</td><td>${n}</td></tr>`).join("")}</table>` : '<p class="muted">None.</p>'}
    </details></div>`;
}
function riskHtml(score) {
  const level = score >= 0.7 ? "high" : score >= 0.5 ? "medium" : "low";
  return `<span class="risk ${level}" title="Risk ${score}: a weight for the kind of decision, plus 0.08 for each table or job that depends on it">
    <span class="bar"><i style="width:${Math.round(score * 100)}%"></i></span>${level} risk</span>`;
}
function gapHtml(g) {
  return `<details class="gap"><summary>
      <span class="pill ${g.in_plan ? "" : "plain"}">${g.gap_id}</span>
      <span class="pill ${g.in_plan ? "warn" : "plain"}">${g.in_plan ? "in interview" : "open gap"}</span>
      <span class="mono muted small">${esc(g.citation)}</span><span class="spacer"></span>
      ${riskHtml(g.score)}
      <div class="gap-q">${mdi(g.question)}</div></summary>
    <div class="body">
      <div class="code"><table><tr class="mark"><td>${highlight(g.snippet, g.artifact.endsWith(".sql") ? "sql" : "python")}</td></tr></table></div>
      <ul class="ctx">${g.context.map((c) => `<li>${mdi(c)}</li>`).join("")}</ul>
      ${g.subquestions.length ? `<b class="small">Good answers cover</b><ol class="ctx">${g.subquestions.map((q) => `<li>${mdi(q)}</li>`).join("")}</ol>` : ""}
    </div></details>`;
}

// ---------------------------------------------------------------- interview
function renderInterview() {
  const st = S.state, v = $("#view");
  const head = hero("Step 2 · Interview the leaver", "Only the questions that matter",
    "Each question points at one line of code. A sentence or two is enough; Relay asks once more if an answer gives no reason.");
  if (!st.ready || st.cant_help) { v.innerHTML = head + needSetup(); return; }
  const demo = st.mode === "demo";
  const pending = st.plan.filter((g) => !st.done.includes(g));
  const pct = Math.round(100 * st.done.length / Math.max(1, st.plan.length));
  let html = head + `
    <div class="row small muted"><b style="color:var(--text)">Question ${Math.min(st.done.length + 1, st.plan.length)} of ${st.plan.length}</b>
      <span>· ${demo ? "2-minute demo" : "45-minute budget"}</span></div>
    <div class="progress"><div style="width:${pct}%"></div></div>`;
  if (!pending.length) {
    html += `<div class="card"><div class="callout ok" style="margin:0 0 12px"><b>Interview complete.</b> ${st.done.length} answers saved.
      ${esc(st.context.successor)} can now ask about them, and they're in the package.</div>
      <a class="btn primary" href="#package">Review the package →</a></div>`;
  } else {
    const g = st.gaps.find((x) => x.gap_id === pending[0]);
    const nb = g.lines.startsWith("cell");
    const start = nb ? (demo ? 0 : 1) : (demo ? 3 : 6), step = nb ? 1 : 10;
    const radius = g.gap_id in S.radius ? S.radius[g.gap_id] : start;
    const view = call("code", g.citation, radius === null ? -1 : radius);
    const whole = radius === null;
    const followUp = st.answers[g.gap_id]?.status === "follow_up";
    html += `<div class="card">
      <div class="row"><span class="pill">${g.gap_id}</span><span class="pill plain">${esc(g.kind)}</span><span class="pill warn">not explained anywhere</span></div>
      <div class="q-headline">${mdi(g.question)}</div>
      <div class="q-cite"><span class="mono">${esc(g.citation)}</span> · the highlighted line</div>
      ${codeHtml(view)}
      <div class="code-bar">
        <button class="btn small" id="more" ${whole || (view.total && radius * 2 + 1 >= view.total) ? "disabled" : ""}>Show more (+${step} ${nb ? "cell" : "lines"})</button>
        <button class="btn small" id="less" ${!whole && radius <= start ? "disabled" : ""}>Show less</button>
        <button class="btn small" id="all" ${whole ? "disabled" : ""}>${nb ? "Whole notebook" : "Whole file"}</button>
        <span class="muted small">${view.total} ${nb ? "cells" : "lines"} in ${esc(fname(g.artifact))}</span>
      </div>
      <details class="plain" style="margin-top:12px" ${demo ? "" : "open"}><summary>What Relay checked, and what to cover</summary>
        <ul class="ctx">${g.context.map((c) => `<li>${mdi(c)}</li>`).join("")}</ul>
        ${g.subquestions.length ? `<b class="small">Good answers cover</b><ol class="ctx">${g.subquestions.map((q) => `<li>${mdi(q)}</li>`).join("")}</ol>` : ""}
        ${g.related.map((c) => `<div class="small muted" style="margin-top:8px">Same value at <span class="mono">${esc(c)}</span></div>`).join("")}
      </details>
      ${followUp ? `<div class="callout warn">Your successor will need a reason. Who decided this, or why?
        ${g.subquestions[0] ? "For example: " + mdi(g.subquestions[0]) : ""}</div>` : ""}
      <hr>
      <label class="field" for="ans">Your answer</label>
      <textarea id="ans" placeholder="One or two sentences: why it's this way, and who decided." style="margin-top:6px"></textarea>
      <div class="row" style="margin-top:10px">
        <button class="btn primary" id="save">Save answer</button>
        <span class="muted small"><span class="kbd">⌘</span> <span class="kbd">Enter</span></span>
        <span class="spacer"></span>
        <button class="btn ghost" id="skip">I don't know: leave it as an open gap</button>
      </div>
    </div>`;
    setTimeout(() => {
      const id = g.gap_id;
      $("#more").onclick = () => { S.radius[id] = (radius ?? start) + step; renderInterview(); };
      $("#less").onclick = () => { S.radius[id] = start; renderInterview(); };
      $("#all").onclick = () => { S.radius[id] = null; renderInterview(); };
      const save = async () => {
        const t = $("#ans").value.trim();
        if (!t) { $("#ans").focus(); return; }
        const r = await act(() => call("answer", id, t));
        if (r && r.status === "follow_up") toast("Relay needs a reason. Try once more.");
        renderInterview();
        $("#ans")?.focus();
      };
      $("#save").onclick = save;
      $("#ans").onkeydown = (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) save(); };
      $("#skip").onclick = async () => { await act(() => call("skip", id)); renderInterview(); };
      $("#ans").focus({ preventScroll: true });
    });
  }
  if (st.done.length) {
    html += `<div class="card"><h2>Answered</h2>${st.done.map((gid) => {
      const a = st.answers[gid];
      const [cls, label] = { complete: ["ok", "saved"], partial: ["warn", "partial"], skipped: ["warn", "open gap"] }[a.status];
      return `<div class="answered"><span class="pill ${cls}">${gid} · ${label}</span><span>${esc(a.answer || "—")}</span></div>`;
    }).join("")}</div>`;
  }
  v.innerHTML = html;
}

// ---------------------------------------------------------------- package
function renderPackage() {
  const st = S.state, v = $("#view");
  const head = hero("Step 3 · Package & sign-off", "Runbooks, decisions, open gaps",
    "Every bullet cites a file, line or interview answer. The leaver checks the facts; the manager approves each section.");
  if (!st.ready) { v.innerHTML = head + needSetup(); return; }
  const pkg = call("package"), keys = Object.keys(pkg), ctx = st.context;
  const approved = keys.filter((k) => st.review[k]?.status === "approved").length;
  const pending = keys.length - approved;
  v.innerHTML = head + `
    <div class="card">
      ${st.handed_over ? `<div class="callout ok" style="margin-top:0"><b>Handed over.</b> ${esc(ctx.leaver)} checked the facts and ${esc(ctx.manager)} approved every section.</div>`
        : `<div class="callout info" style="margin-top:0">Not handed over yet · leaver review: <b>${st.leaver_reviewed ? "done ✓" : "pending"}</b> · manager approval: <b>${approved} of ${keys.length}</b> sections</div>`}
      <div class="row">
        <label class="check"><input type="checkbox" id="lr" ${st.leaver_reviewed ? "checked" : ""}> ${esc(ctx.leaver)}: I have checked these facts</label>
        <span class="spacer"></span>
        <button class="btn" id="dl">Download package (.md)</button>
        <button class="btn primary" id="appall" ${pending ? "" : "disabled"}>${esc(ctx.manager)}: approve ${pending ? `all ${pending}` : "all"} sections</button>
      </div>
    </div>
    ${keys.map((k, i) => {
      const r = st.review[k] || {};
      const badge = r.status === "approved" ? '<span class="pill ok">approved</span>' : r.status === "rejected" ? '<span class="pill bad">rejected</span>' : '<span class="pill plain">to review</span>';
      return `<details class="section"><summary>${badge}<span>${esc(k.replace(/^runbook: /, "Runbook · ").replace(/^decision log$/, "Decision log").replace(/^open gaps$/, "Open gaps"))}</span></summary>
        <div class="body"><div class="md">${md(pkg[k])}</div>
          ${r.notes ? `<p class="muted small">Reviewer notes: ${esc(r.notes)}</p>` : ""}
          <div class="row" style="margin-top:10px"><input type="text" placeholder="Notes (required to reject)" data-notes="${i}" style="flex:1; min-width:200px">
            <button class="btn small" data-ok="${i}">Approve</button><button class="btn small" data-no="${i}">Reject</button></div>
        </div></details>`;
    }).join("")}`;
  $("#lr").onchange = async (e) => { await act(() => call("set_leaver_reviewed", e.target.checked)); renderPackage(); };
  $("#appall").onclick = async () => { await act(() => call("approve_all")); toast("All sections approved"); renderPackage(); };
  $("#dl").onclick = () => {
    const blob = new Blob([keys.map((k) => pkg[k]).join("\n\n")], { type: "text/markdown" });
    const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = "handover_package.md"; a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };
  $$("[data-ok]").forEach((b) => b.onclick = async () => {
    const k = keys[+b.dataset.ok]; await act(() => call("review", k, "approved", $(`[data-notes="${b.dataset.ok}"]`).value)); renderPackage();
  });
  $$("[data-no]").forEach((b) => b.onclick = async () => {
    const notes = $(`[data-notes="${b.dataset.no}"]`).value.trim();
    if (!notes) { toast("Add a note saying what's wrong first"); return; }
    await act(() => call("review", keys[+b.dataset.no], "rejected", notes)); renderPackage();
  });
}

// ---------------------------------------------------------------- ask
function renderAsk() {
  const st = S.state, v = $("#view");
  const head = hero("Step 4 · Ask Relay", "Answers with receipts",
    "Answers come only from the code and the leaver's interview, always with sources. If nothing answers it, Relay says so and routes the question to a person.");
  if (!st.ready) { v.innerHTML = head + needSetup(); return; }
  v.innerHTML = head + `<div class="chat" id="chat">${S.chat.length ? S.chat.map(msgHtml).join("")
    : `<div class="empty"><div class="big">Ask about any pipeline, report or number ${esc(st.context.leaver)} owned</div>
       <p>For example, why a filter exists, where a number comes from, or which file loads the data.</p></div>`}</div>
    <div class="composer"><form id="askf"><input id="q" autocomplete="off" placeholder="Ask a question as ${esc(st.context.successor)}…">
      <button class="btn primary" id="askb">Ask</button></form></div>`;
  $("#askf").onsubmit = async (e) => {
    e.preventDefault();
    const q = $("#q").value.trim();
    if (!q) return;
    S.chat.push({ role: "user", q });
    const r = await act(() => call("ask", q));
    if (r) S.chat.push({ role: "bot", r });
    saveChat(); renderAsk();
    window.scrollTo({ top: document.body.scrollHeight, behavior: "smooth" });
  };
  $("#q").focus({ preventScroll: true });
}
function msgHtml(m) {
  if (m.role === "user") return `<div class="msg user"><div class="avatar">You</div><div class="bubble">${esc(m.q)}</div></div>`;
  const r = m.r;
  let body;
  if (r.escalated) {
    body = `<b>I don't know.</b> Nothing in the code or the interview answers this, so I haven't guessed.
      <div class="meta"><span class="pill warn">escalated to the ${esc(r.routed_to)}</span><span class="mono small muted">${esc(r.q_id)}</span>
      <a class="small" href="#escalations">Their answer will be added to the vault →</a></div>`;
  } else {
    const conf = { high: ["ok", "high confidence"], medium: ["warn", "medium confidence"], low: ["bad", "low confidence"] }[r.confidence] || ["plain", ""];
    body = `<div>${mdi(r.answer)}</div>
      <div class="meta"><span class="pill ${conf[0]}">${conf[1]}</span>${r.sources.map((s) => `<span class="pill plain mono">${esc(s)}</span>`).join("")}</div>
      ${r.views.map((vw) => `<details><summary>Show ${esc(vw.title)}</summary><div class="srcbox">
        ${vw.rows ? rowsHtml(vw.rows, vw.title.includes(".sql") ? "sql" : "python") : `<div class="srctext">${esc(vw.text)}</div>`}</div></details>`).join("")}`;
  }
  return `<div class="msg bot"><div class="avatar">R</div><div class="bubble">${body}</div></div>`;
}

// ---------------------------------------------------------------- escalations
function renderEscalations() {
  const st = S.state, v = $("#view");
  const head = hero("Step 5 · Escalations", "Questions Relay couldn't answer",
    "The owner answers here; the answer joins the vault, so the next person who asks gets it.");
  if (!st.ready) { v.innerHTML = head + needSetup(); return; }
  const open = st.escalations.filter((e) => e.status === "open"), done = st.escalations.filter((e) => e.status === "answered");
  const log = call("qa_log");
  const answered = log.filter((r) => r.outcome === "answered").length;
  v.innerHTML = head + `
    <div class="grid metrics" style="margin-bottom:16px">
      <div class="metric"><div class="l">Questions asked</div><div class="v">${log.length}</div></div>
      <div class="metric"><div class="l">Answered with sources</div><div class="v">${answered}</div></div>
      <div class="metric"><div class="l">Said "I don't know"</div><div class="v">${log.length - answered}</div></div>
      <div class="metric accent"><div class="l">Waiting for an owner</div><div class="v">${open.length}</div></div>
    </div>
    <div class="card"><h2>Open (${open.length})</h2>
      ${open.length ? open.map((e, i) => `<div style="padding:10px 0; border-top:1px solid var(--border)">
        <div class="row"><span class="pill warn">${esc(e.q_id)}</span><span class="muted small">for the ${esc(e.routed_to)}</span></div>
        <p style="margin:8px 0; font-weight:600">${esc(e.question)}</p>
        <textarea data-e="${i}" placeholder="Answer (added to the vault as a citable source)"></textarea>
        <div class="row" style="margin-top:8px"><button class="btn primary small" data-s="${i}">Save answer</button></div></div>`).join("")
        : '<p class="muted">Nothing waiting.</p>'}
    </div>
    ${done.length ? `<div class="card"><h2>Answered (${done.length})</h2>${done.map((e) => `<div class="answered"><span class="pill ok">${esc(e.q_id)}</span>
      <span><b>${esc(e.question)}</b><br>${esc(e.answer)}</span></div>`).join("")}</div>` : ""}
    ${log.length ? `<div class="card"><details class="plain"><summary>Question log (${log.length})</summary><div class="tablewrap"><table class="list">
      <tr><th>Question</th><th>Outcome</th><th>Sources</th></tr>${log.slice().reverse().map((r) => `<tr><td>${esc(r.question)}</td>
      <td><span class="pill ${r.outcome === "answered" ? "ok" : "warn"}">${r.outcome}</span></td><td class="mono small">${esc((r.sources || []).join(" "))}</td></tr>`).join("")}
      </table></div></details></div>` : ""}`;
  $$("[data-s]").forEach((b) => b.onclick = async () => {
    const i = +b.dataset.s, t = $(`[data-e="${i}"]`).value.trim();
    if (!t) return;
    await act(() => call("answer_escalation", open[i].q_id, t));
    toast("Saved. Relay will use this answer from now on.");
    renderEscalations();
  });
}

boot();
