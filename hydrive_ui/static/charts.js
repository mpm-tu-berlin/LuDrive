// Thin wrappers around ECharts for the three chart kinds the UI needs.
/* global echarts */
import { t, getLang } from "./i18n.js";

const charts = new Set();
window.addEventListener("resize", () => charts.forEach(c => c.resize()));
// Charts inside hidden tabs have size 0; resize them when they become visible.
export function resizeAll() { charts.forEach(c => c.resize()); }

function init(el) {
  const c = echarts.init(el, null, { renderer: "canvas" });
  charts.add(c);
  new ResizeObserver(() => c.resize()).observe(el);
  return c;
}

const numFmt = d => v => (v == null ? "–" : (getLang() === "de" ? v.toFixed(d).replace(".", ",") : v.toFixed(d)));

export function makeGauge(el, { min, max, splitNumber = 5, color, titleKey, decimals = 1, scale = 1, labelDecimals = 0 }) {
  const c = init(el);
  const opt = () => ({
    series: [{
      type: "gauge", min, max, splitNumber, radius: "92%", center: ["50%", "58%"],
      startAngle: 215, endAngle: -35,
      progress: { show: true, width: 10, itemStyle: { color } },
      axisLine: { lineStyle: { width: 10, color: [[1, "#e6eaee"]] } },
      axisTick: { distance: -14, length: 4, lineStyle: { color: "#9aa4ae" } },
      splitLine: { distance: -16, length: 9, lineStyle: { color: "#9aa4ae", width: 1.5 } },
      axisLabel: { distance: 16, color: "#6b7682", fontSize: 10, formatter: v => numFmt(labelDecimals)(v / scale) },
      pointer: { width: 4, length: "62%", itemStyle: { color: "#37424d" } },
      anchor: { show: true, size: 10, itemStyle: { color: "#37424d" } },
      title: { offsetCenter: [0, "72%"], fontSize: 11, color: "#6b7682" },
      detail: { offsetCenter: [0, "42%"], fontSize: 17, fontWeight: 700, color: "#1d2329",
                formatter: v => numFmt(decimals)(v / scale) },
      data: [{ value: 0, name: t(titleKey) }],
    }],
  });
  c.setOption(opt());
  let last = 0;
  return {
    set(v) { last = v ?? 0; c.setOption({ series: [{ data: [{ value: last, name: t(titleKey) }] }] }); },
    relabel() { c.setOption(opt()); this.set(last); },
  };
}

// series: [{key, label, color, axis: 0|1}], get(sample, key)
export function makeTimeChart(el, { titleKey, series, axes, legend = true }) {
  const c = init(el);
  let visible = new Set(series.map(s => s.key));
  const base = () => ({
    animation: false,
    title: titleKey ? { text: t(titleKey), left: 8, top: 4, textStyle: { fontSize: 13, fontWeight: 600 } } : undefined,
    grid: { left: 54, right: axes.length > 1 ? 58 : 18, top: titleKey ? 64 : legend ? 40 : 16, bottom: 34 },
    legend: { show: legend, top: titleKey ? 28 : 4, type: "scroll", textStyle: { fontSize: 11 } },
    tooltip: { trigger: "axis", valueFormatter: numFmt(3) },
    xAxis: { type: "time", axisLabel: { fontSize: 10, formatter: "{HH}:{mm}:{ss}" } },
    // Units are in the series names, so the axes stay unnamed (avoids legend overlap).
    yAxis: axes.map((_a, i) => ({ type: "value", axisLabel: { fontSize: 10 }, splitLine: { show: i === 0 } })),
    series: series.map(s => ({
      id: s.key, name: t(s.label), type: "line", yAxisIndex: s.axis || 0, showSymbol: false,
      sampling: "lttb", lineStyle: { width: 1.6, color: s.color }, itemStyle: { color: s.color },
      data: [],
    })),
  });
  c.setOption(base());
  return {
    chart: c,
    update(samples, get) {
      c.setOption({
        series: series.map(s => ({ id: s.key, data: visible.has(s.key) ? samples.map(m => [m.t, get(m, s.key)]) : [] })),
      });
    },
    setVisible(keys) { visible = new Set(keys); c.setOption({ legend: { selected: Object.fromEntries(series.map(s => [t(s.label), visible.has(s.key)])) } }); },
    relabel() { c.setOption(base(), { replaceMerge: ["series", "yAxis"] }); },
  };
}

// XY "characteristic curve": scatter + smooth-ish line through points sorted by x.
export function makeXY(el, { titleKey, xName, series, axes }) {
  const c = init(el);
  const base = () => ({
    animation: false,
    title: { text: t(titleKey), left: 8, top: 4, textStyle: { fontSize: 13, fontWeight: 600 } },
    grid: { left: 54, right: axes.length > 1 ? 58 : 18, top: 64, bottom: 44 },
    legend: { top: 28, textStyle: { fontSize: 11 } },
    tooltip: { trigger: "item", formatter: p => `${p.seriesName}<br>${numFmt(3)(p.value[0])} ; ${numFmt(3)(p.value[1])}` },
    xAxis: { type: "value", name: t(xName), nameLocation: "middle", nameGap: 26, nameTextStyle: { fontSize: 11 }, axisLabel: { fontSize: 10 } },
    yAxis: axes.map((a, i) => ({ type: "value", name: t(a), nameTextStyle: { fontSize: 10, align: i ? "right" : "left" }, axisLabel: { fontSize: 10 }, splitLine: { show: i === 0 } })),
    series: series.map(s => ({
      id: s.key, name: t(s.label), type: "scatter", yAxisIndex: s.axis || 0, symbolSize: 4,
      itemStyle: { color: s.color, opacity: .75 }, data: [],
    })),
  });
  c.setOption(base());
  return {
    update(points) { c.setOption({ series: series.map(s => ({ id: s.key, data: points[s.key] || [] })) }); },
    relabel() { c.setOption(base(), { replaceMerge: ["series", "yAxis"] }); },
  };
}
