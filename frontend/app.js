/* Night Watch demo dashboard. Plain JS, no build step, no libraries.
 * Plays a scenario (frontend/scenarios/*.json) against the real service: every event goes to
 * POST /decide, and after each step GET /demo/sessions/{id} gives the night's state.
 * Optional ?api=https://other-host to talk to another server (that server must allow CORS). */
"use strict";

const API = (new URLSearchParams(location.search).get("api") || "").replace(/\/$/, "");
const $ = (id) => document.getElementById(id);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const fmt = (n) => (n === null || n === undefined ? "—" : Number(n).toLocaleString("en-IN"));
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const DECISIONS = {
  APPROVE: ["s-approve", "✓", "Approve"],
  HOLD: ["s-hold", "⏸", "Hold"],
  DECLINE: ["s-decline", "✕", "Decline"],
  ACK: ["s-ack", "•", "Ack"],
};
const REASONS = {
  ACCOUNT_TAKEOVER: "Account takeover", MULE_ACTIVITY: "Mule activity",
  SOCIAL_ENGINEERING_SCAM: "Social engineering scam", CARD_TESTING: "Card testing",
  DORMANT_REACTIVATION: "Dormant reactivation", NONE: "No fraud reason",
  ACCOUNT_FROZEN: "Account frozen", INSUFFICIENT_FUNDS: "Insufficient funds",
  HOLD_CAPACITY_EXCEEDED: "Hold capacity used up",
};
const ERRORS = {
  MALFORMED_JSON: "The body is not a JSON object.",
  MISSING_FIELD: "A required field is missing or null.",
  INVALID_FIELD: "A field has the wrong type or an impossible value.",
  UNKNOWN_TYPE: "The event type is not one the service knows.",
  UNKNOWN_SESSION: "No SESSION_START has been seen for this session.",
  UNKNOWN_ACCOUNT: "The account is not in this night's configuration.",
  PAYLOAD_MISMATCH: "This seq was already used by an event with different content.",
  STALE_SEQ: "This seq was given up after waiting gap_timeout_ms; a late copy is refused.",
  COMPILATION_FAILED: "The ruleset could not be compiled.",
  NETWORK: "The service could not be reached.",
};
const TYPES = {
  SESSION_START: "Night starts", SESSION_END: "Night ends", RULES_UPDATE: "Rules update",
  TRANSFER: "Transfer", MFS_CASHOUT: "MFS cash-out", CARD_TXN: "Card payment", BILL_PAY: "Bill payment",
  LOGIN: "Login", DEVICE_CHANGE: "Device change", SIM_SWAP: "SIM swap", PASSWORD_RESET: "Password reset",
  BENEFICIARY_ADD: "Beneficiary added", SALARY_CREDIT: "Salary credit", REMITTANCE_IN: "Remittance in",
  ANALYST_VERDICT: "Analyst verdict",
};
const OPS = { eq: "=", neq: "≠", gt: ">", gte: "≥", lt: "<", lte: "≤", in: "is one of", not_in: "is none of",
  contains_any: "contains any of", is_missing: "is missing" };
const GRADED = ["decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts", "error"];

const S = {
  scenarios: [], scenario: null, night: null, groups: [], gi: 0, sid: null,
  rows: [], snap: null, playing: false, busy: false, selected: null,
  offset: 0, seqMap: {}, custom: false, lastTs: null, resetAfter: false,
};

/* ---------------------------------------------------------------- API */
async function post(ev) {
  try {
    const r = await fetch(API + "/decide", { method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify(ev) });
    return { status: r.status, body: await r.json() };
  } catch (e) {
    return { status: 0, body: { error: "NETWORK" } };
  }
}

async function refreshSnapshot() {
  try {
    const r = await fetch(API + "/demo/sessions/" + encodeURIComponent(S.sid));
    S.snap = r.ok ? await r.json() : null;
  } catch (e) { /* keep the last one */ }
}

async function checkHealth() {
  const el = $("health");
  try {
    const r = await fetch(API + "/health", { cache: "no-store" });
    const ok = r.ok && (await r.json()).status === "ok";
    el.className = "health " + (ok ? "ok" : "down");
    el.querySelector(".label").textContent = ok ? "Service online" : "Service not healthy";
  } catch (e) {
    el.className = "health down";
    el.querySelector(".label").textContent = "Service offline";
  }
}

