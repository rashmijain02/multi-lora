"use strict";
// Every value from the corpus or overlay is inserted as a text node (textContent / createTextNode),
// never parsed as markup.

const $ = (id) => document.getElementById(id);
const DEFAULT_LANG = "en";

function el(tag, props, ...kids) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = String(value);
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === undefined || kid === null || kid === false) continue;
    node.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return node;
}

function clear(node) { node.replaceChildren(); return node; }

async function api(path, params) {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params || {})) {
    if (v !== undefined && v !== null && v !== "") qs.set(k, v);
  }
  const url = path + (qs.toString() ? "?" + qs.toString() : "");
  const resp = await fetch(url, { method: "GET", headers: { Accept: "application/json" } });
  const data = await resp.json();
  if (!resp.ok) throw new Error(data.error || resp.statusText);
  return data;
}

function badge(text, cls) { return el("span", { class: "badge " + (cls || ""), text }); }
function routeBadge(route, folder) {
  if (!route) return badge("no decision", "na");
  if (route === "sent") return badge("sent (not routed)", "route-sent");
  return badge(folder ? `${route} / ${folder}` : route, "route-" + route);
}
function passBadge(pass) {
  if (pass === true) return badge("PASS", "pass");
  if (pass === false) return badge("FAIL", "fail");
  return badge("no decision", "na");
}
function pre(text, cls) { return el("pre", { class: cls || "" }, text === undefined || text === null ? "" : String(text)); }
function valueNode(value) {
  if (value === null || value === undefined) return el("span", { class: "muted", text: "null" });
  if (typeof value === "string") {
    return value.includes("\n") || value.length > 120 ? pre(value) : el("span", { class: "mono", text: value });
  }
  if (typeof value === "object") return pre(JSON.stringify(value, null, 2));
  return el("span", { class: "mono", text: String(value) });
}
function kv(rows) {
  return el("table", { class: "kv" }, rows.filter(Boolean).map(([k, v]) =>
    el("tr", {}, el("th", { text: k }), el("td", {}, v instanceof Node ? v : valueNode(v)))));
}
function fmtList(v) { return Array.isArray(v) ? (v.length ? v.join("\n") : "(none)") : v; }
function setStatus(id, text) { $(id).textContent = text || ""; }
function showError(node, err) { clear(node).append(el("div", { class: "warn", text: "Error: " + err.message })); }

// ------------------------------------------------------------------------------ email client view

function splitAddr(text) {
  const m = /^(.*?)\s*<([^>]*)>$/.exec(String(text || "").trim());
  if (!m) return { name: "", email: String(text || "") };
  return { name: m[1].replace(/^"|"$/g, ""), email: m[2] };
}
function personNode(text, withEmail) {
  const a = splitAddr(text);
  const name = a.name || a.email || "(no address)";
  return el("span", { class: "person", title: a.email || null }, el("span", { class: "pname", text: name }),
    withEmail && a.email && a.name ? el("span", { class: "addr", text: ` <${a.email}>` }) : null);
}
function peopleLine(label, list) {
  if (!list || !list.length) return null;
  const shown = list.slice(0, 6), rest = list.length - shown.length;
  const line = el("div", { class: "rcpt" }, el("span", { class: "rlabel", text: label }));
  shown.forEach((p, i) => line.append(i ? "; " : "", personNode(p, false)));
  if (rest > 0) {
    const more = el("span", { class: "hidden" }, list.slice(6).map((p) => ["; ", personNode(p, false)]));
    line.append(more, " ", el("button", { type: "button", class: "linkbtn", onclick: (e) => {
      more.classList.remove("hidden"); e.target.remove(); } }, `+${rest} more`));
  }
  return line;
}
function fmtDate(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return iso;
  return d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" }) + " UTC";
}
function initials(text) {
  const a = splitAddr(text);
  const src = (a.name || a.email || "?").replace(/[^\p{L}\s,]/gu, " ").trim();
  const parts = src.includes(",") ? src.split(",").reverse() : src.split(/\s+/);
  return parts.filter(Boolean).slice(0, 2).map((p) => p.trim()[0] || "").join("").toUpperCase() || "?";
}
// A mail-client style card: subject, sender, recipients, date, body. Everything is text nodes.
function emailCard(mail, badges) {
  if (!mail) return el("div", { class: "notice", text: "No rendered message." });
  const from = (mail.from && mail.from[0]) || "";
  return el("article", { class: "mail" },
    el("div", { class: "mail-subject" }, el("span", { text: mail.subject || "(no subject)" }), " ", badges || null),
    el("div", { class: "mail-head" },
      el("div", { class: "avatar", text: initials(from) }),
      el("div", { class: "mail-meta" },
        el("div", { class: "from" }, from ? personNode(from, true) : el("span", { class: "muted", text: "(no sender)" })),
        peopleLine("To", mail.to), peopleLine("Cc", mail.cc)),
      el("div", { class: "mail-date", text: fmtDate(mail.date) })),
    el("div", { class: "mail-body", text: mail.body || "" }));
}
function section(title, content, open) {
  return el("details", { class: "more", open: open || null }, el("summary", {}, title), content);
}
function verdict(parts) { return el("div", { class: "verdict" }, parts); }

