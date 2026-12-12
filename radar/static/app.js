"use strict";

const KIND = { above: "KURS ÜBER", below: "KURS UNTER", pct_up: "ANSTIEG ≥", pct_down: "FALL ≥" };
const isAbs = (kind) => kind === "above" || kind === "below";
const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];

let stocks = [];
let conf = null;          // saved settings
let defaults = {};
let placeholders = {};
let status = {};
let version = null;       // server change counter, reload data when it changes
let tab = "watch";
let newQuote = null;      // quote of the stock being added
let pendingRender = false;
const expanded = new Set();

// ------------------------------------------------------------------ helpers

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function num(v, digits) {
  if (v == null || isNaN(v)) return "–";
  if (digits == null) digits = Math.abs(v) >= 1 ? 2 : 4;
  return Number(v).toLocaleString("de-DE", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}
function signed(v, digits = 2) {
  return (v >= 0 ? "+" : "−") + num(Math.abs(v), digits);
}
function signedHtml(v, digits = 2) {
  return `<span class="${v >= 0 ? "up" : "down"}">${signed(v, digits)}%</span>`;
}
function parseNum(s) {
  s = String(s ?? "").trim().replace(/\s/g, "");
  if (!s) return null;
  if (s.includes(",")) s = s.replace(/\./g, "").replace(",", ".");
  const v = Number(s);
  return isNaN(v) ? NaN : v;
}
function roundPrice(v) {
  const f = v >= 1 ? 100 : 10000;
  return Math.round(v * f) / f;
}
function fmtTime(iso) {
  if (!iso) return "–";
  const d = new Date(iso);
  const time = d.toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === new Date().toDateString()) return time;
  return d.toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit" }) + ". " + time;
}
function home() {
  return status.home_currency || (conf && conf.home_currency) || "EUR";
}
/** Factor from the stock's currency into `cur`, or null if unknown. */
function rateTo(s, cur) {
  if (!cur || cur === s.currency) return 1;
  if (cur === home() && s.fx_rate) return s.fx_rate;
  return null;
}
/** Distance of the current price to an absolute limit, in percent. */
function distance(r, s) {
  const rate = rateTo(s, r.currency || s.currency);
  if (s.last_price == null || !rate) return null;
  return (r.threshold / (s.last_price * rate) - 1) * 100;
}
/** Current move a percent rule is measuring. */
function change(r, s) {
  const base = r.reference === "week" ? (r.kind === "pct_up" ? s.week_low : s.week_high) : s.prev_close;
  if (s.last_price == null || !base) return null;
  return (s.last_price / base - 1) * 100;
}

