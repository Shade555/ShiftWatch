import { $, el, add, button, select, panel, stats, number, gb, stamp, codes, legend, getJSON } from "./ui.js";
import { canvas, lines, heatmap, cleanup } from "./charts.js";

const names = {
  overview: "Overview",
  incidents: "Incidents",
  network: "Cell map",
  sleeping: "Sleeping cells",
  pipeline: "Pipeline health",
  answers: "Assessment answers",
};
const screen = $("view"),
  dialog = $("detail");
let r = null,
  status = { state: "connecting" },
  playback = null,
  detailToken = 0;
const page = () => (Object.hasOwn(names, location.hash.slice(1)) ? location.hash.slice(1) : "overview");
const goto = (id, text) =>
  button(
    text,
    () => {
      location.hash = id;
    },
    "btn-link",
  );
const currentCell = (id) => r.cells.find((c) => c.cell === id);
const freeze = () => {
  clearInterval(playback);
  playback = null;
};
function alertMessage(text) {
  $("notice").replaceChildren(...(text ? [el("div", "alert", text)] : []));
}
function heading(title, sub) {
  const left = add(el("div"), el("h1", "", title), el("p", "", sub));
  const h = add(el("div", "heading"), left);
  if (r) {
    const fmt = new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", timeZone: "UTC" });
    const first = Date.parse(r.start),
      last = first + (r.slots - 1) * r.step * 1000;
    h.append(
      el(
        "div",
        "date",
        fmt.format(first) + " – " + fmt.format(last) + " " + new Date(last).getUTCFullYear() + " · UTC",
      ),
    );
  }
  screen.append(h);
}
function metric(title, value, unit, note, cls = "") {
  return add(
    el("div", "card"),
    el("div", "metric-title", title),
    add(el("div", "value " + cls, value), el("span", "unit", unit)),
    el("small", "", note),
  );
}
function openDialog(title) {
  const token = ++detailToken;
  $("detail-title").textContent = title;
  $("detail-body").replaceChildren();
  cleanup();
  if (!dialog.open) dialog.showModal();
  return token;
}
$("close-detail").onclick = () => dialog.close();
dialog.addEventListener("close", () => {
  detailToken++;
  $("detail-body").replaceChildren();
  cleanup();
});
dialog.addEventListener("click", (e) => {
  if (e.target === dialog) {
    const b = dialog.getBoundingClientRect();
    if (e.clientX < b.left || e.clientX > b.right || e.clientY < b.top || e.clientY > b.bottom)
      dialog.close();
  }
});
async function cellDetail(id, episode = null) {
  const c = currentCell(id),
    token = openDialog((episode ? "Sleeping-cell evidence · " : "Cell detail · ") + id);
  const body = $("detail-body");
  body.append(el("p", "detail-copy", [c.site, c.cluster, c.vendor, c.band + " MHz"].join("  /  ")));
  if (episode) {
    body.append(
      el("p", "detail-copy", episode.rationale),
      stats([
        ["Longest supported run", episode.minutes + " min"],
        ["Day one", gb(episode.baseline) + " GB"],
        ["Day two", gb(episode.observed) + " GB"],
        ["Suppression", episode.suppression + "%"],
        ["Day-one → day-two users", number(episode.baseline_users, 1) + " → " + number(episode.users, 1)],
        ["Day-one → day-two PRB", number(episode.baseline_prb, 1) + " → " + number(episode.prb, 1) + "%"],
        ["Availability", episode.availability + " / 300 s"],
      ]),
    );
    body.append(
      el(
        "p",
        "caption",
        "Supported periods (UTC) · " +
          episode.episodes.map((e) => stamp(r, e.start) + " – " + stamp(r, e.end, true)).join("  /  "),
      ),
    );
  }
  const loading = el("p", "caption", "Loading cell history…");
  body.append(loading);
  try {
    const s = await getJSON("/api/cells/" + encodeURIComponent(id) + "/timeseries?version=" + r.id);
    if (token !== detailToken) return;
    loading.remove();
    const chart = canvas("Day-one and day-two downlink traffic, matched by time of day", "chart tall");
    body.append(
      el("h2", "spacer", "Traffic by time of day"),
      el("p", "caption", "Megabytes per five-minute interval · UTC"),
      legend([
        ["Day one", "#829fc9"],
        ["Day two", "#61ddda"],
      ]),
      chart,
    );
    const mb = s.volume.map((x) => (x == null ? null : x / 1e6));
    lines(
      chart,
      mb.slice(0, r.day).map((_, i) => stamp(r, i, true)),
      [
        ["Day one", mb.slice(0, r.day), "#829fc9"],
        ["Day two", mb.slice(r.day), "#61ddda"],
      ],
      "MB",
      episode?.episodes.map((e) => [e.start - r.day, e.end - r.day - 1]),
    );
    if (!episode) {
      const states = [...r.timeline[id]];
      body.append(stats(r.states.map((name, i) => [name, states.filter((v) => +v === i).length + " slots"])));
    }
  } catch (err) {
    if (token === detailToken) loading.textContent = err.message;
  }
}
function incidentDetail(i) {
  openDialog(i.id + " · " + i.site);
  const body = $("detail-body");
  body.append(
    stats([
      ["Classification", i.classification],
      ["Start UTC", stamp(r, i.start)],
      ["End UTC", stamp(r, i.end)],
      ["Duration", i.minutes + " min"],
      ["Maintenance ticket", i.ticket ?? "None"],
    ]),
  );
  const box = panel("Affected sectors", "Observed consecutive down intervals · end times are exclusive");
  body.append(box);
  for (const span of i.evidence) {
    box.append(
      add(
        el("div", "list-row"),
        button(span.cell, () => cellDetail(span.cell), "cell-link mono"),
        el("span", "mono", stamp(r, span.start) + " – " + stamp(r, span.end, true)),
      ),
    );
  }
  const chart = canvas("Availability by sector around the outage");
  body.append(
    el("h2", "", "Availability around incident"),
    el("p", "caption", "Available seconds per interval · 0 is down"),
    chart,
  );
  const token = detailToken;
  Promise.all(
    i.cells.map((id) => getJSON("/api/cells/" + encodeURIComponent(id) + "/timeseries?version=" + r.id)),
  )
    .then((series) => {
      if (token !== detailToken) return;
      const a = Math.max(0, i.start - 4),
        z = Math.min(r.slots, i.end + 4),
        palette = ["#61ddda", "#f3bd72", "#c4a6ff"];
      body.insertBefore(legend(i.cells.map((c, n) => [c, palette[n % 3]])), chart);
      lines(
        chart,
        series[0].avail.slice(a, z).map((_, k) => stamp(r, a + k, true)),
        series.map((s, n) => [i.cells[n], s.avail.slice(a, z), palette[n % 3]]),
        "s",
        [[i.start - a, i.end - 1 - a]],
      );
    })
    .catch((e) => {
      if (token === detailToken) chart.textContent = e.message;
    });
}
function table(headers, rows) {
  const t = el("table"),
    thead = el("thead"),
    row = el("tr"),
    body = el("tbody");
  for (const h of headers) row.append(add(el("th"), h));
  for (const values of rows) {
    const tr = el("tr");
    for (const v of values) tr.append(add(el("td"), v));
    body.append(tr);
  }
  return add(el("div", "tablewrap"), add(t, add(thead, row), body));
}
const tag = (i) => el("span", "tag " + i.classification.toLowerCase(), i.classification);
function overview() {
  const a = r.current ?? r.answers,
    planned = r.incidents.length - a.A3,
    sites = new Set(r.cells.map((c) => c.site)).size;
  heading(
    "Night shift handover",
    r.cells.length + " cells across " + sites + " sites · 48-hour network review",
  );
  screen.append(
    add(
      el("div", "cards"),
      metric("Clean readings", number(a.A1), "", number(r.metrics.duplicates) + " duplicates resolved"),
      metric("Downlink traffic", number(a.A2, 2), "GB", "Across both observation days", "cyan"),
      metric("Unplanned incidents", a.A3, "", planned + " planned incidents", "red"),
      metric("Mean PRB utilisation", a.A4 ?? "—", "%", number(r.prb_count) + " reporting intervals"),
    ),
  );
  const grid = el("div", "grid");
  screen.append(grid);
  const switches = el("div", "seg"),
    tr = panel("Network traffic", "Aggregate downlink · GB per five-minute interval", switches);
  const line = canvas("Network traffic across the observation period"),
    key = el("div");
  grid.append(tr);
  tr.append(key, line);
  function redraw(compare) {
    switches.replaceChildren();
    for (const [label, mode] of [
      ["48 hours", false],
      ["Compare days", true],
    ]) {
      const b = button(label, () => redraw(mode));
      b.setAttribute("aria-pressed", mode === compare);
      switches.append(b);
    }
    const all = r.traffic.map((v) => v / 1e9),
      values = compare ? all.slice(0, r.day) : all;
    key.replaceChildren(
      legend(
        compare
          ? [
              ["Day one", "#829fc9"],
              ["Day two", "#61ddda"],
            ]
          : [["Downlink", "#61ddda"]],
      ),
    );
    lines(
      line,
      values.map((_, i) => (compare ? stamp(r, i, true) : stamp(r, i))),
      compare
        ? [
            ["Day one", values, "#829fc9"],
            ["Day two", all.slice(r.day), "#61ddda", "rgba(97,221,218,.18)"],
          ]
        : [["Downlink", values, "#61ddda", "rgba(97,221,218,.22)"]],
      "GB",
    );
  }
  redraw(false);
  const mix = panel("Incident breakdown", "Merged site incidents over 48 hours");
  const bar = el("div", "mixbar");
  for (const [v, color] of [
    [a.A3, "var(--red)"],
    [planned, "var(--amber)"],
  ]) {
    const n = el("span");
    n.style.width = (100 * v) / (r.incidents.length || 1) + "%";
    n.style.background = color;
    bar.append(n);
  }
  mix.append(
    add(el("div", "headline-num"), String(r.incidents.length), el("span", "unit", "site incidents")),
    bar,
  );
  for (const [label, v, cls] of [
    ["Unplanned", a.A3, "red"],
    ["Planned", planned, "amber"],
  ])
    mix.append(add(el("div", "list-row"), el("span", cls, label), el("strong", "mono", v)));
  grid.append(mix);
  const recent = panel("Recent incidents", "Latest observed site outages", goto("incidents", "View all →"));
  recent.append(
    table(
      ["Site", "Start UTC", "Duration", "Class"],
      [...r.incidents]
        .reverse()
        .slice(0, 5)
        .map((i) => [
          button(i.site, () => incidentDetail(i), "cell-link mono"),
          el("time", "", stamp(r, i.start)),
          i.minutes + " min",
          tag(i),
        ]),
    ),
  );
  const sleep = panel(
    "Sleeping-cell suspects",
    "Ranked by longest supported run",
    goto("sleeping", "Inspect →"),
  );
  r.sleeping.slice(0, 5).forEach((c, i) => {
    const b = button("", () => cellDetail(c.cell, c), "cardlink");
    b.append(
      add(el("span"), el("span", "rank", String(i + 1).padStart(2, "0")), el("strong", "mono", c.cell)),
      el("small", "", c.minutes + " min"),
    );
    sleep.append(b);
  });
  if (!r.sleeping.length) sleep.append(el("p", "empty", "No cells met the criteria."));
  grid.append(recent, sleep);
  const p = panel("Pipeline health", "Published analysis", goto("pipeline", "View run →"));
  p.classList.add("spacer");
  p.append(
    stats([
      ["Workers", r.metrics.worker_processes],
      ["Ingestion rate", number(r.metrics.rate) + " rows/s"],
      ["Validation failures", r.metrics.rejected],
      ["Snapshot", r.completed.slice(11, 19) + " UTC"],
    ]),
  );
  screen.append(p);
}
function incidentPage() {
  heading(
    "Incident explorer",
    "Inspect site outages and the cell-level intervals behind each classification.",
  );
  const box = panel("Site incidents"),
    filters = el("div", "toolbar"),
    holder = el("div");
  let cls = "",
    query = "",
    sort = "start",
    ascending = false;
  const search = el("input");
  search.type = "search";
  search.placeholder = "Search site, cell or ticket";
  search.setAttribute("aria-label", search.placeholder);
  filters.append(
    select(
      "Classification",
      [
        ["", "All classifications"],
        ["Planned", "Planned"],
        ["Unplanned", "Unplanned"],
      ],
      (v) => {
        cls = v;
        render();
      },
    ),
    search,
  );
  search.oninput = () => {
    query = search.value.toLowerCase().trim();
    render();
  };
  screen.append(box);
  box.append(filters, holder);
  const columns = [
    ["Incident", "id"],
    ["Site", "site"],
    ["Start UTC", "start"],
    ["End UTC", "end"],
    ["Duration", "minutes"],
    ["Class", "classification"],
    ["Cells", "cells"],
    ["Ticket", "ticket"],
  ];
  function render() {
    const data = r.incidents.filter(
      (i) =>
        (!cls || i.classification === cls) &&
        [i.site, i.id, ...i.cells, i.ticket ?? ""].join(" ").toLowerCase().includes(query),
    );
    const value = (i) => (sort === "cells" ? i.cells.length : (i[sort] ?? ""));
    data.sort((a, b) => (value(a) < value(b) ? -1 : value(a) > value(b) ? 1 : 0) * (ascending ? 1 : -1));
    const heads = columns.map(([name, key]) => {
      const b = button(
        name + (key === sort ? (ascending ? " ↑" : " ↓") : ""),
        () => {
          ascending = sort === key ? !ascending : true;
          sort = key;
          render();
        },
        "thbtn",
      );
      b.setAttribute("aria-pressed", sort === key);
      return b;
    });
    holder.replaceChildren(
      data.length
        ? table(
            heads,
            data.map((i) => [
              button(i.id, () => incidentDetail(i), "cell-link mono"),
              i.site,
              stamp(r, i.start),
              stamp(r, i.end),
              i.minutes + " min",
              tag(i),
              i.cells.join(", "),
              i.ticket ?? "—",
            ]),
          )
        : el("p", "empty", "No matching incidents."),
    );
  }
  render();
}
function sleepingPage() {
  heading("Sleeping-cell explorer", "Day-two traffic compared with the same cell and time on day one.");
  const b = panel(
    "Ranked suspects",
    "Select a cell to compare traffic, availability, connected users and PRB.",
  );
  b.append(
    table(
      ["Rank", "Cell", "Cluster", "Longest run", "Baseline GB", "Observed GB", "Suppression", "Available"],
      r.sleeping.map((c, i) => [
        String(i + 1),
        button(c.cell, () => cellDetail(c.cell, c), "cell-link mono"),
        c.cluster,
        c.minutes + " min",
        gb(c.baseline),
        gb(c.observed),
        number(c.suppression) + "%",
        c.availability + " s",
      ]),
    ),
  );
  if (!r.sleeping.length) b.append(el("p", "empty", "No cells met the criteria."));
  screen.append(b);
}
function networkPage() {
  heading(
    "Network cell map",
    "Logical topology by cluster, site and sector. Select a cell to inspect its traffic history.",
  );
  const shell = panel("Cell status"),
    tools = el("div", "toolbar"),
    control = el("div", "toolbar"),
    key = el("div", "legend"),
    topology = el("div");
  const heat = panel(
    "Cell timeline",
    "Every five-minute interval · drag the lower handle to zoom in time and the right handle to scroll cells.",
  );
  const h = canvas("Cell-by-time state heatmap", "heat");
  heat.append(h);
  screen.append(shell, heat);
  shell.append(tools, control, key, topology);
  let cluster = "",
    vendor = "",
    query = "",
    t = r.slots - 1,
    shown = [],
    sectors = [];
  const search = el("input");
  search.type = "search";
  search.placeholder = "Find site or cell";
  search.setAttribute("aria-label", search.placeholder);
  let debounce = 0;
  search.oninput = () => {
    clearTimeout(debounce);
    debounce = setTimeout(() => {
      if (!h.isConnected) return;
      query = search.value.trim().toLowerCase();
      build();
    }, 160);
  };
  for (const [label, field, fn] of [
    ["All clusters", "cluster", (v) => (cluster = v)],
    ["All vendors", "vendor", (v) => (vendor = v)],
  ]) {
    const values = [...new Set(r.cells.map((c) => c[field]))].sort().map((v) => [v, v]);
    tools.append(
      select(label, [["", label], ...values], (v) => {
        fn(v);
        build();
      }),
    );
  }
  tools.append(search);
  const slider = el("input");
  slider.type = "range";
  slider.min = 0;
  slider.max = r.slots - 1;
  slider.value = t;
  slider.setAttribute("aria-label", "Observation interval");
  const time = el("output", "rangevalue");
  const play = button("▶ Play", () => {
    if (playback) {
      freeze();
      play.textContent = "▶ Play";
    } else {
      play.textContent = "Ⅱ Pause";
      playback = setInterval(() => {
        t = (t + 1) % r.slots;
        slider.value = t;
        update();
      }, 450);
    }
  });
  slider.oninput = () => {
    t = +slider.value;
    update();
  };
  control.append(play, slider, time);
  r.states.forEach((s, i) =>
    key.append(add(el("span", "legend-item"), el("b", "legend-code state state" + i, codes[i]), s)),
  );
  function update() {
    time.textContent = stamp(r, t) + " UTC";
    slider.setAttribute("aria-valuetext", time.textContent);
    sectors.forEach(([b, c]) => {
      const state = +r.timeline[c.cell][t];
      b.className = "sector state state" + state;
      b.textContent = c.cell.split("-").at(-1) + " " + codes[state];
      b.title = c.cell + " · " + r.states[state] + " · " + time.textContent;
      b.setAttribute("aria-label", b.title);
    });
  }
  function build() {
    shown = r.cells.filter(
      (c) =>
        (!cluster || c.cluster === cluster) &&
        (!vendor || vendor === c.vendor) &&
        c.cell.toLowerCase().includes(query),
    );
    sectors = [];
    topology.replaceChildren();
    let lastCluster, lastSite, sites, group;
    for (const c of shown) {
      if (c.cluster !== lastCluster) {
        lastCluster = c.cluster;
        lastSite = null;
        sites = el("div", "sites");
        topology.append(el("h3", "cluster", c.cluster), sites);
      }
      if (c.site !== lastSite) {
        lastSite = c.site;
        group = el("div", "sectors");
        sites.append(add(el("div", "site"), el("span", "", c.site), group));
      }
      const b = button("", () => cellDetail(c.cell));
      sectors.push([b, c]);
      group.append(b);
    }
    update();
    heat.hidden = !shown.length;
    if (shown.length) heatmap(h, r, shown, cellDetail);
    else topology.append(el("p", "empty", "No cells match these filters."));
  }
  build();
}
function pipelinePage() {
  heading("Pipeline health", "Ingestion progress and the latest published analysis.");
  const box = panel("Run status", "Ingestion metrics refresh every five seconds.");
  const m = status;
  box.append(
    stats([
      ["State", m.state],
      ["Raw rows", number(m.raw)],
      ["Clean readings", number(m.clean)],
      ["Duplicates", number(m.duplicates)],
      ["Rejected", number(m.rejected)],
      ["Workers", m.workers ?? "—"],
      ["Elapsed", m.elapsed == null ? "—" : number(m.elapsed, 2) + " s"],
      ["Rows per second", number(m.rate ?? (m.elapsed ? m.raw / m.elapsed : null))],
      ["Behind latest interval", number(m.late)],
      ["Batch size", number(m.batch_size)],
      ["Pending batch limit", m.max_pending ?? "—"],
      ["Analysis completed", r?.completed?.replace("T", " ").slice(0, 19) ?? "Pending"],
    ]),
  );
  if (m.error)
    box.append(el("p", "alert", "Run failed · " + m.error + ". Inspect the local log and quarantine."));
  if (r)
    box.append(
      el("p", "caption", "Published snapshot " + r.id + " · " + number(r.resets) + " counter resets."),
    );
  screen.append(box);
}
function answersPage() {
  heading(
    "Assessment answers",
    "Computed from the published snapshot. Times and counters use the original assessment rules.",
  );
  const labels = [
    "Clean readings",
    "Total traffic (GB)",
    "Unplanned incidents",
    "Mean PRB (%)",
    "Sleeping-cell IDs",
    "Changed traffic (GB)",
    "Changed unplanned incidents",
  ];
  const b = panel("Handover values");
  const rows = Object.entries(r.answers).map(([k, v], i) => {
    const text = Array.isArray(v) ? v.join(", ") : String(v),
      copy = button("Copy", async () => {
        try {
          await navigator.clipboard.writeText(text);
          copy.textContent = "Copied";
        } catch {
          copy.textContent = "Select value to copy";
        }
      });
    return [
      el("span", "key", k),
      labels[i],
      el(
        "span",
        v == null ? "muted" : "mono answer-value",
        v == null ? (i >= 5 ? "Pending change request" : "No reported values") : text,
      ),
      v == null ? "" : copy,
    ];
  });
  b.append(table(["Answer", "Measure", "Value", ""], rows));
  b.classList.add("answer-table");
  screen.append(b);
}
function render() {
  freeze();
  if (dialog.open) dialog.close();
  const target = page();
  $("breadcrumb").textContent = names[target];
  document.title = names[target] + " · ShiftWatch";
  for (const a of document.querySelectorAll("nav a")) {
    if (a.hash === "#" + target) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  screen.replaceChildren();
  cleanup();
  if (!r && target !== "pipeline") {
    heading("Night shift handover", "Waiting for a published analysis.");
    screen.append(goto("pipeline", "View pipeline health →"));
    return;
  }
  ({
    overview,
    incidents: incidentPage,
    network: networkPage,
    sleeping: sleepingPage,
    pipeline: pipelinePage,
    answers: answersPage,
  })[target]();
}
let lastStatus = "";
async function poll() {
  try {
    const s = await getJSON("/api/pipeline/status"),
      changed = JSON.stringify(s) !== lastStatus;
    status = s;
    lastStatus = JSON.stringify(s);
    $("top-state").textContent = s.state === "complete" ? "Analysis complete" : "Pipeline " + s.state;
    const fresh = s.snapshot && s.snapshot !== r?.id;
    if (fresh) r = await getJSON("/api/summary");
    alertMessage(
      ["failed", "interrupted"].includes(s.state)
        ? "Latest run " +
            s.state +
            ". " +
            (r ? "Showing the last published analysis." : "Inspect pipeline health.")
        : "",
    );
    if (fresh || (!r && changed) || (changed && page() === "pipeline")) render();
  } catch (e) {
    alertMessage(e.message + " Retrying in five seconds.");
  }
  setTimeout(poll, 5000);
}
window.addEventListener("hashchange", () => {
  render();
  window.scrollTo(0, 0);
});
window.addEventListener("DOMContentLoaded", () => {
  render();
  poll();
});