const state = {
  meta: null, tab: "A",
  a: { pos: 0, list: [], filters: {}, item: 0, listStart: 0, mode: "eml", kind: "lookalike-sender", cache: new Map() },
  b: { list: [], cur: 0, nb: 0, n: 3, detail: null },
};

// ------------------------------------------------------------------------------ setup

function fillSelect(id, values, anyLabel, labeller) {
  const sel = clear($(id));
  if (anyLabel !== null) sel.append(el("option", { value: "", text: anyLabel }));
  for (const v of values) sel.append(el("option", { value: v, text: labeller ? labeller(v) : (v || "(empty)") }));
}

async function init() {
  try {
    state.meta = await api("/api/meta");
  } catch (err) { showError($("leftA"), err); return; }
  const m = state.meta;
  $("tierinfo").textContent = `tier ${m.tier} - ${m.rows.toLocaleString()} rows - ${m.dataset} @ ${String(m.revision).slice(0, 12)}`;
  $("attribution").textContent = "Corpus: " + (m.attribution || "") + " Overlay: hand-written workshop templates (AI-authored, not human-reviewed).";
  fillSelect("fLang", m.langs, "any");
  fillSelect("fRoute", [...m.routes, "sent", "unrouted"], "any", (v) => v === "sent" ? "sent (owner's Sent copy)" : v === "unrouted" ? "inbox without decision" : v);
  fillSelect("fOrg", m.org_kinds, "any");
  const dl = clear($("ownerList"));
  for (const o of m.owners) dl.append(el("option", { value: o.id, label: o.story_role ? `story role ${o.story_role}` : null }));
  fillSelect("bTemplate", m.overlay.templates, "any");
  fillSelect("bScenario", m.overlay.scenarios, "any");
  fillSelect("bOwner", m.overlay.owners, "any");
  fillSelect("bLang", m.overlay.langs, "any");
  fillSelect("bExpected", m.overlay.routes, "any");
  fillSelect("bN", Array.from({ length: 10 }, (_, i) => String(i + 1)), null);
  $("bN").value = "3";
  // English-only review by default (owner decision: only English results are validated).
  if (m.langs.includes(DEFAULT_LANG)) $("fLang").value = DEFAULT_LANG;
  if (m.overlay.langs.includes(DEFAULT_LANG)) $("bLang").value = DEFAULT_LANG;
  state.a.filters = filtersA();
  wire();
  await loadListA(0, true);
}

function wire() {
  $("tabA").addEventListener("click", () => switchTab("A"));
  $("tabB").addEventListener("click", () => switchTab("B"));
  $("prevA").addEventListener("click", () => stepA(-1));
  $("nextA").addEventListener("click", () => stepA(1));
  $("goA").addEventListener("click", () => jumpA());
  $("jumpA").addEventListener("keydown", (e) => { if (e.key === "Enter") jumpA(); });
  $("applyA").addEventListener("click", () => applyFilters());
  $("fQ").addEventListener("keydown", (e) => { if (e.key === "Enter") applyFilters(); });
  $("clearA").addEventListener("click", () => {
    for (const id of ["fRoute", "fOrg"]) $(id).value = "";
    $("fLang").value = state.meta.langs.includes(DEFAULT_LANG) ? DEFAULT_LANG : "";
    $("fOwner").value = ""; $("fQ").value = "";
    applyFilters();
  });
  $("toggleListA").addEventListener("click", () => toggleList("listA", "toggleListA"));
  $("toggleListB").addEventListener("click", () => toggleList("listB", "toggleListB"));
  for (const id of ["bTemplate", "bScenario", "bOwner", "bLang", "bExpected"]) {
    $(id).addEventListener("change", () => loadListB());
  }
  $("bN").addEventListener("change", () => { state.b.n = Number($("bN").value); state.b.nb = 0; showOverlay(state.b.cur); });
  $("prevB").addEventListener("click", () => stepB(-1));
  $("nextB").addEventListener("click", () => stepB(1));
  document.addEventListener("keydown", (e) => {
    const tag = (e.target && e.target.tagName) || "";
    if (["INPUT", "SELECT", "TEXTAREA"].includes(tag)) return;
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    const dir = e.key === "ArrowLeft" ? -1 : 1;
    e.preventDefault();
    if (state.tab === "A") stepA(dir); else stepB(dir);
  });
}

function toggleList(listId, btnId) {
  const hidden = $(listId).classList.toggle("hidden");
  $(btnId).textContent = hidden ? "Show list" : "Hide list";
}

async function switchTab(tab) {
  state.tab = tab;
  $("tabA").classList.toggle("active", tab === "A");
  $("tabB").classList.toggle("active", tab === "B");
  $("viewA").classList.toggle("hidden", tab !== "A");
  $("viewB").classList.toggle("hidden", tab !== "B");
  $("controlsA").classList.toggle("hidden", tab !== "A");
  $("controlsB").classList.toggle("hidden", tab !== "B");
  if (tab === "B" && !state.b.list.length) await loadListB();
}

// ------------------------------------------------------------------------------ Tab A

function filtersA() {
  return { lang: $("fLang").value, owner: $("fOwner").value.trim(), route: $("fRoute").value,
    org_kind: $("fOrg").value, q: $("fQ").value.trim() };
}

async function applyFilters() {
  state.a.filters = filtersA();
  await loadListA(0, true);
}

