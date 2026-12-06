// Jarvis HUD: a holographic view of what Jarvis is doing right now. Loaded by index.html only when
// the HUD tab is opened, so the voice app itself stays exactly as it was.
//
//  - a glowing 3D core that reacts to the conversation (listening level, thinking, speaking)
//  - one orbit per background job (and per open Jarvis development request, in violet): a stream of
//    light flowing round the globe ("Light stream", picked from /orbits); its bright arc is the job's to-do list (step 3 of 5),
//    a sweeping arc when the job hasn't shared steps yet; a gold flash when a job finishes
//  - job cards, a live activity feed, timer arcs, the next reminders and server gauges
//  - a holographic screen for pictures and videos Jarvis shows you (show_on_screen), and a camera
//    button to show Jarvis a photo or video (it goes with your next question)
//  - captions of the conversation and any link Jarvis wants you to open
// Data: GET /api/hud every 2 s while the HUD is on screen (nothing runs while it's hidden).
// three.js comes from a CDN; without it (offline, old phone) the HUD still works with a flat core.

const THREE_URL = "https://cdn.jsdelivr.net/npm/three@0.169.0/build/three.module.min.js";
const COLORS = ["#4cc9f0", "#f72585", "#80ed99", "#ffb703"];   // ring colours, matched by the job cards
const GOLD = "#ffd166";
const DEV = "#b388ff";   // Jarvis development requests: violet orbits (gold while one needs you)
const POLL_MS = 2000;

let root, els = {}, data = null, clockOffset = 0, pollTimer = null, running = false, lastOk = 0;
let demo = false, scene3d = null, prevStatus = new Map(), seenLines = new Set(), expanded = new Set();
let shownSeq = 0, firstPoll = true, attachState = null;   // attachState: {phase, kind, id, pct, name}

const $ = (sel) => root.querySelector(sel);
const token = () => { try { return localStorage.getItem("jarvis-token") || ""; } catch { return ""; } };
const nowMs = () => Date.now() + clockOffset;
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const dur = (s) => { s = Math.max(0, Math.round(s));
  return s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`
    : `${Math.floor(s / 3600)}h ${String(Math.floor(s / 60) % 60).padStart(2, "0")}m`; };
const ago = (t) => { const m = Math.round((nowMs() / 1000 - t) / 60); return m < 1 ? "just now" : m < 60 ? `${m} min ago` : `${Math.round(m / 60)} h ago`; };
const clock = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

// ---------------------------------------------------------------- layout

const TEMPLATE = `
  <div class="hud-grid"></div><div class="hud-scan"></div>
  <div class="hud-top">
    <div class="hud-brand">J.A.R.V.I.S.<small id="hudLink">LINKING…</small></div>
    <div class="hud-top-right"><span id="hudClock"></span><span id="hudMode" class="hud-chip"></span>
      <button id="hudClose" type="button" aria-label="Close HUD">✕</button></div>
  </div>
  <div class="hud-gauges" id="hudGauges"></div>
  <div class="hud-main">
    <section class="hud-stage" id="hudStage">
      <div class="hud-core2d" id="hudCore2d" hidden></div>
      <div id="hudLabels"></div>
      <button class="hud-tap" id="hudTap" type="button" aria-label="Talk to Jarvis"></button>
      <div class="hud-status" id="hudStatus"></div>
      <div class="hud-banner" id="hudBanner"></div>
      <button class="hud-attach" id="hudAttach" type="button" aria-label="Show Jarvis a photo or video">
        <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round">
          <path d="M3 8.5A1.5 1.5 0 0 1 4.5 7h2.6l1.6-2.2h6.6L16.9 7h2.6A1.5 1.5 0 0 1 21 8.5v9A1.5 1.5 0 0 1 19.5 19h-15A1.5 1.5 0 0 1 3 17.5z"/>
          <circle cx="12" cy="12.8" r="3.6"/></svg></button>
      <input type="file" id="hudFile" accept="image/*,video/*" hidden>
      <div class="hud-screen" id="hudScreen" hidden>
        <div class="hud-screen-head"><span class="cap" id="hudScreenCap"></span>
          <a id="hudScreenOpen" target="_blank" rel="noopener" hidden>OPEN ↗</a>
          <button id="hudScreenClose" type="button" aria-label="Close">✕</button></div>
        <div class="hud-screen-body" id="hudScreenBody"></div>
      </div>
    </section>
    <div class="hud-attach-chip" id="hudChip" hidden></div>
    <a class="hud-link" id="hudLinkChip" target="_blank" rel="noopener" hidden></a>
    <div class="hud-comms" id="hudComms"></div>
    <section class="hud-side">
      <div class="hud-panel" id="hudDevPanel" hidden><h3>Jarvis development</h3><div id="hudDev"></div></div>
      <div class="hud-panel"><h3>Operations</h3><div id="hudJobs"></div></div>
      <div class="hud-panel" id="hudTimersPanel" hidden><h3>Timers</h3><div class="hud-timers" id="hudTimers"></div></div>
      <div class="hud-panel"><h3>Live feed</h3><div class="hud-feed" id="hudFeed"></div></div>
      <div class="hud-panel" id="hudAgendaPanel" hidden><h3>Agenda</h3><div id="hudAgenda"></div></div>
    </section>
  </div>`;

const CSS = `
#hudView { position: fixed; inset: 0; z-index: 40; overflow-y: auto; overflow-x: hidden; color: #d8f6ff;
  background: radial-gradient(ellipse at 50% 28%, #0a2030 0%, #03070c 55%, #000 100%);
  padding: env(safe-area-inset-top) 16px calc(env(safe-area-inset-bottom) + 16px);
  font: 14px/1.4 -apple-system, BlinkMacSystemFont, "SF Pro Text", Roboto, sans-serif; -webkit-user-select: none; user-select: none; }
#hudView .hud-grid { position: fixed; inset: 0; pointer-events: none; opacity: .5;
  background-image: linear-gradient(rgba(76,201,240,.05) 1px, transparent 1px), linear-gradient(90deg, rgba(76,201,240,.05) 1px, transparent 1px);
  background-size: 28px 28px; mask-image: radial-gradient(ellipse at 50% 35%, #000 20%, transparent 75%); -webkit-mask-image: radial-gradient(ellipse at 50% 35%, #000 20%, transparent 75%); }
#hudView .hud-scan { position: fixed; inset: 0; pointer-events: none; opacity: .25;
  background: repeating-linear-gradient(0deg, rgba(0,0,0,.35) 0 1px, transparent 1px 3px); }
#hudView .hud-top { position: relative; display: flex; justify-content: space-between; align-items: center; padding: 12px 0 6px; }
#hudView .hud-brand { font-weight: 700; letter-spacing: .32em; color: #7fe3ff; text-shadow: 0 0 12px rgba(76,201,240,.7); font-size: 14px; }
#hudView .hud-brand small { display: block; font: 600 9px/1.6 ui-monospace, Menlo, monospace; letter-spacing: .25em; color: #4f7f93; text-shadow: none; }
#hudView .hud-brand small.ok { color: #80ed99; } #hudView .hud-brand small.bad { color: #f72585; }
#hudView .hud-top-right { display: flex; align-items: center; gap: 8px; font: 13px ui-monospace, Menlo, monospace; color: #9fdcf0; }
#hudView .hud-chip { border: 1px solid rgba(76,201,240,.4); border-radius: 4px; padding: 1px 6px; font-size: 10px; letter-spacing: .15em; }
#hudView .hud-chip.night { color: #ffb703; border-color: rgba(255,183,3,.5); }
#hudView #hudClose { background: none; border: 1px solid rgba(76,201,240,.35); color: #9fdcf0; border-radius: 50%;
  width: 32px; height: 32px; font-size: 14px; line-height: 1; }
