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
const cap = (s) => String(s).charAt(0).toUpperCase() + String(s).slice(1);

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

// ---------------------------------------------------------------- pop-ups: a source, or "are you sure"
function dialog(title, body, buttons) {
  const d = $("#dlg");
  d.innerHTML = `<div class="dlg-head"><h2 id="dlg-t">${title}</h2></div><div class="dlg-body">${body}</div><div class="dlg-foot">${buttons}</div>`;
  d.onclick = (e) => { if (e.target === d || e.target.closest("[data-close]")) d.close(); };
  d.showModal();
  return d;
}
function showSource(cite) {
  const code = /\.(sql|py|ipynb):(\d+(-\d+)?|cell\d+)$/.test(cite);
  const v = code ? null : call("source", cite);
  dialog(`<span class="mono">${esc(cite.replace(/^repo\//, ""))}</span>`,
    code ? codeHtml(call("code", cite, /cell\d+$/.test(cite) ? 0 : 8)) : `<div class="srctext">${esc(v.text || "Relay can't find this source any more.")}</div>`,
    '<button class="btn" data-close>Close</button>');
  const mark = $("#dlg .mark"), box = $("#dlg .dlg-body");
  if (mark) box.scrollTop = mark.getBoundingClientRect().top - box.getBoundingClientRect().top - box.clientHeight / 3;
}
// The package writes citations as [repo/x.sql:14] or [ticket:AB-1]; show each as a button that opens it.
const CITE = "(?:[^\\[\\]`\\n]+\\.(?:sql|py|ipynb):(?:\\d+(?:-\\d+)?|cell\\d+)|(?:ticket|interview|escalation|slack):[^\\[\\]`\\n]+)";
function citedMd(text) {
  const box = document.createElement("div");
  box.innerHTML = md(text.replace(new RegExp(`\\[(${CITE})\\]`, "g"), "`$1`"));
  const whole = new RegExp(`^${CITE}$`);
  $$(":not(pre) > code", box).forEach((c) => {
    const cite = c.textContent;
    if (whole.test(cite)) c.outerHTML = `<button class="cite-link" data-cite="${esc(cite)}">${esc(cite.replace(/^repo\//, ""))}</button>`;
  });
  return box.innerHTML;
}
function askReset() {
  const d = dialog("Reset Relay?", "<p>This deletes the current handover, its answers and questions, and any code you added. It can't be undone.</p>",
    '<button class="btn" data-close>Cancel</button><button class="btn danger" id="reset-yes">Delete everything</button>');
  $("#reset-yes").onclick = async () => {
    d.close();
    await act(() => call("reset"));
    S.chat = []; saveChat();
    Object.assign(S, { radius: {}, section: null, rejecting: null, draft: null, editing: null,
      setup: { source: "demo", team: null, length: "demo", imported: null, ghStatus: "", ghBusy: false, form: null } });
    if (currentRoute() === "setup") route(); else location.hash = "setup";
    toast("Relay is empty again");
  };
}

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
    $("#reset").onclick = askReset;
    route();
  } catch (e) {
    console.error(e);
    status("Relay couldn't start: " + (e.message || e) + ". Try reloading the page.");
  }
}