/* ---------------------------------------------------------------- scenario */
function buildGroups(night) {
  const dels = night.deliveries, out = [];
  let i = 0;
  while (i < dels.length) {
    const d = dels[i];
    if (d.wave === "seq") { out.push([d]); i++; continue; }
    let j = i;
    while (j < dels.length && dels[j].wave === d.wave && dels[j].block === d.block) j++;
    const group = dels.slice(i, j);
    const wave = (night.waves || []).find((w) => w.kind === d.wave);
    if (wave && wave.order) {
      const pos = (g) => { const k = wave.order.indexOf(g.event.seq); return k < 0 ? 99 : k; };
      group.sort((a, b) => pos(a) - pos(b));
    }
    out.push(group);
    i = j;
  }
  return out;
}

async function loadScenarios() {
  const r = await fetch("scenarios/index.json");
  S.scenarios = await r.json();
  const box = $("scenarios");
  box.innerHTML = "";
  S.scenarios.forEach((sc, i) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "scenario";
    b.setAttribute("role", "radio");
    b.innerHTML = `<b>${esc(sc.title)}</b><span>${esc(sc.description)}</span>`;
    b.addEventListener("click", () => selectScenario(i));
    box.appendChild(b);
  });
  await selectScenario(0);
}

async function selectScenario(i) {
  if (S.playing || S.busy) return;
  S.scenario = S.scenarios[i];
  [...$("scenarios").children].forEach((b, k) => b.setAttribute("aria-checked", String(k === i)));
  const r = await fetch("scenarios/" + S.scenario.file);
  S.night = await r.json();
  reset();
}

function reset() {
  S.playing = false;
  S.sid = "DEMO-" + Math.random().toString(36).slice(2, 8).toUpperCase();
  S.groups = buildGroups(S.night);
  S.gi = 0; S.rows = []; S.snap = null; S.selected = null;
  S.offset = 0; S.seqMap = {}; S.custom = false; S.lastTs = null;
  $("narration").innerHTML = `<p class="muted">Press <b>Play</b> or <b>Step</b>. Each event goes to the real <code>/decide</code> endpoint.</p>`;
  render();
}

/* Clone a scenario event for this run: own session id, seq shifted past any events you sent yourself. */
function prepare(d) {
  const ev = JSON.parse(JSON.stringify(d.event));
  ev.session_id = S.sid;
  const orig = ev.seq;
  ev.seq = S.seqMap[orig] || orig + S.offset; // a resend keeps the seq its first copy was sent with
  S.seqMap[orig] = ev.seq;
  if (typeof ev.ref_seq === "number") ev.ref_seq = S.seqMap[ev.ref_seq] || ev.ref_seq + S.offset;
  return ev;
}

async function sendGroup(items) {
  const ooo = items.length > 1;
  const newRows = items.map(({ ev, note, expected }) => {
    const tags = [];
    if (S.rows.some((r) => r.ev.seq === ev.seq)) tags.push("resend");
    if (ooo) tags.push("out of order");
    const row = { n: S.rows.length + 1, ev, note, expected: S.custom ? null : expected, tags, pending: true, fresh: true };
    S.rows.push(row);
    return row;
  });
  narrate(newRows);
  render();
  await Promise.all(newRows.map(async (row, k) => {
    await sleep(k * 150); // arrive in this order, but do not wait for each other's answers
    const res = await post(row.ev);
    row.status = res.status; row.body = res.body; row.pending = false;
    render();
  }));
  for (const row of newRows) if (row.ev.ts > (S.lastTs || "")) S.lastTs = row.ev.ts;
  await refreshSnapshot();
  for (const row of newRows) row.rules = S.snap ? S.snap.rules : null;
  if (S.selected === null || S.playing) S.selected = newRows[newRows.length - 1].n;
  render();
}

async function stepOnce() {
  if (S.gi >= S.groups.length) return false;
  S.busy = true; render();
  const group = S.groups[S.gi++];
  await sendGroup(group.map((d) => ({ ev: prepare(d), note: d.note,
    expected: "status" in d ? { status: d.status, body: d.body } : null })));
  S.busy = false;
  if (S.resetAfter) { S.resetAfter = false; reset(); return false; }
  render();
  return S.gi < S.groups.length;
}

