// HyDrive Control Suite - browser side.
// The server is the authority on setpoints and safety; this file only sends
// operator intents and renders what the server reports.
import { t, fmt, applyI18n, getLang, setLang } from "./i18n.js";
import { makeGauge, makeTimeChart, makeXY, resizeAll } from "./charts.js";
import { buildFlow, relabelFlow, updateFlow } from "./flow.js";

const $ = sel => document.querySelector(sel);
const $$ = sel => [...document.querySelectorAll(sel)];

const MAX_SAMPLES = 6000;
const HEARTBEAT_MS = 400;

const app = {
  ws: null, client: null, state: null, last: null,
  samples: [], logs: [], plotsPaused: false, plotsFrom: 0,
  xy: { elz: { a: [], w: [] }, fc: { v: [], w: [] }, sc: { v: [], a: [], t0: null } },
  tab: "control", lastHb: 0, renderQueued: false, dragging: null,
  elastic: localStorage.getItem("hydrive.elastic") === "1",
};
const isController = () => app.state && app.state.controller === app.client;
const isConnected = () => app.state?.link.status === "connected";
const get = (m, key) => key.startsWith("set.") ? m.set?.[key.slice(4)] : m[key];

// ---------------------------------------------------------------- websocket
function connectWs() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  app.ws = ws;
  ws.onopen = () => send({ type: "lang", lang: getLang() });
  ws.onmessage = ev => {
    const msg = JSON.parse(ev.data);
    // Event-driven heartbeat: keeps working when the browser throttles timers
    // in background tabs, because samples keep arriving.
    heartbeat();
    switch (msg.type) {
      case "hello": app.client = msg.client; break;
      case "history":
        app.samples = msg.samples.slice(-MAX_SAMPLES);
        app.logs = msg.logs; app.last = app.samples.at(-1) || null;
        renderLog(); queueRender(); break;
      case "state": app.state = msg; renderState(); break;
      case "sample": onSample(msg.d); break;
      case "log": app.logs.push(msg.entry); if (app.logs.length > 500) app.logs.shift();
        appendLog(msg.entry); if (msg.entry.level !== "info") toast(msg.entry.msg, msg.entry.level); break;
      case "rejected":
        toast(msg.msg, "warning"); renderState();
        if (msg.request?.type === "scan") $("#scan-status").textContent = msg.msg;
        break;
      case "scan_state": onScanState(msg); break;
    }
  };
  ws.onclose = () => {
    app.state = null; renderState();
    setTimeout(connectWs, 1000);
  };
}
function send(msg) { if (app.ws?.readyState === WebSocket.OPEN) app.ws.send(JSON.stringify(msg)); }
function heartbeat(force = false) {
  const now = Date.now();
  if (force || now - app.lastHb >= HEARTBEAT_MS) { app.lastHb = now; send({ type: "hb" }); }
}
setInterval(heartbeat, HEARTBEAT_MS);

// ---------------------------------------------------------------- controls
const pending = new Map();
function setValue(key, value, immediate = false) {
  // Coalesce slider drags to ~10 messages/s; always send the final value.
  if (immediate) { clearTimeout(pending.get(key)?.timer); pending.delete(key); send({ type: "set", key, value }); return; }
  const p = pending.get(key);
  if (p) { p.value = value; return; }
  send({ type: "set", key, value });
  const entry = { value, timer: setTimeout(() => {
    pending.delete(key);
    if (entry.value !== value) send({ type: "set", key, value: entry.value });
  }, 100) };
  pending.set(key, entry);
}

