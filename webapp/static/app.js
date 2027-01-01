import { api, h, svg } from "./dom.js";
import { download, toCSV, toPayload } from "./exports.js";
import * as viewer from "./viewer.js";

const $ = (id) => document.getElementById(id);
const FIELDS = [
  ["invoice_number", "Invoice number"], ["invoice_date", "Invoice date"],
  ["subtotal", "Subtotal"], ["discount", "Discount"], ["tax", "Tax"], ["total", "Total"],
];
const LABEL = Object.fromEntries(FIELDS);
const MONEY = new Set(["subtotal", "discount", "tax", "total"]);
const DEFAULT_ID = "acme";

let samples = [];
let config = null;
let doc = null;            // the open document
let page = null;           // its open page
let focused = null;        // key of the value last focused
let hovered = null;
let rowSeq = 0;
let opening = 0;           // newest request to open a document
const loading = new Map(); // one request per sample, however often it is clicked
const docs = new Map();    // every document opened so far, with its edits

/* ---------- state ---------- */

function makeDoc(r) {
  const d = {
    id: r.id, kind: r.kind, title: r.title || r.filename, filename: r.filename, source: r.source_url,
    index: 0, hook: null, sending: false,
    pages: r.pages.map((p) => {
      const rows = p.rows.map((values, i) => ({
        id: ++rowSeq, values: [...values], orig: [...values], boxes: p.boxes?.cells?.[i] ?? [],
      }));
      return {
        number: p.number, image: p.image, width: p.width, height: p.height, columns: [...p.columns],
        carried: p.carried ?? 0, notes: p.reading_notes ?? [],
        fields: { ...p.fields }, origFields: { ...p.fields }, fieldBoxes: p.boxes?.fields ?? {},
        rows, origRows: [...rows],
        checks: p.checks, first: p.checks, removed: [], lineSum: p.checks.line_sum ?? null,
        reviewed: false, state: "ok", seq: 0, timer: 0, pending: null,
      };
    }),
  };
  for (const p of d.pages) p.doc = d;
  return d;
}

// A value is named "f:tax" or "c:<row id>:<column>".
const cell = (key) => {
  const [, id, c] = key.split(":");
  return { row: page.rows.find((r) => r.id === +id), c: +c };
};
const isField = (key) => key[0] === "f";
const read = (key) => { if (isField(key)) return page.fields[key.slice(2)]; const { row, c } = cell(key); return row?.values[c]; };
const original = (key) => { if (isField(key)) return page.origFields[key.slice(2)]; const { row, c } = cell(key); return row?.orig?.[c]; };
const boxOf = (key) => { if (isField(key)) return page.fieldBoxes[key.slice(2)] ?? null; const { row, c } = cell(key); return row?.boxes[c] ?? null; };
const edited = (key) => original(key) !== undefined && read(key) !== original(key);
function labelOf(key) {
  if (isField(key)) return LABEL[key.slice(2)];
  const { row, c } = cell(key);
  return `${page.columns[c] || `Column ${c + 1}`}, row ${page.rows.indexOf(row) + 1}`;
}
function keysOf(p) {
  return [...FIELDS.map(([f]) => `f:${f}`), ...p.rows.flatMap((r) => p.columns.map((_, c) => `c:${r.id}:${c}`))];
}
const inputOf = (key) => $("form").querySelector(`[data-key="${key}"]`);
const changed = (p) => FIELDS.some(([f]) => p.fields[f] !== p.origFields[f]) ||
  p.rows.length !== p.origRows.length || p.rows.some((r, i) => r !== p.origRows[i] || r.values.some((v, c) => v !== r.orig[c]));

/* ---------- opening ---------- */

async function open(id, { push = true, pageNo = 1 } = {}) {
  const mine = ++opening;
  notice(null);
  markCurrent(id);
  if (!docs.has(id)) {
    $("data").setAttribute("aria-busy", "true");
    if (!loading.has(id)) {
      loading.set(id, api(`/api/samples/${encodeURIComponent(id)}`)
        .then((r) => { docs.set(id, makeDoc(r)); }).finally(() => loading.delete(id)));
    }
    try { await loading.get(id); } catch (e) {
      if (mine !== opening) return;
      $("data").removeAttribute("aria-busy");
      markCurrent(doc?.id);
      if (e.status === 404 && id !== DEFAULT_ID) {
        await open(DEFAULT_ID, { push: false });
        notice("That link points to an invoice that is not here. This is the first sample instead.");
      } else notice(e.message, () => open(id, { push, pageNo }));
      return;
    }
    if (mine !== opening) return;
  }
  doc = docs.get(id);
  doc.index = Math.min(Math.max(pageNo, 1), doc.pages.length) - 1;
  remember(push);
  show();
}

function setView(name) {
  if (document.body.dataset.view === name) return;
  document.body.dataset.view = name;
  scrollTo({ top: 0, behavior: "instant" });
}

/** Back to the start page. The open invoice and its edits are kept. */
function showStart(push) {
  opening++;
  notice(null);
  setView("start");
  document.title = "Invoice Extractor";
  if (push) history.pushState({ start: true }, "", location.pathname);
}

/** The open document stays. Another one may still be on its way, so give that up. */
function stay() {
  opening++;
  notice(null);
  $("data").removeAttribute("aria-busy");
  markCurrent(doc.id);
}

/** The history entry names the document, because an upload has no address of its own. */
function remember(push) {
  const state = { id: doc.id, page: doc.index + 1 };
  if (push) history.pushState(state, "", address());
  else history.replaceState(state, "", address() + location.hash);
}

function address() {
  if (doc.kind === "upload") return location.pathname;
  const q = new URLSearchParams({ invoice: doc.id });
  if (doc.index) q.set("page", doc.index + 1);
  return `${location.pathname}?${q}`;
}