async function play() {
  if (S.playing) { S.playing = false; render(); return; }
  if (S.gi >= S.groups.length) reset();
  S.playing = true; render();
  while (S.playing) {
    const more = await stepOnce();
    if (!more) break;
    await sleep(Number($("speed").value));
  }
  S.playing = false; render();
}

function narrate(rows) {
  const lines = rows.map((r) => {
    const what = TYPES[r.ev.type] || r.ev.type;
    return `<p><span class="seq">#${r.ev.seq}</span><b>${esc(what)}.</b> ${esc(r.note || "")}</p>`;
  });
  if (rows.length > 1) lines.unshift(`<p class="muted">These ${rows.length} events arrive out of order, close together.</p>`);
  $("narration").innerHTML = lines.join("");
}

/* ---------------------------------------------------------------- your own transfer */
function addMinutes(ts, m) {
  const d = new Date(Date.parse(ts) + m * 60000 + 6 * 3600000);
  return d.toISOString().slice(0, 19) + "+06:00";
}

function customerFor(acc) {
  for (let i = S.rows.length - 1; i >= 0; i--) {
    const e = S.rows[i].ev;
    if (e.account_id === acc && e.customer) return e.customer;
  }
  const cid = (S.snap && S.snap.customers[acc]) || "C-" + acc;
  return { id: cid, segment: "GENERAL", age_band: "26-35", avg_monthly_out: 30000, home_geo: "Dhaka",
    account_age_days: 365, last_active_days: 1 };
}

async function sendOwn(e) {
  e.preventDefault();
  if (!canCompose()) return;
  const acc = $("cAccount").value, amount = Math.floor(Number($("cAmount").value));
  if (!(amount > 0)) { $("cHint").textContent = "Enter an amount above 0."; return; }
  const known = S.rows.map((r) => r.ev.counterparty).filter((c) => c && c.first_seen);
  const cp = $("cPayee").value === "known"
    ? (known[0] || { account_id: "X-310", bank: "Eastern Bank", name: "Hall Canteen", first_seen: "2026-01-01" })
    : { account_id: "X-NEW-" + (S.rows.length + 1), bank: "City Bank", name: "New Payee", first_seen: null };
  const prevDevice = [...S.rows].reverse().find((r) => r.ev.account_id === acc && r.ev.device_id);
  const seq = Math.max(0, ...S.rows.map((r) => r.ev.seq)) + 1;
  const ts = addMinutes(S.lastTs, 1);
  const ev = { session_id: S.sid, seq, received_at: ts, ts, type: "TRANSFER", customer: customerFor(acc),
    account_id: acc, rail: "NPSB", device_id: prevDevice ? prevDevice.ev.device_id : "D-WEB", geo: "Dhaka",
    counterparty: cp, amount };
  S.offset += 1; // later scenario events move up one seq
  S.custom = true; // reference answers no longer apply
  S.busy = true; render();
  await sendGroup([{ ev, note: `You sent ${fmt(amount)} Tk to a ${cp.first_seen ? "known" : "new"} payee.`, expected: null }]);
  S.busy = false; render();
}

function canCompose() {
  return S.snap && !S.snap.ended && !S.busy && !S.playing;
}

/* ---------------------------------------------------------------- rule evaluation (mirrors engine.py) */
const MISSING = Symbol("missing");
function jtype(v) {
  if (v === null) return "null";
  if (typeof v === "boolean") return "bool";
  if (typeof v === "number") return "num";
  if (typeof v === "string") return "str";
  if (Array.isArray(v)) return "list";
  return "obj";
}
const norm = (s) => s.normalize("NFC").toLowerCase();
function evalLeaf(f, op, v) {
  if (op === "is_missing") return f === MISSING || f === null;
  if (f === MISSING || f === null) return false;
  const tf = jtype(f);
  if (op === "eq" || op === "neq") { if (jtype(v) !== tf) return false; return op === "eq" ? f === v : f !== v; }
  if (["gt", "gte", "lt", "lte"].includes(op)) {
    if (tf !== "num" || jtype(v) !== "num") return false;
    return { gt: f > v, gte: f >= v, lt: f < v, lte: f <= v }[op];
  }
  if (op === "in" || op === "not_in") {
    if (!Array.isArray(v)) return false;
    const hit = v.some((e) => jtype(e) === tf && e === f);
    return op === "in" ? hit : !hit;
  }
  if (op === "contains_any") {
    if (tf !== "str" || !Array.isArray(v)) return false;
    return v.some((e) => typeof e === "string" && norm(f).includes(norm(e)));
  }
  return false;
}