#hudView .hud-gauges { position: relative; display: flex; gap: 14px; font: 600 9px ui-monospace, Menlo, monospace; letter-spacing: .15em; color: #5d8ea3; }
#hudView .hud-gauges .g { flex: 1; } #hudView .hud-gauges .bar { height: 3px; background: rgba(76,201,240,.12); margin-top: 3px; }
#hudView .hud-gauges .bar i { display: block; height: 100%; background: #4cc9f0; box-shadow: 0 0 6px #4cc9f0; transition: width .6s; }
#hudView .hud-gauges .warn i { background: #ffb703; box-shadow: 0 0 6px #ffb703; }
#hudView .hud-main { position: relative; }
#hudView .hud-stage { position: relative; height: min(46vh, 92vw); min-height: 260px; margin: 4px -16px 0; }
#hudView .hud-stage canvas { position: absolute; inset: 0; width: 100% !important; height: 100% !important; }
#hudView .hud-tap { position: absolute; left: 50%; top: 50%; width: 42%; aspect-ratio: 1; transform: translate(-50%, -50%);
  border-radius: 50%; background: none; border: none; cursor: pointer; }
#hudView .hud-status { position: absolute; left: 0; right: 0; bottom: 4px; text-align: center; font: 600 10px ui-monospace, Menlo, monospace;
  letter-spacing: .3em; text-transform: uppercase; color: #7fe3ff; opacity: .75; }
#hudView .hud-banner { position: absolute; left: 0; right: 0; top: 10px; text-align: center; font: 700 13px ui-monospace, Menlo, monospace;
  letter-spacing: .35em; color: ${GOLD}; text-shadow: 0 0 14px ${GOLD}; opacity: 0; transition: opacity .5s; }
#hudView .hud-banner.show { opacity: 1; }
#hudView #hudLabels .lbl { position: absolute; transform: translate(-50%, -130%); font: 700 10px ui-monospace, Menlo, monospace;
  letter-spacing: .1em; padding: 1px 5px; border: 1px solid currentColor; border-radius: 3px; background: rgba(0,10,16,.65);
  white-space: nowrap; pointer-events: none; }
#hudView .hud-core2d { position: absolute; left: 50%; top: 50%; width: 38%; aspect-ratio: 1; transform: translate(-50%, -50%); border-radius: 50%;
  background: radial-gradient(circle at 50% 45%, #e9fbff 0 6%, #4cc9f0 20%, rgba(12,90,122,.6) 50%, transparent 70%);
  box-shadow: 0 0 60px rgba(76,201,240,.5); animation: hudBreathe 3s ease-in-out infinite; }
@keyframes hudBreathe { 50% { transform: translate(-50%, -50%) scale(1.06); box-shadow: 0 0 90px rgba(76,201,240,.7); } }
#hudView .hud-panel { position: relative; margin-top: 14px; border: 1px solid rgba(76,201,240,.18); border-radius: 6px;
  background: linear-gradient(180deg, rgba(10,32,48,.55), rgba(3,10,16,.55)); padding: 10px 12px; }
#hudView .hud-panel::before, #hudView .hud-panel::after { content: ""; position: absolute; width: 10px; height: 10px; border: 2px solid #4cc9f0; opacity: .7; }
#hudView .hud-panel::before { left: -1px; top: -1px; border-right: none; border-bottom: none; }
#hudView .hud-panel::after { right: -1px; bottom: -1px; border-left: none; border-top: none; }
#hudView .hud-panel h3 { margin: 0 0 8px; font: 700 10px ui-monospace, Menlo, monospace; letter-spacing: .3em; text-transform: uppercase; color: #5d8ea3; }
#hudView .hjob { padding: 8px 0; border-top: 1px solid rgba(76,201,240,.1); cursor: pointer; }
#hudView .hjob:first-child { border-top: none; padding-top: 0; }
#hudView .hjob .t { display: flex; gap: 8px; align-items: baseline; }
#hudView .hjob .id { font: 700 12px ui-monospace, Menlo, monospace; }
#hudView .hjob .name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
#hudView .hjob .time { font: 12px ui-monospace, Menlo, monospace; color: #7fa9bb; }
#hudView .hjob .segs { display: flex; gap: 3px; margin: 6px 0 4px; height: 4px; }
#hudView .hjob .segs i { flex: 1; background: rgba(76,201,240,.13); border-radius: 1px; }
#hudView .hjob .segs i.done { background: var(--c); box-shadow: 0 0 6px var(--c); }
#hudView .hjob .segs i.now { background: var(--c); animation: hudBlink 1.1s ease-in-out infinite; }
#hudView .hjob .segs.sweep i { background: linear-gradient(90deg, transparent, var(--c), transparent); background-size: 200% 100%; animation: hudSweep 1.6s linear infinite; }
@keyframes hudBlink { 50% { opacity: .3; } }
@keyframes hudSweep { from { background-position: 200% 0; } to { background-position: -200% 0; } }
#hudView .hjob .sub { font-size: 12.5px; color: #9fc7d6; }
#hudView .hjob .sub b { color: #d8f6ff; font-weight: 600; }
#hudView .hjob .hint { font-size: 11.5px; color: #5d8ea3; margin-top: 2px; }
#hudView .hjob ol { margin: 6px 0 0; padding-left: 20px; font-size: 12.5px; color: #9fc7d6; }
#hudView .hjob ol li.completed { color: #5d8ea3; text-decoration: line-through; }
#hudView .hjob ol li.in_progress { color: #fff; }
#hudView .hjob.finished { opacity: .55; }
#hudView .hjob .pill { font: 700 9px ui-monospace, Menlo, monospace; letter-spacing: .15em; padding: 1px 5px; border-radius: 3px; border: 1px solid currentColor; }
#hudView .empty { color: #5d8ea3; font-size: 13px; }
#hudView .hdev { padding: 8px 0; border-top: 1px solid rgba(76,201,240,.1); }
#hudView .hdev:first-child { border-top: none; padding-top: 0; }
#hudView .hdev .t { display: flex; gap: 8px; align-items: baseline; }
#hudView .hdev .name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
#hudView .hdev .pill { font: 700 9px ui-monospace, Menlo, monospace; letter-spacing: .15em; padding: 1px 5px; border-radius: 3px;
  border: 1px solid currentColor; white-space: nowrap; }
#hudView .hdev .meta { font: 11px ui-monospace, Menlo, monospace; color: #5d8ea3; margin-top: 2px; }
#hudView .hdev .note { font-size: 12.5px; color: #9fc7d6; margin-top: 3px; display: -webkit-box; -webkit-line-clamp: 3;
  -webkit-box-orient: vertical; overflow: hidden; }
#hudView .hdev .q { font-size: 12.5px; color: #ffe3a3; margin-top: 4px; border-left: 2px solid #ffd166; padding-left: 7px; }
#hudView .hdev a { color: #7fe3ff; font: 600 11px ui-monospace, Menlo, monospace; text-decoration: none; letter-spacing: .08em; }
#hudView .hdev.finished { opacity: .6; }
#hudView .hud-feed { font: 11.5px/1.55 ui-monospace, Menlo, monospace; color: #8fd8ee; max-height: 220px; overflow: hidden;
  display: flex; flex-direction: column; justify-content: flex-end; }