function show() {
  page = doc.pages[doc.index];
  setView("work");
  $("step-export").className = "";
  $("step-review").className = "now";
  showJSON(false);
  $("data").removeAttribute("aria-busy");
  if (ready?.id === doc.id) setReady(null);
  focused = hovered = null;
  dropUndo();   // it belongs to the page just left
  document.title = `${doc.title} – Invoice Extractor`;
  markCurrent(doc.id);
  $("filename").textContent = doc.filename;
  $("filename").title = doc.filename;
  $("source").hidden = !/^https?:\/\//.test(doc.source ?? "");
  if (!$("source").hidden) $("source").href = doc.source;
  renderHook();
  renderPages();
  renderData();
  if (page.state === "failed") recheck(page);
}

function renderPages() {
  $("pages").hidden = doc.pages.length < 2;
  $("pages").replaceChildren(...doc.pages.map((p, i) => h("button", {
    type: "button", text: String(p.number), class: needsReview(p) && !p.reviewed ? "flagged" : "",
    "aria-label": `Page ${p.number}${needsReview(p) && !p.reviewed ? ", needs review" : ""}`,
    "aria-current": i === doc.index ? "page" : null,
    onclick: () => { doc.index = i; remember(true); show(); $("pages").children[i].focus(); },
  })));
}

/** Rebuilds the form, the table and the marks. Typing never comes here. */
function renderData() {
  renderFields();
  renderTable();
  viewer.draw(page, doc.title, keysOf(page).map((key) => ({ key, label: labelOf(key), box: boxOf(key) })),
    { pick: (key) => inputOf(key)?.focus(), hover: setHover });
  for (const key of keysOf(page)) paintEdit(key);
  renderStatus();
  renderInspect();
  renderRemoved();
}

/* ---------- form ---------- */

function bind(input, key) {
  input.dataset.key = key;
  input.maxLength = 4000;   // the most /api/check accepts
  input.autocomplete = "off";
  input.spellcheck = false;
  input.translate = false;
  input.addEventListener("input", () => edit(key, input.value.replace(/[\r\n]+/g, " ")));
  input.addEventListener("focus", () => { focused = key; hovered = null; lit(true); });
  input.addEventListener("pointerenter", (e) => e.pointerType === "mouse" && setHover(key));
  input.addEventListener("pointerleave", (e) => e.pointerType === "mouse" && setHover(null));
  input.addEventListener("keydown", (e) => {
    if (e.isComposing) return;
    if (e.key === "Escape" && edited(key)) { e.preventDefault(); restore(key); }
    if (e.key === "Enter") { e.preventDefault(); below(key)?.focus(); }
  });
  return input;
}

function below(key) {
  if (isField(key)) return inputOf(`f:${FIELDS[FIELDS.findIndex(([f]) => f === key.slice(2)) + 1]?.[0]}`);
  const { row, c } = cell(key);
  const next = page.rows[page.rows.indexOf(row) + 1];
  return next && inputOf(`c:${next.id}:${c}`);
}

function renderFields() {
  const group = (names, cls) => h("div", { class: cls }, names.map((f) => {
    const input = bind(h("input", { type: "text", id: `f-${f}`, name: f, value: page.fields[f] ?? "",
      placeholder: page.origFields[f] ? "Blank" : "Not printed", "aria-describedby": `n-${f}` }), `f:${f}`);
    return h("div", { class: `field ${f}` }, h("label", { htmlFor: `f-${f}`, text: LABEL[f] }), input,
      h("div", { class: "note", id: `n-${f}` }));
  }));
  $("who").replaceChildren(group(["invoice_number", "invoice_date"], "who"));
  $("fields").replaceChildren(group(["subtotal", "discount", "tax", "total"], "sum"));
}

/** Figures line up on the right. A leading column of numbers is a position or a count, so it stays left. */
function numeric(c) {
  const filled = page.origRows.map((r) => r.values[c]).filter(Boolean);
  const n = filled.filter((v) => /^[^\p{L}\d]{0,3}\d/u.test(v) && v.length <= 14 && !/\d{4}-\d\d|\d\d[./]\d\d[./]\d/.test(v)).length;
  return c > 0 && filled.length > 0 && n / filled.length > 0.6;
}

function renderTable() {
  const wrap = $("table-wrap");
  if (!page.rows.length) {
    wrap.replaceChildren(h("p", { class: "empty", text: "No line items here. Use Add Row to type them in from the invoice." }));
    return;
  }
  const right = page.columns.map((_, c) => numeric(c));
  const wide = page.columns.map((name, c) => Math.max(...name.split(/\s+/).map((w) => w.length + 1), ...page.rows.map((r) => r.values[c].length)));
  const table = h("table", {},
    h("thead", {}, h("tr", {}, h("th", { scope: "col", class: "n" }, h("span", { class: "sr", text: "Row" })),
      page.columns.map((name, c) => h("th", { scope: "col", class: right[c] ? "r" : "", text: name || `Column ${c + 1}`, translate: false })),
      h("th", { scope: "col", class: "x" }, h("span", { class: "sr", text: "Remove" })))),
    h("tbody", {}, page.rows.map((row, i) => h("tr", { "data-row": row.id, class: row.orig ? "" : "added" },
      h("th", { scope: "row", class: "n", text: String(i + 1) }),
      page.columns.map((name, c) => {
        const key = `c:${row.id}:${c}`;
        const long = wide[c] > 16;
        const input = bind(h(long ? "textarea" : "input", { name: `r${i + 1}c${c + 1}`, value: row.values[c],
          "aria-label": `${name || `Column ${c + 1}`}, row ${i + 1}`, ...(long ? { rows: 1 } : { type: "text" }) }), key);
        input.style.setProperty("--ch", Math.min(Math.max(wide[c], 3), 22));
        if (long) input.addEventListener("input", () => grow(input));
        return h("td", { class: `${right[c] ? "r" : ""}${long ? " long" : ""}` }, input);
      }),
      h("td", { class: "x" }, h("button", { type: "button", "aria-label": `Remove row ${i + 1}`, title: "Remove row",
        text: "×", onclick: () => removeRow(row) }))))));
  wrap.replaceChildren(table);
  growAll();
  hintScroll();
}