function factOf(name, row) {
  if (name.startsWith("event.")) {
    let cur = row.ev;
    for (const p of name.slice(6).split(".")) {
      if (p.startsWith("_") || cur === null || typeof cur !== "object" || !(p in cur)) return MISSING;
      cur = cur[p];
    }
    return cur === null ? MISSING : cur;
  }
  const facts = (row.body && row.body.facts) || {};
  if (name in facts) return facts[name] === null ? MISSING : facts[name];
  return MISSING; // not in the keyword table: always missing
}

const show = (v) => (v === MISSING ? "missing" : JSON.stringify(v));

/* Returns { ok, html }. row = null renders the condition without checking it. */
function condTree(c, row) {
  const mark = (ok) => (row ? `<span class="res ${ok ? "t" : "f"}" aria-label="${ok ? "true" : "false"}">${ok ? "✓" : "✗"}</span>` : "");
  if (c.all || c.any) {
    const key = c.all ? "all" : "any";
    const kids = c[key].map((k) => condTree(k, row));
    const ok = key === "all" ? kids.every((k) => k.ok) : kids.some((k) => k.ok);
    const label = key === "all" ? (c.all.length ? "All of" : "All of (empty: always true)")
      : (c.any.length ? "Any of" : "Any of (empty: never true)");
    return { ok, html: `${mark(ok)}<span class="grp">${label}</span><ul class="cond">${kids.map((k) => `<li>${k.html}</li>`).join("")}</ul>` };
  }
  if (c.not) {
    const k = condTree(c.not, row);
    return { ok: !k.ok, html: `${mark(!k.ok)}<span class="grp">Not</span><ul class="cond"><li>${k.html}</li></ul>` };
  }
  const val = row ? factOf(c.fact, row) : MISSING;
  const ok = row ? evalLeaf(val, c.op, c.value) : false;
  const rhs = c.op === "is_missing" ? "" : " " + esc(JSON.stringify(c.value));
  const now = row ? ` <span class="now">(now ${esc(show(val))})</span>` : "";
  return { ok, html: `${mark(ok)}<span class="leaf">${esc(c.fact)} ${esc(OPS[c.op] || c.op)}${rhs}</span>${now}` };
}

/* ---------------------------------------------------------------- rendering */
function chip(row, big) {
  if (row.pending) return `<span class="chip s-pending${big ? " big-chip" : ""}"><i></i>Waiting</span>`;
  if (row.status !== 200) {
    const code = (row.body && row.body.error) || "ERROR";
    return `<span class="chip s-error${big ? " big-chip" : ""}"><i>!</i>${row.status || ""} ${esc(code)}</span>`;
  }
  const [cls, icon, label] = DECISIONS[row.body.decision] || ["s-ack", "•", row.body.decision];
  return `<span class="chip ${cls}${big ? " big-chip" : ""}"><i>${icon}</i>${esc(label)}</span>`;
}

function details(ev) {
  const t = ev.type;
  if (["TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY", "SALARY_CREDIT", "REMITTANCE_IN"].includes(t)) {
    let to = "";
    if (ev.counterparty) to = ` → ${esc(ev.counterparty.name)}${ev.counterparty.first_seen ? "" : ' <span class="tag">new payee</span>'}`;
    else if (ev.merchant) to = ` → ${esc(ev.merchant.category)}`;
    else if (ev.agent_id) to = ` → agent ${esc(ev.agent_id)}`;
    else if (ev.source) to = ` from ${esc(ev.source)}`;
    else if (ev.source_country) to = ` from ${esc(ev.source_country)}`;
    return `<b>${fmt(ev.amount)} Tk</b> <span class="code">${esc(ev.account_id)}</span>${to}`;
  }
  if (t === "LOGIN") return `${esc(ev.customer.id)} · ${ev.success ? "success" : "<b>failed</b>"} · ${esc(ev.device_id)}`;
  if (t === "ANALYST_VERDICT") return `<b>${esc(ev.verdict)}</b> on seq ${esc(ev.ref_seq)}`;
  if (t === "RULES_UPDATE") return `version ${esc(ev.rules.version || "")} · ${ev.rules.rules.length} rules`;
  if (t === "SESSION_START") return `${ev.config.accounts.length} accounts · ${ev.config.rules.rules.length} rules`;
  if (ev.customer) return esc(ev.customer.id);
  return "";
}