function toast(msg, error) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast show" + (error ? " error" : "");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.className = "toast" + (error ? " error" : "")), error ? 5000 : 2200);
}
async function api(method, url, body) {
  const res = await fetch(url, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Fehler ${res.status}`);
  return data;
}
async function run(fn) {
  try { return await fn(); } catch (e) { toast(e.message, true); }
}

// ------------------------------------------------------------------ status, clock, tape

async function poll() {
  status = await api("GET", "/api/status");
  renderStatus();
  if (status.version !== version) {
    version = status.version;
    await loadStocks();
    if (tab === "settings") await loadEvents();
  }
}

function renderStatus() {
  $("#dot").className = "dot" + (status.running ? " running" : "");
  let text;
  if (status.running) {
    text = "PRÜFE KURSE …";
  } else {
    const next = status.next_run_in != null ? ` · NÄCHSTE IN ${Math.max(1, Math.ceil(status.next_run_in / 60))} MIN` : "";
    text = `LETZTE ${fmtTime(status.last_run)}${next}`;
  }
  $("#status-text").textContent = text;
  $("#th-home").textContent = "IN " + home();
  $("#pw-warning").hidden = !status.example_password;
  $("#version").textContent = status.app_version === "dev" ? "Entwicklungsversion" : `v${status.app_version}`;
}

function tickClock() {
  $("#clock").textContent = new Date().toLocaleTimeString("de-DE");
}

let lastTape = "";
function renderTape() {
  const items = stocks
    .filter((s) => s.active && s.last_price != null)
    .map((s) => {
      const chg = s.prev_close ? (s.last_price / s.prev_close - 1) * 100 : null;
      return `<span class="tape-item"><b>${esc(s.ticker)}</b>${num(s.last_price)} ${chg == null ? "" : signedHtml(chg)}</span>`;
    });
  if (!items.length) { $("#tape").hidden = true; return; }
  // repeat short lists so the band is wider than the screen, then double it for a seamless loop
  let once = items.join("");
  for (let n = items.length; n < 14; n += items.length) once += items.join("");
  if (once === lastTape) return;
  lastTape = once;
  $("#tape").hidden = false;
  $("#tape-track").innerHTML = once + once;
  $("#tape-track").style.animationDuration = `${Math.max(30, once.length / 25)}s`;
}

// ------------------------------------------------------------------ watchlist

async function loadStocks() {
  stocks = await api("GET", "/api/stocks");
  renderWatchlist();
  renderTape();
}

function renderWatchlist() {
  // don't destroy a field the user is typing in; render when it loses focus
  const el = document.activeElement;
  if (el && $("#rows").contains(el) && (el.tagName === "SELECT" || (el.tagName === "INPUT" && el.type !== "checkbox"))) {
    pendingRender = true;
    return;
  }
  pendingRender = false;
  const visible = hideInactive ? stocks.filter((s) => !isInactive(s)) : stocks;
  const hidden = stocks.length - visible.length;
  $("#count").textContent = `${visible.length} ${visible.length === 1 ? "WERT" : "WERTE"}`
    + (hidden ? ` · ${hidden} INAKTIVE AUSGEBLENDET` : "");
  let empty = '<div class="empty">NOCH KEINE WERTE · OBEN SUCHEN UND HINZUFÜGEN</div>';
  if (hidden) empty = '<div class="empty">ALLE WERTE SIND INAKTIV · FILTER AUSSCHALTEN, UM SIE ZU SEHEN</div>';
  $("#rows").innerHTML = visible.length ? visible.map(stockRow).join("") : empty;
}

/** Inactive = paused, or none of its rules is active anymore (e.g. fixed limits that fired). */
function isInactive(s) {
  return !s.active || !s.rules.some((r) => r.active);
}

let hideInactive = localStorage.getItem("hideInactive") === "1";
$("#hide-inactive").checked = hideInactive;
$("#hide-inactive").addEventListener("change", (ev) => {
  hideInactive = ev.target.checked;
  localStorage.setItem("hideInactive", hideInactive ? "1" : "0");
  renderWatchlist();
});

function currencyOptions(s, selected) {
  const list = [...new Set([s.currency, home(), selected].filter(Boolean))];
  return list.map((c) => `<option ${c === selected ? "selected" : ""}>${esc(c)}</option>`).join("");
}

function defaultCurrency(s) {
  return conf.default_limit_currency === "home" && rateTo(s, home()) ? home() : s.currency || home();
}

function stockRow(s) {
  const p = s.last_price;
  const chg = p != null && s.prev_close ? (p / s.prev_close - 1) * 100 : null;
  const h = home();
  const homeVal = s.currency !== h && s.fx_rate && p != null ? p * s.fx_rate : null;
  let range = "";
  if (s.week_low != null && s.week_high != null && p != null) {
    const span = s.week_high - s.week_low;
    const pos = span > 0 ? Math.min(100, Math.max(0, ((p - s.week_low) / span) * 100)) : 50;
    range = `<div class="bar"><i style="left:${pos.toFixed(1)}%"></i></div>
             <small><span>${num(s.week_low)}</span><span>${num(s.week_high)}</span></small>`;
  }
  const err = s.last_error ? `<span class="warn" title="${esc(s.last_error)}">⚠ </span>` : "";
  return `<div class="srow ${expanded.has(s.id) ? "open" : ""} ${s.active ? "" : "paused"}" data-stock="${s.id}">
    <div class="srow-main" data-action="toggle">
      <div class="sym"><span class="caret">▶</span><b>${esc(s.ticker)}</b><span class="nm">${esc(s.name)}</span></div>
      <div class="r price">${num(p)}<small>${esc(s.currency || "")}</small></div>
      <div class="r">${chg == null ? "–" : `<span class="chg ${chg >= 0 ? "up" : "down"}">${signed(chg)}%</span>`}</div>
      <div class="r c-home">${homeVal == null ? "" : `${num(homeVal)}<small>${esc(h)}</small>`}</div>
      <div class="range">${range}</div>
      <div class="chips">
        <label class="sw sw-stock" title="${s.active ? "Aktiv – klicken zum Pausieren" : "Pausiert – klicken zum Aktivieren"}"><input type="checkbox" data-stock-active ${s.active ? "checked" : ""}><span></span></label>
        ${s.rules.map((r) => chip(r, s)).join("") || '<span class="muted small">KEINE REGELN</span>'}
      </div>
      <div class="r c-time">${s.active ? err + fmtTime(s.last_checked) : "PAUSIERT"}</div>
    </div>
    ${expanded.has(s.id) ? detail(s) : ""}
  </div>`;
}

function chip(r, s) {
  const hit = r.last_fired_at && Date.now() - new Date(r.last_fired_at) < 86400000;
  const cls = `chip${r.active ? "" : " off"}${hit ? " hit" : ""}`;
  if (isAbs(r.kind)) {
    const cur = r.currency || s.currency || "";
    const d = distance(r, s);
    const arrow = r.kind === "above" ? '<span class="ar-up">▲</span>' : '<span class="ar-down">▼</span>';
    return `<span class="${cls}" title="${KIND[r.kind]} ${num(r.threshold)} ${esc(cur)}${r.active ? "" : " (inaktiv)"}">${arrow}${num(r.threshold)} ${esc(cur)}${d == null ? "" : `<em>${signed(d, 1)}%</em>`}</span>`;
  }
  const ref = r.reference === "week" ? (r.kind === "pct_up" ? "zum Wochentief" : "zum Wochenhoch") : "zum Vortag";
  const sign = r.kind === "pct_up" ? '<span class="ar-up">+' : '<span class="ar-down">−';
  return `<span class="${cls}" title="${KIND[r.kind]} ${num(r.threshold, 1)} % ${ref}${r.active ? "" : " (inaktiv)"}">${sign}${num(r.threshold, 1)}%</span><em>${r.reference === "week" ? "WOCHE" : "TAG"}</em></span>`;
}

function detail(s) {
  return `<div class="detail">
    ${s.rules.map((r) => ruleEdit(r, s)).join("")}
    <div class="detail-actions">
      <select data-new="kind">${Object.entries(KIND).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}</select>
      <input class="num" data-new="threshold" inputmode="decimal" placeholder="WERT">
      <select data-new="currency">${currencyOptions(s, defaultCurrency(s))}</select>
      <button type="button" class="btn" data-action="add-rule">+ REGEL</button>
      <span class="grow"></span>
      <button type="button" class="btn" data-action="rename">UMBENENNEN</button>
      <button type="button" class="btn btn-danger" data-action="delete-stock">LÖSCHEN</button>
    </div>
  </div>`;
}

function ruleEdit(r, s) {
  const abs = isAbs(r.kind);
  const cur = r.currency || s.currency || "";
  const unit = abs
    ? `<select data-f="currency" title="Währung des Limits">${currencyOptions(s, cur)}</select>`
    : `<span class="muted">%</span>
       <select data-f="reference">
         <option value="prev_close" ${r.reference === "prev_close" ? "selected" : ""}>ZUM VORTAG</option>
         <option value="week" ${r.reference === "week" ? "selected" : ""}>${r.kind === "pct_up" ? "ZUM WOCHENTIEF" : "ZUM WOCHENHOCH"}</option>
       </select>`;
  const auto = abs
    ? `<label class="chk" title="Dynamisch: Nach einer Meldung wandern oberes und unteres Limit mit dem Kurs mit (± Abstand). Fehlt die Gegenseite, wird sie angelegt. Ohne Haken wird die Regel nach der Meldung deaktiviert.">
         <input type="checkbox" data-f="auto_adjust" ${r.auto_adjust ? "checked" : ""}> DYNAMISCH</label>
       ${r.auto_adjust ? `<input class="num-s" data-f="adjust_pct" value="${num(r.adjust_pct, 1)}" inputmode="decimal" title="Abstand des neuen Limits"><span class="muted">%</span>` : ""}`
    : `<label class="chk" title="Höchstens eine Meldung pro Handelstag. Ohne Haken wird die Regel nach der ersten Meldung deaktiviert.">
         <input type="checkbox" data-f="auto_adjust" ${r.auto_adjust ? "checked" : ""}> TÄGLICH WIEDERHOLEN</label>`;
  const d = abs ? distance(r, s) : change(r, s);
  const dist = d == null ? "" : `${abs ? "ABSTAND" : "AKTUELL"} ${signedHtml(d, 1)}`;
  return `<div class="rule-edit ${r.active ? "" : "off"}" data-rule="${r.id}">
    <label class="sw keep" title="Regel aktiv"><input type="checkbox" data-f="active" ${r.active ? "checked" : ""}><span></span></label>
    <span class="r-kind">${KIND[r.kind]}</span>
    <input class="num" data-f="threshold" value="${num(r.threshold, abs ? undefined : 1)}" inputmode="decimal">
    <span class="r-unit">${unit}</span>
    <span class="r-auto">${auto}</span>
    <span class="r-dist">${dist}</span>
    <span class="r-fired">${r.last_fired_at ? "AUSGELÖST " + fmtTime(r.last_fired_at) : ""}</span>
    <button type="button" class="btn-x keep" data-action="delete-rule" title="Regel löschen">✕</button>
  </div>`;
}

$("#rows").addEventListener("focusout", () => setTimeout(() => pendingRender && renderWatchlist(), 0));

$("#rows").addEventListener("change", (ev) => {
  const el = ev.target;
  if (el.matches("[data-stock-active]")) {
    const s = stocks.find((x) => x.id == el.closest("[data-stock]").dataset.stock);
    run(async () => {
      await api("PATCH", `/api/stocks/${s.id}`, { active: el.checked });
      toast(el.checked ? `${s.ticker} wird wieder überwacht` : `${s.ticker} pausiert`);
      await loadStocks();
    });
    return;
  }
  if (el.dataset.new === "kind") {
    el.closest(".detail-actions").querySelector('[data-new="currency"]').hidden = !isAbs(el.value);
    return;
  }
  const row = el.closest("[data-rule]");
  if (!row || !el.dataset.f) return;
  const s = stocks.find((x) => x.id == el.closest("[data-stock]").dataset.stock);
  const r = s.rules.find((x) => x.id == row.dataset.rule);
  let body, note = "Gespeichert";

  if (el.type === "checkbox") {
    body = { [el.dataset.f]: el.checked };
  } else if (el.dataset.f === "currency") {
    // keep the limit's meaning: convert the value into the new currency
    const from = rateTo(s, r.currency || s.currency), to = rateTo(s, el.value);
    body = { currency: el.value };
    if (from && to) {
      body.threshold = roundPrice((r.threshold / from) * to);
      note = `Limit umgerechnet: ${num(r.threshold)} ${r.currency || s.currency} → ${num(body.threshold)} ${el.value}`;
    }
  } else if (el.tagName === "SELECT") {
    body = { [el.dataset.f]: el.value };
  } else {
    const v = parseNum(el.value);
    if (!(v > 0)) { toast("Bitte eine positive Zahl eingeben", true); return; }
    body = { [el.dataset.f]: v };
  }
  if (el.type !== "checkbox") el.blur();
  run(async () => {
    await api("PATCH", `/api/rules/${r.id}`, body);
    toast(note);
    await loadStocks();
  });
});

$("#rows").addEventListener("keydown", (ev) => {
  if (ev.key === "Enter" && ev.target.matches("[data-new='threshold']")) {
    ev.target.closest(".detail-actions").querySelector("[data-action='add-rule']").click();
  }
});

$("#rows").addEventListener("click", (ev) => {
  if (ev.target.closest(".sw-stock")) return; // the on/off switch must not open the row
  const target = ev.target.closest("[data-action]");
  if (!target) return;
  const s = stocks.find((x) => x.id == target.closest("[data-stock]").dataset.stock);
  const action = target.dataset.action;

  if (action === "toggle") {
    expanded.has(s.id) ? expanded.delete(s.id) : expanded.add(s.id);
    renderWatchlist();
  } else if (action === "delete-rule") {
    if (!confirm("Regel löschen?")) return;
    run(async () => { await api("DELETE", `/api/rules/${target.closest("[data-rule]").dataset.rule}`); await loadStocks(); });
  } else if (action === "delete-stock") {
    if (!confirm(`${s.name} mit allen Regeln löschen?`)) return;
    run(async () => { await api("DELETE", `/api/stocks/${s.id}`); expanded.delete(s.id); await loadStocks(); });
  } else if (action === "rename") {
    const name = prompt("Neuer Name", s.name);
    if (!name) return;
    run(async () => { await api("PATCH", `/api/stocks/${s.id}`, { name }); await loadStocks(); });
  } else if (action === "add-rule") {
    const box = target.closest(".detail-actions");
    const kind = $("[data-new='kind']", box).value;
    const threshold = parseNum($("[data-new='threshold']", box).value);
    if (!(threshold > 0)) return toast("Bitte einen Wert eingeben", true);
    const body = {
      kind, threshold,
      auto_adjust: conf.default_auto_adjust,
      adjust_pct: conf.default_adjust_pct,
      reference: conf.default_reference,
    };
    if (isAbs(kind)) body.currency = $("[data-new='currency']", box).value;
    run(async () => {
      await api("POST", `/api/stocks/${s.id}/rules`, body);
      toast("Regel hinzugefügt");
      await loadStocks();
    });
  }
});

// ------------------------------------------------------------------ search & add

$("#cmd").addEventListener("submit", (ev) => {
  ev.preventDefault();
  const q = $("#cmd-q").value.trim();
  if (!q) return;
  run(async () => {
    $("#results").innerHTML = '<div class="muted">SUCHE …</div>';
    const hits = await api("GET", `/api/search?q=${encodeURIComponent(q)}`);
    const direct = /^[\w.^=-]{1,15}$/.test(q) && !hits.some((h) => h.ticker.toUpperCase() === q.toUpperCase())
      ? [{ ticker: q.toUpperCase(), name: "Ticker direkt verwenden", exchange: "", type: "" }] : [];
    const all = [...hits, ...direct];
    $("#results").innerHTML = all.length
      ? all.map((h) => `<button type="button" data-ticker="${esc(h.ticker)}"><b>${esc(h.ticker)}</b><span>${esc(h.name)}</span><span class="muted">${esc([h.exchange, h.type].filter(Boolean).join(" · "))}</span></button>`).join("")
      : '<div class="muted">NICHTS GEFUNDEN</div>';
  });
});

$("#results").addEventListener("click", (ev) => {
  const btn = ev.target.closest("button[data-ticker]");
  if (!btn) return;
  btn.disabled = true;
  run(async () => {
    try {
      openNew(await api("POST", "/api/lookup", { ticker: btn.dataset.ticker }));
    } finally {
      btn.disabled = false;
    }
  });
});

function openNew(q) {
  newQuote = q;
  $("#results").innerHTML = "";
  const form = $("#new-panel");
  form.reset();
  form.hidden = false;
  const chg = (q.price / q.prev_close - 1) * 100;
  const h = home();
  $("#new-ticker").textContent = q.ticker;
  $("#new-quote").innerHTML = `${num(q.price)} ${esc(q.currency || "")} ${signedHtml(chg)}`
    + (q.fx_rate && q.currency !== h ? ` <span class="muted">≈ ${num(q.price * q.fx_rate)} ${esc(h)}</span>` : "")
    + ` <span class="muted">· 5T ${num(q.week_low)} – ${num(q.week_high)}</span>`;
  $("#new-name").value = q.name;
  const currencies = [...new Set([q.currency, q.fx_rate ? h : null].filter(Boolean))];
  const preferred = conf.default_limit_currency === "home" && q.fx_rate ? h : q.currency;
  $("#new-currency").innerHTML = currencies.map((c) => `<option ${c === preferred ? "selected" : ""}>${esc(c)}</option>`).join("");
  $("#new-reference").value = conf.default_reference;
  $("#new-auto").checked = conf.default_auto_adjust;
  $("#new-adjust").value = num(conf.default_adjust_pct, 1);
  updateHints();
  if (stocks.some((s) => s.ticker === q.ticker)) toast(`${q.ticker} ist schon in der Liste, neue Regeln werden ergänzt`);
  $("#new-above").focus();
}

function updateHints() {
  if (!newQuote) return;
  const cur = $("#new-currency").value;
  const rate = cur === newQuote.currency ? 1 : newQuote.fx_rate;
  $$("[data-hint]").forEach((h) => (h.textContent = rate ? `aktuell ${num(newQuote.price * rate)} ${cur}` : ""));
}
$("#new-currency").addEventListener("change", updateHints);
$("#new-cancel").addEventListener("click", () => { $("#new-panel").hidden = true; newQuote = null; });

$("#new-panel").addEventListener("submit", (ev) => {
  ev.preventDefault();
  const common = {
    reference: $("#new-reference").value,
    auto_adjust: $("#new-auto").checked,
    adjust_pct: parseNum($("#new-adjust").value) || conf.default_adjust_pct,
  };
  const rules = [];
  for (const kind of Object.keys(KIND)) {
    const v = parseNum($(`#new-${kind}`).value);
    if (v == null) continue;
    if (!(v > 0)) return toast(`${KIND[kind]}: ungültiger Wert`, true);
    rules.push({ ...common, kind, threshold: v, ...(isAbs(kind) ? { currency: $("#new-currency").value } : {}) });
  }
  if (!rules.length) return toast("Mindestens eine Regel ausfüllen", true);
  run(async () => {
    const res = await api("POST", "/api/stocks", { ticker: newQuote.ticker, name: $("#new-name").value, rules });
    toast(`${newQuote.ticker} hinzugefügt`);
    expanded.add(res.id);
    $("#new-panel").hidden = true;
    $("#cmd-q").value = "";
    newQuote = null;
    await loadStocks();
  });
});