function grow(t) { t.style.height = "0"; t.style.height = `${t.scrollHeight}px`; }
function growAll() {
  const all = [...document.querySelectorAll("#table-wrap textarea")];
  all.forEach((t) => { t.style.height = "0"; });
  const tall = all.map((t) => t.scrollHeight);
  all.forEach((t, i) => { t.style.height = `${tall[i]}px`; });
}

/** Says so when columns are out of sight. */
function hintScroll() {
  const w = $("table-wrap");
  $("scroll-hint").hidden = w.scrollWidth <= w.clientWidth + 1;
  w.classList.toggle("more", w.scrollLeft + w.clientWidth < w.scrollWidth - 2);
}
$("table-wrap").addEventListener("scroll", hintScroll, { passive: true });
new ResizeObserver(() => { growAll(); hintScroll(); }).observe($("table-wrap"));

/* ---------- editing ---------- */

function edit(key, value) {
  if (isField(key)) page.fields[key.slice(2)] = value;
  else { const { row, c } = cell(key); row.values[c] = value; }
  paintEdit(key);
  touched();
  // Typing wins over a mouse that happens to rest on another value.
  if (hovered && hovered !== key) { hovered = null; lit(false); } else renderInspect();
}

/** After any change: the review no longer stands, and the figures are checked again. */
function touched(wait = 350) {
  dropUndo();   // taking the older change back now would take this one with it
  page.reviewed = false;
  recheck(page, wait);
  renderStatus();
}

function paintEdit(key) {
  const is = edited(key);
  inputOf(key)?.classList.toggle("edited", is);
  viewer.setEdited(key, is);
  $("restore-all").hidden = !changed(page);
  if (isField(key)) renderNote(key.slice(2));
}

/** "19% 269,80" -> "269,80": the rate was read together with the amount. */
function amountOnly(text) {
  const m = /^\s*\(?[\d.,]+\s*%\)?\s*[:|]?\s*(\S.*)$/.exec(text) ?? /^(.*\S)\s+\(?[\d.,]+\s*%\)?\s*$/.exec(text);
  return m && /\d/.test(m[1]) && !m[1].includes("%") ? m[1] : null;
}

function renderNote(f) {
  const key = `f:${f}`;
  const note = $(`n-${f}`);
  const was = original(key);
  if (edited(key)) {
    note.replaceChildren(h("span", { class: "was" }, h("span", { class: "sr", text: "Edited. It read: " }),
      was ? h("del", { text: was, translate: false }) : "was empty"),
    h("button", { type: "button", class: "link", text: "Restore", "aria-label": `Restore ${LABEL[f]}`, onclick: () => { restore(key); inputOf(key).focus(); } }));
  } else {
    const fix = (f === "tax" || f === "discount") && amountOnly(page.fields[f]);
    note.replaceChildren(...(fix ? [h("span", { class: "hint", text: "Contains the rate" }),
      h("button", { type: "button", class: "fix", onclick: () => { setValue(key, fix); inputOf(key).focus(); } },
        "Keep ", h("b", { text: fix, translate: false }))] : []));
  }
}

function setValue(key, value) {
  const input = inputOf(key);
  if (input) { input.value = value; if (input.tagName === "TEXTAREA") grow(input); }
  edit(key, value);
}

function restore(key) {
  const before = read(key);
  setValue(key, original(key));
  toast(`${labelOf(key)} restored.`, ["Undo", () => { setValue(key, before); inputOf(key)?.focus(); }]);
}

function removeRow(row) {
  const i = page.rows.indexOf(row);
  page.removed.push({ row, before: page.rows.slice(0, i), n: i + 1 });
  page.rows = page.rows.filter((r) => r !== row);
  focused = hovered = null;
  renderData();
  touched(0);
  const next = page.rows[Math.min(i, page.rows.length - 1)];
  (next ? document.querySelector(`[data-row="${next.id}"] .x button`) : $("add-row")).focus();
}

/** Puts the last removed row back below the row it followed. Nothing else changes. */
function undoRemove() {
  const last = page.removed.pop();
  if (!last) return;
  const above = last.before.findLast((r) => page.rows.includes(r));
  page.rows = page.rows.toSpliced(above ? page.rows.indexOf(above) + 1 : 0, 0, last.row);
  renderData();
  touched(0);
  inputOf(`c:${last.row.id}:0`)?.focus();
}

const MAC = /Mac|iPhone|iPad/.test(navigator.platform);
function renderRemoved() {
  const last = page.removed.at(-1);
  $("removed").replaceChildren(...(last ? [h("span", { text: `Row ${last.n} removed.` }),
    h("button", { type: "button", class: "link", text: "Undo", title: MAC ? "⌘Z" : "Ctrl+Z",
      "aria-keyshortcuts": MAC ? "Meta+Z" : "Control+Z", onclick: undoRemove })] : []));
}

$("add-row").addEventListener("click", () => {
  if (page.rows.length >= 1000) return toast("This table is full. It can hold 1,000 rows.");
  if (!page.columns.length) page.columns = ["Description", "Quantity", "Unit price", "Amount"];
  page.rows = [...page.rows, { id: ++rowSeq, values: page.columns.map(() => ""), orig: null, boxes: [] }];
  page.removed = [];
  renderData();
  touched(0);
  inputOf(`c:${page.rows.at(-1).id}:0`).focus();
});

$("restore-all").addEventListener("click", () => {
  const p = page;
  const before = { fields: { ...p.fields }, rows: p.rows.map((r) => [r, [...r.values]]), removed: p.removed };
  p.fields = { ...p.origFields };
  p.rows = p.origRows.map((r) => { r.values = [...r.orig]; return r; });
  p.removed = [];
  focused = hovered = null;
  renderData();
  touched(0);
  // Any later edit takes this Undo away, so it can never overwrite one.
  toast("All values restored.", ["Undo", () => {
    p.fields = before.fields;
    p.rows = before.rows.map(([r, v]) => { r.values = v; return r; });
    p.removed = before.removed;
    renderData();
    touched(0);
    $("restore-all").focus();
  }]);
  $("add-row").focus();
});

