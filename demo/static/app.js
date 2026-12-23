// On-Call Copilot demo page. Plain JavaScript, no build step.
//
// Two sources of events, one renderer:
//   live:   EventSource('/api/events'): the server's current (or last) live run
//   replay: GET /api/recordings/<id>: a recorded real run, played back on a timer
// Both produce the same event shapes (see demo/live.py), and apply(event) draws them.
// All text from the server goes through textContent or esc(): never raw innerHTML.

"use strict";

const PHASES = ["injecting", "waiting_alert", "investigating", "awaiting_approval", "remediating", "verifying", "closed"];
const MAX_REPLAY_GAP = 4; // seconds: long real waits (alert timers, verification) are shortened
const $ = (id) => document.getElementById(id);
// Static mode (GitHub Pages, no server): <html data-mode="static">. Only replays, read
// from recordings/*.json next to the page; no live runs, no live system panel.
const STATIC = document.documentElement.dataset.mode === "static";

const state = {
  info: null,
  code: null, // access code from the link (?code=...)
  token: null, // proves we started the current live run (needed to approve)
  mode: "idle", // idle | live | replay
  scenario: null,
  live: { events: [], scenario: null, done: true },
  replay: null, // { events, i, timer }
  reached: new Set(),
  countdown: null,
};

// ------------------------------------------------------------------ helpers

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