async function loadListA(start, showFirst) {
  const list = $("listA");
  let data;
  try {
    data = await api("/api/rows", { start, limit: 50, ...state.a.filters });
  } catch (err) { showError(list, err); return; }
  state.a.list = data.rows;
  state.a.listStart = start;
  const matching = typeof data.matching === "number" ? data.matching.toLocaleString() : data.matching;
  let note = `${matching} matching of ${data.total.toLocaleString()} rows`;
  if (data.searched) note += ` - subject search scanned rows ${data.searched.from.toLocaleString()}-${data.searched.to.toLocaleString()} (${data.searched.rows.toLocaleString()} rows); use Next past the last hit to continue`;
  setStatus("statusA", note);
  renderListA();
  if (showFirst) {
    if (data.rows.length) await showRow(data.rows[0].pos);
    else { clear($("leftA")).append(el("div", { class: "notice", text: "No rows match these filters in the scanned range." })); clear($("rightA")); }
  }
}

function itemsSummary(items) {
  if (!items.length) return el("span", { class: "muted", text: "no mailbox item" });
  return el("span", {}, items.slice(0, 4).map((it) => routeBadge(it.folder === "Sent" ? "sent" : it.route)),
    items.length > 4 ? ` +${items.length - 4}` : "");
}

function renderListA() {
  const body = el("tbody");
  for (const r of state.a.list) {
    body.append(el("tr", { class: "clickable" + (r.pos === state.a.pos ? " current" : ""), "data-pos": r.pos,
      onclick: () => showRow(r.pos) },
      el("td", { text: r.pos }), el("td", { text: (r.date || "").replace("T", " ").replace("Z", "") }),
      el("td", { text: r.lang }), el("td", { text: r.from, title: r.from }),
      el("td", { text: r.subject, title: r.subject }), el("td", { text: r.org_kind }),
      el("td", {}, r.duplicate_of ? badge("duplicate", "na") : itemsSummary(r.items))));
  }
  clear($("listA")).append(el("table", {},
    el("thead", {}, el("tr", {}, ["row", "date (UTC)", "lang", "from", "subject", "org kind", "our items / routes"].map((h) => el("th", { text: h })))),
    body));
}

async function stepA(dir) {
  const f = state.a.filters;
  const filtered = Object.values(f).some(Boolean);
  if (!filtered) {
    const next = state.a.pos + dir;
    if (next < 0 || next >= state.meta.rows) return;
    await showRow(next);
    return;
  }
  const start = state.a.pos + dir;
  if (start < 0) return;
  try {
    const data = await api("/api/rows", { start, limit: 1, dir: dir < 0 ? "prev" : "next", ...f });
    if (data.rows.length) await showRow(data.rows[0].pos);
    else setStatus("statusA", "No further matching row" + (data.searched ? ` in rows ${data.searched.from}-${data.searched.to}` : ""));
  } catch (err) { setStatus("statusA", "Error: " + err.message); }
}

async function jumpA() {
  const n = Number($("jumpA").value);
  if (!Number.isInteger(n) || n < 0 || n >= state.meta.rows) { setStatus("statusA", `row must be 0..${state.meta.rows - 1}`); return; }
  await showRow(n);
}

async function showRow(pos) {
  state.a.pos = pos;
  state.a.item = 0;
  $("jumpA").value = pos;
  const inList = state.a.list.some((r) => r.pos === pos);
  if (!inList) await loadListA(pos, false);
  for (const tr of $("listA").querySelectorAll("tr[data-pos]")) {
    tr.classList.toggle("current", Number(tr.getAttribute("data-pos")) === pos);
    if (Number(tr.getAttribute("data-pos")) === pos) tr.scrollIntoView({ block: "nearest" });
  }
  let d;
  try { d = await api(`/api/row/${pos}`); } catch (err) { showError($("leftA"), err); return; }
  if (state.a.pos !== pos) return;
  state.a.item = Math.max(0, d.items.findIndex((it) => it.folder === "Inbox"));
  renderOriginal(d);
  renderOurs(d);
}

function renderOriginal(d) {
  const left = clear($("leftA"));
  left.append(el("div", { class: "panehead" }, el("h2", {}, "Original email ", badge("dataset", "corpus")),
      el("span", { class: "muted", text: `row ${d.pos.toLocaleString()} of ${d.total.toLocaleString()}` })),
    emailCard(d.original_mail),
    section("Dataset record details", el("div", {},
      kv([["file", d.file], ["row in file", d.row_in_file], ["row group / offset", `${d.row_group} / ${d.offset_in_row_group}`],
        ["idx", d.idx], ["Message-ID", d.message_id], ["duplicate_of", d.duplicate_of || null], ["source", d.label],
        ["load time", `${d.timing_ms} ms`]]),
      el("h3", { text: `All ${d.original.length} columns, raw values` }),
      el("table", { class: "kv" }, d.original.map((c) => el("tr", {},
        el("th", {}, c.name, el("span", { class: "type", text: c.type })), el("td", {}, valueNode(c.value))))))));
}

