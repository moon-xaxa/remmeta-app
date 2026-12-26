// Kleiner Ersatz für Seite und Python-Seite: genug, um transfer.js und viele.js ohne Browser laufen zu lassen.
import fs from "node:fs";
import vm from "node:vm";

const STATIC = new URL("../../../src/remmeta/ui/static/", import.meta.url);

class Node {
  constructor(tag = "") {
    Object.assign(this, { tag, children: [], attrs: {}, on: {}, dataset: {}, className: "", own: "", value: "" });
    this.classList = { add() {}, remove() {}, toggle() {}, contains: () => false };
    this.style = {};
  }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k.startsWith("data-")) this.dataset[k.slice(5)] = String(v); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  addEventListener(k, f) { this.on[k] = f; }
  append(...xs) { this.children.push(...xs); }
  replaceChildren(...xs) { this.children = xs; }
  set textContent(v) { this.own = String(v); this.children = []; }
  get textContent() { return this.own + this.children.map((c) => c.textContent).join(""); }
  all() { return [this, ...this.children.flatMap((c) => c.all())]; }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  contains() { return false; }
  focus() {}
}

// Antwort, die der Test selbst auslöst: so liegt die Reihenfolge fest, ohne Wartezeiten
export function later() {
  let done;
  const promise = new Promise((r) => { done = r; });
  return { promise, done };
}
export const settle = async () => { for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r)); };

export function page(api) {
  const root = new Node("div");
  const document = { createElement: (t) => new Node(t), createTextNode: (s) => { const n = new Node(); n.own = s; return n; },
    querySelector: (s) => s === "#transfer" ? root : null, querySelectorAll: () => [], addEventListener() {}, elementFromPoint: () => null,
    documentElement: { lang: "de" }, activeElement: null };
  const actions = [];
  const base = { transfer_info: async (path) => ({ path, name: path, folder: "", label: "", size: 1, writable: true }),
    transfer_order: async (paths) => paths,
    batch_add: async (paths) => ({ files: paths.map((path) => ({ path, name: path })), skipped: 0 }) };
  const calls = Object.assign(base, api);
  const h = (tag, attrs, ...children) => {
    const el = new Node(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === false || v === null || v === undefined) continue;
      if (k === "text") el.textContent = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (const c of children.flat(9)) if (c !== null && c !== undefined && c !== false) el.append(c instanceof Node ? c : document.createTextNode(String(c)));
    return el;
  };
  const t = (s, v = {}) => s.replace(/\{(\w+)\}/g, (_, k) => v[k] ?? "");
  const settings = { backup: "off" };
  const window = { remmeta: { h, t, api: async () => calls, wantsBackup: () => settings.backup === "on",
    changeSetting: async (k, v) => { settings[k] = v; window.remmetaTransfer.show(); }, toast() {}, say() {}, fmtSize: String, fmtNum: String, copyText() {},
    explainError: (e) => ({ title: "Fehler", text: e }), locale: () => "de-DE", mode: () => "uebertragen", saveAs: () => new Node(),
    fileIcon: () => new Node(), openPath() {}, frame: (top, result, list) => h("div", {}, top, result, list), redraw: (el, ...nodes) => { el.children = nodes; }, noteAction: (p, what) => actions.push([p, what]),
    trackProgress: (area) => { actions.push(["fortschritt", area]); return () => actions.push(["fortschritt aus", area]); }, progressMark: (area) => h("span", { "data-progress": area }) } };
  const ctx = vm.createContext({ window, document, Node, setTimeout, clearTimeout, console, requestAnimationFrame: (f) => f(), navigator: { platform: "Win32" } });
  for (const f of ["viele.js", "transfer.js"]) vm.runInContext(fs.readFileSync(new URL(f, STATIC), "utf8"), ctx, { filename: f });
  const button = (text) => root.all().filter((n) => n.tag === "button" && n.textContent === text);
  return { root, button, actions, settings, T: window.remmetaTransfer, state: window.remmetaTransfer._state, B: window.remmetaBatch };
}
