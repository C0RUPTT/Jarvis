// Jarvis HUD: a holographic view of what Jarvis is doing right now. Loaded by index.html only when
// the HUD tab is opened, so the voice app itself stays exactly as it was.
//
//  - a glowing 3D core that reacts to the conversation (listening level, thinking, speaking)
//  - one orbiting ring per background job; its bright arc is the job's to-do list (step 3 of 5),
//    a sweeping arc when the job hasn't shared steps yet; a gold flash when a job finishes
//  - job cards, a live activity feed, timer arcs, the next reminders and server gauges
// Data: GET /api/hud every 2 s while the HUD is on screen (nothing runs while it's hidden).
// three.js comes from a CDN; without it (offline, old phone) the HUD still works with a flat core.

const THREE_URL = "https://cdn.jsdelivr.net/npm/three@0.169.0/build/three.module.min.js";
const COLORS = ["#4cc9f0", "#f72585", "#80ed99", "#ffb703"];   // ring colours, matched by the job cards
const GOLD = "#ffd166";
const POLL_MS = 2000;

let root, els = {}, data = null, clockOffset = 0, pollTimer = null, running = false, lastOk = 0;
let demo = false, scene3d = null, prevStatus = new Map(), seenLines = new Set(), expanded = new Set();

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
    </section>
    <section class="hud-side">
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
  renderJobs(d.jobs);
  renderFeed(d.jobs);
  renderAgenda(d);
  scene3d?.setJobs(d.jobs.filter(j => j.status === "running" || j.status === "queued").slice(0, 4).map(j => ({ ...j, color: colorFor(j) })));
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

  // one orbit per job
  const rings = new Map();   // id -> {group, base, arc, head, radius, color, frac, sweep}
  const flashes = [];
  function circlePoints(r, from, to, n = 96) {
    const p = []; for (let i = 0; i <= n; i++) { const a = from + (to - from) * i / n; p.push(new THREE.Vector3(Math.cos(a) * r, Math.sin(a) * r, 0)); } return p;
  }
  function makeRing(job, index) {
    const radius = 1.85 + index * .42, group = new THREE.Group();
    group.rotation.set(1.2 + index * .22, (index % 2 ? -1 : 1) * (.25 + index * .18), 0);
    const base = new THREE.Line(new THREE.BufferGeometry().setFromPoints(circlePoints(radius, 0, Math.PI * 2, 128)),
      new THREE.LineDashedMaterial({ ...additive(job.color, .3), dashSize: .08, gapSize: .06 }));
    base.computeLineDistances();
    const head = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTexture(THREE, "#ffffff", job.color), ...additive("#ffffff", 1) }));
    head.scale.setScalar(.32);
    group.add(base, head); add(group);
    return { group, base, arc: null, head, radius, color: job.color, frac: -1, phase: Math.random() * 6 };
  }
  function setArc(r, frac) {
    if (r.arc) { r.group.remove(r.arc); r.arc.geometry.dispose(); }
    const len = Math.max(.04, frac) * Math.PI * 2;
    const curve = new THREE.CatmullRomCurve3(circlePoints(r.radius, 0, len, Math.max(8, Math.round(64 * frac))));
    r.arc = new THREE.Mesh(new THREE.TubeGeometry(curve, Math.max(8, Math.round(96 * frac)), .028, 6, false),
      new THREE.MeshBasicMaterial(additive(r.color, .95)));
    r.group.add(r.arc); r.frac = frac;
  }
  function setJobs(jobs) {
    const ids = new Set(jobs.map(j => j.id));
    for (const [id, r] of rings) if (!ids.has(id) && !r.leaving) { r.leaving = 1; }
    jobs.forEach((j, i) => {
      let r = rings.get(j.id);
      if (!r || r.leaving) { if (r) scene.remove(r.group); r = makeRing(j, i); rings.set(j.id, r); }
      if (r.color !== j.color) { r.color = j.color; r.base.material.color.set(j.color); r.head.material.map = glowTexture(THREE, "#ffffff", j.color); r.frac = -1; }
      r.label = `#${j.id}${j.status === "queued" ? " · QUEUED" : j.total ? ` · ${j.done}/${j.total}` : ""}`;
      r.queued = j.status === "queued";
      r.sweep = j.status === "running" && !j.total;
      const frac = r.queued ? 0 : r.sweep ? .22 : j.done / j.total;
      if (Math.abs(frac - r.frac) > .001) setArc(r, frac);
      if (r.arc) r.arc.visible = !r.queued;
      r.head.visible = !r.queued;
      r.base.material.opacity = r.queued ? .18 : .3;
    });
  }
  function flash(id, color) {
    const r = rings.get(id);
    const radius = r ? r.radius : 2;
    const m = new THREE.Mesh(new THREE.TorusGeometry(radius, .05, 8, 128), new THREE.MeshBasicMaterial(additive(color, 1)));
    if (r) m.rotation.copy(r.group.rotation); else m.rotation.x = 1.2;
    add(m); flashes.push({ m, t: 0 });
    if (r) { scene.remove(r.group); rings.delete(id); }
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
    ticks.rotation.y += dt * .1;
    for (const [id, r] of rings) {
      if (r.leaving) { r.leaving += dt; r.group.scale.setScalar(Math.max(.01, 1 - r.leaving)); if (r.leaving > 1) { scene.remove(r.group); rings.delete(id); } continue; }
      r.group.rotation.z += dt * (r.sweep ? .9 : .12);
      const a = r.sweep ? 0 : Math.max(.04, r.frac) * Math.PI * 2;
      r.head.position.set(Math.cos(a) * r.radius, Math.sin(a) * r.radius, 0);
      r.head.scale.setScalar(.28 + .08 * Math.sin(t * 4 + r.phase));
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
      el.style.color = r.color; el.textContent = r.label || ""; el.style.opacity = r.leaving ? 0 : 1;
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
    els = { link: $("#hudLink"), clock: $("#hudClock"), mode: $("#hudMode"), gauges: $("#hudGauges"), jobs: $("#hudJobs"),
      feed: $("#hudFeed"), timers: $("#hudTimers"), timersPanel: $("#hudTimersPanel"), agenda: $("#hudAgenda"),
      agendaPanel: $("#hudAgendaPanel"), status: $("#hudStatus"), banner: $("#hudBanner"), stage: $("#hudStage") };
    $("#hudClose").onclick = () => opts.onClose?.();
    $("#hudTap").onclick = () => document.getElementById("orb")?.click();   // talk to Jarvis from the HUD
    els.jobs.onclick = (e) => { const j = e.target.closest(".hjob"); if (!j) return;
      const id = +j.dataset.id; expanded.has(id) ? expanded.delete(id) : expanded.add(id); render(); };
  }
  running = true;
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