#hudView .hud-feed div { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
#hudView .hud-feed .ts { color: #3f6f82; } #hudView .hud-feed .dot { display: inline-block; width: 6px; height: 6px; border-radius: 50%; margin: 0 6px 1px 4px; }
#hudView .hud-feed .new { animation: hudIn .6s ease-out; }
@keyframes hudIn { from { opacity: 0; transform: translateX(-8px); color: #fff; } }
#hudView .hud-timers { display: flex; flex-wrap: wrap; gap: 12px; }
#hudView .tmr { display: flex; align-items: center; gap: 8px; min-width: 140px; flex: 1; }
#hudView .tmr svg { width: 54px; height: 54px; flex: none; }
#hudView .tmr .v { font: 700 13px ui-monospace, Menlo, monospace; color: #ffd166; }
#hudView .tmr .m { font-size: 12px; color: #9fc7d6; overflow: hidden; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
#hudView .agenda { display: flex; justify-content: space-between; gap: 8px; padding: 3px 0; font-size: 13px; }
#hudView .agenda span:last-child { font: 12px ui-monospace, Menlo, monospace; color: #7fa9bb; white-space: nowrap; }
#hudView .hud-attach { position: absolute; right: 18px; bottom: 6px; width: 46px; height: 46px; border-radius: 50%;
  background: rgba(4,20,30,.7); border: 1px solid rgba(76,201,240,.5); color: #7fe3ff; display: grid; place-items: center;
  box-shadow: 0 0 14px rgba(76,201,240,.25); z-index: 3; }
#hudView .hud-attach:active { transform: scale(.94); }
#hudView .hud-attach-chip { position: relative; display: flex; align-items: center; gap: 10px; margin-top: 10px; padding: 8px 10px;
  border: 1px solid rgba(255,209,102,.45); border-radius: 6px; background: rgba(40,30,0,.25); font-size: 13px; color: #ffe3a3; }
#hudView .hud-attach-chip img, #hudView .hud-attach-chip .ico { width: 44px; height: 44px; object-fit: cover; border-radius: 4px;
  flex: none; display: grid; place-items: center; background: rgba(255,209,102,.1); font-size: 20px; }
#hudView .hud-attach-chip .txt { flex: 1; min-width: 0; }
#hudView .hud-attach-chip .txt small { display: block; color: #b8a26a; font-size: 11.5px; }
#hudView .hud-attach-chip button { background: none; border: 1px solid rgba(255,209,102,.5); color: #ffd166; border-radius: 999px;
  padding: 6px 12px; font: 600 12px -apple-system, sans-serif; }
#hudView .hud-attach-chip .bar { height: 3px; background: rgba(255,209,102,.15); margin-top: 5px; }
#hudView .hud-attach-chip .bar i { display: block; height: 100%; background: #ffd166; transition: width .2s; }
#hudView .hud-link { position: relative; display: block; margin-top: 10px; padding: 10px 12px; text-align: center; text-decoration: none;
  border: 1px solid rgba(76,201,240,.5); border-radius: 6px; color: #7fe3ff; font-weight: 600; background: rgba(4,30,44,.5); }
#hudView .hud-comms { position: relative; margin-top: 10px; font-size: 13.5px; line-height: 1.45; }
#hudView .hud-comms div { display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; margin-top: 4px; }
#hudView .hud-comms b { font: 700 10px ui-monospace, Menlo, monospace; letter-spacing: .2em; margin-right: 6px; }
#hudView .hud-comms .you { color: #9fc7d6; } #hudView .hud-comms .you b { color: #5d8ea3; }
#hudView .hud-comms .jarvis { color: #e6fbff; } #hudView .hud-comms .jarvis b { color: #4cc9f0; }
#hudView .hud-screen { position: absolute; inset: 6px 10px 6px; z-index: 4; display: flex; flex-direction: column;
  border: 1px solid rgba(76,201,240,.55); border-radius: 8px; background: rgba(2,12,18,.86); overflow: hidden;
  box-shadow: 0 0 28px rgba(76,201,240,.35), inset 0 0 30px rgba(76,201,240,.12); animation: hudScreenIn .45s ease-out; }
#hudView .hud-screen::after { content: ""; position: absolute; inset: 0; pointer-events: none;
  background: repeating-linear-gradient(0deg, rgba(76,201,240,.05) 0 1px, transparent 1px 3px); }
@keyframes hudScreenIn { 0% { opacity: 0; transform: scaleY(.04) scaleX(.6); } 40% { opacity: 1; transform: scaleY(.04); } 100% { transform: none; } }
#hudView .hud-screen-head { display: flex; align-items: center; gap: 8px; padding: 6px 8px 6px 12px; border-bottom: 1px solid rgba(76,201,240,.25);
  font: 700 10px ui-monospace, Menlo, monospace; letter-spacing: .2em; color: #7fe3ff; text-transform: uppercase; }