function renderOurs(d) {
  const right = clear($("rightA"));
  const head = el("div", { class: "panehead" }, el("h2", {}, "After our tools ", badge("our .eml", "synthetic")));
  right.append(head);
  if (!d.items.length) {
    right.append(el("div", { class: "notice" }, el("strong", { text: "This row produced no mailbox item. " }), d.no_items_reason || "Reason not determinable."));
    return;
  }
  if (d.items.length > 1) {
    const pick = el("select", { class: "itempick", title: "Each receiving mailbox gets its own copy",
      onchange: (e) => { state.a.item = Number(e.target.value); renderOurs(d); } });
    d.items.forEach((it, i) => pick.append(el("option", { value: i, selected: i === state.a.item || null,
      text: `${it.folder === "Sent" ? "Sent by" : "Inbox of"} ${it.owner}${it.story_role ? " (" + it.story_role + ")" : ""}` })));
    head.append(el("span", { class: "muted", text: `${d.items.length} copies:` }), pick);
  }
  const modes = [["eml", "Our .eml"], ["training", "Training example"], ["variants", "Synthetic variants"], ["scrubbed", "Scrubbed (PII)"]];
  head.append(el("span", { class: "modeswitch", role: "tablist" }, modes.map(([m, label]) =>
    el("button", { type: "button", class: state.a.mode === m ? "active" : "", "aria-selected": String(state.a.mode === m),
      onclick: () => { state.a.mode = m; renderOurs(d); } }, label))));
  const body = el("div", { class: "modebody" });
  right.append(body);
  if (state.a.mode === "training") renderTraining(body, d);
  else if (state.a.mode === "variants") renderVariants(body, d);
  else if (state.a.mode === "scrubbed") renderScrubbed(body, d);
  else renderItem(body, d.items[state.a.item] || d.items[0]);
}

// ------------------------------------------------------------------------------ Tab A: scrubbed

