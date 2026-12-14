import { el, stamp, number } from "./ui.js";
const charts = new Map();
const observer = new ResizeObserver((entries) => {
  for (const e of entries) charts.get(e.target)?.resize();
});
export function cleanup() {
  for (const [node, inst] of charts)
    if (!node.isConnected) {
      observer.unobserve(node);
      inst.dispose();
      charts.delete(node);
    }
}
function draw(node, opt) {
  let c = charts.get(node);
  if (!c) {
    c = echarts.init(node, null, { renderer: "canvas" });
    charts.set(node, c);
    observer.observe(node);
  }
  c.setOption(opt, { notMerge: true });
  return c;
}
export function canvas(label, cls = "chart") {
  const n = el("div", cls);
  n.setAttribute("role", "img");
  n.setAttribute("aria-label", label);
  return n;
}
const axis = {
  axisLine: { lineStyle: { color: "#34404d" } },
  axisTick: { show: false },
  axisLabel: { color: "#91a0b2", fontFamily: "Consolas,monospace", fontSize: 10, hideOverlap: true },
};
const gridLines = { lineStyle: { color: "#26313c", type: "dashed" } };
export const colors = ["#647384", "#71c79a", "#ff8e8d", "#f3bd72", "#bf9cf0", "#9e9eaa", "#72b4ec"];
export function lines(node, labels, series, unit, range = null) {
  const s = series.map(([name, data, color, fill], i) => ({
    name,
    type: "line",
    showSymbol: false,
    connectNulls: false,
    data,
    itemStyle: { color },
    lineStyle: { color, width: i === 0 ? 2 : 1.5 },
    areaStyle: fill
      ? {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: fill },
            { offset: 1, color: "rgba(32,53,67,0.02)" },
          ]),
        }
      : undefined,
    markArea:
      i === 0 && range
        ? {
            silent: true,
            itemStyle: { color: "rgba(181,145,233,.14)" },
            data: range.map((e) => [{ xAxis: labels[e[0]] }, { xAxis: labels[e[1]] }]),
          }
        : undefined,
  }));
  draw(node, {
    animation: false,
    grid: { left: 8, right: 12, top: 18, bottom: 4, containLabel: true },
    tooltip: {
      trigger: "axis",
      renderMode: "richText",
      confine: true,
      valueFormatter: (v) => number(v, 2) + " " + unit,
    },
    xAxis: {
      ...axis,
      type: "category",
      boundaryGap: false,
      data: labels,
      axisLabel: {
        ...axis.axisLabel,
        showMaxLabel: false,
        interval: Math.max(0, Math.floor(labels.length / 6) - 1),
      },
    },
    yAxis: { ...axis, type: "value", splitNumber: 4, splitLine: gridLines },
    series: s,
  });
}
export function heatmap(node, r, cells, open) {
  // Run-length rectangles draw the exact states at every slot with far fewer shapes.
  const blocks = [];
  cells.forEach((c, y) => {
    const row = r.timeline[c.cell];
    let a = 0;
    for (let z = 1; z <= row.length; z++)
      if (row[z] !== row[a]) {
        blocks.push([a, z, y, +row[a]]);
        a = z;
      }
  });
  const c = draw(node, {
    animation: false,
    grid: { left: 83, right: 37, top: 10, bottom: 60 },
    tooltip: {
      renderMode: "richText",
      confine: true,
      formatter: (p) => {
        const [a, z, y, state] = p.value;
        return cells[y].cell + " · " + r.states[state] + "\n" + stamp(r, a) + " – " + stamp(r, z) + " UTC";
      },
    },
    xAxis: {
      ...axis,
      type: "value",
      min: 0,
      max: r.slots,
      interval: 72,
      axisLabel: { ...axis.axisLabel, formatter: (v) => stamp(r, v, true) },
    },
    yAxis: {
      ...axis,
      type: "category",
      inverse: true,
      data: cells.map((c) => c.cell),
      axisLabel: { ...axis.axisLabel, interval: 0 },
    },
    dataZoom: [
      { type: "slider", xAxisIndex: 0, filterMode: "none", height: 16, bottom: 13, showDetail: false },
      {
        type: "slider",
        yAxisIndex: 0,
        filterMode: "none",
        width: 12,
        right: 4,
        startValue: 0,
        endValue: Math.min(cells.length - 1, 21),
        showDetail: false,
      },
    ],
    series: [
      {
        type: "custom",
        data: blocks,
        encode: { x: [0, 1], y: 2 },
        renderItem: (params, api) => {
          const s = api.coord([api.value(0), api.value(2)]),
            e = api.coord([api.value(1), api.value(2)]);
          const h = Math.max(1, Math.abs(api.size([0, 1])[1]) * 0.82);
          const shape = echarts.graphic.clipRectByRect(
            { x: s[0], y: s[1] - h / 2, width: e[0] - s[0], height: h },
            params.coordSys,
          );
          return shape ? { type: "rect", shape, style: { fill: colors[api.value(3)] } } : null;
        },
      },
    ],
  });
  c.off("click");
  c.on("click", (p) => open(cells[p.value[2]].cell));
}
