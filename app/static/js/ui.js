export const $ = (id) => document.getElementById(id);
export function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}
export function add(parent, ...children) {
  parent.append(...children);
  return parent;
}
export function button(label, action, cls = "") {
  const n = el("button", cls, label);
  n.type = "button";
  n.addEventListener("click", action);
  return n;
}
export function select(label, options, change) {
  const field = el("select");
  field.setAttribute("aria-label", label);
  for (const [value, text] of options) {
    const option = el("option", "", text);
    option.value = value;
    field.append(option);
  }
  field.onchange = () => change(field.value);
  return field;
}
export function panel(title, subtitle, action) {
  const body = el("section", "panel"),
    head = el("div", "panel-head"),
    labels = el("div");
  labels.append(el("h2", "", title));
  if (subtitle) labels.append(el("p", "caption", subtitle));
  head.append(labels);
  if (action) head.append(action);
  body.append(head);
  return body;
}
export function stats(entries) {
  const dl = el("dl", "stats");
  for (const [k, v] of entries) dl.append(add(el("div"), el("dt", "", k), el("dd", "", v ?? "—")));
  return dl;
}
export const number = (v, d = 0) =>
  v == null ? "—" : Number(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
export const gb = (b, d = 2) => number(b / 1e9, d);
export function stamp(report, slot, short = false) {
  const iso = new Date(Date.parse(report.start) + slot * report.step * 1000).toISOString();
  return short ? iso.slice(11, 16) : iso.slice(5, 10).replace("-", "/") + " " + iso.slice(11, 16);
}
export const codes = ["?", "✓", "×", "P", "S", "–", "~"];
export function legend(items) {
  const box = el("div", "legend");
  for (const [label, color] of items) {
    const sw = el("i", "swatch");
    sw.style.background = color;
    box.append(add(el("span"), sw, document.createTextNode(label)));
  }
  return box;
}
export async function getJSON(path) {
  const r = await fetch(path, { cache: "no-store" });
  if (!r.ok)
    throw Error(
      r.status === 503 ? "Waiting for a completed analysis." : "Request failed (" + r.status + ").",
    );
  return r.json();
}