// ---------------------------------------------------------------- chrome (sidebar)
const STEPS = [
  ["setup", "Setup", "Manager"], ["interview", "Interview", "Leaver"], ["package", "Sign-off", "Leaver and manager"],
  ["ask", "Ask Relay", "Successor"], ["escalations", "Escalations", "Leaver, then manager"],
];
const CHECK = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3.5 8.5l3 3 6-7"/></svg>';
function currentRoute() { const r = location.hash.replace("#", ""); return STEPS.some(([k]) => k === r) ? r : "setup"; }
function usable() { return S.state.ready && !S.state.cant_help; }
function renderChrome() {
  const st = S.state, r = currentRoute(), ok = usable();
  const left = ok ? st.plan.length - st.done.length : 0;
  const openEsc = ok ? st.escalations.filter((e) => e.status === "open").length : 0;
  const done = { setup: ok, interview: ok && st.plan.length && !left, package: ok && st.handed_over };
  const count = { interview: left || "", escalations: openEsc || "" };
  const hint = { interview: "questions left", escalations: "waiting for an answer" };
  $("#steps").innerHTML = STEPS.map(([k, label, person], i) => `
    <a class="step ${k === r ? "active" : ""} ${done[k] ? "done" : ""} ${!ok && k !== "setup" ? "locked" : ""}" href="#${k}" ${k === r ? 'aria-current="page"' : ""}>
      <span class="num">${done[k] ? CHECK : i + 1}</span>
      <span class="label">${label}<small>${person}</small></span>
      ${count[k] ? `<span class="count" title="${count[k]} ${hint[k]}">${count[k]}</span>` : ""}
    </a>`).join("");
  $("#who").innerHTML = ok
    ? `<b>${esc(st.context.company.replace(/\s*\(.*\)$/, ""))}</b><span>${esc(cap(st.context.leaver))} → ${esc(st.context.successor)}</span><span>Last day ${esc(st.context.last_day)}</span>`
    : "<span>No handover yet</span>";
  const nav = $("#steps"), here = $(".step.active");      // on a phone the steps scroll sideways
  nav.scrollLeft = here.offsetLeft - nav.offsetLeft - 16;
}
function route() {
  renderChrome();
  ({ setup: renderSetup, interview: renderInterview, package: renderPackage, ask: renderAsk, escalations: renderEscalations })[currentRoute()]();
  window.scrollTo({ top: 0 });
}
// Every screen: a title, one line of help, at most one main action, the work, then how decisions are made.
function page(title, sub, action, body) {
  const r = currentRoute();
  $("#view").innerHTML = `<header class="head"><div><h1>${title}</h1><p>${sub}</p></div><div class="head-act">${action || ""}</div></header>
    ${r === "ask" ? decidesHtml(r) + body : body + decidesHtml(r)}`;
  const d = $(".decides");
  if (d) d.ontoggle = () => { S.decidesOpen = d.open; };
}
function needSetup() {
  return `<div class="empty"><h2>${S.state.cant_help ? "Relay couldn't read that code" : "No handover yet"}</h2>
    <p>Choose the leaver's code first. Everything else follows from it.</p><a class="btn primary" href="#setup">Go to Setup</a></div>`;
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
  return `<details class="decides" ${S.decidesOpen ? "open" : ""}>
    <summary>How decisions are made here <span>Fixed rules and people, no AI model</span></summary>
    <table>${DECIDES[step].map(([who, what, , how]) => `<tr><td><span class="tag ${who}">${who === "rule" ? "Rule" : "Person"}</span></td>
      <td><b>${what}</b><br>${how}</td></tr>`).join("")}</table></details>`;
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
const SOURCES = [["demo", "Demo team"], ["paste", "Paste code"], ["github", "GitHub"], ["zip", "Zip file"]];
function setupReady() {
  const su = S.setup;
  return su.team && (su.source === "demo" || (su.source === "paste" ? su.pasteSaved === su.team : su.imported?.saved));
}
function renderSetup() {
  const st = S.state, su = S.setup;
  if (st.ready && !su.editing) return st.cant_help ? renderCant() : renderResults();
  if (!su.team && su.source === "demo") su.team = (st.ready && S.teams.find((t) => t.company === st.context.company)?.path) || S.teams[0]?.path || null;
  page("New handover", "Relay reads the leaver's code and finds the decisions nobody explained.",
    st.ready ? '<button class="btn" id="cancel">Cancel</button>' : "", `
    <section class="panel">
      <h2>Where is the code?</h2>
      <div class="seg" id="src">${SOURCES.map(([k, l]) => `<button data-k="${k}" aria-pressed="${su.source === k}">${l}</button>`).join("")}</div>
      <div id="src-body"></div>
    </section>
    <section class="panel">
      <h2>How long is the interview?</h2>
      <div class="seg" id="len">
        <button data-k="demo" aria-pressed="${su.length === "demo"}">2 minutes</button>
        <button data-k="full" aria-pressed="${su.length === "full"}">Up to 45 minutes</button>
      </div>
      <p class="help">${su.length === "demo" ? "Asks about the 3 riskiest decisions." : "Asks about as many decisions as fit, riskiest first."}</p>
    </section>
    <div class="go"><button class="btn primary big" id="go" ${setupReady() ? "" : "disabled"}>Find unexplained decisions</button>
      ${st.ready ? '<span class="help">This replaces the current handover and its answers.</span>' : ""}</div>`);
  $$("#src button").forEach((b) => b.onclick = () => { su.source = b.dataset.k; if (b.dataset.k === "demo") su.team = null; renderSetup(); });
  $$("#len button").forEach((b) => b.onclick = () => { su.length = b.dataset.k; renderSetup(); });
  if ($("#cancel")) $("#cancel").onclick = () => { su.editing = false; renderSetup(); };
  renderSource();
  $("#go").onclick = runSetup;
}

function renderSource() {
  const su = S.setup, body = $("#src-body");
  if (su.source === "demo") {
    body.innerHTML = `<div class="teams">${S.teams.map((t) => `
      <button class="team" aria-pressed="${su.team === t.path}" data-p="${esc(t.path)}">
        <b>${esc(t.company)}</b><span>${esc(t.team)}</span><span>${esc(t.leaver)} → ${esc(t.successor)}</span>
      </button>`).join("")}</div>`;
    $$(".team", body).forEach((b) => b.onclick = () => { su.team = b.dataset.p; renderSetup(); });
    return;
  }
  if (su.source === "paste") return renderPaste(body);
  if (su.imported && !su.imported.error) return renderImportForm(body);
  if (su.source === "github") {
    body.innerHTML = `
      <div class="row nowrap">
        <input type="url" id="gh" aria-label="GitHub link" placeholder="https://github.com/owner/repo" value="${esc(su.ghUrl || "")}">
        <button class="btn" id="ghgo" ${su.ghBusy ? "disabled" : ""}>${su.ghBusy ? '<span class="spinner"></span> Fetching' : "Fetch repo"}</button>
      </div>
      <p class="help" id="ghs">${esc(su.ghStatus || "Public repos only. You can also link to one folder.")}</p>`;
    $("#ghgo").onclick = () => fetchGithub($("#gh").value.trim());
    $("#gh").onkeydown = (e) => { if (e.key === "Enter") fetchGithub(e.target.value.trim()); };
  } else {
    body.innerHTML = `<label class="drop" id="drop"><input type="file" accept=".zip" id="zipf">
      <b>Drop a .zip here, or click to choose one</b></label><p class="help" id="zips">${esc(su.zipStatus || "")}</p>`;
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
  su.names = su.names || { leaver: "", successor: "", manager: "" };
  body.innerHTML = `
    ${su.paste.map((f, i) => `<div class="paste">
      <div class="row nowrap"><input type="text" class="mono" data-pn="${i}" aria-label="File name" value="${esc(f.name)}" placeholder="churn.py">
        ${su.paste.length > 1 ? `<button class="btn ghost" data-drop="${i}">Remove</button>` : ""}</div>
      <textarea class="mono" data-pt="${i}" aria-label="Code" spellcheck="false" placeholder="Paste Python, SQL or notebook code">${esc(f.text)}</textarea>
    </div>`).join("")}
    <div class="form-grid">${[["leaver", "Who is leaving"], ["successor", "Who takes over"], ["manager", "Manager"]].map(([k, l]) =>
      `<label class="field">${l} (optional)<input type="text" data-nm="${k}" value="${esc(su.names[k])}"></label>`).join("")}</div>
    <div class="row">
      <button class="btn" id="usepaste">${ready ? "Saved" : "Use this code"}</button>
      <button class="btn ghost" id="addf">Add a file</button></div>
    ${su.pasteStatus ? `<div class="note ${su.pasteCant ? "bad" : "warn"}">${mdi(su.pasteStatus)}</div>` : ""}
    <p class="help samples">Or try a sample: ${SAMPLES.map(([f, l]) => `<button class="link" data-sample="${f}">${l}</button>`).join("")}</p>`;
  const dirty = () => {
    if (!su.pasteSaved) return;
    su.pasteSaved = null; su.team = null; $("#go").disabled = true; $("#usepaste").textContent = "Use this code";
  };
  $$("[data-nm]", body).forEach((i) => i.oninput = () => { su.names[i.dataset.nm] = i.value; dirty(); });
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
    const form = { team: "Data science team", company: "Pasted code", leaver: su.names.leaver.trim() || "the leaver", successor: su.names.successor.trim() || "the successor",
      manager: su.names.manager.trim() || "the manager", last_day: new Date(Date.now() + 14 * 864e5).toISOString().slice(0, 10), workstreams: info.workstreams.slice(0, 5) };
    await act(() => call("save_context", info.path, JSON.stringify(form)));
    su.team = su.pasteSaved = info.path; renderSetup();
    toast("Code saved");
  };
}

function renderImportForm(body) {
  const su = S.setup, info = su.imported;
  const f = su.form || (su.form = { team: "Data science team", company: info.name.replace(/__/g, " / "), leaver: "", successor: "",
    manager: "", last_day: new Date(Date.now() + 14 * 864e5).toISOString().slice(0, 10), workstreams: info.workstreams.slice(0, 5) });
  body.innerHTML = `
    <div class="row"><span><b>${esc(info.name.replace(/__/g, " / "))}</b> <span class="help">${info.counts[".py"]} Python, ${info.counts[".ipynb"]} notebooks, ${info.counts[".sql"]} SQL</span></span>
      <button class="link" id="another">Change</button></div>
    <div class="form-grid">
      ${[["leaver", "Who is leaving"], ["successor", "Who takes over"], ["manager", "Manager"], ["team", "Team"], ["company", "Company or project"]]
        .map(([k, l]) => `<label class="field">${l}<input type="text" data-f="${k}" value="${esc(f[k])}"></label>`).join("")}
      <label class="field">Last day<input type="date" data-f="last_day" value="${esc(f.last_day)}"></label>
    </div>
    <p class="field">Folders the leaver owns</p>
    <div class="chips">${info.workstreams.map((w) => `<button class="chip-toggle ${f.workstreams.includes(w) ? "on" : ""}" aria-pressed="${f.workstreams.includes(w)}" data-w="${esc(w)}">${esc(w === "." ? "whole repo" : w)}</button>`).join("")}</div>
    <div class="row"><button class="btn" id="savef">${info.saved ? "Saved" : "Save details"}</button>
      <span class="help" id="fmsg" role="status"></span></div>`;
  $$("[data-f]", body).forEach((i) => i.oninput = () => { f[i.dataset.f] = i.value; });
  $$("[data-w]", body).forEach((b) => b.onclick = () => {
    const w = b.dataset.w; f.workstreams = f.workstreams.includes(w) ? f.workstreams.filter((x) => x !== w) : [...f.workstreams, w];
    b.setAttribute("aria-pressed", b.classList.toggle("on"));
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
    toast("Details saved");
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
  S.chat = []; saveChat(); S.radius = {}; S.section = S.editing = S.draft = S.rejecting = null; S.answersOpen = false;
  if (st) su.editing = false;
  renderSetup();
  window.scrollTo({ top: 0 });
}
const newBtn = '<button class="btn" id="new">New handover</button>';
function wireNew() { $("#new").onclick = () => { S.setup.editing = true; renderSetup(); window.scrollTo({ top: 0 }); }; }

function renderCant() {
  const st = S.state;
  page("Relay can't help with this input", "There is nothing to ask anyone about, so Relay stops here instead of guessing.",
    '<button class="btn primary" id="new">Try other code</button>', `
    <div class="note bad">${mdi(st.cant_help.replace(/^Relay can't help with this input\. /, ""))}</div>
    <section class="panel"><h2>Files</h2>${skippedTable(st)}</section>`);
  wireNew();
}
function skippedTable(st) {
  return `<div class="tablewrap"><table class="list">${st.skipped.files.map((f) => `<tr><td class="mono">${esc(f.path)}</td><td>${esc(f.reason)}</td></tr>`).join("")}</table></div>`;
}
function renderResults() {
  const st = S.state, m = st.metrics;
  const left = st.plan.length - st.done.length;
  const asked = st.gaps.filter((g) => g.in_plan), rest = st.gaps.filter((g) => !g.in_plan);
  const next = !m.gaps ? "" : left ? `<a class="btn primary" href="#interview">${st.done.length ? "Continue" : "Start"} the interview</a>`
    : '<a class="btn primary" href="#package">Review and sign off</a>';
  page(m.gaps ? `${m.gaps} decision${m.gaps === 1 ? "" : "s"} nobody explained` : "Nothing unexplained",
    `Relay read ${m.units} pieces of code, tickets and messages. ${m.explained} decision${m.explained === 1 ? " was" : "s were"} already explained.`,
    newBtn + next, `
    ${asked.length ? `<section><h2>In the interview <span class="n">${asked.length}</span></h2><div class="rows">${asked.map(gapHtml).join("")}</div></section>` : ""}
    ${rest.length ? `<details class="more"><summary>Lower risk, left open for ${esc(st.context.successor)} <span class="n">${rest.length}</span></summary><div class="rows">${rest.map(gapHtml).join("")}</div></details>` : ""}
    ${st.explained.length ? `<details class="more"><summary>Already explained <span class="n">${st.explained.length}</span></summary>
      <div class="tablewrap"><table class="list">${st.explained.map((x) => `<tr><td class="mono">${esc(x.citation)}</td><td class="mono">${esc(x.snippet)}</td><td>${esc(x.explained_by)}</td></tr>`).join("")}</table></div></details>` : ""}
    ${st.skipped.total ? `<details class="more"><summary>Files not read <span class="n">${st.skipped.total}</span></summary>${skippedTable(st)}</details>` : ""}
    ${m.redactions ? `<p class="help">${m.redactions} password${m.redactions === 1 ? "" : "s"} or key${m.redactions === 1 ? "" : "s"} hidden before anything was saved.</p>` : ""}`);
  wireNew();
}
function riskHtml(score) {
  const level = score >= 0.7 ? "high" : score >= 0.5 ? "medium" : "low";
  return `<span class="risk ${level}" title="Risk score ${score}: a weight for the kind of decision, plus 0.08 for each table or job that depends on it">${level[0].toUpperCase() + level.slice(1)} risk</span>`;
}
function gapHtml(g) {
  return `<details class="gap"><summary>
      <code class="snip">${highlight(g.snippet, g.artifact.endsWith(".sql") ? "sql" : "python")}</code>
      <span class="cite">${esc(g.citation.replace(/^repo\//, ""))}</span>${riskHtml(g.score)}</summary>
    <div class="body"><p class="gap-q">${mdi(g.question)}</p>
      <ul class="ctx">${g.context.map((c) => `<li>${mdi(c)}</li>`).join("")}</ul></div></details>`;
}

// ---------------------------------------------------------------- interview
function renderInterview() {
  const st = S.state;
  if (!usable()) { page("Interview", "The leaver explains only the decisions that matter.", "", needSetup()); return; }
  const who = esc(st.context.leaver), pending = st.plan.filter((g) => !st.done.includes(g));
  const answered = st.done.length ? `<details class="more" id="answered" ${pending.length && !S.editing && !S.answersOpen ? "" : "open"}><summary>Answered <span class="n">${st.done.length}</span></summary>
    <div class="rows">${st.done.map((gid) => {
      const a = st.answers[gid], g = st.gaps.find((x) => x.gap_id === gid);
      if (S.editing === gid) return `<div class="qa"><p id="eq">${mdi(g.question)}</p><textarea id="edit" aria-labelledby="eq">${esc(a.answer)}</textarea>
        <div class="row"><button class="btn" id="edit-save">Save change</button><button class="btn ghost" id="edit-no">Cancel</button></div></div>`;
      return `<div class="qa"><p>${mdi(g.question)}</p><button class="link" data-edit="${gid}">${a.status === "skipped" ? "Answer" : "Edit"}</button><p>${a.status === "skipped" ? '<span class="tag warn">Left open</span>' : esc(a.answer)}
        ${a.status === "partial" ? '<span class="tag warn">No reason given</span>' : ""}</p></div>`;
    }).join("")}</div></details>` : "";
  if (!pending.length) {
    page("Interview complete", st.plan.length ? `${cap(who)} has been through every question.` : "There was nothing to ask.",
      '<a class="btn primary" href="#package">Review and sign off</a>', answered);
    wireEdits();
    return;
  }
  const g = st.gaps.find((x) => x.gap_id === pending[0]), demo = st.mode === "demo";
  const nb = g.lines.startsWith("cell"), start = nb ? (demo ? 0 : 1) : 6, step = nb ? 1 : 10;
  const radius = g.gap_id in S.radius ? S.radius[g.gap_id] : start, whole = radius === null;
  const view = call("code", g.citation, whole ? -1 : radius);
  const all = whole || (view.total && radius * 2 + 1 >= view.total);
  const followUp = st.answers[g.gap_id]?.status === "follow_up";
  page(`Question ${st.done.length + 1} of ${st.plan.length}`, `For ${who}. One or two sentences is enough.`, "", `
    <div class="progress" role="progressbar" aria-label="Interview progress" aria-valuemin="0" aria-valuemax="${st.plan.length}" aria-valuenow="${st.done.length}"><i style="width:${100 * st.done.length / st.plan.length}%"></i></div>
    <div class="split">
      <section class="ask-side">
        <h2 class="question" id="qtext">${mdi(g.question)}</h2>
        ${followUp ? `<div class="note warn"><b>${esc(cap(st.context.successor))} will need a reason.</b> Who decided this, or why?</div>` : ""}
        <textarea id="ans" aria-labelledby="qtext" placeholder="Why it's this way, and who decided"></textarea>
        <div class="row"><button class="btn primary" id="save">Save answer</button>
          <button class="btn ghost" id="skip">I don't know</button></div>
        <details class="more"><summary>What Relay already checked</summary>
          <ul class="ctx">${g.context.map((c) => `<li>${mdi(c)}</li>`).join("")}</ul>
          ${g.related.map((c) => `<p class="help">Same value at <span class="mono">${esc(c)}</span></p>`).join("")}</details>
      </section>
      <section class="code-side">
        <div class="code-head"><span class="mono">${esc(g.citation.replace(/^repo\//, ""))}</span>
          <span>${all ? "" : `<button class="link" id="more">More ${nb ? "cells" : "lines"}</button><button class="link" id="all">Whole ${nb ? "notebook" : "file"}</button>`}
          ${g.gap_id in S.radius ? '<button class="link" id="less">Less</button>' : ""}</span></div>
        ${codeHtml(view)}
      </section>
    </div>${answered}`);
  const id = g.gap_id, draft = S.draft?.id === id ? S.draft.text : "";
  const on = (sel, fn) => { const el = $(sel); if (el) el.onclick = fn; };
  $("#ans").value = draft;
  $("#ans").oninput = (e) => { S.draft = { id, text: e.target.value }; };
  on("#more", () => { S.radius[id] = radius + step; renderInterview(); });
  on("#all", () => { S.radius[id] = null; renderInterview(); });
  on("#less", () => { delete S.radius[id]; renderInterview(); });
  const save = async () => {
    const t = $("#ans").value.trim();
    if (!t) { $("#ans").focus(); return; }
    const r = await act(() => call("answer", id, t));
    if (r) S.draft = null;
    renderInterview();
    window.scrollTo({ top: 0 });
  };
  $("#save").onclick = save;
  $("#ans").onkeydown = (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) save(); };
  $("#skip").onclick = async () => { S.draft = null; await act(() => call("skip", id)); renderInterview(); };
  wireEdits();
  const mark = $(".code-side .mark"), box = $(".code-side .code");
  if (mark) box.scrollTop = mark.getBoundingClientRect().top - box.getBoundingClientRect().top - box.clientHeight / 3;
  if (!S.editing) $("#ans").focus({ preventScroll: true });
}
function wireEdits() {
  const list = $("#answered");
  if (list) list.ontoggle = () => { S.answersOpen = list.open; };
  $$("[data-edit]").forEach((b) => b.onclick = () => { S.editing = b.dataset.edit; renderInterview(); });
  const box = $("#edit"), id = S.editing;
  if (!box) return;
  const close = () => { S.editing = null; S.answersOpen = true; renderInterview(); $(`[data-edit="${id}"]`)?.focus({ preventScroll: true }); };
  const save = async () => {
    const t = box.value.trim(), old = S.state.answers[id].answer;
    if (!t) { box.focus(); return; }
    if (t === old) { close(); return; }
    const signed = S.state.leaver_reviewed || Object.keys(S.state.review).length;
    const r = await act(() => call("edit_answer", id, t));
    if (!r) return;
    close();
    toast(r.status === "partial" ? "Saved, but it still gives no reason" : signed ? "Saved. The changed sections need sign-off again." : "Answer updated");
  };
  $("#edit-save").onclick = save;
  $("#edit-no").onclick = close;
  box.onkeydown = (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) save(); if (e.key === "Escape") close(); };
  box.focus(); box.setSelectionRange(box.value.length, box.value.length);
}

// ---------------------------------------------------------------- package
const sectionName = (k) => k.replace(/^runbook: /, "").replace(/^decision log$/, "Decision log").replace(/^open gaps$/, "Open gaps");
function renderPackage() {
  const st = S.state;
  if (!usable()) { page("Sign-off", "Check the handover package, then approve it.", "", needSetup()); return; }
  const pkg = call("package"), keys = Object.keys(pkg), ctx = st.context;
  const status = (k) => st.review[k]?.status || "todo";
  const pending = keys.filter((k) => status(k) !== "approved");
  if (!keys.includes(S.section)) S.section = keys[0];
  const k = S.section, r = st.review[k] || {}, word = { approved: "Approved", rejected: "Rejected", todo: "To review" };
  page(st.handed_over ? "Handed over" : "Sign-off",
    st.handed_over ? `${esc(cap(ctx.leaver))} checked the facts and ${esc(ctx.manager)} approved every section.`
      : `${esc(cap(ctx.leaver))} checks the facts, then ${esc(ctx.manager)} approves each section.`,
    `<button class="btn" id="dl">Download</button>${st.handed_over ? '<a class="btn primary" href="#ask">Ask Relay</a>' : ""}`, `
    <div class="docs">
      <div class="docs-nav">
        <nav aria-label="Package sections">${keys.map((x, i) => `<button data-sec="${i}" class="${status(x)}" ${x === k ? 'aria-current="true"' : ""}>
          <i title="${word[status(x)]}"></i><span>${esc(sectionName(x))}</span></button>`).join("")}</nav>
        <div class="signoff">
          <label class="check"><input type="checkbox" id="lr" ${st.leaver_reviewed ? "checked" : ""}><span>${esc(cap(ctx.leaver))} has checked the facts</span></label>
          <button class="btn" id="appall" ${pending.length ? "" : "disabled"}>${pending.length ? `Approve all ${pending.length}` : "All approved"}</button>
        </div>
      </div>
      <article class="panel doc">
        <div class="md">${citedMd(pkg[k])}</div>
        ${r.notes ? `<div class="note ${r.status === "rejected" ? "bad" : ""}">Reviewer note: ${esc(r.notes)}</div>` : ""}
        <div class="review">
          <span class="state ${status(k)}">${word[status(k)]}</span>
          ${S.rejecting === k ? `<input type="text" id="note" aria-label="What needs fixing" placeholder="What needs fixing?"><button class="btn" id="rejsend">Reject section</button><button class="btn ghost" id="rejno">Cancel</button>`
            : `<button class="btn ghost" id="rej">Reject</button><button class="btn" id="okk" ${status(k) === "approved" ? "disabled" : ""}>Approve section</button>`}
        </div>
      </article>
    </div>`);
  const on = (sel, fn) => { const el = $(sel); if (el) el.onclick = fn; };
  $$("[data-sec]").forEach((b) => b.onclick = () => { S.section = keys[+b.dataset.sec]; S.rejecting = null; renderPackage(); $(`[data-sec="${b.dataset.sec}"]`).focus({ preventScroll: true }); });
  $$("[data-cite]").forEach((b) => b.onclick = () => showSource(b.dataset.cite));
  $("#lr").onchange = async (e) => { await act(() => call("set_leaver_reviewed", e.target.checked)); renderPackage(); };
  on("#appall", async () => { await act(() => call("approve_all")); renderPackage(); });
  on("#okk", async () => {
    await act(() => call("review", k, "approved", ""));
    S.section = keys.find((x) => !["approved", "rejected"].includes(S.state.review[x]?.status)) || k; renderPackage();
  });
  on("#rej", () => { S.rejecting = k; renderPackage(); $("#note").focus(); });
  on("#rejno", () => { S.rejecting = null; renderPackage(); });
  on("#rejsend", async () => {
    const notes = $("#note").value.trim();
    if (!notes) { toast("Say what needs fixing first"); $("#note").focus(); return; }
    await act(() => call("review", k, "rejected", notes)); S.rejecting = null; renderPackage();
  });
  on("#dl", () => {
    const blob = new Blob([keys.map((x) => pkg[x]).join("\n\n")], { type: "text/markdown" });
    const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = "handover_package.md"; a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  });
}

// ---------------------------------------------------------------- ask
function renderAsk() {
  const st = S.state;
  if (!usable()) { page("Ask Relay", "Answers are quotes from the code or the leaver, always with the source.", "", needSetup()); return; }
  const tries = st.done.filter((x) => st.answers[x].status === "complete").slice(0, 3)
    .map((x) => st.gaps.find((g) => g.gap_id === x).question.replace(/`/g, ""));
  page("Ask Relay", `Every answer is a quote from the code or ${esc(st.context.leaver)}, with its source.`, "", `
    <div class="chat" id="chat" aria-live="polite">${S.chat.length ? S.chat.map(msgHtml).join("") : `<div class="empty">
      <h2>What do you want to know about ${esc(st.context.leaver)}'s work?</h2>
      <p>If nothing answers your question, Relay says so and sends it to a person.</p>
      ${tries.length ? `<div class="tries">${tries.map((q) => `<button data-try="${esc(q)}">${esc(q)}</button>`).join("")}</div>` : ""}</div>`}</div>
    <form class="composer" id="askf"><input id="q" type="text" autocomplete="off" aria-label="Your question" placeholder="Why is this filter here? Where does this number come from?">
      <button class="btn primary" id="askb">Ask</button></form>`);
  const send = async (q) => {
    if (!q || S.busy) return;
    const r = await act(() => call("ask", q));
    if (!r) return;
    S.chat.push({ role: "user", q }, { role: "bot", r });
    saveChat(); renderAsk();
    window.scrollTo({ top: document.body.scrollHeight });
  };
  $("#askf").onsubmit = (e) => { e.preventDefault(); send($("#q").value.trim()); };
  $$("[data-try]").forEach((b) => b.onclick = () => send(b.dataset.try));
  $("#q").focus({ preventScroll: true });
}
function msgHtml(m) {
  if (m.role === "user") return `<div class="msg user">${esc(m.q)}</div>`;
  const r = m.r;
  if (r.escalated) return `<div class="msg bot"><p><b>I don't know.</b> Nothing in the code or the interview answers this.</p>
    <p class="help">Sent to the ${esc(r.routed_to)}. <a href="#escalations">See escalations</a></p></div>`;
  const person = (r.sources[0] || "").startsWith("escalation:") ? "a colleague's answer" : "the leaver's answer";
  const conf = { high: `High confidence: ${person}, backed by a second source`, medium: `Medium confidence: ${person}`,
    low: "Low confidence: the closest match, not an explanation" }[r.confidence] || "";
  return `<div class="msg bot"><p>${mdi(r.answer)}</p><p class="conf ${esc(r.confidence)}">${conf}</p>
    ${r.views.map((vw) => `<details><summary class="mono">${esc(vw.title.replace(/^repo\//, ""))}</summary>
      ${vw.rows ? rowsHtml(vw.rows, vw.title.includes(".sql") ? "sql" : "python") : `<div class="srctext">${esc(vw.text)}</div>`}</details>`).join("")}</div>`;
}

// ---------------------------------------------------------------- escalations
function renderEscalations() {
  const st = S.state;
  const sub = "Questions Relay couldn't answer. Once a person answers, Relay can quote it.";
  if (!usable()) { page("Escalations", sub, "", needSetup()); return; }
  const open = st.escalations.filter((e) => e.status === "open"), done = st.escalations.filter((e) => e.status === "answered");
  const log = call("qa_log"), people = { leaver: st.context.leaver, manager: st.context.manager };
  page("Escalations", sub, "", `
    ${open.length ? open.map((e, i) => `<section class="panel"><p class="help">For ${esc(people[e.routed_to] || e.routed_to)}</p>
        <h2 class="question" id="eq${i}">${esc(e.question)}</h2><textarea data-e="${i}" aria-labelledby="eq${i}" placeholder="Your answer"></textarea>
        <div class="row"><button class="btn ${i ? "" : "primary"}" data-s="${i}">Save answer</button></div></section>`).join("")
      : `<div class="empty"><h2>Nothing waiting</h2><p>Questions show up here when Relay answers “I don't know”.</p><a class="btn" href="#ask">Ask a question</a></div>`}
    ${done.length ? `<details class="more" open><summary>Answered <span class="n">${done.length}</span></summary><div class="rows">${done.map((e) =>
      `<div class="qa"><p>${esc(e.question)}</p><p>${esc(e.answer)}</p></div>`).join("")}</div></details>` : ""}
    ${log.length ? `<details class="more"><summary>Every question asked <span class="n">${log.length}</span></summary><div class="tablewrap"><table class="list">
      ${log.slice().reverse().map((r) => `<tr><td>${esc(r.question)}</td><td>${r.outcome === "answered" ? "Answered" : "I don't know"}</td><td class="mono">${esc((r.sources || []).join(" "))}</td></tr>`).join("")}
      </table></div></details>` : ""}`);
  $$("[data-s]").forEach((b) => b.onclick = async () => {
    const i = +b.dataset.s, t = $(`[data-e="${i}"]`).value.trim();
    if (!t) { $(`[data-e="${i}"]`).focus(); return; }
    await act(() => call("answer_escalation", open[i].q_id, t));
    toast("Saved. Relay can quote this from now on.");
    renderEscalations();
  });
}

boot();