function bindControls() {
  $$("input[data-key], select[data-key]").forEach(el => {
    const key = el.dataset.key;
    const val = () => Number(el.value);
    if (el.type === "range") {
      el.addEventListener("pointerdown", () => { app.dragging = el; });
      el.addEventListener("input", () => { syncTwins(el); setValue(key, val()); });
      el.addEventListener("change", () => {
        app.dragging = null;
        if (SPRING_KEYS.has(key) && app.elastic) springBack(el);
        else setValue(key, val(), true);
      });
    } else {
      el.addEventListener("change", () => setValue(key, val(), true));
      el.addEventListener("keydown", e => { if (e.key === "Enter") el.blur(); });
    }
  });
  document.addEventListener("pointerup", () => {
    const el = app.dragging; app.dragging = null;
    if (SPRING_KEYS.has(el?.dataset.key) && app.elastic) springBack(el);
  });
  $$(".toggle[data-key]").forEach(el => el.addEventListener("click", () => {
    const key = el.dataset.key, on = el.getAttribute("aria-pressed") !== "true";
    if (key === "electrolyzer") setValue("electrolyzer_v", on ? 4 : 0, true);
    else setValue(key, on, true);
  }));
  $$("[data-preset]").forEach(el => el.addEventListener("click", () =>
    setValue(el.dataset.preset, Number(el.dataset.value), true)));
  $("#btn-elastic").addEventListener("click", () => {
    app.elastic = !app.elastic; localStorage.setItem("hydrive.elastic", app.elastic ? "1" : "0");
    renderState();
    if (app.elastic) for (const k of SPRING_KEYS) if (app.state?.setpoints?.[k] > 0) setValue(k, 0, true);
  });
}
function syncTwins(src) {
  $$(`[data-key="${src.dataset.key}"]`).forEach(el => { if (el !== src && el.tagName === "INPUT") el.value = src.value; });
}
// Elastic, as in the original: both the power and the recuperation slider
// spring back to 0 when released (accelerator / brake pedal).
const SPRING_KEYS = new Set(["vehicle_power_pct", "recuperation_pct"]);
function springBack(el) {
  el.value = 0; syncTwins(el); setValue(el.dataset.key, 0, true);
}
function stopAll() { send({ type: "stop" }); heartbeat(true); }

// ---------------------------------------------------------------- state rendering
function renderState() {
  const s = app.state;
  const status = s ? s.link.status : "disconnected";
  $("#link-dot").className = "dot " + status;
  $("#link-text").textContent = s ? t("link." + status) + (s.link.error && status === "error" ? "" : "") : "…";
  $("#link-text").title = s?.link.error || "";
  const ctl = isController();
  $("#btn-connect").hidden = ["connected", "connecting", "reconnecting"].includes(status);
  $("#btn-disconnect").hidden = !$("#btn-connect").hidden;
  $("#btn-connect").disabled = !ctl; $("#btn-disconnect").disabled = !ctl;
  $("#role-text").textContent = !s ? "" : ctl ? t("role.control") : s.controller ? t("role.view") : t("role.none");
  $("#btn-take").hidden = !s || ctl;
  document.body.classList.toggle("viewonly", !!s && !ctl);
  $("#st-sim").hidden = !s?.simulated;

  const rec = s?.recording;
  $("#btn-record").setAttribute("aria-pressed", rec?.active ? "true" : "false");
  $("#rec-text").textContent = t(rec?.active ? "rec.stop" : "rec.start");
  $("#btn-record").disabled = !ctl;
  $("#btn-record").title = rec?.active ? rec.file : "";

  const sp = s?.setpoints || {};
  const enabled = ctl && status === "connected";
  $$("input[data-key], select[data-key], .toggle[data-key], [data-preset]").forEach(el => { el.disabled = !enabled; });
  $$("input[data-key], select[data-key]").forEach(el => {
    const v = sp[el.dataset.key];
    if (v === undefined || el === app.dragging || el === document.activeElement || pending.has(el.dataset.key)) return;
    if (el.tagName === "SELECT") el.value = String(v); else el.value = v;
  });
  $$(".toggle[data-key]").forEach(el => {
    const key = el.dataset.key;
    const on = key === "electrolyzer" ? sp.electrolyzer_v > 0 : !!sp[key];
    el.setAttribute("aria-pressed", on ? "true" : "false");
  });
  // Mirror the server's interlocks so impossible actions look impossible.
  if (enabled) {
    const benchBusy = sp.testbench_power_pct > 0 || sp.coasting;
    $$('.toggle[data-key="electrolyzer"]').forEach(el => { el.disabled = benchBusy && !(sp.electrolyzer_v > 0); });
    $$('[data-key="electrolyzer_v"]').forEach(el => { el.disabled = benchBusy; });
  }
  $("#btn-elastic").setAttribute("aria-pressed", app.elastic ? "true" : "false");
  $("#btn-elastic").disabled = !enabled;

  const tm = s?.timers || {};
  $("#recup-timer").textContent = tm.recup_left_s != null ? `${t("recup.left")} ${mmss(tm.recup_left_s)}` : "";
  $("#elz-timer").textContent = tm.elz_left_s != null ? `${t("elz.left")} ${mmss(tm.elz_left_s)}` : "";
  renderDriveState();
  $("#st-bt").className = "led " + (status === "connected" ? "blue" : status === "reconnecting" || status === "error" ? "bad" : "");
  $("#st-acq").className = "led " + (rec?.active ? "on" : "");
  renderAbout();
}
const mmss = s => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