function refCell(row) {
  if (!row.expected || row.pending) return `<span class="muted" title="No reference answer">—</span>`;
  return matches(row) ? `<span class="ref-ok" title="Matches the reference answer">✓</span>`
    : `<span class="ref-bad" title="Differs from the reference answer">✗</span>`;
}

function diffs(row) {
  const out = [];
  if (row.status !== row.expected.status) out.push(["status", row.expected.status, row.status]);
  for (const k of GRADED) {
    if (!(k in row.expected.body)) continue;
    const a = JSON.stringify(row.expected.body[k]), b = JSON.stringify((row.body || {})[k]);
    if (a !== b) out.push([k, a, b]);
  }
  return out;
}
const matches = (row) => diffs(row).length === 0;

function renderRows() {
  const tb = $("rows");
  if (!S.rows.length) { tb.innerHTML = `<tr class="empty"><td colspan="8">No events yet.</td></tr>`; return; }
  tb.innerHTML = S.rows.map((r) => {
    const b = r.body || {};
    const reasons = (b.reason_codes || []).filter((x) => !(x === "NONE" && b.decision === "ACK"))
      .map((x) => esc(REASONS[x] || x)).join(", ");
    const tags = r.tags.map((t) => `<span class="tag">${esc(t)}</span>`).join("");
    return `<tr data-n="${r.n}" tabindex="0" class="${r.n === S.selected ? "selected" : ""}${r.fresh ? " new" : ""}"
      aria-selected="${r.n === S.selected}">
      <td class="seqcell">${r.ev.seq}</td>
      <td class="code">${esc((r.ev.ts || "").slice(11, 16))}</td>
      <td>${esc(TYPES[r.ev.type] || r.ev.type)}${tags}</td>
      <td class="details">${details(r.ev)}</td>
      <td>${chip(r)}</td>
      <td class="details">${reasons}</td>
      <td class="num">${b.balance_after !== undefined ? fmt(b.balance_after) : ""}</td>
      <td>${refCell(r)}</td></tr>`;
  }).join("");
  S.rows.forEach((r) => { r.fresh = false; });
}

function renderAccounts() {
  const box = $("accounts");
  if (!S.snap) {
    box.innerHTML = `<div class="panel account"><div class="account-cust">Accounts</div>
      <div class="balance"><small>Tk</small>—</div><div class="delta">Start the night to see balances.</div></div>`;
    return;
  }
  const s = S.snap;
  const cards = Object.keys(s.balances).map((acc) => {
    const bal = s.balances[acc], start = s.start_balances[acc], d = bal - start;
    const holds = s.open_holds.filter((h) => h.account_id === acc);
    const flags = [];
    if (s.frozen.includes(acc)) flags.push(`<span class="chip s-decline"><i>✕</i>Frozen</span>`);
    if (holds.length) flags.push(`<span class="chip s-hold"><i>⏸</i>${holds.length} on hold · ${fmt(holds.reduce((a, h) => a + h.amount, 0))} Tk</span>`);
    if (!flags.length) flags.push(`<span class="chip s-approve"><i>✓</i>Active</span>`);
    return `<div class="panel account">
      <div class="account-head"><span class="account-id">${esc(acc)}</span><span class="account-cust">${esc(s.customers[acc])}</span></div>
      <div class="balance"><small>Tk</small>${fmt(bal)}</div>
      <div class="delta">${d === 0 ? "No change tonight" : (d > 0 ? "+" : "−") + fmt(Math.abs(d)) + " Tk since the night began"}</div>
      <div class="flags">${flags.join("")}</div></div>`;
  });
  const hour = (S.lastTs || "").slice(0, 13);
  const used = s.hold_used[hour] || 0, cap = s.hold_capacity_per_hour;
  const pct = cap ? Math.min(100, (used / cap) * 100) : 100;
  const hh = hour.slice(11, 13);
  cards.push(`<div class="panel meter-card">
    <div class="meter-label"><span>Analyst holds this hour</span><span>${hh ? esc(hh) + ":00–" + esc(hh) + ":59" : ""}</span></div>
    <div class="meter-value">${used} <small>of ${cap}</small></div>
    <div class="meter${used >= cap ? " full" : ""}" role="meter" aria-valuemin="0" aria-valuemax="${cap}" aria-valuenow="${used}"
      aria-label="Analyst holds used this hour"><div style="width:${pct}%"></div></div>
    <div class="hint">${used >= cap ? "Full: a new hold becomes APPROVE (HOLD_CAPACITY_EXCEEDED)." : "Holds left before they turn into approvals: " + (cap - used)}</div></div>`);
  box.innerHTML = cards.join("");
}

