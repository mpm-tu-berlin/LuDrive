// Energy-flow schematic: which component feeds which, live.
// Edge colour = energy type (legend of the original), animation = direction,
// animation speed = magnitude.
import { t, fmt } from "./i18n.js";

const W = 185, H = 64;
const NODES = {
  water:   { x: 45,  y: 70,  band: "var(--e-water)" },
  elz:     { x: 45,  y: 250, band: "var(--elz)" },
  h2tank:  { x: 45,  y: 430, band: "var(--e-h2)" },
  fc:      { x: 275, y: 70,  band: "var(--fc)" },
  fan:     { x: 520, y: 70,  band: "var(--fc)", w: 140 },
  emc:     { x: 330, y: 250, band: "var(--emc)" },
  motor:   { x: 570, y: 250, band: "var(--motor)", w: 160 },
  sc:      { x: 275, y: 430, band: "var(--sc)" },
  bat:     { x: 560, y: 430, band: "#8a949e" },
  pc:      { x: 825, y: 60,  band: "var(--e-info)" },
  tbmotor: { x: 825, y: 240, band: "var(--bench)" },
  tbc:     { x: 825, y: 345, band: "var(--bench)" },
  eload:   { x: 825, y: 450, band: "var(--bench)" },
  supply:  { x: 825, y: 545, band: "#8a949e" },
};
const EDGES = [
  { id: "water",     type: "water", d: "M137 134 V250" },
  { id: "elz-h2",    type: "h2",    d: "M137 314 V430" },
  { id: "h2-fc",     type: "h2",    d: "M230 462 H245 V102 H275" },
  { id: "tbc-elz",   type: "elec",  d: "M825 365 H800 V615 H240 V282 H230" },
  { id: "supply",    type: "elec",  d: "M917 545 V409" },
  { id: "tbc-tb",    type: "elec",  d: "M917 345 V304" },
  { id: "tbc-bat",   type: "elec",  d: "M825 392 H775 V462 H745" },
  { id: "fc-emc",    type: "elec",  d: "M367 134 V190 H422 V250" },
  { id: "sc-emc",    type: "elec",  d: "M367 430 V314" },
  { id: "emc-motor", type: "elec",  d: "M515 282 H570" },
  { id: "emc-fan",   type: "elec",  d: "M470 250 V200 H590 V134" },
  { id: "emc-eload", type: "elec",  d: "M422 314 V395 H785 V482 H825" },
  { id: "mech",      type: "mech",  d: "M730 282 H780 V272 H825" },
  { id: "bt",        type: "info",  d: "M515 262 H540 V165 H790 V92 H825" },
];
const ZONES = [
  { key: "flow.zone.station", x: 25,  y: 30,  w: 222, h: 480 },
  { key: "flow.zone.car",     x: 255, y: 30,  w: 520, h: 490 },
  { key: "flow.zone.bench",   x: 805, y: 200, w: 225, h: 425 },
];
const LEGEND = [["elec", "flow.leg.elec"], ["h2", "flow.leg.h2"], ["mech", "flow.leg.mech"],
                ["water", "flow.leg.water"], ["info", "flow.leg.info"]];

let root;

export function buildFlow(el) {
  const svg = [];
  svg.push(`<svg viewBox="0 0 1050 640" xmlns="http://www.w3.org/2000/svg">`);
  for (const z of ZONES) {
    svg.push(`<rect class="zone" x="${z.x}" y="${z.y}" width="${z.w}" height="${z.h}"/>`);
    svg.push(`<text class="zone-label" data-k="${z.key}" x="${z.x + 12}" y="${z.y + 18}"></text>`);
  }
  for (const e of EDGES) svg.push(`<path class="edge ${e.type}" id="e-${e.id}" d="${e.d}"/>`);
  for (const [id, n] of Object.entries(NODES)) {
    const w = n.w || W;
    svg.push(`<g class="fnode" id="n-${id}" style="--c:${n.band}" transform="translate(${n.x},${n.y})">
      <rect width="${w}" height="${H}"/>
      <rect class="band" width="6" height="${H - 16}" x="0" y="8" fill="${n.band}"/>
      <text class="title" x="16" y="24" data-k="flow.${id}"></text>
      <text class="val" x="16" y="46" id="v-${id}"></text></g>`);
  }
  svg.push(`<g class="flow-legend" transform="translate(35,560)">`);
  LEGEND.forEach(([type, key], i) => {
    const x = (i % 3) * 250, y = Math.floor(i / 3) * 24;
    svg.push(`<path class="edge ${type} on" d="M${x} ${y} h34" style="animation:none"/>
              <text x="${x + 42}" y="${y + 4}" data-k="${key}"></text>`);
  });
  svg.push(`</g></svg>`);
  el.innerHTML = svg.join("");
  root = el;
  relabelFlow();
}