function renderDriveState() {
  const sp = app.state?.setpoints || {};
  const el = $("#drive-state");
  let cls = "", txt = t("drive.idle");
  if (sp.brake) { cls = "recup"; txt = t("drive.recup"); }
  else if (sp.vehicle_power_pct > 0) {
    cls = "drive"; txt = t(sp.reverse ? "drive.reverse" : "drive.drive");
    if (!sp.fuel_cell && !sp.supercap) txt = t("drive.nosource");
  }
  el.className = "drive-state " + cls; el.textContent = isConnected() ? txt : "–";
}

// ---------------------------------------------------------------- samples
function onSample(m) {
  app.samples.push(m);
  if (app.samples.length > MAX_SAMPLES) app.samples.splice(0, app.samples.length - MAX_SAMPLES);
  app.last = m;
  collectXY(m);
  queueRender();
}
function queueRender() {
  if (app.renderQueued) return;
  app.renderQueued = true;
  requestAnimationFrame(() => { app.renderQueued = false; renderSample(); });
}

let gauges = {}, timeCharts = {}, xyCharts = {}, lastChartDraw = 0;
function renderSample() {
  const m = app.last;
  $$("[data-m]").forEach(el => { el.textContent = m ? fmt(m[el.dataset.m], Number(el.dataset.d || 2)) : "–"; });
  $("#speed").textContent = m ? fmt(m.speed_kmh, 1) : "–";
  const sp = app.state?.setpoints || {};
  gauges.power?.set(isConnected() ? sp.vehicle_power_pct : 0);
  gauges.rpm?.set(m?.motor_rpm ?? 0);
  gauges.tb?.set(m?.tb_a ?? 0);
  $$("#cells .bar i").forEach((bar, i) => {
    const v = m ? m[`cell${i + 1}_v`] : 0;
    bar.style.height = `${Math.max(0, Math.min(1, v)) * 100}%`;
    bar.classList.toggle("low", m && sp.fuel_cell && v < 0.4);
    bar.parentElement.title = m ? `${fmt(v, 3)} V` : "";
  });
  $("#sc-meter").style.width = `${m ? m.sc_pct : 0}%`;
  $("#sc-pct").textContent = m ? `${fmt(m.sc_pct, 0)} %` : "–";
  // status bar
  const conn = isConnected() && m;
  $("#st-bat").className = "led " + (!conn ? "" : m.battery_warning ? "bad" : m.charger_state === "charging" ? "warn" : "on");
  $("#st-bat-v").textContent = conn ? `${fmt(m.battery_v)} V` : "–";
  $("#st-bat-state").textContent = conn ? t("charger." + m.charger_state) : "";
  $("#st-elz").className = "led " + (conn && m.elz_a > 0.02 ? "on" : "");
  $("#st-tb").className = "led " + (conn && m.testbench_connected ? "on" : "");
  $("#st-pp").className = "led " + (conn && m.supply_connected ? "on" : "");
  $("#st-pp-v").textContent = conn ? `${fmt(m.supply_v)} V` : "–";
  $("#st-error").textContent = conn && m.error_code ? `⚠ ${m.error_text}` : "";
  if (app.tab === "flow") updateFlow(m, sp, isConnected());
  // Charts are the expensive part: ~4 fps is plenty.
  const now = performance.now();
  if (now - lastChartDraw > 250) { lastChartDraw = now; drawCharts(); }
}