function renderStats() {
  const done = S.rows.filter((r) => !r.pending);
  const firstAnswer = new Map();
  for (const r of done) if (!r.tags.includes("resend") && !firstAnswer.has(r.ev.seq)) firstAnswer.set(r.ev.seq, r);
  const uniq = [...firstAnswer.values()];
  const count = (d) => uniq.filter((r) => r.status === 200 && r.body.decision === d).length;
  const stopped = uniq.filter((r) => r.status === 200 && ["HOLD", "DECLINE"].includes(r.body.decision)
    && !(r.body.reason_codes || []).includes("INSUFFICIENT_FUNDS")).reduce((a, r) => a + (r.ev.amount || 0), 0);
  const tiles = [
    ["Events answered", "", done.length],
    ["Approved", `<i style="color:var(--good)">✓</i>`, count("APPROVE")],
    ["Held", `<i style="color:var(--warning)">⏸</i>`, count("HOLD")],
    ["Declined", `<i style="color:var(--critical)">✕</i>`, count("DECLINE")],
    ["Tk held or declined", "", fmt(stopped)],
  ];
  const withRef = done.filter((r) => r.expected);
  if (withRef.length) tiles.push(["Match the reference", "", `${withRef.filter(matches).length}/${withRef.length}`]);
  $("stats").innerHTML = tiles.map(([l, icon, v]) =>
    `<div class="panel stat"><div class="stat-label">${icon}${esc(l)}</div><div class="stat-value">${v}</div></div>`).join("");
}

function ruleCard(r, row, matched) {
  const comp = r.compiled;
  const tree = comp ? condTree(comp.when, row) : null;
  const th = comp ? comp.then : null;
  const thenHtml = th ? `<div class="then">then ${chip({ status: 200, body: { decision: th.decision } })}
      <span>${esc(REASONS[th.reason] || th.reason)}</span>
      ${th.freeze ? '<span class="tag">freeze account</span>' : ""}
      <span class="tag">${comp.stop ? "stop here" : "keep checking"}</span></div>` : "";
  return `<div class="rule-card${matched ? " matched" : ""}">
    <div class="rule-top"><span class="rule-id">${esc(r.id)}</span>
      <span class="muted">priority ${esc(r.priority)}${r.enabled === false ? " · disabled" : ""}${matched ? " · matched" : ""}</span></div>
    <div class="rule-text">“${esc(r.text)}”</div>
    ${tree ? `<div style="margin-top:8px">${tree.html}</div>` : `<p class="hint">Not compiled${r.enabled === false ? " (disabled)" : ""}.</p>`}
    ${thenHtml}
    ${comp ? `<details><summary>Compiled JSON (made by the LLM)</summary><pre>${esc(JSON.stringify(comp, null, 1))}</pre></details>` : ""}
  </div>`;
}