// ------------------------------------------------------------------ settings

async function loadSettings() {
  const d = await api("GET", "/api/settings");
  conf = d.values;
  defaults = d.defaults;
  placeholders = d.placeholders;
}

function fillSettings(values) {
  $$("#tab-settings [data-key]").forEach((el) => {
    const v = values[el.dataset.key];
    if (v === undefined) return;
    if (el.type === "checkbox") el.checked = !!v;
    else if (el.dataset.scale) el.value = num(v / Number(el.dataset.scale), 0);
    else if (el.dataset.type === "number") el.value = num(v, 1);
    else el.value = v;
  });
  updateDirty();
}

function collectSettings() {
  const out = {};
  $$("#tab-settings [data-key]").forEach((el) => {
    const key = el.dataset.key;
    if (el.type === "checkbox") out[key] = el.checked;
    else if (el.dataset.scale) out[key] = Math.round(parseNum(el.value) * Number(el.dataset.scale));
    else if (el.dataset.type === "number") out[key] = parseNum(el.value);
    else out[key] = el.value;
  });
  return out;
}

function isDirty() {
  const now = collectSettings();
  return Object.keys(now).some((k) => String(now[k]) !== String(conf[k]));
}

function updateDirty() {
  const minutes = parseNum($("[data-key='check_interval']").value);
  $("#interval-note").classList.toggle("warn", minutes != null && minutes < 5);
  const dirty = isDirty();
  $("#savebar").classList.toggle("dirty", dirty);
  $("#dirty").textContent = dirty ? "UNGESPEICHERTE ÄNDERUNGEN" : "ALLE ÄNDERUNGEN GESPEICHERT";
  $("#btn-save").disabled = !dirty;
}