function windowed(seconds) {
  const from = Math.max(app.plotsFrom, Date.now() - seconds * 1000);
  let i = app.samples.length;
  while (i > 0 && app.samples[i - 1].t >= from) i--;
  return app.samples.slice(i);
}
function drawCharts() {
  if (app.tab === "control") timeCharts.trend.update(windowed(120), get);
  if (app.tab === "plots" && !app.plotsPaused) timeCharts.all.update(windowed(Number($("#plots-window").value)), get);
  for (const k of ["elz", "fc", "sc"]) {
    if (app.tab !== k) continue;
    timeCharts[k].update(windowed(120), get);
    const xy = app.xy[k];
    xyCharts[k].update(k === "elz" ? { a: xy.a, w: xy.w } : k === "fc" ? { v: xy.v, w: xy.w } : { v: xy.v, a: xy.a });
  }
}

function collectXY(m) {
  const sp = m.set || {};
  const cap = (arr, p) => { arr.push(p); if (arr.length > 5000) arr.shift(); };
  if (sp.electrolyzer_v > 0 || m.elz_v > 0.05) { cap(app.xy.elz.a, [m.elz_v, m.elz_a]); cap(app.xy.elz.w, [m.elz_v, m.elz_w]); }
  if (sp.fuel_cell) { cap(app.xy.fc.v, [m.fc_a, m.fc_v]); cap(app.xy.fc.w, [m.fc_a, m.fc_w]); }
  if (sp.supercap) {
    const sc = app.xy.sc; if (sc.t0 == null) sc.t0 = m.t;
    const ts = (m.t - sc.t0) / 1000; cap(sc.v, [ts, m.sc_v]); cap(sc.a, [ts, m.sc_a]);
  }
}