function renderWhy() {
  const view = $("viewWhy");
  const row = S.rows.find((r) => r.n === S.selected);
  if (!row) {
    view.innerHTML = `<p class="muted">Click an event to see why it got its decision: the rules that matched, each condition checked against the facts, and the money that moved.</p>`;
    return;
  }
  const b = row.body || {};
  const parts = [`<div class="why-head"><div><h3>#${row.ev.seq} · ${esc(TYPES[row.ev.type] || row.ev.type)}</h3>
    <div class="muted">${esc((row.ev.ts || "").slice(0, 16).replace("T", " "))} Dhaka · arrived ${ordinal(row.n)}${row.tags.length ? " · " + esc(row.tags.join(", ")) : ""}</div></div>
    ${chip(row, true)}</div>`];
  if (row.note) parts.push(`<p>${esc(row.note)}</p>`);
  if (row.pending) { view.innerHTML = parts.join(""); return; }

  if (row.status !== 200) {
    parts.push(`<div class="block"><h4>Rejected</h4><p>HTTP ${row.status} · <code>${esc(b.error)}</code></p>
      <p class="muted">${esc(ERRORS[b.error] || "")}</p></div>`);
  } else {
    if ((b.reason_codes || []).length && b.decision !== "ACK") {
      parts.push(`<div class="block"><h4>Reasons</h4><p>${b.reason_codes.map((x) => `<span class="tag" style="margin:0 6px 0 0">${esc(REASONS[x] || x)}</span>`).join("")}</p>
        ${b.explanation ? `<p class="muted">${esc(b.explanation)}</p>` : ""}</div>`);
    }
    if ("balance_after" in b) {
      const acts = (b.actions || []).map((a) => `${esc(a.type)} ${esc(a.account_id)}`).join(", ");
      parts.push(`<div class="block"><h4>Money</h4><table class="kv">
        <tr><td>amount</td><td>${fmt(row.ev.amount)} Tk</td></tr>
        <tr><td>balance_after</td><td>${fmt(b.balance_after)} Tk</td></tr>
        <tr><td>actions</td><td>${acts || "none"}</td></tr></table></div>`);
    }
    const factNames = Object.keys(b.facts || {});
    if (factNames.length) {
      parts.push(`<div class="block"><h4>Facts the rules read</h4><table class="kv">${factNames.map((k) =>
        `<tr><td>${esc(k)}</td><td>${esc(JSON.stringify(b.facts[k]))}</td></tr>`).join("")}</table></div>`);
    }
    const rules = (row.rules && row.rules.rules) || [];
    const isMoneyOut = ["TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"].includes(row.ev.type);
    const checked = isMoneyOut && !(b.reason_codes || []).some((x) => x === "ACCOUNT_FROZEN" || x === "INSUFFICIENT_FUNDS");
    if (isMoneyOut && !checked) {
      parts.push(`<p class="muted">No rule was checked: the pipeline stops before the rules when the account is frozen or the balance is too low.</p>`);
    }
    if (checked && rules.length) {
      const matched = b.matched_rules || [];
      const hit = rules.filter((r) => matched.includes(r.id));
      const miss = rules.filter((r) => !matched.includes(r.id) && r.enabled !== false);
      parts.push(`<h2 style="margin-top:14px">Matched rules</h2>`);
      parts.push(hit.length ? hit.map((r) => ruleCard(r, row, true)).join("")
        : `<p class="muted">No rule matched, so the default applies: ${esc(row.rules.default ? row.rules.default.decision : "APPROVE")}.</p>`);
      if (miss.length) {
        parts.push(`<details ${hit.length ? "" : "open"}><summary>Rules that did not match (${miss.length})</summary>${miss.map((r) => ruleCard(r, row, false)).join("")}</details>`);
      }
    }
  }
  if (row.expected && !matches(row)) {
    parts.push(`<div class="block"><h4>Differs from the reference</h4><table class="kv diff">${diffs(row).map(([k, e, g]) =>
      `<tr><td>${esc(k)}</td><td>expected ${esc(e)}<br>got ${esc(g)}</td></tr>`).join("")}</table></div>`);
  } else if (row.expected) {
    parts.push(`<p class="muted"><span class="ref-ok">✓</span> Matches the reference answer field by field.</p>`);
  }
  parts.push(`<details><summary>Request and answer JSON</summary><pre>${esc(JSON.stringify(row.ev, null, 1))}</pre>
    <pre>${esc(JSON.stringify({ status: row.status, body: b }, null, 1))}</pre></details>`);
  view.innerHTML = parts.join("");
}