let previewTimer;
function schedulePreview() {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(renderPreview, 300);
}

function prettyBody(body) {
  try { return JSON.stringify(JSON.parse(body), null, 2); } catch { return body; }
}

async function renderPreview() {
  const pre = $("#preview-request");
  try {
    const d = await api("POST", "/api/settings/preview", collectSettings());
    for (const [kind, msg] of Object.entries(d.messages)) $(`[data-preview="${kind}"]`).textContent = msg;
    const r = d.request;
    pre.classList.remove("err");
    pre.innerHTML = `<span class="k">${esc(r.method)}</span> ${esc(r.url)}\n`
      + Object.entries(r.headers).map(([k, v]) => `<span class="k">${esc(k)}:</span> ${esc(v)}`).join("\n")
      + `\n\n${esc(prettyBody(r.body))}`;
  } catch (e) {
    pre.classList.add("err");
    pre.textContent = e.message;
  }
}

function renderPlaceholders() {
  $("#placeholders").innerHTML = Object.entries(placeholders)
    .map(([k, desc]) => `<button type="button" data-ph="${esc(k)}" title="${esc(desc)}">{${esc(k)}}</button>`)
    .join("");
}

let lastTemplateField = null;
$("#tab-settings").addEventListener("focusin", (ev) => {
  if (ev.target.matches("[data-template]")) lastTemplateField = ev.target;
});