// ---------------------------------------------------------------- charts setup
const PLOT_GROUPS = [
  ["grp.system", [["battery_v", "#607d8b"], ["supply_v", "#9e9e9e"]]],
  ["grp.sc", [["sc_v", "#7cb342"], ["sc_a", "#c0ca33"], ["sc_ws", "#33691e"]]],
  ["grp.fc", [["fc_a", "#1e88e5"], ["fc_v", "#3949ab"], ["fc_w", "#00838f"],
              ["cell1_v", "#90caf9"], ["cell2_v", "#64b5f6"], ["cell3_v", "#42a5f5"], ["cell4_v", "#2196f3"], ["cell5_v", "#1976d2"]]],
  ["grp.elz", [["elz_v", "#00897b"], ["elz_a", "#26a69a"], ["elz_w", "#004d40"]]],
  ["grp.bench", [["tb_a", "#7e57c2"], ["speed_kmh", "#ef6c00"]]],
];
function setupCharts() {
  gauges.power = makeGauge($("#g-power"), { min: 0, max: 100, color: "#ef8a17", titleKey: "g.power", decimals: 0 });
  gauges.rpm = makeGauge($("#g-rpm"), { min: 0, max: 2000, splitNumber: 4, color: "#1565c0", titleKey: "g.rpm", decimals: 1, scale: 100 });
  gauges.tb = makeGauge($("#g-tb"), { min: 0, max: 2, splitNumber: 8, color: "#7e6bb5", titleKey: "g.tb", decimals: 3, labelDecimals: 2 });

  const all = PLOT_GROUPS.flatMap(([, s]) => s.map(([key, color]) => ({ key, color, label: "s." + key })));
  timeCharts.all = makeTimeChart($("#chart-all"), { series: all, axes: [""], legend: false });
  const saved = JSON.parse(localStorage.getItem("hydrive.series") || "null")
    || ["battery_v", "sc_v", "sc_a", "fc_a", "fc_v", "elz_v", "elz_a", "tb_a"];
  const picker = $("#series-picker");
  picker.innerHTML = PLOT_GROUPS.map(([g, s]) => `<h4 data-i18n="${g}"></h4>` + s.map(([key, color]) =>
    `<label><input type="checkbox" value="${key}" ${saved.includes(key) ? "checked" : ""}>
     <span class="sw" style="background:${color}"></span><span data-i18n="s.${key}"></span></label>`).join("")).join("");
  const applyPick = () => {
    const keys = $$("#series-picker input:checked").map(i => i.value);
    localStorage.setItem("hydrive.series", JSON.stringify(keys));
    timeCharts.all.setVisible(keys); drawCharts();
  };
  applyI18n(picker);
  picker.addEventListener("change", applyPick);
  timeCharts.all.setVisible(saved);

  timeCharts.trend = makeTimeChart($("#chart-trend"), { axes: ["", ""], series: [
    { key: "speed_kmh", label: "s.speed_kmh", color: "#ef6c00" }, { key: "fc_w", label: "s.fc_w", color: "#1e88e5" },
    { key: "sc_v", label: "s.sc_v", color: "#7cb342" }, { key: "tb_a", label: "s.tb_a", color: "#7e57c2", axis: 1 }] });
  timeCharts.elz = makeTimeChart($("#chart-elz"), { titleKey: "t.elz.title", axes: ["V, A, W"], series: [
    { key: "set.electrolyzer_v", label: "s.set.electrolyzer_v", color: "#9e9e9e" },
    { key: "elz_v", label: "s.elz_v", color: "#00897b" }, { key: "elz_a", label: "s.elz_a", color: "#1e88e5" },
    { key: "elz_w", label: "s.elz_w", color: "#e53935" }] });
  timeCharts.fc = makeTimeChart($("#chart-fc"), { titleKey: "t.fc.title", axes: ["V, A, W", "cm³/s"], series: [
    { key: "set.eload_a", label: "s.set.eload_a", color: "#9e9e9e" }, { key: "fc_a", label: "s.fc_a", color: "#1e88e5" },
    { key: "fc_v", label: "s.fc_v", color: "#3949ab" }, { key: "fc_w", label: "s.fc_w", color: "#e53935" },
    { key: "set.fan_cm3s", label: "s.set.fan_cm3s", color: "#7cb342", axis: 1 }] });
  timeCharts.sc = makeTimeChart($("#chart-sc"), { titleKey: "t.sc.title", axes: ["V, Ws, A (E-Last)", "A"], series: [
    { key: "set.eload_a", label: "s.set.eload_a", color: "#9e9e9e" }, { key: "sc_v", label: "s.sc_v", color: "#7cb342" },
    { key: "sc_ws", label: "s.sc_ws", color: "#33691e" }, { key: "sc_a", label: "s.sc_a", color: "#c0ca33", axis: 1 }] });

  xyCharts.elz = makeXY($("#xy-elz"), { titleKey: "xy.elz.title", xName: "s.elz_v", axes: ["A", "W"], series: [
    { key: "a", label: "s.elz_a", color: "#1e88e5" }, { key: "w", label: "s.elz_w", color: "#e53935", axis: 1 }] });
  xyCharts.fc = makeXY($("#xy-fc"), { titleKey: "xy.fc.title", xName: "s.fc_a", axes: ["V", "W"], series: [
    { key: "v", label: "s.fc_v", color: "#3949ab" }, { key: "w", label: "s.fc_w", color: "#e53935", axis: 1 }] });
  xyCharts.sc = makeXY($("#xy-sc"), { titleKey: "xy.sc.title", xName: "s", axes: ["V", "A"], series: [
    { key: "v", label: "s.sc_v", color: "#7cb342" }, { key: "a", label: "s.sc_a", color: "#c0ca33", axis: 1 }] });

  $$("[data-clear-xy]").forEach(b => b.addEventListener("click", () => {
    const k = b.dataset.clearXy;
    app.xy[k] = k === "elz" ? { a: [], w: [] } : k === "fc" ? { v: [], w: [] } : { v: [], a: [], t0: null };
    drawCharts();
  }));
  $("#plots-pause").addEventListener("click", () => {
    app.plotsPaused = !app.plotsPaused;
    $("#plots-pause").textContent = t(app.plotsPaused ? "plots.resume" : "plots.pause");
    drawCharts();
  });
  $("#plots-clear").addEventListener("click", () => { app.plotsFrom = Date.now(); drawCharts(); });
  $("#plots-window").addEventListener("change", drawCharts);
  $("#plots-csv").addEventListener("click", () => download(tableText(","), "text/csv",
    `HyDrive-Plot_${new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-")}.csv`));
  $("#plots-copy").addEventListener("click", async () => {
    await navigator.clipboard.writeText(tableText("\t")); toast(t("plots.copied"), "info");
  });
}
function tableText(sep) {
  const keys = $$("#series-picker input:checked").map(i => i.value);
  const rows = windowed(Number($("#plots-window").value));
  const dec = v => (v == null ? "" : getLang() === "de" && sep !== "," ? String(v).replace(".", ",") : String(v));
  return [["time", ...keys.map(k => t("s." + k))].join(sep),
          ...rows.map(m => [new Date(m.t).toLocaleTimeString(), ...keys.map(k => dec(get(m, k)))].join(sep))].join("\n");
}
function download(text, type, name) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type })); a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