addEventListener("keydown", (e) => {
  if (!(MAC ? e.metaKey : e.ctrlKey) || e.shiftKey || e.altKey || e.key.toLowerCase() !== "z") return;
  if (e.target.closest?.("input, textarea")) return;   // the browser's own undo works there
  if (toastUndo) { e.preventDefault(); toastUndo(); } else if (page?.removed.length) { e.preventDefault(); undoRemove(); }
});

$("form").addEventListener("submit", (e) => e.preventDefault());

/* ---------- checking ---------- */

function recheck(p, wait = 0) {
  clearTimeout(p.timer);
  p.release?.();
  const mine = ++p.seq;
  p.state = "checking";
  p.pending = new Promise((done) => {
    p.release = done;
    p.timer = setTimeout(async () => {
      try {
        const got = await api("/api/check", { columns: p.columns, rows: p.rows.map((r) => r.values),
          fields: p.fields, carried: p.carried, original: p.origFields }, 10000);
        if (mine !== p.seq) return done();
        p.checks = got;
        p.lineSum = got.line_sum ?? null;
        p.state = "ok";
      } catch (e) {
        if (mine !== p.seq) return done();
        p.lineSum = null;
        fail(p, e.status === 429 ? "That was a lot of edits at once. Wait a minute, then check again."
          : e.status >= 400 && e.status < 500 ? "A value or the table is larger than the check accepts."
            : "The check did not answer. Try again in a minute.");
      }
      carryOn(p.doc);
      if (p.doc === doc) renderStatus();
      done();
    }, wait);
  });
}

function fail(p, problem) { p.state = "failed"; p.problem = problem; }

/** An invoice prints its total once, so a later page needs the line amounts of the pages before it.
    A page not checked since it was opened is checked now, to learn its sum. */
function carryOn(d) {
  d.pages.forEach((q, i) => {
    const number = q.fields.invoice_number;
    const before = number ? d.pages.slice(0, i).filter((p) => p.fields.invoice_number === number) : [];
    if (before.some((p) => p.state === "failed")) {
      if (q.state === "ok") fail(q, "It needs the line items of an earlier page, and those could not be checked.");
      return;
    }
    const unknown = before.filter((p) => p.lineSum === null);
    if (unknown.length) {
      // Without line_sum in the reply there is nothing to add up, so do not ask again.
      for (const p of unknown) if (p.state === "ok" && !p.asked) { p.asked = true; recheck(p); }
      return;
    }
    const sum = before.reduce((n, p) => n + p.lineSum, 0);
    const moved = Math.abs(sum - q.carried) > 0.005;
    if (moved) { q.carried = sum; q.reviewed = false; }
    if (moved || (before.length && q.state === "failed" && q.problem.startsWith("It needs"))) recheck(q);
  });
}

/** Waits until every page is checked as it stands now, or cannot be. Never blocks an export. */
async function settled(d) {
  for (const p of d.pages) if (p.state === "failed") recheck(p);
  for (let p; (p = d.pages.find((x) => x.state === "checking"));) await p.pending;
  return d.pages.every((p) => p.state === "ok");
}

/** The same reason with other figures or row numbers is the same reason. */
const gist = (m) => m.replace(/^Row\(s\) [\d, ]+:/, "Row(s) #:").replace(/“[^”]*”/g, "“”").replace(/[\d.,]+/g, "#");

/** The first reasons that are no longer given: `lapsed` when the figures behind them are gone, since
    deleting a figure settles nothing. */
function gone(p) {
  const has = (f) => p.fields[f].trim() !== "";
  const out = p.first.messages.filter((m) => !p.checks.messages.some((n) => gist(n) === gist(m))).map((m) => {
    let lapsed = false;
    const rows = rowsIn(m);
    if (rows) {
      lapsed = rows.map((n) => p.origRows[n - 1]).some((r) => r && p.rows.includes(r) &&
        r.values.some((v, c) => r.orig[c].trim() && !v.trim()));
    } else if (/^Line items/.test(m)) lapsed = p.checks.line_items === "not_checked";
    else if (m.startsWith("Subtotal, tax")) lapsed = p.checks.total === "not_checked";
    else if (m.startsWith("The total reads")) lapsed = !has("total");
    else if (m.startsWith("The invoice number reads")) lapsed = !has("invoice_number");
    else if (m.startsWith("A rate was read")) lapsed = ["tax", "discount"].some((f) => p.origFields[f].includes("%") && !has(f));
    return { m, lapsed };
  });
  for (const [k, name] of [["line_items", "line items"], ["total", "totals"]]) {
    if (p.first[k] !== "not_checked" && p.checks[k] === "not_checked" && !out.some((x) => x.lapsed)) {
      out.push({ m: `Sum of the ${name}.`, lapsed: true });
    }
  }
  return out;
}
const rowsIn = (m) => /^Row\(s\) ([\d, ]+):/.exec(m)?.[1].split(",").map(Number);
const lapsed = (p) => gone(p).filter((x) => x.lapsed);
const needsReview = (p) => p.state === "failed" || p.checks.needs_review || p.notes.length > 0 || lapsed(p).length > 0;

function verdict(p) {
  const checked = p.state === "ok";
  return { needs_review: needsReview(p), checked, reviewed: p.reviewed,
    reasons: [...(checked ? [...p.checks.messages, ...lapsed(p).map((x) => `No longer checked: ${x.m}`)]
      : ["The last edit could not be checked."]), ...p.notes] };
}