#hudView .hud-screen-head .cap { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
#hudView .hud-screen-head a { color: #7fe3ff; text-decoration: none; border: 1px solid rgba(76,201,240,.4); border-radius: 3px; padding: 2px 6px; }
#hudView .hud-screen-head button { background: none; border: none; color: #9fdcf0; font-size: 16px; padding: 2px 6px; }
#hudView .hud-screen-body { flex: 1; min-height: 0; display: grid; place-items: center; position: relative; }
#hudView .hud-screen-body img, #hudView .hud-screen-body video { max-width: 100%; max-height: 100%; object-fit: contain; display: block; }
#hudView .hud-screen-body iframe { width: 100%; height: 100%; border: 0; }
#hudView .hud-screen-body .msg { padding: 20px; text-align: center; color: #9fc7d6; font-size: 14px; }
#hudView .hud-screen.full { position: fixed; inset: env(safe-area-inset-top) 0 env(safe-area-inset-bottom); z-index: 45; border-radius: 0; }
#hudView .hud-stage.has-screen canvas, #hudView .hud-stage.has-screen #hudLabels { opacity: .25; transition: opacity .4s; }
@media (min-width: 900px) {
  #hudView .hud-main { display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(320px, 1fr); gap: 24px; align-items: start; }
  #hudView .hud-stage { height: calc(100vh - 120px); margin: 0; position: sticky; top: 0; }
  #hudView .hud-feed { max-height: 320px; }
}`;

// ---------------------------------------------------------------- data

async function poll() {
  try {
    const res = await fetch("/api/hud" + (demo ? "?demo=1" : ""), { headers: { "X-Jarvis-Token": token() }, cache: "no-store" });
    if (!res.ok) throw new Error(res.status === 401 ? "BAD TOKEN" : `ERROR ${res.status}`);
    const d = await res.json();
    clockOffset = d.now * 1000 - Date.now();
    data = d; lastOk = Date.now();
    els.link.textContent = d.demo ? "DEMO DATA" : "LINK ESTABLISHED"; els.link.className = "ok";
    render();
    syncShown(d.shown);
    syncAttachment(d.attachment);
    firstPoll = false;
  } catch (e) {
    els.link.textContent = Date.now() - lastOk > 10000 ? `LINK LOST · ${e.message || "OFFLINE"}`.toUpperCase() : els.link.textContent;
    if (Date.now() - lastOk > 10000) els.link.className = "bad";
  }
}

function colorFor(job) {
  const active = (data?.jobs || []).filter(j => j.status === "running" || j.status === "queued");
  const i = active.findIndex(j => j.id === job.id);
  return i >= 0 ? COLORS[i % COLORS.length] : "#5d8ea3";
}

function render() {
  if (!data) return;
  const d = data;
  els.mode.textContent = d.night ? "NIGHT" : String(d.mode || "normal").toUpperCase();
  els.mode.className = "hud-chip" + (d.night || d.mode !== "normal" ? " night" : "");

  // gauges
  const h = d.health || {};
  els.gauges.innerHTML = [["MEM", h.mem], ["SWAP", h.swap], ["DISK", h.disk]].filter(([, v]) => v !== undefined)
    .map(([k, v]) => `<div class="g ${v >= 85 ? "warn" : ""}">${k} ${v}%<div class="bar"><i style="width:${v}%"></i></div></div>`).join("");

  // jobs: finished ones flash gold (in 3D and the banner)
  for (const j of d.jobs) {
    const before = prevStatus.get(j.id);
    if (before === "running" && j.status !== "running") {
      banner(j.status === "done" ? `JOB ${j.id} COMPLETE` : `JOB ${j.id} ${j.status.toUpperCase()}`);
      scene3d?.flash(j.id, j.status === "done" ? GOLD : COLORS[1]);
    }
    prevStatus.set(j.id, j.status);
  }
  // dev requests: an orbit each while open, a gold flash when one is finished
  for (const i of d.dev || []) {
    const before = prevStatus.get("dev" + i.id);
    if (before && DEV_OPEN.includes(before) && !DEV_OPEN.includes(i.status)) {
      banner(i.status === "done" ? `DEV REQUEST ${i.id} COMPLETE` : `DEV REQUEST ${i.id} ${String(i.status).toUpperCase()}`);
      scene3d?.flash("dev" + i.id, i.status === "done" ? GOLD : COLORS[1]);
    }
    prevStatus.set("dev" + i.id, i.status);
  }
  renderJobs(d.jobs);
  renderDev(d.dev || []);
  renderFeed(d.jobs);
  renderAgenda(d);
  scene3d?.setJobs(orbitsFor(d));
}

// What the globe orbits: running/queued jobs, and open Jarvis development requests (up to 2 of
// those, 4 orbits in all). A dev request run as a background job is shown once, as the job.
const DEV_OPEN = ["queued", "working", "waiting"];
function orbitsFor(d) {
  const jobs = d.jobs.filter(j => j.status === "running" || j.status === "queued").map(j => ({ ...j, color: colorFor(j) }));
  const asJobs = new Set(jobs.map(j => j.id));
  const dev = (d.dev || []).filter(i => DEV_OPEN.includes(i.status) && !(i.job && asJobs.has(i.job))).slice(0, 2).map(i => {
    const steps = i.steps || [], done = steps.filter(s => s.status === "completed").length;
    return { id: "dev" + i.id, color: i.status === "waiting" ? GOLD : DEV, status: i.status === "queued" ? "queued" : "running",
      total: steps.length, done, dev: true,
      label: `DEV #${i.id}${i.status === "waiting" ? " · NEEDS YOU" : i.status === "queued" ? " · QUEUED" : steps.length ? ` · ${done}/${steps.length}` : ""}` };
  });
  const all = [...jobs.slice(0, 4 - dev.length), ...dev];
  // nothing running: one quiet stream, so the globe is never still (as in the /orbits preview)
  return all.length ? all : [{ id: "idle", color: "#7fe3ff", status: "running", total: 0, done: 0, ambient: true }];
}

function renderJobs(jobs) {
  if (!jobs.length) { els.jobs.innerHTML = `<div class="empty">All systems idle. No jobs running, ${esc(data.user_name || "sir")}.</div>`; return; }
  els.jobs.innerHTML = jobs.map(j => {
    const c = colorFor(j), live = j.status === "running" || j.status === "queued";
    let segs = "", sub = "", hint = "";
    if (j.status === "running" && j.total) {
      segs = `<div class="segs">${j.steps.map(s => `<i class="${s.status === "completed" ? "done" : s.status === "in_progress" ? "now" : ""}"></i>`).join("")}</div>`;
      sub = `Step ${Math.min(j.done + (j.current ? 1 : 0), j.total) || j.done} of ${j.total}${j.current ? ` · <b>${esc(j.current)}</b>` : ""}`;
    } else if (j.status === "running") {
      segs = `<div class="segs sweep"><i></i></div>`;
      sub = j.milestone ? `Last push: <b>${esc(j.milestone)}</b>` : "Working…";
      if (j.cloud && !j.live) hint = "Step-by-step progress appears once the cloud progress hook is set up (see docs/HUD.md).";
    } else if (j.status === "queued") {
      sub = "Queued: starts when the current job finishes";
    } else {
      sub = `${j.status === "done" ? "Done" : j.status[0].toUpperCase() + j.status.slice(1)} ${j.finished ? ago(j.finished) : ""} · took ${dur(j.seconds)}`;
    }
    const time = j.status === "running" ? dur(j.seconds + (nowMs() / 1000 - data.now)) : "";
    const list = expanded.has(j.id) && j.steps.length
      ? `<ol>${j.steps.map(s => `<li class="${s.status}">${esc(s.text)}</li>`).join("")}</ol>` : "";
    return `<div class="hjob ${live ? "" : "finished"}" data-id="${j.id}" style="--c:${c}">
      <div class="t"><span class="id" style="color:${c}">#${j.id}</span><span class="name">${esc(j.title)}</span>
        ${live ? `<span class="time" data-run="${j.status === "running" ? j.seconds : ""}">${time}</span>` : `<span class="pill" style="color:${j.status === "done" ? GOLD : COLORS[1]}">${j.status.toUpperCase()}</span>`}</div>
      ${segs}<div class="sub">${sub}</div>${hint ? `<div class="hint">${hint}</div>` : ""}${list}</div>`;
  }).join("");
}

// Work sent to Jarvis development: what was asked, when, where it's at, and any question for you.
const DEV_LABEL = { queued: ["QUEUED", "#7fa9bb"], working: ["WORKING", "#4cc9f0"], waiting: ["NEEDS YOU", "#ffd166"],
  done: ["DONE", "#80ed99"], failed: ["FAILED", "#f72585"] };