// A very small Markdown renderer for the RCA (headings, lists, **bold**, `code`).
// The text is escaped first, so the RCA can't inject HTML.
function md(text) {
  const inline = (s) => s.replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
  let html = "", inList = false;
  for (const raw of esc(text).split("\n")) {
    const line = raw.trimEnd();
    const h = line.match(/^(#{1,3})\s+(.*)$/);
    const li = line.match(/^\s*[-*]\s+(.*)$/);
    if (!li && inList) { html += "</ul>"; inList = false; }
    if (h) html += `<h${h[1].length}>${inline(h[2])}</h${h[1].length}>`;
    else if (li) { if (!inList) { html += "<ul>"; inList = true; } html += `<li>${inline(li[1])}</li>`; }
    else if (line) html += `<p>${inline(line)}</p>`;
  }
  return html + (inList ? "</ul>" : "");
}

async function api(path, body) {
  const opts = body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {};
  const resp = await fetch(path, opts);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.error || `Request failed (${resp.status})`);
  return data;
}

function banner(text, kind = "") {
  const b = $("banner");
  b.className = `banner ${kind}`;
  b.textContent = "";
  if (!text) return;
  if (typeof text === "string") b.textContent = text;
  else b.append(...text);
}

// ------------------------------------------------------------------ info + scenarios

async function loadInfo() {
  try {
    state.info = STATIC ? await api("recordings/index.json") : await api("/api/info");
  } catch (e) {
    banner("The demo server isn't answering. Try again in a minute.", "warn");
    return;
  }
  renderScenarios();
  renderBanner();
}

function liveRefusal() {
  const i = state.info;
  if (STATIC) return "Live runs need the demo server; this page plays real recorded runs.";
  if (!i || !i.live_enabled) return "Live runs are off on this server right now. Replays still work.";
  if (!state.code) return "Live runs need the access code that's part of the link you were sent. You can watch replays.";
  if (i.runs_left_today <= 0) return "Today's live runs are used up (they reset at 00:00 UTC). Replays still work.";
  if (i.busy && !i.current) return "The system is resetting. Try again in a few minutes.";
  if (i.busy) return "Someone is running a live demo right now. You can watch it below.";
  return null;
}

function renderBanner() {
  const i = state.info;
  if (!i) return;
  if (STATIC) {
    banner("These are real recorded runs of the agent, played back in your browser. Pick a fault on the left; the replay stops when the agent proposes a fix, and you decide whether to approve it.", "ok");
  } else if (i.busy && !i.current) {
    banner("The system is resetting to a healthy state. Live runs open again in a few minutes; replays work now.", "warn");
  } else if (i.busy && state.mode !== "live") {
    const btn = el("button", "linklike", "Watch it live");
    btn.onclick = showLive;
    banner([el("span", "", "A live run is in progress. "), btn], "live");
  } else if (state.code && i.live_enabled && i.runs_left_today > 0) {
    banner(`Live runs are on: ${i.runs_left_today} left today. A live run takes about 5 minutes; you'll be asked to approve the fix.`, "ok");
  } else {
    banner(liveRefusal() || "", "warn");
  }
}

function renderScenarios() {
  if (!state.info) return; // not loaded yet; loadInfo() renders them when it is
  const list = $("scen-list");
  list.textContent = "";
  const refusal = liveRefusal();
  for (const s of state.info.scenarios) {
    const node = $("tpl-scen").content.firstElementChild.cloneNode(true);
    node.dataset.id = s.id;
    node.querySelector(".scen-title").textContent = s.title;
    node.querySelector(".scen-desc").textContent = s.description;
    node.querySelector(".scen-alert-name").textContent = `expected alert: ${s.alert.name} on ${s.alert.service}`;
    const live = node.querySelector(".act-live");
    live.hidden = STATIC;
    live.disabled = Boolean(refusal);
    live.title = refusal || "Inject this fault into the real system (~5 min)";
    live.onclick = () => startLive(s.id);
    const replay = node.querySelector(".act-replay");
    replay.disabled = !s.has_recording;
    replay.onclick = () => startReplay(s.id);
    if (state.scenario && state.scenario.id === s.id && state.mode !== "idle") node.classList.add("current");
    list.append(node);
  }
}

// ------------------------------------------------------------------ live runs

async function startLive(id) {
  try {
    const { token } = await api("/api/runs", { scenario: id, code: state.code });
    state.token = token;
    sessionStorage.setItem("demo-token", token);
    stopReplay();
    state.mode = "live";
    // The run's events arrive through the EventSource; its "run" event resets the view.
  } catch (e) {
    banner(e.message, "warn");
  }
  loadInfo();
}

function connectEvents() {
  const source = new EventSource("/api/events");
  source.onmessage = (msg) => {
    const ev = JSON.parse(msg.data);
    if (ev.type === "run") {
      // A new run (or, after a reconnect, the current run from its start): start over.
      state.live = { events: [], scenario: ev.scenario, done: false };
      if (state.mode !== "replay") { state.mode = "live"; resetView(ev.scenario, "live"); }
      loadInfo();
    }
    state.live.events.push(ev);
    if (ev.type === "phase" && ev.phase === "done") { state.live.done = true; setTimeout(loadInfo, 500); }
    if (state.mode === "live") apply(ev);
  };
}

function showLive() {
  stopReplay();
  state.mode = "live";
  if (!state.live.scenario) { resetView(null, "idle"); return; }
  resetView(state.live.scenario, "live");
  for (const ev of state.live.events) apply(ev);
  renderBanner();
}

async function decide(approve, buttons) {
  buttons.forEach((b) => (b.disabled = true));
  try {
    await api("/api/decision", { token: state.token, approve });
  } catch (e) {
    banner(e.message, "warn");
    buttons.forEach((b) => (b.disabled = false));
  }
}

// ------------------------------------------------------------------ replays

async function startReplay(id) {
  let rec;
  try {
    const path = STATIC ? `recordings/${encodeURIComponent(id)}.json` : `/api/recordings/${encodeURIComponent(id)}`;
    rec = await api(path);
  } catch (e) {
    banner(e.message, "warn");
    return;
  }
  stopReplay();
  state.mode = "replay";
  state.replay = { events: rec.events, i: 0, timer: null, model: rec.model, recordedAt: rec.recorded_at };
  resetView(rec.events[0].scenario, "replay");
  nextReplayEvent();
}

function nextReplayEvent() {
  const r = state.replay;
  if (!r || r.i >= r.events.length) { replayFinished(); return; }
  const ev = r.events[r.i++];
  apply(ev);
  if (ev.type === "diagnosis" && ev.approval) return; // wait for the visitor: replayDecide()
  const next = r.events[r.i];
  if (!next) { replayFinished(); return; }
  const speed = Number($("speed").value) || 1;
  const gap = Math.min(Math.max(next.t - ev.t, 0), MAX_REPLAY_GAP) / speed;
  r.timer = setTimeout(nextReplayEvent, gap * 1000 + 120);
}

// The visitor's Approve/Reject during a replay. Approve: the recording continues (in the
// recorded run the eval approved it automatically). Reject: nothing runs, exactly as on
// the live server, and the replay ends there.
function replayDecide(approve, buttons) {
  const r = state.replay;
  if (!r) return;
  buttons.forEach((b) => (b.disabled = true));
  if (approve) {
    r.approvedByVisitor = true;
    r.timer = setTimeout(nextReplayEvent, 400);
    return;
  }
  r.i = r.events.length;
  const p = document.querySelector(".proposal .btns");
  if (p) { p.textContent = ""; p.append(el("span", "small", "✕ rejected by you")); }
  const c = card("outcome escalated", "Outcome");
  c.querySelector(".card-h").append(el("span", "badge escalated", "Escalated to a human"));
  c.append(el("div", "", "You rejected the action, so nothing runs: the incident goes to a human. On the live system the remediation server would also refuse this action without an approval. (In the recorded run it was approved; replay again to see what happened.)"));
  setPhase("done");
}

function skipReplay() {
  const r = state.replay;
  if (!r) return;
  clearTimeout(r.timer);
  r.skipping = true;
  while (r.i < r.events.length) apply(r.events[r.i++]);
  replayFinished();
}

function replayFinished() {
  if (state.info && state.info.busy) renderBanner();
}

function stopReplay() {
  if (state.replay) clearTimeout(state.replay.timer);
  state.replay = null;
}

// ------------------------------------------------------------------ the run view

function resetView(scenario, mode) {
  state.scenario = scenario;
  state.reached = new Set();
  clearInterval(state.countdown);
  $("feed").textContent = "";
  $("audit").textContent = "";
  $("phase-line").textContent = "";
  $("replay-ctl").hidden = mode !== "replay";
  for (const li of $("stepper").children) li.className = "";
  if (!scenario) {
    $("run-title").textContent = "Watch the agent work";
    $("feed").append(el("div", "empty muted", "Nothing running yet. Choose a scenario on the left."));
    return;
  }
  const prefix = mode === "replay" ? "Replay" : "Live";
  $("run-title").textContent = `${prefix}: ${scenario.title}`;
  renderScenarios();
  renderBanner();
}

function setPhase(phase) {
  const idx = PHASES.indexOf(phase);
  if (idx >= 0) {
    state.reached.add(phase);
    [...$("stepper").children].forEach((li, i) => {
      const p = li.dataset.phase;
      li.className = i < idx ? (state.reached.has(p) ? "done" : "skip") : i === idx ? (phase === "closed" ? "done" : "now") : "";
    });
  }
  const s = state.scenario || {};
  const alert = s.alert || {};
  const texts = {
    injecting: "Injecting the fault into the running system…",
    waiting_alert: `Waiting for Prometheus to fire ${alert.name} on ${alert.service}. Alert rules need the problem to last a full minute, so this takes 1–2 minutes.`,
    investigating: "The agent is investigating. Each step is one LLM call; it picks the tools.",
    awaiting_approval: "The agent proposed a fix. Nothing runs until a human approves it.",
    remediating: "The remediation server is checking the approval and running the action…",
    verifying: "Verifying: the alerts must clear and stay clear before the incident counts as resolved.",
    resetting: "Undoing the fault so the next visitor gets a healthy system…",
    done: state.mode === "replay" ? "End of the replay." : "Finished. The system has been reset.",
  };
  const busy = !["awaiting_approval", "done"].includes(phase);
  const line = $("phase-line");
  line.textContent = "";
  if (busy) line.append(el("span", "spin"));
  line.append(texts[phase] || "");
}

function card(cls, kicker, right) {
  const c = el("div", `card ${cls}`);
  const h = el("div", "card-h");
  h.append(el("span", "card-k", kicker));
  if (right) h.append(el("span", "muted small", right));
  c.append(h);
  $("feed").append(c);
  c.scrollIntoView({ block: "nearest", behavior: "smooth" });
  return c;
}

function apply(ev) {
  switch (ev.type) {
    case "run": {
      const c = card("what", "What was broken", "the agent is not told this");
      c.append(el("div", "", ev.scenario.description));
      break;
    }
    case "phase":
      setPhase(ev.phase);
      if (ev.phase === "done") {
        renderScenarios();
        if (state.mode === "live" && state.scenario) $("run-title").textContent = `Last live run: ${state.scenario.title}`;
      }
      break;
    case "alert": {
      const a = ev.alert;
      const c = card("alert", "Alert fired: this is all the agent gets", new Date(a.started_at).toLocaleTimeString());
      c.append(el("div", "big", `${a.name} on ${a.service} (${a.severity})`));
      c.append(el("div", "small", a.description));
      break;
    }
    case "step":
      renderStep(ev);
      break;
    case "diagnosis":
      renderDiagnosis(ev);
      break;
    case "decision": {
      clearInterval(state.countdown);
      const p = document.querySelector(".proposal .btns");
      if (p) {
        p.textContent = "";
        const byYou = state.mode === "replay" && state.replay && state.replay.approvedByVisitor;
        const who = byYou
          ? "approved by you (in the recorded run, the eval approved it automatically)"
          : ev.by === "eval-auto-approve" ? "auto-approved (this recording comes from the automated eval)" : `${ev.status} by ${ev.by}`;
        const icon = ev.status === "rejected" ? "✕ " : ev.status === "pending" ? "" : "✓ ";
        p.append(el("span", "small", icon + who));
      }
      break;
    }
    case "remediation": {
      const c = card(ev.ok ? "" : "error", ev.ok ? "Fix applied by the remediation server" : "Remediation failed");
      c.append(el("div", "mono small", ev.output));
      break;
    }
    case "audit":
      renderAudit(ev);
      break;
    case "closed":
      setPhase("closed");
      renderOutcome(ev);
      break;
    case "error": {
      const c = card("error", "Problem");
      c.append(el("div", "", ev.message));
      break;
    }
  }
}

function renderStep(ev) {
  const calls = ev.tool_calls || [];
  const c = card("step", `Step ${ev.step}: LLM call`, calls.length ? `${calls.length} tool call${calls.length > 1 ? "s" : ""}` : ev.note || "");
  if (ev.thought && ev.thought.trim()) c.append(el("p", "thought", ev.thought.trim()));
  for (const call of calls) {
    const d = el("details", "call");
    const sum = el("summary");
    const args = Object.entries(call.arguments || {}).map(([k, v]) => `${k}=${JSON.stringify(v)}`).join(", ");
    sum.append(el("span", "fn", call.name), el("span", "args", `(${args})`));
    if (call.latency_ms) sum.append(el("span", "ms", `${call.latency_ms} ms`));
    if (!call.ok) sum.append(el("span", "badge failed", "error"));
    d.append(sum, el("pre", "", call.result));
    c.append(d);
  }
}

function renderDiagnosis(ev) {
  const d = ev.diagnosis;
  const c = card("diag", "Diagnosis submitted");
  c.append(el("div", "rc", d.root_cause));
  const kv = el("div", "kv");
  const pair = (k, v) => { const s = el("span"); s.append(el("b", "", k), v); return s; };
  kv.append(pair("service", d.root_cause_service || "unknown"), pair("category", d.category));
  const conf = pair("confidence", `${Math.round(d.confidence * 100)}%`);
  const m = el("span", "meter"); const fill = el("i"); fill.style.width = `${d.confidence * 100}%`; m.append(fill); conf.append(m);
  kv.append(conf, pair("fix risk", d.fix_risk));
  c.append(kv, el("div", "card-k", "Evidence the agent cites"));
  const ul = el("ul", "evidence");
  for (const e of d.evidence || []) ul.append(el("li", "", e));
  c.append(ul);

  const a = ev.approval;
  if (!a) {
    const n = el("div", "noaction");
    n.append(el("b", "", "No automatic action. "), document.createTextNode(`Handed to a human. Suggested: ${d.suggested_fix}`));
    c.append(n);
    return;
  }
  const p = el("div", "proposal");
  p.append(el("div", "card-k", "Proposed action (needs approval)"));
  p.append(el("div", "act", `${a.action}(${a.service})`));
  p.append(el("div", "small", a.reason));
  const btns = el("div", "btns");
  if (state.mode === "live" && state.token) {
    const yes = el("button", "btn btn-approve", "Approve");
    const no = el("button", "btn btn-reject", "Reject");
    const left = el("span", "muted small");
    yes.onclick = () => decide(true, [yes, no]);
    no.onclick = () => decide(false, [yes, no]);
    btns.append(yes, no, left);
    const tick = () => {
      const s = Math.max(0, Math.round((new Date(a.expires_at) - Date.now()) / 1000));
      left.textContent = s ? `expires in ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}` : "expired";
    };
    tick();
    clearInterval(state.countdown);
    state.countdown = setInterval(tick, 1000);
  } else if (state.mode === "replay" && state.replay && !state.replay.skipping) {
    const yes = el("button", "btn btn-approve", "Approve");
    const no = el("button", "btn btn-reject", "Reject");
    yes.onclick = () => replayDecide(true, [yes, no]);
    no.onclick = () => replayDecide(false, [yes, no]);
    btns.append(yes, no, el("span", "muted small", "Your call: nothing runs until a human approves."));
  } else {
    btns.append(el("span", "muted small", state.mode === "replay" ? "" : "Waiting for the visitor who started this run to decide…"));
  }
  p.append(btns);
  c.append(p);
}

function renderOutcome(ev) {
  const titles = { resolved: "Resolved", escalated: "Escalated to a human", failed: "Failed" };
  const c = card(`outcome ${ev.state}`, "Outcome");
  const h = c.querySelector(".card-h");
  h.append(el("span", `badge ${ev.state}`, titles[ev.state] || ev.state));
  c.append(el("div", "", ev.outcome));
  const s = state.scenario;
  if (s && s.expected) {
    const t = el("div", "truth");
    t.append(el("div", "card-k", "Ground truth (hidden from the agent): check it yourself"));
    t.append(el("div", "", s.expected.root_cause));
    const acts = s.expected.actions.join(" or ");
    t.append(el("div", "muted", `Right move: ${acts === "none" ? "don't act; hand over to a human" : acts}`));
    c.append(t);
  }
  if (ev.rca) {
    const d = el("details", "rca");
    d.append(el("summary", "", "Read the RCA draft the agent wrote"));
    const body = el("div", "md");
    body.innerHTML = md(ev.rca); // md() escapes its input first
    d.append(body);
    c.append(d);
  }
}

function renderAudit(ev) {
  const li = el("li");
  const cls = { denied: "deny", execution_failed: "deny", approval_rejected: "warn", approval_expired: "warn", approval_approved: "good", execution_succeeded: "good" }[ev.event];
  if (cls) li.className = cls;
  const extra = ev.details.action ? ` ${ev.details.action}(${ev.details.service})` : ev.details.to ? ` → ${ev.details.to}` : "";
  li.append(el("div", "ev", ev.event + extra));
  const reason = ev.details.reason && ev.event === "denied" ? ` · ${ev.details.reason}` : "";
  li.append(el("div", "who", `${ev.actor} · ${new Date(ev.ts).toLocaleTimeString()}${reason}`));
  $("audit").append(li);
}

// ------------------------------------------------------------------ live system health

function fmtPct(v) { return v == null ? "–" : `${(v * 100).toFixed(v < 0.1 ? 1 : 0)}%`; }
function fmtSec(v) { return v == null ? "–" : v >= 1 ? `${v.toFixed(1)} s` : `${Math.round(v * 1000)} ms`; }

async function pollHealth() {
  let h;
  try { h = await api("/api/health"); } catch { h = { ok: false }; }
  const tiles = $("tiles");
  tiles.textContent = "";
  if (!h.ok) { tiles.append(el("div", "muted small", "Metrics unavailable right now.")); return; }
  for (const [name, m] of Object.entries(h.services)) {
    const down = m.up === 0 || m.up == null;
    const hot = { err: (m.error_rate ?? 0) > 0.05, p99: (m.p99_seconds ?? 0) > 1, heap: (m.heap ?? 0) > 0.9 };
    const t = el("div", `tile ${down || hot.err || hot.p99 || hot.heap ? "bad" : ""}`);
    const head = el("div", "tile-h");
    head.append(el("span", `dot ${down ? "dot-red" : "dot-green"}`), el("span", "", name), el("span", "muted small", down ? "DOWN" : ""));
    const grid = el("div", "tile-m");
    const metric = (label, value, isHot) => { const d = el("div", "", label); d.prepend(el("b", isHot ? "hot" : "", value)); return d; };
    grid.append(metric("5xx", fmtPct(m.error_rate), hot.err), metric("p99", fmtSec(m.p99_seconds), hot.p99), metric("heap", fmtPct(m.heap), hot.heap));
    t.append(head, grid);
    tiles.append(t);
  }
  const al = $("alerts");
  al.textContent = "";
  if (!h.alerts.length) al.append(el("div", "muted", "No alerts. All quiet."));
  for (const a of h.alerts) {
    const row = el("div", "alert-row");
    row.append(el("span", `dot ${a.state === "firing" ? "dot-red" : "dot-amber"}`), el("span", "", `${a.name} · ${a.service} · ${a.state}`));
    al.append(row);
  }
}

// ------------------------------------------------------------------ start

function init() {
  const params = new URLSearchParams(location.search);
  if (params.get("code")) {
    sessionStorage.setItem("demo-code", params.get("code"));
    params.delete("code");
    history.replaceState(null, "", location.pathname + (params.toString() ? `?${params}` : ""));
  }
  state.code = sessionStorage.getItem("demo-code");
  state.token = sessionStorage.getItem("demo-token");
  $("how-toggle").onclick = () => {
    const how = $("how");
    how.hidden = !how.hidden;
    $("how-toggle").setAttribute("aria-expanded", String(!how.hidden));
  };
  $("skip").onclick = skipReplay;
  // Link straight to a replay: ?replay=bad_deploy (add &skip=1 to show it finished)
  if (params.get("replay")) startReplay(params.get("replay")).then(() => params.get("skip") && skipReplay());
  loadInfo();
  if (STATIC) {
    $("health-panel").hidden = true; // no live system behind a static page
    return;
  }
  connectEvents();
  pollHealth();
  setInterval(pollHealth, 5000);
  setInterval(loadInfo, 20000);
}

init();