/** Which value a reason is about, so the page can point at it. */
function aim(message) {
  if (message.startsWith("A rate was read")) return ["tax", "discount"].filter((f) => page.fields[f].includes("%")).map((f) => `f:${f}`);
  if (message.startsWith("The invoice number reads")) return ["f:invoice_number"];
  if (message.startsWith("Subtotal, tax and discount") || message.startsWith("The total reads")) return ["f:total"];
  if (message.startsWith("Line items")) return [page.fields.subtotal ? "f:subtotal" : "f:total"];
  const blank = /^The (\w+) was read and is now blank/.exec(message)?.[1].toLowerCase();
  if (blank in LABEL) return [`f:${blank}`];
  return (rowsIn(message) ?? []).map((n) => page.rows[n - 1]).filter(Boolean)
    .map((r) => `c:${r.id}:${Math.max(r.values.findLastIndex(Boolean), 0)}`);
}

/* ---------- status ---------- */

const CHECK_WORDS = {
  ok: "agree", mismatch: "do not agree", not_checked: "not checked",
};

function renderStatus() {
  const p = page;
  const failed = p.state === "failed";
  const now = failed ? [] : p.checks.messages;   // older reasons no longer describe these values
  const past = failed ? [] : gone(p);
  const open = needsReview(p);
  const flagged = now.length + p.notes.length > 0;
  const mood = p.reviewed ? "done" : failed || (open && !flagged) ? "none" : open ? "bad" : "good";
  const box = $("status");
  const was = box.dataset.mood;
  box.dataset.mood = mood;
  box.dataset.state = p.state;

  const had = new Set([...box.querySelectorAll(".cleared")].map((n) => n.dataset.gist));
  const same = box.dataset.page === `${doc.id}/${p.number}`;
  box.dataset.page = `${doc.id}/${p.number}`;

  const items = [
    ...now.map((m) => {
      const target = aim(m)[0];
      return h("li", {}, h("span", { text: m }), target && [" ", h("button", { type: "button", class: "link",
        text: `Go to ${isField(target) ? LABEL[target.slice(2)] : `Row ${page.rows.indexOf(cell(target).row) + 1}`}`,
        onclick: () => inputOf(target)?.focus() })],
      !p.first.messages.includes(m) && p.first.messages.some((f) => gist(f) === gist(m)) && h("small", { text: " Updated by your edit." }));
    }),
    ...p.notes.map((m) => h("li", {}, h("span", { text: m }), h("small", { text: " About the reading itself, so editing cannot clear it." }))),
    ...past.map(({ m, lapsed: off }) => {
      if (off) return h("li", { class: "lapsed" }, h("span", { text: m }), h("small", { text: " No longer checked, because a figure is missing." }));
      const li = h("li", { class: `cleared${same && !had.has(gist(m)) ? " fresh" : ""}` },
        h("del", { text: m }), h("small", { text: " Cleared by your edit." }));
      li.dataset.gist = gist(m);
      return li;
    }),
  ];

  const head = p.reviewed ? "Reviewed" : failed ? "Not Checked" : mood === "none" ? "Not Fully Checked" : open ? "Needs Review" : "No Problems Found";
  let line = "";
  const points = items.length - past.filter((x) => !x.lapsed).length;
  if (p.reviewed) line = failed ? "You reviewed this page, but its figures were not checked."
    : open ? `You accepted this page with ${points === 1 ? "1 point" : `${points} points`} still open.` : "You checked this page against the invoice.";
  else if (failed) line = "Compare the values with the invoice yourself. You can still export them, marked as not checked.";
  else if (!open) {
    const agree = [p.checks.line_items === "ok" && "line items", p.checks.total === "ok" && "totals"].filter(Boolean);
    line = agree.length === 2 ? "The figures agree with each other. That does not prove they were read correctly, so compare them with the invoice."
      : agree.length ? `The ${agree[0]} agree, but the ${agree[0] === "totals" ? "line items" : "totals"} could not be checked. Compare the values with the invoice.`
        : "Nothing looks wrong, but the sums could not be checked. Compare the values with the invoice.";
  } else if (p.checks.total === "mismatch" && !now.some((m) => m.includes("is now blank")) && !["tax", "discount"].some((f) => p.fields[f].includes("%"))) {
    line = "If these values match the paper, the invoice itself does not add up. Ask the supplier before you pay.";
  }

  const state = p.state === "checking" ? h("span", { class: "checking", text: "Checking…" })
    : failed ? h("span", {}, "Your edits are kept. ", p.problem, " ",
      h("button", { type: "button", class: "link", text: "Check Again", onclick: () => { recheck(p); renderStatus(); } })) : null;

  const review = h("button", { type: "button", id: "review", class: p.reviewed ? "link" : "btn",
    text: p.reviewed ? "Undo Review" : "Mark as Reviewed",
    onclick: () => { p.reviewed = !p.reviewed; renderStatus(); $("review").focus({ preventScroll: true }); } });
  if (p.state !== "checking") {
    const said = `${head}.${p.reviewed || failed ? "" : ` ${[...now, ...p.notes].join(" ")}`}`;
    if ($("live").textContent !== said) $("live").textContent = said;
  }
  const hadFocus = document.activeElement?.id === "review";

  const sums = h("dl", { class: "sums" },
    [["Line items", failed ? "" : p.checks.line_items], ["Totals", failed ? "" : p.checks.total]].map(([k, v]) => h("div", { class: v }, h("dt", { text: k }), h("dd", { text: CHECK_WORDS[v] ?? "not checked" }))));

  const list = items.length ? h("ul", { class: "reasons" }, items) : null;
  box.replaceChildren(
    h("div", { class: "status-main" },
      h("div", { class: "verdict" }, h("h2", { text: head }), state),
      list, line && h("p", { class: "line", text: line }), sums),
    h("div", { class: "status-side" }, p.reviewed && stamp(was !== "done" && same), review));
  if (same && was && was !== mood) box.classList.add("turn"); else box.classList.remove("turn");
  if (hadFocus) $("review").focus({ preventScroll: true });

  // Red pencil: a rate in an amount explains a wrong sum, so ring the cause before the symptom.
  const rate = now.find((m) => m.startsWith("A rate was read"));
  const targets = p.reviewed ? [] : now.filter((m) => !(rate && m.startsWith("Subtotal, tax"))).flatMap(aim);
  document.querySelectorAll(".suspect").forEach((n) => n.classList.remove("suspect"));
  for (const k of targets) inputOf(k)?.classList.add("suspect");
  viewer.ring(targets);
  paintTray();
  renderPageFlags();
  const count = open ? Math.max(now.length + p.notes.length, 1) : 0;
  $("issues").textContent = p.reviewed ? "Reviewed" : p.state === "checking" ? "Checking…" : count ? `${count} ${count === 1 ? "issue" : "issues"} to review` : "No problems found";
  $("issues").dataset.mood = mood;
  $("linesum").textContent = p.lineSum === null ? "not checked" : new Intl.NumberFormat(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(p.lineSum);
  if (!$("json-view").hidden) $("json-view").textContent = asJSON(doc);
}

function renderPageFlags() {
  [...$("pages").children].forEach((b, i) => {
    const flag = needsReview(doc.pages[i]) && !doc.pages[i].reviewed;
    b.classList.toggle("flagged", flag);
    b.setAttribute("aria-label", `Page ${doc.pages[i].number}${flag ? ", needs review" : ""}`);
  });
}

function stamp(fresh) {
  const day = new Intl.DateTimeFormat(undefined, { day: "2-digit", month: "short", year: "numeric" }).format(new Date());
  return h("div", { class: `stamp${fresh ? " fresh" : ""}`, "aria-hidden": "true" }, h("b", { text: "Reviewed" }), h("span", { text: day }));
}

/* ---------- highlight and close-up ---------- */

function setHover(key) {
  hovered = key;
  lit(false);
}

let lastLit = null;
function lit(reveal) {
  const key = hovered ?? focused;
  if (lastLit?.isConnected) lastLit.classList.remove("lit");
  lastLit = key ? inputOf(key) : null;
  lastLit?.classList.add("lit");
  viewer.light(key, reveal);
  renderInspect();
}

function renderInspect() {
  const box = $("inspect");
  const key = hovered ?? focused;
  if (!key || read(key) === undefined) {
    box.replaceChildren(h("p", { class: "idle", text: "Select any value to see where it is printed. Click a marked figure on the invoice to jump to its field." }));
    box.dataset.key = "";
    return;
  }
  const at = boxOf(key);
  const was = original(key);
  const text = h("div", { class: "what" }, h("b", { text: labelOf(key) }),
    h("span", { class: "sub" }, was === undefined ? "Added by you"
      : edited(key) ? ["Read as ", was ? h("del", { text: was, translate: false }) : "empty"]
        : at ? "As printed on the invoice" : read(key) ? "Not located on the page" : "Nothing was read here"));
  // Keep the picture while typing; only the words change.
  const crop = box.dataset.key === `${doc.id}/${page.number}/${key}` ? box.querySelector(".crop") : null;
  box.replaceChildren(...[at && (crop ?? viewer.closeUp(page, at, innerWidth <= 760 ? 150 : innerWidth < 1280 ? 190 : 250, 52)), text,
    edited(key) && h("button", { type: "button", class: "btn small", text: "Restore", onclick: () => { restore(key); inputOf(key)?.focus(); } })].filter(Boolean));
  box.dataset.key = `${doc.id}/${page.number}/${key}`;
}

/* ---------- tray and uploads ---------- */

function renderTray() {
  const at = document.activeElement?.closest?.("#samples a")?.dataset.id;
  const uploads = [...docs.values()].filter((d) => d.kind === "upload").reverse();
  $("samples").replaceChildren(...uploads.map((d) => trayItem({ id: d.id, upload: true, title: d.filename, thumb: d.pages[0].image,
    line: `Your upload, ${count(d.pages.reduce((n, p) => n + p.rows.length, 0))}` })),
  ...samples.map((s) => trayItem({ ...s, line: `${s.language}, ${count(s.items)}` })));
  if (at) $("samples").querySelector(`[data-id="${at}"]`)?.focus();
  markCurrent(doc?.id);
  paintTray();
}
const count = (n) => `${n}\u00a0${n === 1 ? "item" : "items"}`;

function trayItem(s) {
  return h("li", {}, h("a", { href: s.upload ? "#" : `?invoice=${encodeURIComponent(s.id)}`, "data-id": s.id,
    onclick: (e) => {
      if (e.metaKey || e.ctrlKey || e.shiftKey || e.button) return;
      e.preventDefault();
      // On a phone the table is below the fold, so go to it.
      if (doc?.id === s.id && document.body.dataset.view === "work") stay(); else open(s.id);
    } },
  h("img", { src: s.thumb, alt: "", width: 44, height: 62 }),
  h("span", { class: "t" }, h("b", { text: s.title, translate: false }), h("span", { text: s.line }), h("span", { class: "flag" }))));
}

function markCurrent(id) {
  for (const a of $("samples").querySelectorAll("a")) {
    if (a.dataset.id === id) {
      a.setAttribute("aria-current", "true");
      // Along the strip only: the page itself must not move.
      const strip = $("samples"), s = strip.getBoundingClientRect(), r = a.getBoundingClientRect();
      if (r.left < s.left || r.right > s.right) strip.scrollLeft += r.left - s.left - 16;
    } else a.removeAttribute("aria-current");
  }
}

function paintTray() {
  for (const a of $("samples").querySelectorAll("a")) {
    const d = docs.get(a.dataset.id);
    const s = samples.find((x) => x.id === a.dataset.id);
    const flag = a.querySelector(".flag");
    const done = d?.pages.every((p) => p.reviewed);
    const bad = d ? d.pages.some((p) => needsReview(p) && !p.reviewed) : s?.needs_review;
    flag.textContent = done ? "Reviewed" : bad ? "Needs review" : "";
    flag.dataset.mood = done ? "done" : bad ? "bad" : "";
  }
}

let busy = false;
function renderUpload() {
  const on = config?.uploads === "on";
  $("pick").hidden = !on;
  $("pick").disabled = busy;
  $("drop").classList.toggle("off", !on);
  $("drop-hint").hidden = !on;
  $("limits").textContent = !config ? "Uploads are not available right now. Try one of the samples."
    : !on ? "Uploads are off right now. The samples work fully, so try one of those."
      : `Up to ${config.max_mb}\u00a0MB and ${config.max_pages} pages, ${config.per_hour} an hour. We delete the file after processing.${config.notice ? ` ${config.notice}` : ""}`;
}
$("pick").addEventListener("click", () => $("file").click());
$("file").addEventListener("change", () => { const f = $("file").files[0]; $("file").value = ""; if (f) upload(f); });

function uploadError(text) {
  $("upload-error").hidden = !text;
  $("upload-error").textContent = text ?? "";
}

async function upload(file) {
  uploadError(null);
  if (busy) return uploadError("One invoice is still being read. Wait for it to finish, then upload the next.");
  if (config?.uploads !== "on") return uploadError("Uploads are off right now. Try one of the samples.");
  if (!/\.pdf$/i.test(file.name) && file.type !== "application/pdf") return uploadError(`“${file.name}” is not a PDF. Save it as a PDF and upload that.`);
  if (file.size > config.max_mb * 1024 * 1024) return uploadError(`“${file.name}” is larger than ${config.max_mb}\u00a0MB. Upload a smaller PDF.`);
  busy = true;
  setReady(null);
  if (document.body.dataset.view !== "start") showStart(true);
  let elsewhere = false;
  const watch = new AbortController();
  for (const kind of ["pointerdown", "keydown", "wheel"]) addEventListener(kind, () => { elsewhere = true; }, { signal: watch.signal, passive: true });
  renderUpload();
  const began = performance.now();
  let state = "sending", message = "", tick = 0;
  const paint = () => {
    const s = Math.round((performance.now() - began) / 1000);
    const steps = [["sending", "Check the file"], ["queued", "Wait for a free slot"], ["starting", "Start the model"], ["reading", "Read the invoice"]];
    const at = steps.findIndex(([k]) => k === state);
    $("job").querySelector("ol")?.remove();
    clock.textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
    $("job").insertBefore(h("ol", {}, steps.map(([, t], i) => h("li", { class: i < at ? "past" : i === at ? "now" : "", "aria-current": i === at ? "step" : null, text: t }))), said);
    said.textContent = state === "sending" ? "Checking the file… A complex PDF can take a little longer. You can look at the samples meanwhile." : [message, state !== "reading" && "The first invoice after a quiet spell takes about a minute while the model starts.", "You can look at the samples meanwhile."].filter(Boolean).join(" ");
  };
  const clock = h("span", { class: "clock", "aria-hidden": "true" });
  const said = h("p", {});
  $("job").replaceChildren(h("p", { class: "job-name" }, h("b", { text: file.name, translate: false }), clock), said);
  $("job").hidden = false;
  paint();
  tick = setInterval(() => { const s = Math.round((performance.now() - began) / 1000); clock.textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; }, 1000);
  try {
    const body = new FormData();
    body.append("file", file);
    const { job } = await api("/api/extract", body);
    let misses = 0;
    for (;;) {
      let j;
      try { j = await api(`/api/jobs/${encodeURIComponent(job)}`); misses = 0; } catch (e) {
        if ((e.status && e.status < 500) || ++misses > 5) throw e;
        await sleep(2500);
        continue;
      }
      if (j.state === "error") throw new Error(j.message || "The invoice could not be read. Try another PDF.");
      if (j.state === "done") {
        const d = makeDoc({ ...j.result, id: `upload-${Date.now()}`, kind: "upload" });
        if (!d.pages.length) throw new Error("No pages came back for this file. Try another PDF.");
        docs.set(d.id, d);
        renderTray();
        if (elsewhere) {
          setReady(d);
          toast(`${file.name} is ready.`, ["Open", () => open(d.id)]);
        } else {
          await open(d.id);
          toast(`${file.name} is ready.`);
        }
        break;
      }
      if (j.state !== state || (j.message ?? "") !== message) { state = j.state; message = j.message ?? ""; paint(); }
      await sleep(1500);
    }
  } catch (e) {
    uploadError(e.message);
  } finally {
    clearInterval(tick);
    watch.abort();
    busy = false;
    $("job").hidden = true;
    renderUpload();
  }
}

/** A finished upload waits here while the visitor works on something else. */
let ready = null;
function setReady(d) {
  ready = d;
  $("ready").hidden = !d;
  $("ready").replaceChildren(...(d ? [h("span", {}, h("b", { text: d.filename, translate: false }), " is ready."),
    h("button", { type: "button", class: "btn main small", text: "Open", onclick: () => open(d.id).then(() => $("data").focus({ preventScroll: true })) })] : []));
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Drop a file anywhere on the page.
let depth = 0;
const files = (e) => [...(e.dataTransfer?.types ?? [])].includes("Files");
addEventListener("dragenter", (e) => { if (files(e)) { depth++; if (config?.uploads === "on") document.body.classList.add("dragging"); } });
addEventListener("dragleave", (e) => { if (files(e) && --depth <= 0) { depth = 0; document.body.classList.remove("dragging"); } });
addEventListener("dragover", (e) => { if (files(e)) e.preventDefault(); });
addEventListener("drop", (e) => {
  if (!files(e)) return;
  e.preventDefault();
  depth = 0;
  document.body.classList.remove("dragging");
  if (e.dataTransfer.files.length > 1) uploadError("Drop one PDF at a time.");
  else if (e.dataTransfer.files[0]) upload(e.dataTransfer.files[0]);
});

/* ---------- export ---------- */

const stem = (d) => d.filename.replace(/\.pdf$/i, "").replace(/[^\p{L}\p{N}._-]+/gu, "_") || "invoice";
const asJSON = (d) => JSON.stringify(toPayload(d, verdict), null, 2);

/** Always the document that was open at the click, even if another is open by the time it is checked. */
async function exporting(run) {
  const d = doc;
  if (!d) return;
  $("step-review").className = "done";
  $("step-export").className = "now";
  if (d.pages.some((p) => p.state !== "ok")) toast("Checking your last edit first…");
  const checked = await settled(d);
  try { toast((await run(d)) + (checked ? "" : " The last edit could not be checked, so look it over.")); } catch (e) { toast(e.message); }
}
$("csv").addEventListener("click", () => exporting((d) => {
  download(`${stem(d)}.csv`, "text/csv;charset=utf-8", toCSV(d));
  return `${stem(d)}.csv downloaded.${d.pages.some((p) => p.rows.length) ? "" : " It has only headings, because there are no line items."}`;
}));
$("json").addEventListener("click", () => exporting((d) => { download(`${stem(d)}.json`, "application/json", asJSON(d)); return `${stem(d)}.json downloaded.`; }));
$("copy").addEventListener("click", () => exporting(async (d) => {
  try { await navigator.clipboard.writeText(asJSON(d)); } catch { throw new Error("Your browser blocked the copy. Use Download JSON instead."); }
  return `JSON for ${d.filename} copied.`;
}));

/** Each document keeps its own webhook result. */
function renderHook() {
  const { text, cls } = doc.hook ?? { text: "CSV holds one row per line item. JSON holds everything, with the review status.", cls: "" };
  $("hook-out").textContent = text;
  $("hook-out").className = `hook-out ${cls}`;
  $("hook-url").setAttribute("aria-invalid", String(cls === "err"));
  $("hook-go").disabled = doc.sending;
}

$("hook").addEventListener("submit", async (e) => {
  e.preventDefault();
  const d = doc;
  if (!d || d.sending) return;
  const say = (text, cls) => { d.hook = { text, cls }; if (d === doc) renderHook(); };
  let url;
  try { url = new URL($("hook-url").value.trim()); if (url.protocol !== "https:") throw 0; } catch {
    say("Enter a full web address that starts with https://.", "err");
    $("hook-url").focus();
    return;
  }
  d.sending = true;
  say(`Sending to ${url.host}…`, "");
  const checked = await settled(d);
  let r = null, problem = "";
  try { r = await api("/api/webhook", { url: url.href, payload: toPayload(d, verdict) }); } catch (err) { problem = err.message; }
  d.sending = false;
  if (!r) say(problem, "err");
  else if (r.ok) say(`Sent. ${url.host} answered ${r.status}.${checked ? "" : " The last edit is marked as not checked."}`, "ok");
  else say(`${url.host} answered ${r.status}, so it may not have accepted the data. Check the address and try again.`, "err");
});

/* ---------- messages ---------- */

let toastTimer = 0;
let toastUndo = null;
function hideToast() {
  clearTimeout(toastTimer);
  toastUndo = null;
  $("toast").classList.remove("up");
}
const dropUndo = () => { if (toastUndo) hideToast(); };

function toast(text, [label, act] = []) {
  const box = $("toast");
  hideToast();
  const run = () => { hideToast(); act(); };
  if (label === "Undo") toastUndo = run;
  box.replaceChildren(h("span", { text }), ...(act ? [h("button", { type: "button", text: label, onclick: run })] : []));
  box.classList.add("up");
  const arm = () => { toastTimer = setTimeout(() => (box.matches(":hover, :focus-within") ? arm() : hideToast()), act ? 9000 : 5000); };
  arm();
}

function notice(text, retry) {
  $("notice").hidden = !text;
  $("notice").replaceChildren(...(text ? [h("span", { text }), retry && h("button", { type: "button", class: "btn small", text: "Try Again", onclick: retry })].filter(Boolean) : []));
}

addEventListener("beforeunload", (e) => {
  if ([...docs.values()].some((d) => d.kind === "upload" && d.pages.some(changed))) e.preventDefault();
});

/* ---------- start ---------- */

const wanted = () => {
  const q = new URLSearchParams(location.search);
  return [q.get("invoice"), { push: false, pageNo: parseInt(q.get("page"), 10) || 1 }];
};
/** "How It Works" and the skip link only move within the page. Their history entries get the open
    document's name, so that Back finds it. */
function moved(state) {
  if (state?.start) return showStart(false);
  if (!state) return document.body.dataset.view === "work" && doc && remember(false);
  if (state.id === doc?.id && state.page === doc.index + 1) { setView("work"); return stay(); }
  if (state.id.startsWith("upload-") && !docs.has(state.id)) {
    remember(false);
    return notice("That upload is no longer here. Upload the PDF again to see it.");
  }
  open(state.id, { push: false, pageNo: state.page });
}
addEventListener("popstate", (e) => moved(e.state));

async function loadSamples() {
  try { samples = await api("/api/samples"); renderTray(); } catch (e) {
    $("samples").replaceChildren(h("li", { class: "err" }, e.message, " ", h("button", { type: "button", class: "link", text: "Try Again", onclick: loadSamples })));
  }
}
loadSamples();
api("/api/config").then((c) => { config = c; }, () => {}).then(renderUpload);
// Nothing is opened for a new visitor: the page starts with the place to load an invoice.
if (wanted()[0]) open(...wanted());
else history.replaceState({ start: true }, "", location.pathname + location.hash);

$("new").addEventListener("click", () => showStart(true));
$("home").addEventListener("click", (e) => { e.preventDefault(); showStart(true); });
$("try").addEventListener("click", () => open(DEFAULT_ID));
$("issues").addEventListener("click", () => { showJSON(false); $("status").scrollIntoView({ block: "center" }); });
$("to-export").addEventListener("click", () => { document.querySelector(".export").scrollIntoView({ block: "center" }); $("csv").focus({ preventScroll: true }); });
$("as-table").addEventListener("click", () => showJSON(false));
$("as-json").addEventListener("click", () => showJSON(true));

function showJSON(on) {
  $("json-view").hidden = !on;
  $("form").hidden = on;
  $("as-json").setAttribute("aria-pressed", String(on));
  $("as-table").setAttribute("aria-pressed", String(!on));
  if (on && doc) $("json-view").textContent = asJSON(doc);
}