$("#placeholders").addEventListener("click", (ev) => {
  const btn = ev.target.closest("[data-ph]");
  if (!btn) return;
  const field = lastTemplateField || $("[data-key='msg_above']");
  const text = `{${btn.dataset.ph}}`;
  const a = field.selectionStart ?? field.value.length, b = field.selectionEnd ?? a;
  field.value = field.value.slice(0, a) + text + field.value.slice(b);
  field.focus();
  field.selectionStart = field.selectionEnd = a + text.length;
  field.dispatchEvent(new Event("input", { bubbles: true }));
});

$("#tab-settings").addEventListener("input", (ev) => {
  if (!ev.target.dataset.key) return;
  updateDirty();
  schedulePreview();
});
$("#tab-settings").addEventListener("change", (ev) => {
  if (!ev.target.dataset.key) return;
  updateDirty();
  schedulePreview();
});

$("#tab-settings").addEventListener("click", (ev) => {
  const btn = ev.target.closest("[data-reset]");
  if (!btn) return;
  const values = {};
  btn.dataset.reset.split(",").forEach((k) => (values[k] = defaults[k]));
  fillSettings({ ...collectSettings(), ...values });
  schedulePreview();
  toast("Standardwerte eingesetzt – zum Übernehmen speichern");
});

$("#btn-save").addEventListener("click", () => run(async () => {
  const d = await api("PUT", "/api/settings", collectSettings());
  conf = d.values;
  fillSettings(conf);
  toast("Einstellungen gespeichert");
  await poll();
  renderWatchlist();
}));