function renderDev(items) {
  els.devPanel.hidden = !items.length;
  els.dev.innerHTML = items.map(i => {
    const [label, c] = DEV_LABEL[i.status] || [String(i.status).toUpperCase(), "#7fa9bb"];
    const open = ["queued", "working", "waiting"].includes(i.status);
    return `<div class="hdev ${open ? "" : "finished"}">
      <div class="t"><span class="name">${esc(i.title)}</span><span class="pill" style="color:${c}">${label}</span></div>
      <div class="meta">sent ${clock(i.sent)}${i.updated ? ` · updated ${ago(i.updated)}` : ""}${i.via === "job" && i.job ? ` · job #${i.job}` : ""}</div>
      ${i.note ? `<div class="note">${esc(i.note)}</div>` : ""}
      ${i.question ? `<div class="q">${esc(i.question)}</div>` : ""}
      ${i.url ? `<a href="${esc(i.url)}" target="_blank" rel="noopener">WATCH SESSION ↗</a>` : ""}</div>`;
  }).join("");
}

function renderFeed(jobs) {
  const lines = [];
  for (const j of jobs.filter(j => j.status === "running")) {
    const c = colorFor(j);
    for (const a of j.activity) {
      const m = /^(\d\d:\d\d:\d\d)\s+(.*)$/.exec(a) || [null, "", a];
      lines.push({ key: j.id + a, ts: m[1], text: m[2], c });
    }
  }
  lines.sort((a, b) => a.ts.localeCompare(b.ts));
  const shown = lines.slice(-12);
  if (!shown.length) { els.feed.innerHTML = `<div class="empty">Standing by.</div>`; return; }
  els.feed.innerHTML = shown.map(l => {
    const fresh = !seenLines.has(l.key); seenLines.add(l.key);
    return `<div class="${fresh ? "new" : ""}"><span class="ts">${esc(l.ts.slice(0, 5))}</span><span class="dot" style="background:${l.c};box-shadow:0 0 6px ${l.c}"></span>${esc(l.text)}</div>`;
  }).join("");
  if (seenLines.size > 500) seenLines = new Set([...seenLines].slice(-200));
}

function renderAgenda(d) {
  const rows = (d.reminders || []).map(r => [r.text, r.at ? clock(r.at) : (r.event || "").replace(/_/g, " ")])
    .concat((d.watchers || []).map(w => [`Watching: ${w.what}`, w.checked ? `checked ${ago(w.checked)}` : "pending"]));
  els.agendaPanel.hidden = !rows.length;
  els.agenda.innerHTML = rows.map(([a, b]) => `<div class="agenda"><span>${esc(a)}</span><span>${esc(b)}</span></div>`).join("");
}

// Timers and running clocks tick every second without asking the server.
function tick() {
  if (!running) return;
  els.clock.textContent = new Date(nowMs()).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  const t = (data?.timers || []).filter(t => t.ends_at * 1000 > nowMs() - 3000);
  els.timersPanel.hidden = !t.length;
  els.timers.innerHTML = t.map(t => {
    const total = Math.max(1, t.ends_at - t.set_at), left = Math.max(0, t.ends_at - nowMs() / 1000);
    const f = left / total, r = 22, C = 2 * Math.PI * r;
    return `<div class="tmr"><svg viewBox="0 0 54 54"><circle cx="27" cy="27" r="${r}" fill="none" stroke="rgba(255,209,102,.15)" stroke-width="3"/>
      <circle cx="27" cy="27" r="${r}" fill="none" stroke="${GOLD}" stroke-width="3" stroke-linecap="round"
        stroke-dasharray="${C}" stroke-dashoffset="${C * (1 - f)}" transform="rotate(-90 27 27)" style="filter:drop-shadow(0 0 3px ${GOLD})"/>
      <circle cx="27" cy="27" r="15" fill="none" stroke="rgba(255,209,102,.25)" stroke-dasharray="2 3"/></svg>
      <div><div class="v">${left > 0 ? dur(left) : "NOW"}</div><div class="m">${esc(t.message)}</div></div></div>`;
  }).join("");
  if (data) for (const el of els.jobs.querySelectorAll(".time[data-run]")) {
    if (el.dataset.run !== "") el.textContent = dur(+el.dataset.run + (nowMs() / 1000 - data.now));
  }
  const talk = document.getElementById("status");
  els.status.textContent = talk ? talk.textContent : "";
}

function banner(text) {
  els.banner.textContent = text; els.banner.classList.add("show");
  clearTimeout(banner._h); banner._h = setTimeout(() => els.banner.classList.remove("show"), 4000);
}

// ---------------------------------------------------------------- the screen: what Jarvis shows you

const withToken = (src) => src.startsWith("/api/") ? `${src}${src.includes("?") ? "&" : "?"}token=${encodeURIComponent(token())}` : src;
const ytId = (u) => (/(?:youtube\.com\/(?:watch\?(?:.*&)?v=|shorts\/|embed\/|live\/)|youtu\.be\/)([A-Za-z0-9_-]{11})/.exec(u || "") || [])[1];

function syncShown(shown) {
  if (!shown || shown.seq === shownSeq) return;
  shownSeq = shown.seq;
  if (firstPoll && nowMs() / 1000 - shown.time > 120) return;   // old news when the app opens
  openScreen(shown);
}

function openScreen(item) {
  const body = $("#hudScreenBody"), screen = $("#hudScreen");
  body.innerHTML = "";
  $("#hudScreenCap").textContent = item.caption || (item.kind === "video" || item.kind === "youtube" ? "Video" : "Visual");
  const open = $("#hudScreenOpen");
  open.hidden = !item.link; if (item.link) open.href = item.link;
  const fail = (what) => { body.innerHTML = `<div class="msg">Couldn't load the ${what} here.${item.link ? " Tap OPEN ↗ to see it." : ""}</div>`; };
  const id = item.kind === "youtube" ? ytId(item.src) : "";
  if (id) {
    const f = document.createElement("iframe");
    f.src = `https://www.youtube-nocookie.com/embed/${id}?autoplay=1&playsinline=1&rel=0&modestbranding=1`;
    f.allow = "autoplay; encrypted-media; picture-in-picture; fullscreen"; f.allowFullscreen = true;
    f.referrerPolicy = "strict-origin-when-cross-origin";
    body.appendChild(f);
  } else if (item.kind === "video") {
    const v = document.createElement("video");
    Object.assign(v, { src: withToken(item.src), controls: true, autoplay: true, muted: true, playsInline: true, loop: false });
    v.onerror = () => fail("video");
    body.appendChild(v);
  } else {
    const img = document.createElement("img");
    img.referrerPolicy = "no-referrer"; img.alt = item.caption || "";
    img.onerror = () => fail("picture");
    img.src = withToken(item.src);
    body.appendChild(img);
  }
  screen.classList.remove("full");
  screen.hidden = false;
  screen.style.animation = "none"; void screen.offsetWidth; screen.style.animation = "";   // replay the opening
  els.stage.classList.add("has-screen");
}

function closeScreen() {
  $("#hudScreen").hidden = true; $("#hudScreen").classList.remove("full");
  $("#hudScreenBody").innerHTML = "";   // stops a playing video
  els.stage.classList.remove("has-screen");
}

// ---------------------------------------------------------------- the camera button: you show Jarvis

async function shrinkPhoto(file) {
  // Phone photos are 12-48 MP: send at most 2000 px as JPEG (fast upload; also turns HEIC into JPEG).
  try {
    const bmp = await createImageBitmap(file);
    const k = Math.min(1, 2000 / Math.max(bmp.width, bmp.height));
    const c = document.createElement("canvas");
    c.width = Math.round(bmp.width * k); c.height = Math.round(bmp.height * k);
    c.getContext("2d").drawImage(bmp, 0, 0, c.width, c.height);
    const blob = await new Promise(r => c.toBlob(r, "image/jpeg", 0.85));
    return blob ? new File([blob], "photo.jpg", { type: "image/jpeg" }) : file;
  } catch { return file; }
}

async function attachFile(file) {
  if (!file) return;
  const kind = (file.type || "").startsWith("video/") || /\.(mov|mp4|m4v|webm)$/i.test(file.name) ? "video" : "image";
  if (file.size > 200 * 1024 * 1024) { attachState = { phase: "error", kind, msg: "That's over 200 MB. Try a shorter clip." }; renderChip(); return; }
  attachState = { phase: "uploading", kind, pct: 0, name: file.name, preview: kind === "image" ? URL.createObjectURL(file) : "" };
  renderChip();
  const upload = kind === "image" ? await shrinkPhoto(file) : file;
  const form = new FormData(); form.append("file", upload, upload.name || file.name);
  const xhr = new XMLHttpRequest();
  xhr.open("POST", "/api/attach");
  xhr.setRequestHeader("X-Jarvis-Token", token());
  xhr.upload.onprogress = (e) => { if (e.lengthComputable && attachState) { attachState.pct = Math.round(e.loaded / e.total * 100); renderChip(); } };
  xhr.onload = () => {
    let r = {}; try { r = JSON.parse(xhr.responseText); } catch {}
    if (xhr.status === 200) attachState = { ...attachState, phase: "ready", id: r.id, ready: kind === "image" };
    else attachState = { phase: "error", kind, msg: r.detail || `Upload failed (${xhr.status})` };
    renderChip();
  };
  xhr.onerror = () => { attachState = { phase: "error", kind, msg: "Upload failed: no connection to Jarvis." }; renderChip(); };
  xhr.send(form);
}

function syncAttachment(a) {
  if (!attachState || attachState.phase !== "ready") return;
  if (a && a.id === attachState.id) {
    if (a.ready !== attachState.ready) { attachState.ready = a.ready; renderChip(); }
  } else {   // the server no longer has it waiting: it went with your question
    attachState = { phase: "sent", kind: attachState.kind }; renderChip();
    setTimeout(() => { if (attachState?.phase === "sent") { attachState = null; renderChip(); } }, 4000);
  }
}

function renderChip() {
  const chip = $("#hudChip"), a = attachState;
  chip.hidden = !a;
  if (!a) return;
  const icon = a.preview ? `<img src="${a.preview}" alt="">` : `<span class="ico">${a.kind === "video" ? "🎞" : "📷"}</span>`;
  const what = a.kind === "video" ? "Video" : "Photo";
  if (a.phase === "uploading") {
    chip.innerHTML = `${icon}<div class="txt">Sending ${what.toLowerCase()} to Jarvis… ${a.pct}%<div class="bar"><i style="width:${a.pct}%"></i></div></div>`;
  } else if (a.phase === "ready") {
    const prep = a.kind === "video" && !a.ready ? " (preparing frames and sound…)" : "";
    chip.innerHTML = `${icon}<div class="txt">${what} attached${prep}<small>Tap the core and ask about it, or send it as is</small></div>
      <button type="button" data-act="send">Send</button><button type="button" data-act="drop" aria-label="Remove">✕</button>`;
  } else if (a.phase === "sent") {
    chip.innerHTML = `${icon}<div class="txt">✓ ${what} shown to Jarvis</div>`;
  } else {
    chip.innerHTML = `<span class="ico">⚠</span><div class="txt">${esc(a.msg)}</div><button type="button" data-act="drop">OK</button>`;
  }
}

function chipAction(act) {
  if (act === "drop") {
    if (attachState?.phase === "ready") fetch("/api/attach", { method: "DELETE", headers: { "X-Jarvis-Token": token() } }).catch(() => {});
    attachState = null; renderChip();
  } else if (act === "send") {   // ask through the app's normal flow, so the answer is spoken as usual
    const text = document.getElementById("text"), form = document.getElementById("chat");
    if (!text || !form) return;
    text.value = attachState?.kind === "video" ? "Take a look at this video." : "Take a look at this.";
    form.dispatchEvent(new Event("submit", { cancelable: true }));
  }
}

// ---------------------------------------------------------------- captions and links from the voice app

function watchConversation() {
  const log = document.getElementById("log"), chip = document.getElementById("linkChip");
  const update = () => {
    const last = (cls) => { const all = log ? log.querySelectorAll(`.msg.${cls}`) : []; return all.length ? all[all.length - 1] : null; };
    const you = last("you"), jarvis = last("jarvis");
    const order = you && jarvis && (you.compareDocumentPosition(jarvis) & Node.DOCUMENT_POSITION_FOLLOWING) ? [you, jarvis] : [jarvis, you];
    els.comms.innerHTML = order.filter(Boolean).map(m => {
      const who = m.classList.contains("you") ? "you" : "jarvis";
      return `<div class="${who}"><b>${who === "you" ? "YOU" : "JARVIS"}</b>${esc(m.firstChild?.textContent || m.textContent)}</div>`;
    }).join("");
    const link = els.linkChip;
    link.hidden = !chip || chip.hidden;
    if (chip && !chip.hidden) { link.href = chip.href; link.textContent = chip.textContent; }
  };
  if (log) new MutationObserver(update).observe(log, { childList: true, subtree: true, characterData: true });
  if (chip) new MutationObserver(update).observe(chip, { attributes: true, childList: true });
  update();
}

// ---------------------------------------------------------------- 3D

function glowTexture(THREE, inner = "rgba(233,251,255,1)", mid = "rgba(76,201,240,.55)") {
  const c = document.createElement("canvas"); c.width = c.height = 128;
  const g = c.getContext("2d"), grad = g.createRadialGradient(64, 64, 0, 64, 64, 64);
  grad.addColorStop(0, inner); grad.addColorStop(.25, mid); grad.addColorStop(1, "rgba(76,201,240,0)");
  g.fillStyle = grad; g.fillRect(0, 0, 128, 128);
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t;
}

function createScene(THREE, stage, labels) {
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "low-power" });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  stage.prepend(renderer.domElement);
  const scene = new THREE.Scene(), camera = new THREE.PerspectiveCamera(40, 1, 0.1, 100);
  camera.position.set(0, 0.6, 7.2); camera.lookAt(0, 0, 0);
  const add = (o) => (scene.add(o), o);
  const additive = (color, opacity) => ({ color, transparent: true, opacity, blending: THREE.AdditiveBlending, depthWrite: false });

  // the core: two counter-rotating wireframe shells, a hot centre and a dust shell
  const core = add(new THREE.Group());
  const outer = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.IcosahedronGeometry(1, 1)), new THREE.LineBasicMaterial(additive("#4cc9f0", .85)));
  const inner = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.IcosahedronGeometry(.62, 0)), new THREE.LineBasicMaterial(additive("#bdf3ff", .9)));
  const shellMat = new THREE.MeshBasicMaterial({ ...additive("#0d6f94", .18), side: THREE.BackSide });
  core.add(outer, inner, new THREE.Mesh(new THREE.SphereGeometry(1.02, 32, 16), shellMat));
  const glow = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTexture(THREE), ...additive("#ffffff", .95) }));
  glow.scale.setScalar(2.6); core.add(glow);
  const halo = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTexture(THREE, "rgba(76,201,240,.5)", "rgba(76,201,240,.18)"), ...additive("#ffffff", .7) }));
  halo.scale.setScalar(6.5); add(halo);
  const pts = []; for (let i = 0; i < 420; i++) { const v = new THREE.Vector3().randomDirection().multiplyScalar(1.35 + Math.random() * .5); pts.push(v.x, v.y, v.z); }
  const dustGeo = new THREE.BufferGeometry(); dustGeo.setAttribute("position", new THREE.Float32BufferAttribute(pts, 3));
  const dust = add(new THREE.Points(dustGeo, new THREE.PointsMaterial({ ...additive("#7fe3ff", .55), size: .035 })));
  // a flat "floor" ring under the core
  const floor = add(new THREE.Mesh(new THREE.RingGeometry(1.5, 1.52, 96), new THREE.MeshBasicMaterial({ ...additive("#4cc9f0", .35), side: THREE.DoubleSide })));
  floor.rotation.x = -Math.PI / 2; floor.position.y = -1.7;
  const ticks = add(new THREE.LineSegments(new THREE.BufferGeometry(), new THREE.LineBasicMaterial(additive("#4cc9f0", .35))));
  { const p = []; for (let i = 0; i < 72; i++) { const a = i / 72 * Math.PI * 2, r1 = 1.6, r2 = i % 6 ? 1.66 : 1.75; p.push(Math.cos(a) * r1, 0, Math.sin(a) * r1, Math.cos(a) * r2, 0, Math.sin(a) * r2); }
    ticks.geometry.setAttribute("position", new THREE.Float32BufferAttribute(p, 3)); ticks.position.y = -1.7; }

  // a bright segment sweeping round the floor ring, so it visibly turns
  const scan = new THREE.Mesh(new THREE.TubeGeometry(new THREE.CatmullRomCurve3(circlePoints(1.56, 0, Math.PI * .24, 24)), 24, .02, 6, false),
    new THREE.MeshBasicMaterial(additive("#7fe3ff", .9)));
  scan.rotation.x = -Math.PI / 2; scan.position.y = -1.7; add(scan);

  // One orbit per job (and per open dev request): a river of light flowing round the globe, the
  // whole orbit slowly swinging around it, with one dot per step (bright = done). Queued: dim, slow.
  // (Option C, "Light stream", from /orbits. Before, orbits turned within their own plane and
  // looked like a still line.)
  const rings = new Map();   // id -> {group, plane, pts, head, steps, radius, color, ...}
  const flashes = [], ripples = [];
  let rippleClock = 0;
  const FLOW = 200;
  function circlePoints(r, from, to, n = 96) {
    const p = []; for (let i = 0; i <= n; i++) { const a = from + (to - from) * i / n; p.push(new THREE.Vector3(Math.cos(a) * r, Math.sin(a) * r, 0)); } return p;
  }
  function makeRing(job, index) {
    const radius = 1.85 + index * .42, group = new THREE.Group(), plane = new THREE.Group();
    group.rotation.z = (index % 2 ? -1 : 1) * .3; group.rotation.y = index * 1.3;
    plane.rotation.x = 1.2 + index * .2; group.add(plane);
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(new Float32Array(FLOW * 3), 3));
    g.setAttribute("color", new THREE.BufferAttribute(new Float32Array(FLOW * 3), 3));
    const pts = new THREE.Points(g, new THREE.PointsMaterial({ size: .09, vertexColors: true, transparent: true, blending: THREE.AdditiveBlending, depthWrite: false }));
    const head = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTexture(THREE, "#ffffff", job.color), ...additive("#ffffff", 1) }));
    head.scale.setScalar(.3);
    const steps = new THREE.Group();
    plane.add(pts, head, steps); add(group);
    return { group, plane, pts, head, steps, stepKey: "", radius, color: job.color, c: new THREE.Color(job.color),
      tiltX: plane.rotation.x, a: Math.random() * 6, phase: Math.random() * 6 };
  }
  function setSteps(r, done, total) {
    const key = `${r.color}|${done}/${total}`;
    if (key === r.stepKey) return;
    r.stepKey = key;
    for (const s of [...r.steps.children]) { r.steps.remove(s); s.material.dispose(); }
    for (let k = 0; k < Math.min(total, 24); k++) {
      const a = k / Math.min(total, 24) * Math.PI * 2, on = k < done;
      const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTexture(THREE, "#ffffff", r.color), ...additive("#ffffff", on ? 1 : .4) }));
      s.scale.setScalar(on ? .26 : .14); s.position.set(Math.cos(a) * r.radius, Math.sin(a) * r.radius, 0); r.steps.add(s);
    }
  }
  function setJobs(jobs) {
    const ids = new Set(jobs.map(j => j.id));
    for (const [id, r] of rings) if (!ids.has(id) && !r.leaving) { r.leaving = 1; }
    jobs.forEach((j, i) => {
      let r = rings.get(j.id);
      if (!r || r.leaving) { if (r) scene.remove(r.group); r = makeRing(j, i); rings.set(j.id, r); }
      if (r.color !== j.color) { r.color = j.color; r.c.set(j.color); r.head.material.map = glowTexture(THREE, "#ffffff", j.color); }
      r.label = j.ambient ? "" : j.label || `#${j.id}${j.status === "queued" ? " · QUEUED" : j.total ? ` · ${j.done}/${j.total}` : ""}`;
      r.queued = j.status === "queued";
      r.sweep = j.status === "running" && !j.total && !j.ambient;
      setSteps(r, r.queued ? 0 : j.done, j.total || 0);
      r.head.visible = !r.queued;
    });
  }
  function flash(id, color) {
    const r = rings.get(id);
    const radius = r ? r.radius : 2;
    const m = new THREE.Mesh(new THREE.TorusGeometry(radius, .05, 8, 128), new THREE.MeshBasicMaterial(additive(color, 1)));
    if (r) { r.group.updateMatrixWorld(); r.plane.getWorldQuaternion(m.quaternion); } else m.rotation.x = 1.2;
    add(m); flashes.push({ m, t: 0 });
    if (r) { scene.remove(r.group); rings.delete(id); }
  }
  function flow(r, dt, t, spin) {
    r.group.rotation.y += dt * .15 * spin;                                  // the orbit swings round the globe
    r.plane.rotation.x = r.tiltX + Math.sin(t * .5 + r.phase) * .12;        // and gently rocks
    r.a += dt * (r.sweep ? 1.6 : .9) * spin * (1 + energy) * (r.queued ? .3 : 1);
    const pos = r.pts.geometry.attributes.position.array, col = r.pts.geometry.attributes.color.array, TAU = Math.PI * 2;
    for (let k = 0; k < FLOW; k++) {
      const base = k / FLOW * TAU, a = base + r.a * .35, rr = r.radius + Math.sin(base * 9 + t * 2) * .03;
      pos[k * 3] = Math.cos(a) * rr; pos[k * 3 + 1] = Math.sin(a) * rr; pos[k * 3 + 2] = 0;
      const d = ((a - r.a) % TAU + TAU * 1.5) % TAU - Math.PI;               // distance from the bright packet
      const b = (.18 + .82 * Math.max(0, 1 - Math.abs(d) / 1.1)) * (r.queued ? .4 : 1);
      col[k * 3] = r.c.r * b; col[k * 3 + 1] = r.c.g * b; col[k * 3 + 2] = r.c.b * b;
    }
    r.pts.geometry.attributes.position.needsUpdate = true; r.pts.geometry.attributes.color.needsUpdate = true;
    r.head.position.set(Math.cos(r.a) * r.radius, Math.sin(r.a) * r.radius, 0);
    r.head.scale.setScalar(.28 + .08 * Math.sin(t * 4 + r.phase));
  }

  // label elements, positioned over the canvas each frame
  const labelEls = new Map();
  const v = new THREE.Vector3();
  let w = 0, h = 0;
  function resize() {
    const rect = stage.getBoundingClientRect(); w = rect.width; h = rect.height;
    renderer.setSize(w, h, false); camera.aspect = w / h;
    camera.position.z = w / h < .85 ? 7.2 / Math.max(.55, w / h / .85) : 7.2;   // narrow phone: step back so rings fit
    camera.updateProjectionMatrix();
  }
  resize();
  const ro = new ResizeObserver(resize); ro.observe(stage);

  let raf = 0, last = 0, t = 0, energy = 0, alive = true;
  function frame(ms) {
    if (!alive) return;
    raf = requestAnimationFrame(frame);
    if (document.visibilityState !== "visible" || ms - last < 30) return;   // ~30 fps is plenty, saves battery
    const dt = Math.min(.1, (ms - (last || ms)) / 1000); last = ms; t += dt;
    const talk = document.getElementById("orb"), st = document.body.dataset.state || "idle";
    const level = parseFloat(talk?.style.getPropertyValue("--level")) || 0;
    const target = st === "speaking" ? .55 + .35 * Math.abs(Math.sin(t * 7.3) * Math.sin(t * 3.1)) : st === "listening" ? level : st === "thinking" ? .3 : 0;
    energy += (target - energy) * Math.min(1, dt * 10);
    const spin = st === "thinking" ? 2.4 : 1;
    outer.rotation.y += dt * .25 * spin; outer.rotation.x += dt * .08 * spin;
    inner.rotation.y -= dt * .5 * spin; inner.rotation.z += dt * .2 * spin;
    dust.rotation.y -= dt * .05;
    const dim = st === "standby" || data?.night ? .45 : st === "idle" ? .8 : 1;
    core.scale.setScalar(1 + energy * .22 + Math.sin(t * 1.6) * .015);
    glow.material.opacity = (.75 + energy * .25) * dim; glow.scale.setScalar(2.4 + energy * 1.4);
    halo.material.opacity = (.5 + energy * .4) * dim;
    outer.material.opacity = .85 * dim; inner.material.opacity = .9 * dim;
    ticks.rotation.y += dt * .35 * spin; scan.rotation.z += dt * 1.2 * spin;
    for (const [id, r] of rings) {
      if (r.leaving) { r.leaving += dt; r.group.scale.setScalar(Math.max(.01, 1 - r.leaving)); if (r.leaving > 1) { scene.remove(r.group); rings.delete(id); } continue; }
      flow(r, dt, t, spin);
    }
    // speaking: soft ripples out from the core
    rippleClock += dt;
    if (energy > .4 && st === "speaking" && rippleClock > .7) {
      rippleClock = 0;
      const m = new THREE.Mesh(new THREE.RingGeometry(1.05, 1.07, 96), new THREE.MeshBasicMaterial({ ...additive("#7fe3ff", .35), side: THREE.DoubleSide }));
      m.lookAt(camera.position); add(m); ripples.push({ m, t: 0 });
    }
    for (let i = ripples.length - 1; i >= 0; i--) {
      const p = ripples[i]; p.t += dt; p.m.scale.setScalar(1 + p.t * 1.6); p.m.material.opacity = Math.max(0, .35 - p.t * .3) * dim;
      if (p.t > 1.2) { scene.remove(p.m); p.m.geometry.dispose(); p.m.material.dispose(); ripples.splice(i, 1); }
    }
    for (let i = flashes.length - 1; i >= 0; i--) {
      const f = flashes[i]; f.t += dt;
      f.m.scale.setScalar(1 + f.t * .6); f.m.material.opacity = Math.max(0, 1 - f.t / 2.5);
      if (f.t > 2.5) { scene.remove(f.m); f.m.geometry.dispose(); flashes.splice(i, 1); }
    }
    renderer.render(scene, camera);
    // labels follow each ring's glowing head
    for (const [id, r] of rings) {
      let el = labelEls.get(id);
      if (!el) { el = document.createElement("div"); el.className = "lbl"; labels.appendChild(el); labelEls.set(id, el); }
      r.head.getWorldPosition(v).project(camera);
      el.style.left = `${(v.x + 1) / 2 * w}px`; el.style.top = `${(1 - v.y) / 2 * h}px`;
      el.style.color = r.color; el.textContent = r.label || ""; el.style.opacity = r.leaving ? 0 : 1; el.hidden = !r.label;
    }
    for (const [id, el] of labelEls) if (!rings.has(id)) { el.remove(); labelEls.delete(id); }
  }
  raf = requestAnimationFrame(frame);
  return {
    setJobs, flash,
    dispose() { alive = false; cancelAnimationFrame(raf); ro.disconnect(); renderer.dispose(); renderer.domElement.remove(); labels.innerHTML = ""; },
  };
}