function renderRules() {
  const view = $("viewRules");
  const rs = S.snap && S.snap.rules;
  if (!rs) { view.innerHTML = `<p class="muted">The rules appear when a night starts.</p>`; return; }
  const sel = S.rows.find((r) => r.n === S.selected);
  const matched = (sel && sel.body && sel.body.matched_rules) || [];
  const status = { ready: "compiled", compiling: "compiling…", failed: "could not be compiled", none: "none" }[rs.status] || rs.status;
  view.innerHTML = `<p class="muted">Ruleset <b>${esc(rs.version || "")}</b> · ${esc(status)} · default
      ${rs.default ? esc(rs.default.decision) + " / " + esc(REASONS[rs.default.reason] || rs.default.reason) : "—"}.
      The desk writes each rule in English; the LLM turns it into the JSON below, and the engine runs the JSON.</p>
    ${rs.rules.map((r) => ruleCard(r, null, matched.includes(r.id))).join("")}`;
}

function renderControls() {
  const done = S.gi >= S.groups.length;
  $("btnPlay").textContent = S.playing ? "⏸ Pause" : done && S.rows.length ? "↻ Play again" : "▶ Play";
  $("btnStep").disabled = S.playing || S.busy || done;
  [...$("scenarios").children].forEach((b) => { b.disabled = S.playing || S.busy; });
  const total = S.groups.length || 1;
  $("progressBar").style.width = (100 * S.gi / total) + "%";
  $("progressText").textContent = S.groups.length ? `${S.gi} of ${S.groups.length} steps sent` : "";
  $("sessionId").textContent = S.sid ? "session " + S.sid : "";

  const sel = $("cAccount");
  const accs = S.snap ? Object.keys(S.snap.balances) : [];
  if (sel.options.length !== accs.length || accs.some((a, i) => sel.options[i].value !== a)) {
    sel.innerHTML = accs.map((a) => `<option value="${esc(a)}">${esc(a)}</option>`).join("");
  }
  const ok = canCompose();
  for (const id of ["cAccount", "cAmount", "cPayee", "cSend"]) $(id).disabled = !ok;
  $("cHint").textContent = !S.snap ? "Start the night first (Step once)."
    : S.snap.ended ? "The night has ended. Press Reset and send your own transfers before the night ends."
      : S.playing ? "Pause to send your own transfer." : S.custom && S.night.deliveries.some((d) => "status" in d)
        ? "Reference checks are off: your transfers changed the night." : "It goes to /decide like any other event.";
}

function ordinal(n) { const s = ["th", "st", "nd", "rd"], v = n % 100; return n + (s[(v - 20) % 10] || s[v] || s[0]); }

function render() {
  renderControls();
  renderAccounts();
  renderStats();
  renderRows();
  renderWhy();
  renderRules();
}

/* ---------------------------------------------------------------- events */
function selectRow(n) { S.selected = n; render(); }
$("rows").addEventListener("click", (e) => { const tr = e.target.closest("tr[data-n]"); if (tr) selectRow(Number(tr.dataset.n)); });
$("rows").addEventListener("keydown", (e) => {
  const tr = e.target.closest("tr[data-n]");
  if (!tr) return;
  if (e.key === "Enter" || e.key === " ") { e.preventDefault(); selectRow(Number(tr.dataset.n)); }
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    const next = e.key === "ArrowDown" ? tr.nextElementSibling : tr.previousElementSibling;
    if (next) { selectRow(Number(next.dataset.n)); $("rows").querySelector(`tr[data-n="${next.dataset.n}"]`).focus(); }
  }
});
function showTab(which) {
  const why = which === "why";
  $("tabWhy").setAttribute("aria-selected", String(why));
  $("tabRules").setAttribute("aria-selected", String(!why));
  $("viewWhy").hidden = !why;
  $("viewRules").hidden = why;
}
$("tabWhy").addEventListener("click", () => showTab("why"));
$("tabRules").addEventListener("click", () => showTab("rules"));
$("btnPlay").addEventListener("click", play);
$("btnStep").addEventListener("click", () => { if (!S.busy && !S.playing) stepOnce(); });
$("btnReset").addEventListener("click", () => {
  S.playing = false;
  if (S.busy) S.resetAfter = true; else reset();
});
$("composer").addEventListener("submit", sendOwn);

checkHealth();
setInterval(checkHealth, 20000);
loadScenarios().catch((e) => {
  $("narration").innerHTML = `<p>Could not load the scenarios: ${esc(e.message)}</p>`;
});