// ---------------------------------------------------------------- tabs, log, dialogs
function showTab(name) {
  app.tab = name;
  $$(".tabs [role=tab]").forEach(b => b.setAttribute("aria-selected", b.dataset.tab === name ? "true" : "false"));
  $$("section.tab").forEach(s => { s.hidden = s.id !== "tab-" + name; });
  if (name === "log") loadRecordings();
  requestAnimationFrame(() => { resizeAll(); lastChartDraw = 0; renderSample(); });
}

const levelText = { info: "info", warning: "warn", error: "error" };
function logRow(e) {
  const d = document.createElement("div");
  d.className = e.level;
  d.innerHTML = `<span>${new Date(e.t).toLocaleTimeString()}</span><span class="lvl">${levelText[e.level] || e.level}</span><span></span>`;
  d.lastChild.textContent = e.msg;
  return d;
}
function renderLog() { const el = $("#log"); el.replaceChildren(...app.logs.map(logRow).reverse()); }
function appendLog(e) { const el = $("#log"); el.prepend(logRow(e)); while (el.children.length > 500) el.lastChild.remove(); }

async function loadRecordings() {
  const list = await (await fetch("/api/recordings")).json();
  const ul = $("#recordings");
  if (!list.length) { ul.innerHTML = `<li class="muted">${t("rec.none")}</li>`; return; }
  ul.replaceChildren(...list.map(r => {
    const li = document.createElement("li");
    li.innerHTML = `<a href="/api/recordings/${encodeURIComponent(r.name)}"></a><span class="muted"></span>`;
    li.firstChild.textContent = r.name;
    li.lastChild.textContent = r.active ? t("rec.recording") : `${(r.bytes / 1024).toFixed(0)} kB`;
    return li;
  }));
}

function toast(msg, level = "info") {
  const box = $("#toasts");
  // A modal dialog sits in the browser's top layer above everything else:
  // move the toasts into it so they stay visible.
  const host = document.querySelector("dialog[open]") ?? document.body;
  if (box.parentElement !== host) host.append(box);
  const ms = level === "info" ? 3500 : 7000;
  // The same message again (e.g. while a slider is dragged): extend, don't stack.
  const same = [...box.children].find(el => el.textContent === msg);
  if (same) { clearTimeout(same._timer); same._timer = setTimeout(() => same.remove(), ms); return; }
  const el = document.createElement("div");
  el.className = "toast " + level; el.textContent = msg;
  box.append(el);
  el._timer = setTimeout(() => el.remove(), ms);
}

// Scan progress: the server reports start, devices as they are found, and the end.
function onScanState(sc) {
  clearInterval(app.scanTimer);
  if (sc.running) {
    app.scanT0 ??= performance.now();
    const tick = () => {
      const left = Math.max(0, sc.timeout_s - (performance.now() - app.scanT0) / 1000);
      $("#scan-bar").style.width = `${100 * (1 - left / sc.timeout_s)}%`;
      $("#scan-status").textContent = t("connect.scanning")
        .replace("{s}", Math.ceil(left)).replace("{n}", sc.cars.length);
    };
    tick(); app.scanTimer = setInterval(tick, 200);
    renderScan(sc.cars, true);
  } else if (app.scanT0 != null) {          // a scan this page watched has ended
    app.scanT0 = null;
    $("#scan-status").textContent = sc.error ?? t("connect.found").replace("{n}", sc.cars.length);
    if (sc.error) $("#cars").innerHTML = ""; else renderScan(sc.cars);
  }
  $("#scan-progress").hidden = !sc.running;
  $("#btn-scan").disabled = sc.running;
}