$("#btn-test").addEventListener("click", () => run(async () => {
  await api("POST", "/api/test-notify", collectSettings());
  toast("Testnachricht gesendet");
}));

$$("[data-theme-set]").forEach((btn) => btn.addEventListener("click", () => setTheme(btn.dataset.themeSet)));

function setTheme(theme) {
  localStorage.setItem("theme", theme);
  document.documentElement.dataset.theme = theme;
  $$("[data-theme-set]").forEach((b) => b.classList.toggle("active", b.dataset.themeSet === theme));
}

async function loadEvents() {
  const events = await api("GET", "/api/events?limit=100");
  $("#events").innerHTML = events.length
    ? events.map((e) => {
        const tip = e.sent ? "zugestellt" : `${e.error || "nicht zugestellt"}${e.kind === "alert" ? " – wird erneut versucht" : ""}`;
        return `<div class="ev">
          <span class="t">${fmtTime(e.created_at)}</span>
          <span class="tk">${esc(e.ticker || (e.kind === "test" ? "TEST" : ""))}</span>
          <span>${esc(e.message)}</span>
          <span class="st" title="${esc(tip)}">${e.sent ? '<span class="up">✓</span>' : '<span class="down">✕</span>'}</span>
        </div>`;
      }).join("")
    : '<div class="empty">NOCH KEINE MELDUNGEN</div>';
}