export function relabelFlow() {
  root?.querySelectorAll("[data-k]").forEach(n => { n.textContent = t(n.dataset.k); });
}

function edge(id, on, magnitude = 1, reverse = false) {
  const p = root.querySelector(`#e-${id}`);
  p.classList.toggle("on", !!on);
  p.classList.toggle("rev", !!reverse);
  // stronger flow -> faster dashes (0.35 s .. 2 s per cycle)
  p.style.animationDuration = `${Math.max(0.35, 2 - 1.65 * Math.min(1, magnitude))}s`;
}
const val = (id, text) => { root.querySelector(`#v-${id}`).textContent = text; };
const node = (id, on) => root.querySelector(`#n-${id}`).classList.toggle("on", !!on);

export function updateFlow(m, sp, connected) {
  if (!root) return;
  const s = m || {};
  const set = sp || {};
  const elzOn = (s.elz_a ?? 0) > 0.02;
  const fcOn = (s.fc_a ?? 0) > 0.01;
  const scA = s.sc_a ?? 0;
  const tbOn = (s.tb_a ?? 0) > 0.05;
  const moving = (s.speed_kmh ?? 0) > 0.1;
  const driving = (set.vehicle_power_pct ?? 0) > 0 && !set.brake;
  const recup = set.brake && moving;

  edge("water", elzOn, (s.elz_a ?? 0) / 2);
  edge("elz-h2", elzOn, (s.elz_a ?? 0) / 2);
  edge("h2-fc", fcOn, (s.fc_a ?? 0) / 0.8);
  edge("tbc-elz", elzOn, (s.elz_w ?? 0) / 8);
  edge("supply", (s.supply_v ?? 0) > 1, 0.3);
  edge("tbc-tb", tbOn, (s.tb_a ?? 0) / 2);
  edge("tbc-bat", set.charge_battery, 0.3);
  edge("fc-emc", fcOn, (s.fc_w ?? 0) / 1.2);
  // Same sign as the fuel cell: delivering (out of the supercap) > 0, charging < 0.
  edge("sc-emc", Math.abs(scA) > 0.01, Math.abs(scA) / 0.8, scA < 0);
  edge("emc-motor", (driving && moving) || recup, (s.speed_kmh ?? 0) / 8, recup);
  edge("emc-fan", (set.fan_cm3s ?? 0) > 0 && connected, (set.fan_cm3s ?? 0) / 616);
  edge("emc-eload", (set.eload_a ?? 0) > 0 && (fcOn || Math.abs(scA) > 0.01), set.eload_a ?? 0);
  edge("mech", moving, (s.speed_kmh ?? 0) / 8, tbOn && !driving);
  edge("bt", connected, 0.5);

  node("elz", elzOn); node("h2tank", elzOn || fcOn); node("water", elzOn);
  node("fc", set.fuel_cell); node("sc", set.supercap); node("fan", (set.fan_cm3s ?? 0) > 0);
  node("emc", connected); node("motor", moving); node("tbmotor", tbOn); node("tbc", s.testbench_connected);
  node("eload", (set.eload_a ?? 0) > 0); node("supply", (s.supply_v ?? 0) > 1);
  node("bat", true); node("pc", connected);

  const V = (v, d = 2) => fmt(v, d);
  val("elz", m ? `${V(s.elz_v)} V · ${V(s.elz_a)} A · ${V(s.elz_w)} W` : "");
  val("h2tank", "");
  val("water", "");
  val("fc", m ? `${V(s.fc_v)} V · ${V(s.fc_a, 3)} A · ${V(s.fc_w)} W` : "");
  val("fan", `${V(set.fan_cm3s, 0)} cm³/s`);
  val("sc", m ? `${V(s.sc_v)} V · ${V(scA, 3)} A · ${V(s.sc_ws, 1)} Ws` : "");
  val("emc", !connected ? "" : recup ? t("drive.recup") : driving ? t(set.reverse ? "drive.reverse" : "drive.drive") : t("drive.idle"));
  val("motor", m ? `${V(s.speed_kmh, 1)} km/h · ${V(set.vehicle_power_pct, 0)} %` : "");
  val("bat", m ? `${V(s.battery_v)} V · ${t("charger." + s.charger_state)}` : "");
  val("tbmotor", m ? `${V(s.tb_a)} A · ${V(set.testbench_power_pct, 0)} %` : "");
  val("tbc", "");
  val("eload", `${V(set.eload_a)} A`);
  val("supply", m ? `${V(s.supply_v)} V` : "");
  val("pc", connected ? "Bluetooth LE" : "");
}