function renderScan(cars, running = false) {
  const tb = $("#cars");
  if (!cars.length) {
    if (running) { tb.innerHTML = ""; return; } tb.innerHTML = `<tr><td colspan="5" class="muted">${t("connect.none")}</td></tr>`; return; }
  tb.replaceChildren(...cars.map(c => {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td class="mono"></td><td class="mono"></td><td></td><td></td><td><button type="button" class="btn"></button></td>`;
    const td = tr.children;
    td[0].textContent = c.address; td[1].textContent = c.legacy_id || t("connect.hidden");
    td[2].textContent = c.rssi ?? ""; td[3].textContent = c.name || "";
    td[4].firstChild.textContent = t("connect.pick");
    td[4].firstChild.onclick = () => { send({ type: "connect", address: c.address }); $("#dlg-connect").close(); };
    return tr;
  }));
}
function renderAbout() {
  const fw = app.state?.firmware;
  $("#fw").innerHTML = fw ? Object.entries(fw).map(([k, v]) => `<tr><td>${t("fw." + k)}</td><td><b>${v}</b></td></tr>`).join("")
    : `<tr><td class="muted">${t("fw.none")}</td></tr>`;
}

function relabel() {
  applyI18n();
  Object.values(gauges).forEach(g => g.relabel());
  Object.values(timeCharts).forEach(c => c.relabel());
  Object.values(xyCharts).forEach(c => c.relabel());
  timeCharts.all.setVisible($$("#series-picker input:checked").map(i => i.value));
  relabelFlow();
  $("#plots-pause").textContent = t(app.plotsPaused ? "plots.resume" : "plots.pause");
  renderState(); renderLog(); renderSample();
}

// ---------------------------------------------------------------- boot
function boot() {
  $("#lang").value = getLang();
  applyI18n();
  buildFlow($("#flow"));
  setupCharts();
  bindControls();
  $$(".tabs [role=tab]").forEach(b => b.addEventListener("click", () => showTab(b.dataset.tab)));
  $("#btn-stop").addEventListener("click", stopAll);
  document.addEventListener("keydown", e => { if (e.key === "Escape") stopAll(); });
  $("#btn-take").addEventListener("click", () => send({ type: "take_control" }));
  $("#btn-connect").addEventListener("click", () => { $("#dlg-connect").showModal(); });
  $("#btn-scan").addEventListener("click", () => { $("#scan-status").textContent = ""; send({ type: "scan" }); });
  $("#btn-disconnect").addEventListener("click", () => send({ type: "disconnect" }));
  $("#btn-record").addEventListener("click", () => send({ type: "record", on: !app.state?.recording.active }));
  $("#btn-about").addEventListener("click", () => $("#dlg-about").showModal());
  $("#rec-refresh").addEventListener("click", loadRecordings);
  $("#lang").addEventListener("change", e => { setLang(e.target.value); send({ type: "lang", lang: getLang() }); relabel(); });
  setInterval(() => { $("#clock").textContent = new Date().toLocaleTimeString(); if (app.state?.timers) renderTimers(); }, 1000);
  renderState(); renderSample();
  connectWs();
}
// Countdown between state messages (server is authoritative, this just ticks).
function renderTimers() {
  const tm = app.state.timers;
  for (const k of ["recup_left_s", "elz_left_s"]) if (tm[k] != null) tm[k] = Math.max(0, tm[k] - 1);
  $("#recup-timer").textContent = tm.recup_left_s != null ? `${t("recup.left")} ${mmss(tm.recup_left_s)}` : "";
  $("#elz-timer").textContent = tm.elz_left_s != null ? `${t("elz.left")} ${mmss(tm.elz_left_s)}` : "";
}
boot();