// ------------------------------------------------------------------ tabs & start

function showTab(name) {
  tab = name;
  $$("[data-page]").forEach((p) => (p.hidden = p.dataset.page !== name));
  $$("[data-tab]").forEach((a) => a.classList.toggle("active", a.dataset.tab === name));
  if (name === "settings") {
    if (!isDirty()) fillSettings(conf);
    renderPreview();
    run(loadEvents);
  }
}

window.addEventListener("hashchange", () => showTab(location.hash === "#settings" ? "settings" : "watch"));

document.addEventListener("keydown", (ev) => {
  if (ev.target.closest("input, textarea, select") || ev.ctrlKey || ev.metaKey || ev.altKey) return;
  if (ev.key === "1") location.hash = "#watch";
  if (ev.key === "2") location.hash = "#settings";
  if (ev.key === "/") { ev.preventDefault(); location.hash = "#watch"; $("#cmd-q").focus(); }
});

$("#btn-check").addEventListener("click", () => run(async () => {
  await api("POST", "/api/check");
  toast("Prüfung gestartet");
  setTimeout(() => poll().catch(() => {}), 800);
}));

(async function start() {
  setTheme(localStorage.getItem("theme") || "dark");
  tickClock();
  setInterval(tickClock, 1000);
  await run(loadSettings);
  if (!conf) return;
  renderPlaceholders();
  fillSettings(conf);
  showTab(location.hash === "#settings" ? "settings" : "watch");
  const safePoll = () => poll().catch(() => ($("#dot").className = "dot error"));
  await safePoll();
  setInterval(safePoll, 4000);
})();