// ---------------------------------------------------------------- start / stop

export async function start(container, opts = {}) {
  demo = !!opts.demo;
  if (!root) {
    root = container;
    const style = document.createElement("style"); style.textContent = CSS; document.head.appendChild(style);
    root.innerHTML = TEMPLATE;
    els = { dev: $("#hudDev"), devPanel: $("#hudDevPanel"), link: $("#hudLink"), clock: $("#hudClock"), mode: $("#hudMode"), gauges: $("#hudGauges"), jobs: $("#hudJobs"),
      feed: $("#hudFeed"), timers: $("#hudTimers"), timersPanel: $("#hudTimersPanel"), agenda: $("#hudAgenda"),
      agendaPanel: $("#hudAgendaPanel"), status: $("#hudStatus"), banner: $("#hudBanner"), stage: $("#hudStage"),
      comms: $("#hudComms"), linkChip: $("#hudLinkChip") };
    $("#hudClose").onclick = () => opts.onClose?.();
    $("#hudAttach").onclick = () => $("#hudFile").click();
    $("#hudFile").onchange = (e) => { const f = e.target.files?.[0]; e.target.value = ""; attachFile(f); };
    $("#hudChip").onclick = (e) => { const b = e.target.closest("button[data-act]"); if (b) chipAction(b.dataset.act); };
    $("#hudScreenClose").onclick = closeScreen;
    $("#hudScreenBody").onclick = (e) => { if (e.target.tagName === "IMG") $("#hudScreen").classList.toggle("full"); };
    watchConversation();
    $("#hudTap").onclick = () => document.getElementById("orb")?.click();   // talk to Jarvis from the HUD
    els.jobs.onclick = (e) => { const j = e.target.closest(".hjob"); if (!j) return;
      const id = +j.dataset.id; expanded.has(id) ? expanded.delete(id) : expanded.add(id); render(); };
  }
  running = true;
  $("#hudClose").hidden = opts.closable === false;   // the HUD is the app's home screen: nowhere to close to
  if (!scene3d) {
    try {
      const THREE = await import(THREE_URL);
      if (running && !scene3d) scene3d = createScene(THREE, els.stage, $("#hudLabels"));
    } catch (e) {
      console.warn("HUD: 3D unavailable, using the flat core", e);
      $("#hudCore2d").hidden = false;
    }
  }
  clearInterval(pollTimer); clearInterval(tick._h);
  poll(); pollTimer = setInterval(() => document.visibilityState === "visible" && poll(), POLL_MS);
  tick(); tick._h = setInterval(tick, 1000);
  render();
}

export function stop() {
  running = false;
  clearInterval(pollTimer); clearInterval(tick._h);
  scene3d?.dispose(); scene3d = null;   // frees the GPU while the HUD isn't on screen
}