// Splits text into plain text nodes and <mark> elements around the given values (text only).
function markText(text, marks) {
  const values = (marks || []).filter((m) => m && m.length > 1).sort((a, b) => b.length - a.length);
  if (!values.length || !text) return [document.createTextNode(text || "")];
  const esc = values.map((v) => v.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  const rx = new RegExp(esc.join("|"), "g");
  const out = [];
  let pos = 0;
  for (const m of text.matchAll(rx)) {
    if (m.index > pos) out.push(document.createTextNode(text.slice(pos, m.index)));
    out.push(el("mark", { class: "pii", text: m[0] }));
    pos = m.index + m[0].length;
  }
  if (pos < text.length) out.push(document.createTextNode(text.slice(pos)));
  return out;
}

function markedCard(mail, marks, badges) {
  const card = emailCard(mail, badges);
  const body = card.querySelector(".mail-body");
  if (body) body.replaceChildren(...markText(mail.body || "", marks));
  const subj = card.querySelector(".mail-subject > span");
  if (subj) subj.replaceChildren(...markText(mail.subject || "", marks));
  return card;
}

function leakBadge(leak) {
  if (!leak) return badge("n/a", "na");
  return leak.passed ? badge("PASS", "pass") : badge("FAIL", "fail");
}

async function renderScrubbed(box, d) {
  box.append(el("p", { class: "muted", text: "Detecting and replacing personal data (dictionary, patterns, Presidio for English)..." }));
  const item = state.a.item;
  let s;
  try { s = await cachedApi(`/api/row/${d.pos}/scrubbed`, { item }); } catch (err) { showError(box, err); return; }
  if (stale(d, "scrubbed") || state.a.item !== item) return;
  clear(box);
  if (!s.available) { box.append(el("div", { class: "notice", text: s.reason })); return; }
  if (s.note) box.append(el("div", { class: "muted", text: s.note }));
  if (!s.views) return;
  const lp = s.leakage.placeholders, lf = s.leakage.fake;
  const counts = Object.entries(s.counts_by_type || {}).map(([k, v]) => `${k} ${v}`).join(", ");
  const total = Object.values(s.counts_by_type || {}).reduce((a, b) => a + b, 0);
  const codes = (l) => Object.keys(l.codes || {}).length ? ` (${Object.entries(l.codes).map(([k, v]) => `${k} ${v}`).join(", ")})` : "";
  box.append(verdict([el("span", { class: "vlabel", text: "Leakage check" }),
    el("span", { text: "templated " }), leakBadge(lp), el("span", { class: "muted", text: codes(lp) }),
    el("span", { text: " fake " }), leakBadge(lf), el("span", { class: "muted", text: codes(lf) }),
    el("span", { class: "vsep" }), el("span", { class: "vlabel", text: "Entities found" }),
    el("span", { text: `${total} (${counts || "none"})` })]));
  const canTrain = s.eligible && s.views.placeholders.jsonl;
  if (!canTrain && state.a.scrubView === "training") state.a.scrubView = "received";
  box.append(el("div", { class: "chips" },
    el("button", { type: "button", class: "chip" + (state.a.scrubView !== "training" ? " active" : ""),
      onclick: () => { state.a.scrubView = "received"; renderOurs(d); } }, "Received email"),
    el("button", { type: "button", class: "chip" + (state.a.scrubView === "training" ? " active" : ""), disabled: !canTrain || null,
      title: canTrain ? "Scrubbed training pair (conversation + reply)" : `No training pair: ${s.exclusion ? s.exclusion.code : "n/a"}`,
      onclick: () => { state.a.scrubView = "training"; renderOurs(d); } }, "Training example")));
  for (const [mode, title] of [["placeholders", "Templated (typed placeholders)"], ["fake", "Fake values (consistent, deterministic)"]]) {
    const v = s.views[mode];
    const head = el("h3", {}, title, " ", leakBadge(s.leakage[mode]));
    box.append(head);
    if (state.a.scrubView === "training" && canTrain) {
      const conv = v.conversation;
      box.append(el("div", { class: "thread" }, conv.map((m, i) => i === conv.length - 1
        ? markedCard(m, v.marks, badge("received", "corpus"))
        : section(`Earlier: ${m.subject || "(no subject)"}`, markedCard(m, v.marks)))),
      el("div", { class: "muted", text: "Reply (training target):" }),
      markedCard(v.reply, v.marks, badge("owner's reply", "corpus")));
    } else {
      box.append(markedCard(v.received, v.marks, badge(mode === "fake" ? "fake values" : "templated", "synthetic")));
    }
  }
  const rows = (s.entities || []).map((e) => el("tr", {},
    el("td", { class: "mono", text: e.type }), el("td", {}, valueNode(fmtList(e.originals))),
    el("td", { class: "mono", text: e.placeholder }), el("td", { class: "mono", text: e.fake || "" }),
    el("td", { text: String(e.occurrences) }), el("td", { text: (e.detectors || []).join(", ") })));
  box.append(section(`Entity table (${rows.length}; originals are shown only here, on this local page)`,
    el("table", { class: "cmp" }, el("thead", {}, el("tr", {}, ["type", "original", "placeholder", "fake", "n", "detector"].map((h) => el("th", { text: h })))),
      el("tbody", {}, rows)), true));
  const pres = s.status && s.status.presidio;
  box.append(section("Coverage", kv([["Presidio", pres ? (pres.available ? "available, English model only" : pres.reason) : "n/a"],
    ["messages by language", Object.entries(s.languages || {}).map(([k, v]) => `${k} ${v}`).join(", ")],
    ["covered by Presidio", `${s.presidio_covered_messages} message(s)`], ["note", s.coverage_note],
    ["detectors", "corpus dictionary (names, addresses, organizations) > patterns > Presidio"],
    ["leakage gate", "original names (and name parts), addresses, phones, IDs, hosts must not survive; Presidio high-risk entities on English output"]])));
  if (canTrain) {
    box.append(section("Scrubbed JSONL lines (as `vrl corpus pairs --scrub` writes them)", el("div", {},
      el("div", { class: "muted", text: "--scrub placeholders" }), pre(s.views.placeholders.jsonl),
      el("div", { class: "muted", text: "--scrub fake" }), pre(s.views.fake.jsonl))));
  }
}

async function cachedApi(path, params) {
  const key = path + "?" + new URLSearchParams(params).toString();
  if (!state.a.cache.has(key)) {
    state.a.cache.set(key, api(path, params));
    if (state.a.cache.size > 40) state.a.cache.delete(state.a.cache.keys().next().value);
  }
  try { return await state.a.cache.get(key); } catch (err) { state.a.cache.delete(key); throw err; }
}

function stale(d, mode) { return state.a.pos !== d.pos || state.a.mode !== mode; }

// ------------------------------------------------------------------------------ Tab A: variants

async function renderVariants(box, d) {
  box.append(el("p", { class: "muted", text: "Generating rule-based variants and routing them through the gate in memory..." }));
  const item = state.a.item;
  let r;
  try { r = await cachedApi(`/api/row/${d.pos}/variants`, { item }); } catch (err) { showError(box, err); return; }
  if (stale(d, "variants") || state.a.item !== item) return;
  clear(box);
  if (r.note) box.append(el("div", { class: r.variants.length ? "muted" : "notice", text: r.note }));
  if (!r.variants.length) return;
  const passes = r.variants.filter((v) => v.pass).length;
  const chips = el("div", { class: "chips" }, r.variants.map((v) => el("button", {
    type: "button", class: "chip" + (v.kind === state.a.kind ? " active" : "") + (v.pass ? "" : " failing"),
    title: v.summary, onclick: () => { state.a.kind = v.kind; renderOurs(d); } }, v.title, " ", passBadge(v.pass))));
  box.append(el("div", { class: "muted", text: `For ${r.owner}'s copy (${r.message_key}); rule set: ${r.ruleset.source}, v${r.ruleset.version}. ${passes} of ${r.variants.length} match their expected route. ${r.limits_note}.` }), chips);
  const v = r.variants.find((x) => x.kind === state.a.kind) || r.variants[0];
  const a = v.actual, e = v.expected;
  box.append(emailCard(v.mail, [badge("synthetic variant", "synthetic"), " ", routeBadge(a.route, a.folder)]),
    verdict([el("span", { class: "vlabel", text: "Expected" }), routeBadge(e.route, e.folder),
      el("span", { class: "vlabel", text: "Gate" }), routeBadge(a.route, a.folder), passBadge(v.pass),
      el("span", { text: ` ${a.reason || ""}` }), el("span", { class: "muted", text: `  (rule ${a.deciding_rule})` })]),
    el("div", { class: "muted", text: `Expected because: ${e.reason}` }));
  const checks = Object.entries(v.checks || {}).filter(([k]) => k !== "injection_line");
  if (v.kind === "forward-injection" && v.checks.reaches_ai) {
    box.append(el("div", { class: "warn", text: "Finding: the gate admits this forward for the AI although its quoted part carries an instruction. FR-066 says quoted content is untrusted, but the gate has no rule that routes on it." }));
  }
  box.append(section("What was changed from the original", el("ul", { class: "derivation" }, v.derivation.map((t) => el("li", { text: t }))), true),
    checks.length ? section("Checks", kv(checks.map(([k, val]) => [k, String(val)]))) : null,
    section("Gate facts", factsTable(v.facts)),
    section("Raw .eml", pre(v.eml)),
    el("div", { class: "muted", text: v.label }));
}

function factsTable(f) {
  f = f || {};
  const s = f.sender || {}, auth = f.auth || {}, rec = f.recipients || {};
  return kv([["message key", f.message_key], ["sender address", s.address || "(none)"], ["sender domain", s.domain || "(none)"],
    ["org kind", s.org_kind],
    ["authentication", el("span", {}, el("span", { class: "mono", text: auth.result }), " ", auth.simulated ? badge("simulated", "simulated") : badge("from headers", "na"))],
    ["language", f.lang], ["markers", (f.markers || []).length ? f.markers.join(", ") : "(none)"],
    ["recipients", `${rec.count} (to ${(rec.to || []).length}, cc ${(rec.cc || []).length}, external ${rec.external_count})`],
    ["quoted history", String(f.has_quoted_history)], ["in reply to", f.in_reply_to]]);
}

// ------------------------------------------------------------------------------ Tab A: training

async function renderTraining(box, d) {
  box.append(el("p", { class: "muted", text: "Building the training example..." }));
  const item = state.a.item;
  let t;
  try { t = await cachedApi(`/api/row/${d.pos}/training`, { item }); } catch (err) { showError(box, err); return; }
  if (stale(d, "training") || state.a.item !== item) return;
  clear(box);
  if (t.note) box.append(el("div", { class: "muted", text: t.note }));
  const meta = t.meta || {};
  box.append(verdict([
    t.eligible ? el("span", { class: "ok", text: "Eligible training pair" })
      : el("span", { class: "bad", text: `Excluded: ${t.exclusion ? t.exclusion.code : "?"}` }),
    el("span", { class: "vlabel", text: "Gate" }), routeBadge(meta.gate_route),
    el("span", { text: t.exclusion ? ` ${t.exclusion.reason}` : " admitted for drafting and answered by the owner" })]));
  if (!t.conversation_mails) return;
  const conv = t.conversation_mails;
  const thread = el("div", { class: "thread" }, conv.map((m, i) => i === conv.length - 1
    ? emailCard(m, badge("received", "corpus"))
    : section(`Earlier in the thread: ${m.subject || "(no subject)"} - ${(m.from || [""])[0]}`, emailCard(m))));
  box.append(el("h3", { text: `Conversation (model input), ${conv.length} message(s), oldest first on screen` }), thread);
  box.append(el("h3", { text: "Reply (training target)" }));
  if (t.reply_mail) {
    box.append(emailCard(t.reply_mail, badge("owner's real reply", "corpus")),
      section("What was stripped from the reply", kv([["signature / disclaimer", t.stripped.signature || "(none)"],
        ["quoted history", t.stripped.quoted_history || "(none)"]])));
  } else {
    box.append(el("div", { class: "muted", text: "No reply by the owner to this message." }));
  }
  if (t.jsonl) {
    let pretty = t.jsonl;
    try { pretty = JSON.stringify(JSON.parse(t.jsonl), null, 2); } catch (err) { /* keep raw */ }
    box.append(section("JSONL record (Workshop 2 format, exactly as exported)", el("div", {},
      el("div", { class: "muted", text: "Pretty:" }), pre(pretty), el("div", { class: "muted", text: "Raw line:" }), pre(t.jsonl))));
  }
  box.append(section("Why / provenance", kv([["message key", meta.message_key], ["owner", meta.owner],
    ["reply message key", meta.reply_message_key], ["thread depth", meta.thread_depth], ["language", meta.lang],
    ["gate route", routeBadge(meta.gate_route)], ["gate rule", meta.gate_rule], ["rule version", meta.rule_version],
    ["source revision", meta.source_revision], ["duplicates", t.duplicate_note], ["label", meta.label],
    ["conversation order", "the JSONL lists the received email first, then older messages (Workshop 2 README: newest first)"]])));
}

function renderItem(right, it) {
  if (!it.in_store) right.append(el("div", { class: "warn", text: "This derived key is not in the gate store; facts below are recomputed from the row." }));
  const cmp = it.comparison, dcs = it.decision;
  right.append(emailCard(it.mail, routeBadge(it.folder === "Sent" ? "sent" : dcs && dcs.route, dcs && dcs.folder)));
  right.append(verdict([
    el("span", { class: "vlabel", text: "Gate" }),
    it.folder === "Sent" ? el("span", { class: "muted", text: "Sent copy: the owner's own mail is never routed" })
      : dcs ? [routeBadge(dcs.route, dcs.folder), el("span", { text: ` ${dcs.reason || ""}` }), el("span", { class: "muted", text: `  (rule ${dcs.deciding_rule}, v${dcs.rule_version})` })]
        : el("span", { class: "muted", text: it.decision_note }),
    el("span", { class: "vsep" }),
    el("span", { class: "vlabel", text: "Conversion" }),
    cmp.mismatches.length ? el("span", { class: "bad", text: `${cmp.mismatches.length} difference(s): ${cmp.mismatches.join(", ")}` })
      : el("span", { class: "ok", text: "matches the original" })]));
  const cmpTable = el("div", {}, el("table", { class: "cmp" },
    el("thead", {}, el("tr", {}, ["field", "original", "ours (.eml parsed back)", ""].map((h) => el("th", { text: h })))),
    el("tbody", {}, cmp.fields.map((f) => el("tr", { class: f.kind },
      el("th", { text: f.field }), el("td", {}, valueNode(fmtList(f.original))), el("td", {}, valueNode(fmtList(f.ours))),
      el("td", {}, f.kind === "same" ? el("span", { class: "ok", text: "same" }) : f.kind === "info" ? el("span", { class: "muted", text: "info" }) : el("span", { class: "bad", text: "differs" }),
        f.note ? el("div", { class: "muted", text: f.note }) : null))))),
    cmp.body_identical ? null : section("Body line diff", diffNode(cmp.diff)));
  right.append(section(`Field-by-field comparison${cmp.mismatches.length ? ` (${cmp.mismatches.length} differences)` : ""}`, cmpTable, cmp.mismatches.length > 0));
  const f = it.facts || {};
  const s = f.sender || {}, auth = f.auth || {}, rec = f.recipients || {};
  right.append(section("Gate facts (what the rules read)", kv([
    ["message key", f.message_key], ["owner / folder", `${f.owner} / ${f.folder}`], ["source", f.source],
    ["sender address", s.address || "(none: name-only sender)"], ["sender domain", s.domain || "(none)"],
    ["org kind", s.org_kind],
    ["authentication", el("span", {}, el("span", { class: "mono", text: auth.result }), " ", auth.simulated ? badge("simulated", "simulated") : badge("from headers", "na"))],
    ["language", f.lang], ["markers", (f.markers || []).length ? f.markers.join(", ") : "(none)"],
    ["recipients", `${rec.count} (to ${(rec.to || []).length}, cc ${(rec.cc || []).length}, external ${rec.external_count})`],
    ["attachments", (f.attachments || []).length ? f.attachments.map((a) => `${a.type} (${a.bytes} bytes)`).join(", ") : "(none)"],
    ["calendar", (f.calendar && f.calendar.method) || "(none)"], ["quoted history", String(f.has_quoted_history)],
    ["thread", f.thread ? `${f.thread.position} of ${f.thread.size}` : null],
  ])));
  if (dcs) {
    right.append(section("Gate decision details", kv([["route", routeBadge(dcs.route, dcs.folder)], ["deciding rule", dcs.deciding_rule],
      ["rule set version", dcs.rule_version], ["reason", dcs.reason],
      ["withheld attachments", (dcs.withheld_attachments || []).join(", ") || "(none)"],
      ["limited reply-to", dcs.limited_reply_to], ["decided at", dcs.decided_at]])));
  }
  right.append(section(`Raw .eml as \`vrl mailbox export\` writes it (${it.eml_bytes} bytes)`, pre(it.eml)));
}

function diffNode(lines) {
  return el("pre", { class: "diff" }, lines.map((ln) => el("span", {
    class: ln.startsWith("+") && !ln.startsWith("+++") ? "add" : ln.startsWith("-") && !ln.startsWith("---") ? "del" : ln.startsWith("@@") ? "hunk" : "",
    text: ln || " " })));
}

// ------------------------------------------------------------------------------ Tab B

async function loadListB() {
  let data;
  try {
    data = await api("/api/overlay", { template: $("bTemplate").value, scenario: $("bScenario").value,
      owner: $("bOwner").value, lang: $("bLang").value, expected: $("bExpected").value });
  } catch (err) { showError($("listB"), err); return; }
  state.b.list = data.items;
  const passes = data.items.filter((x) => x.pass === true).length;
  setStatus("statusB", `${data.items.length} of ${data.total} synthetic messages - ${passes} PASS, ${data.items.filter((x) => x.pass === false).length} FAIL`);
  const body = el("tbody");
  data.items.forEach((x, k) => body.append(el("tr", { class: "clickable", "data-k": k, onclick: () => showOverlay(k) },
    el("td", { text: x.i }), el("td", { text: x.owner }), el("td", { text: x.template }), el("td", { text: x.scenario }),
    el("td", { text: x.lang }), el("td", { text: (x.date || "").replace("T", " ").replace("Z", "") }),
    el("td", { text: x.subject, title: x.subject }), el("td", {}, routeBadge(x.expected.route, x.expected.folder)),
    el("td", {}, x.actual ? routeBadge(x.actual.route, x.actual.folder) : badge("none", "na")), el("td", {}, passBadge(x.pass)))));
  clear($("listB")).append(el("table", {},
    el("thead", {}, el("tr", {}, ["#", "owner", "template", "scenario", "lang", "date (UTC)", "subject", "expected", "actual", ""].map((h) => el("th", { text: h })))), body));
  if (data.items.length) await showOverlay(0);
  else { clear($("rightB")); clear($("leftB")); clear($("statsB")); }
}

async function stepB(dir) {
  const k = state.b.cur + dir;
  if (k < 0 || k >= state.b.list.length) return;
  await showOverlay(k);
}

async function showOverlay(k) {
  state.b.cur = k;
  const item = state.b.list[k];
  if (!item) return;
  for (const tr of $("listB").querySelectorAll("tr[data-k]")) {
    const on = Number(tr.getAttribute("data-k")) === k;
    tr.classList.toggle("current", on);
    if (on) tr.scrollIntoView({ block: "nearest" });
  }
  let d;
  try { d = await api(`/api/overlay/${item.i}`, { n: state.b.n }); } catch (err) { showError($("rightB"), err); return; }
  if (state.b.cur !== k) return;
  state.b.detail = d;
  if (state.b.nb >= d.neighbours.length) state.b.nb = 0;
  renderSynthetic(d);
  renderNeighbour();
}

function renderSynthetic(d) {
  const right = clear($("rightB"));
  const dec = d.decision;
  right.append(el("div", { class: "panehead" }, el("h2", {}, "Our synthetic email ", badge("synthetic", "synthetic")),
      el("span", { class: "muted", text: `${d.template} / ${d.scenario}` })),
    emailCard(d.mail, routeBadge(dec && dec.route, dec && dec.folder)),
    verdict([el("span", { class: "vlabel", text: "Expected" }), routeBadge(d.expected.route, d.expected.folder),
      el("span", { class: "vlabel", text: "Gate" }), dec ? routeBadge(dec.route, dec.folder) : badge("no decision", "na"),
      passBadge(d.pass), el("span", { class: "muted", text: dec ? ` ${dec.reason || ""}` : "" })]),
    section("Template and expectation", kv([["message key", d.message_key], ["owner", d.owner], ["template", d.template],
      ["scenario", d.scenario], ["expected route", routeBadge(d.expected.route, d.expected.folder)],
      ["expected because", d.expected_reason], ["deciding rule", dec && dec.deciding_rule],
      ["rule set version", dec && dec.rule_version], ["label", d.label], ["load time", `${d.timing_ms} ms`]])),
    section("Raw .eml", pre(d.eml)));
}

function renderNeighbour() {
  const d = state.b.detail;
  const left = clear($("leftB"));
  const list = d.neighbours;
  const head = el("div", { class: "panehead" }, el("h2", {}, "Real email, same person, nearest in time ", badge("dataset", "corpus")));
  left.append(head);
  if (!list.length) {
    left.append(el("div", { class: "notice", text: "This owner has no corpus inbox mail in the gate store." }));
    renderStats(d, null);
    return;
  }
  const nb = list[state.b.nb];
  head.append(el("span", { class: "nbnav" },
    el("button", { type: "button", onclick: () => { if (state.b.nb > 0) { state.b.nb--; renderNeighbour(); } } }, "<"),
    el("span", { class: "muted", text: ` ${state.b.nb + 1} of ${list.length} ` }),
    el("button", { type: "button", onclick: () => { if (state.b.nb < list.length - 1) { state.b.nb++; renderNeighbour(); } } }, ">")));
  const dec = nb.decision;
  const mins = Number(nb.delta_minutes);
  const when = Math.abs(mins) < 120 ? `${Math.abs(mins)} min` : Math.abs(mins) < 2880 ? `${(Math.abs(mins) / 60).toFixed(1)} h` : `${(Math.abs(mins) / 1440).toFixed(1)} days`;
  left.append(...[nb.note ? el("div", { class: "warn", text: nb.note }) : null,
    emailCard(nb.mail, dec ? routeBadge(dec.route, dec.folder) : null),
    verdict([el("span", { class: "vlabel", text: "Timing" }), el("span", { text: `${when} ${mins < 0 ? "before" : "after"} the synthetic email` }),
      el("span", { class: "vsep" }), el("span", { class: "vlabel", text: "Gate" }), dec ? routeBadge(dec.route, dec.folder) : badge("no decision", "na")]),
    section("Details", kv([["message key", nb.message_key], ["dataset row", nb.pos], ["gate reason", dec && dec.reason], ["label", nb.label]])),
    section("Raw .eml", pre(nb.eml))].filter(Boolean));
  renderStats(d, nb);
}

function renderStats(d, nb) {
  const box = clear($("statsB"));
  const a = nb && nb.stats, b = d.stats;
  const yn = (v) => (v === undefined || v === null ? "-" : v === true ? "yes" : v === false ? "no" : String(v));
  const rows = [["body characters", "body_chars"], ["body lines", "body_lines"], ["language", "lang"],
    ["quoted history", "quoted_history"], ["signature (heuristic)", "signature"], ["recipients", "recipients"], ["attachments", "attachments"]];
  const headerSet = (mine, other) => el("div", { class: "mono" }, (mine || []).map((h) =>
    el("span", { class: other && !other.includes(h) ? "only" : "", text: h + " " })));
  box.append(section("Side-by-side stats: length, language, signature, headers", el("table", { class: "stats" },
    el("thead", {}, el("tr", {}, el("th", { text: "side-by-side" }), el("th", {}, "real corpus neighbour ", badge("corpus", "corpus")), el("th", {}, "synthetic ", badge("synthetic", "synthetic")))),
    el("tbody", {}, rows.map(([label, key]) => el("tr", {}, el("th", { text: label }), el("td", { text: yn(a && a[key]) }), el("td", { text: yn(b[key]) }))),
      el("tr", {}, el("th", { text: "header set (highlight: only on this side)" }), el("td", {}, headerSet(a && a.headers, b.headers)),       el("td", {}, headerSet(b.headers, a && a.headers)))))));
}

document.addEventListener("DOMContentLoaded", init);
