// remmeta – Oberfläche „Anzeigen“. Alle Werte aus Dateien sind nicht vertrauenswürdig: nur als Text einsetzen
// (textContent), nie als HTML.
(() => {
  "use strict";

  // ---------- Hilfen ----------
  const $ = (sel, root = document) => root.querySelector(sel);

  function h(tag, attrs, ...children) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === false || v === null || v === undefined) continue;
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (const c of children.flat()) {
      if (c === null || c === undefined || c === false) continue;
      el.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return el;
  }

  // ---------- Sprache ----------
  // Deutsch steht im Code, Englisch in i18n/ui_en.json (Schlüssel = deutscher Text, Platzhalter {name}).
  // Texte aus Python (Berichte, Meldungen) kommen schon übersetzt.
  const settings = Object.assign({ language: "system", theme: "system", lang: "de", systemLang: "de" }, window.__REMMETA_SETTINGS__);
  const EN = window.__REMMETA_EN__ || {};
  function t(text, vars) {
    const s = settings.lang === "en" ? (EN[text] ?? text) : text;
    return vars ? s.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? String(vars[k]) : m)) : s;
  }
  const locale = () => settings.lang === "en" ? "en-GB" : "de-DE";

  const fmtNum = (n) => Number(n).toLocaleString(locale());
  const IS_MAC = /Mac|iPhone|iPad/.test(navigator.platform || "");
  const mod = () => IS_MAC ? "⌘" : t("Strg+");  // Tastenbezeichnung in Texten
  function fmtSize(n) {
    const units = ["B", "KB", "MB", "GB", "TB"];
    let v = n, i = 0;
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
    return i === 0 ? `${fmtNum(n)} B` : `${v.toLocaleString(locale(), { maximumFractionDigits: 1, minimumFractionDigits: 1 })} ${units[i]}`;
  }
  const valueText = (v) => Array.isArray(v) ? v.join(", ") : (v === null || v === undefined ? "" : String(v));
  const baseName = (p) => p.split(/[\\/]/).filter(Boolean).pop() || p;

  let toastTimer = null;
  function toast(msg) {
    const box = $("#toast");
    box.textContent = msg;
    box.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { box.hidden = true; }, Math.max(3500, msg.length * 70));  // lange Meldungen länger
  }

  // Ansage für Vorleseprogramme. Ein fester Bereich: Meldungen in neu gezeichneten Teilen werden oft nicht vorgelesen
  function say(msg) {
    const box = $("#ansage");
    if (box.textContent !== msg) box.textContent = msg;
  }

  // ---------- Neu zeichnen, ohne die Stelle zu verlieren ----------
  // Die Ansichten werden bei jeder Änderung neu aufgebaut. Der Fokus geht danach wieder auf dasselbe Bedienelement
  // (data-fk, id oder Art und Text), sonst auf den Anfang der Ansicht ([data-entry]); ist das Element nur
  // vorübergehend gesperrt, beim nächsten Zeichnen zurück darauf.
  const focusKey = (el) => el.getAttribute("data-fk") || el.id
    || [el.tagName, el.type || "", el.name || "", el.type ? el.textContent.replace(/[▸▾\d]/g, "").trim() : ""].join("|");
  const sameKey = (root, key) => [...root.querySelectorAll("button, input, select, textarea, [tabindex]")].filter((x) => focusKey(x) === key);
  function redraw(root, ...nodes) {
    const active = document.activeElement;
    let want = null;
    if (active && active !== root && root.contains(active)) {
      const key = focusKey(active);
      want = root._want && active.hasAttribute("data-entry") ? root._want : { key, n: sameKey(root, key).indexOf(active) };
    }
    root.replaceChildren(...nodes);
    root._want = null;
    if (!want) return;
    const el = sameKey(root, want.key)[Math.max(0, want.n)];
    if (el) el.focus({ preventScroll: true });
    if (el && document.activeElement === el) return;
    const entry = $("[data-entry]", root);
    if (entry) { entry.focus({ preventScroll: true }); root._want = want; }
  }

  // Rahmen von „Übertragen“ und „Bereinigen“: ein Ergebnis steht in breiten Fenstern als Spalte rechts, sonst über der Liste
  function frame(top, result, list) {
    top = top.filter(Boolean); list = list.filter(Boolean);
    if (!result) return h("div", { class: "tr" }, ...top, ...list);
    return h("div", { class: "tr mit-ergebnis" }, h("div", { class: "tr-oben" }, ...top), result, h("div", { class: "tr-liste" }, ...list));
  }

  function copyText(text) {
    const ta = h("textarea", { style: "position:fixed;left:-9999px;top:0", "aria-hidden": "true" });
    ta.value = text;
    document.body.append(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch (_) { ok = false; }
    ta.remove();
    toast(ok ? t("Kopiert") : t("Kopieren nicht möglich"));
  }

  // Fehlermeldungen aus Python (meist „Typ: Text“ auf Englisch) verständlich machen: Ursache und Abhilfe
  const ERRORS = [
    [/PermissionError|Errno 13|Access is denied|Zugriff verweigert/i, "Kein Zugriff auf die Datei",
      "Vielleicht ist sie gerade in einem anderen Programm geöffnet (z. B. Excel oder Word), oder es fehlen die Rechte. " +
      "Das Programm schließen und erneut versuchen."],
    [/FileNotFoundError|Errno 2\b|No such file|nicht gefunden|nicht mehr verfügbar|not found|no longer available/i, "Datei nicht gefunden",
      "Sie wurde vielleicht verschoben, umbenannt oder gelöscht."],
    [/IsADirectoryError/i, "Das ist ein Ordner", "Ordner bitte über „Ordner wählen“ hinzufügen."],
    [/Timeout|timed out|Zeitüberschreitung/i, "Die Untersuchung hat zu lange gedauert",
      "Bei sehr großen Dateien kann das passieren. Erneut versuchen."],
    [/MemoryError/i, "Zu wenig Arbeitsspeicher", "Andere Programme schließen und erneut versuchen."],
    [/OSError|Errno/i, "Die Datei ließ sich nicht lesen",
      "Liegt sie auf einem Netzlaufwerk, USB-Stick oder in einem Cloud-Ordner, ist sie vielleicht gerade nicht erreichbar."],
  ];
  function explainError(raw) {
    const text = String(raw || "");
    for (const [re, title, hint] of ERRORS) if (re.test(text)) return { title: t(title), hint: t(hint), raw: text };
    return { title: t("Das hat nicht geklappt"), hint: t("Erneut versuchen. Bleibt der Fehler, hilft die technische Meldung " +
      "unten bei der Suche nach der Ursache."), raw: text };
  }

  // ---------- Verbindung zu Python ----------
  let resolveApi;
  const apiReady = new Promise((r) => { resolveApi = r; });
  window.addEventListener("pywebviewready", () => resolveApi(window.pywebview.api));
  if (window.pywebview && window.pywebview.api) resolveApi(window.pywebview.api);
  const api = () => apiReady;

  // ---------- Zustand ----------
  const state = {
    files: [],          // Verlauf: {lid, path, name, status: idle|wait|busy|done|error, rid, report, error, done: []}
                        // idle = aus Bereinigen/Übertragen, wird erst beim Anklicken untersucht; done = was gemacht wurde
    sel: null,          // lid der gewählten Datei
    path: [],           // Indizes in children (eingebettete Datei)
    q: "",
    onlyRisk: false,
    rawKeys: false,
    compareWith: null,
    compareOnlyDiff: true,
    hex: null,          // {offset, length}
    running: false,
    listQ: "",          // Suche im Verlauf
    hexInfo: false,     // Erklärung zur Hex-Ansicht aufgeklappt
  };
  let nextLid = 1;

  const current = () => state.files.find((f) => f.lid === state.sel) || null;
  function currentNode(file) {
    let node = file && file.report;
    for (const i of state.path) node = node && node.children[i];
    return node || null;
  }
  const countWarn = (r) => Object.values(r.groups).flat().filter((f) => f.risk === "warn").length;

  // ---------- Verlauf: was mit einer Datei gemacht wurde ----------
  // Linux unterscheidet Groß- und Kleinschreibung: „a.jpg“ und „A.jpg“ sind dort zwei Dateien
  const IS_LINUX = /Linux/.test(navigator.platform || "");
  const pathKey = (p) => IS_LINUX ? p : p.toLowerCase();
  const sameFile = (a, b) => pathKey(a) === pathKey(b);
  function noteDone(f, what) {
    f.done = f.done || [];
    if (!f.done.includes(what)) f.done.push(what);
  }
  const findPath = (p) => state.files.find((x) => sameFile(x.path, p)) || null;
  // Datei hat sich verändert (z. B. Ziel von „Übertragen“) oder soll frisch gelesen werden: alten Bericht verwerfen,
  // beim nächsten Anzeigen neu untersuchen. Eintrag, Vermerke im Verlauf und Auswahl bleiben erhalten.
  function markStale(f) {
    if (f.status === "wait" || f.status === "busy") return;
    const rid = f.rid;
    if (rid) api().then((a) => a.forget(rid));
    f.rid = null; f.report = null; f.error = null;
    f.status = "idle";
    if (state.sel === f.lid) { state.path = []; state.hex = null; }  // eingebettete Datei gibt es evtl. nicht mehr
  }
  // Aus „Bereinigen“ und „Übertragen“: Datei in den Verlauf aufnehmen (ohne sie gleich zu untersuchen);
  // changed = die Datei selbst wurde verändert (alter Bericht wäre veraltet)
  function noteAction(path, what, changed = false) {
    if (!path) return;
    let f = findPath(path);
    if (!f) {
      f = { lid: nextLid++, path, name: baseName(path), status: "idle" };
      state.files.push(f);
    } else if (changed) markStale(f);
    noteDone(f, what);
    renderList();
  }
  // Eine Datei in „Anzeigen“ öffnen (auch wenn sie schon im Verlauf steht); fresh = vorher neu einlesen
  function openPath(path, fresh = false) {
    if (!path) return;
    setMode("anzeigen");
    let f = findPath(path);
    if (f && fresh) markStale(f);
    if (!f) {
      f = { lid: nextLid++, path, name: baseName(path), status: "wait" };
      state.files.push(f);
    }
    select(f.lid);
    pump();
  }

  // ---------- Dateien hinzufügen und untersuchen ----------
  async function addPaths(paths) {
    const a = await api();
    addFiles(await a.expand(paths));
  }

  function addFiles(res) {
    if (!res) return;
    if ((res.files || []).length) closeStart();
    const known = new Set(state.files.map((f) => pathKey(f.path)));
    let first = null;
    for (const p of res.files || []) {
      if (known.has(pathKey(p))) continue;
      known.add(pathKey(p));
      const f = { lid: nextLid++, path: p, name: baseName(p), status: "wait" };
      state.files.push(f);
      first = first || f;
    }
    if (res.skipped) toast(t("{n} weitere Dateien ausgelassen (höchstens {max} auf einmal)", { n: fmtNum(res.skipped), max: fmtNum(2000) }));
    if (!current()) {  // nichts offen: die erste neue zeigen, sonst die schon bekannte aus dem Verlauf
      const open = first || ((res.files || []).length ? findPath(res.files[0]) : null);
      if (open) select(open.lid);
    } else if (!first && (res.files || []).length) toast(t("Diese Dateien sind schon in der Liste"));
    renderList();
    pump();
  }

  async function pump() {
    if (state.running) return;
    state.running = true;
    try {
      const a = await api();
      for (;;) {
        const cur = current();  // die offene Datei zuerst, dann der Reihe nach
        const f = cur && cur.status === "wait" ? cur : state.files.find((x) => x.status === "wait");
        if (!f) break;
        f.status = "busy";
        renderList();
        if (f.lid === state.sel) renderView();
        let res;
        try { res = JSON.parse(await a.inspect(f.path)); } catch (e) { res = { error: String(e) }; }
        if (!state.files.includes(f)) { if (res.id) a.forget(res.id); continue; }  // inzwischen entfernt
        if (f.again) { f.again = false; if (res.id) a.forget(res.id); f.status = "wait"; continue; }  // Sprache gewechselt
        if (res.error) { f.status = "error"; f.error = res.error; }
        else { f.status = "done"; f.rid = res.id; f.report = res.report; noteDone(f, "angezeigt"); }
        renderList();
        if (f.lid === state.sel || f.lid === state.compareWith) renderView();
        if (f.lid === state.sel && mode === "anzeigen") say(`${f.name}: ${f.report ? f.report.summary.verdict : explainError(f.error).title}`);
      }
    } finally {
      state.running = false;
      renderList();
      selftestCheck();
    }
  }

  // Zwei Dateien nebeneinander vergleichen (z. B. Original und bereinigte Kopie aus „Bereinigen“)
  async function compareFiles(pathA, pathB) {
    setMode("anzeigen");
    // immer frisch einlesen: Original oder Kopie können sich seit dem letzten Mal geändert haben oder gelöscht sein
    // (TB1d3: sonst zeigte der Vergleich eine gelöschte Kopie mit alten Werten). Den Eintrag dabei behalten statt
    // ihn zu entfernen: sonst gingen die Vermerke im Verlauf („bereinigt“) verloren und die Auswahl spränge auf eine
    // andere Datei, die dann ungefragt untersucht würde.
    for (const p of [pathA, pathB]) {
      const old = findPath(p);
      if (old) markStale(old);
    }
    const add = [pathA, pathB].filter((p) => !findPath(p));
    if (add.length) addFiles({ files: add });
    const a = findPath(pathA), b = findPath(pathB);
    if (!a || !b) return;
    if (b.status === "idle") b.status = "wait";
    select(a.lid);
    state.compareWith = b.lid;
    renderView();
    pump();
  }

  function cancelQueue() {
    state.files = state.files.filter((f) => f.status !== "wait");
    if (state.sel !== null && !current()) state.sel = state.files.length ? state.files[0].lid : null;
    renderList();
    renderView();
  }

  async function removeFile(f) {
    const i = state.files.indexOf(f);
    if (i < 0) return;
    state.files.splice(i, 1);
    if (f.rid) (await api()).forget(f.rid);
    if (state.sel === f.lid) {
      const next = state.files[Math.min(i, state.files.length - 1)];
      state.sel = null;
      // select() wechselt nach „Anzeigen“ und untersucht die Datei: nur, wenn man dort ist (Entf im Verlauf geht
      // auch in „Bereinigen“ und „Übertragen“)
      if (next && mode === "anzeigen") select(next.lid); else renderView();
    }
    if (state.compareWith === f.lid) state.compareWith = null;
    renderList();
  }

  async function clearAll() {
    const a = await api();
    for (const f of state.files) if (f.rid) a.forget(f.rid);
    state.files = state.files.filter((f) => f.status === "busy");
    state.sel = null;
    renderList();
    renderView();
  }

  function select(lid, path = []) {
    const f = state.files.find((x) => x.lid === lid);
    if (f && f.status === "idle") { f.status = "wait"; pump(); }
    const changedFile = state.sel !== lid;
    const inView = $("#view").contains(document.activeElement);
    state.sel = lid;
    state.path = path;
    state.hex = null;
    if (changedFile) state.compareWith = null;
    // erst nach dem Setzen der Auswahl: setMode() untersucht sonst eine veraltete vorher gewählte Datei mit
    if (mode !== "anzeigen") setMode("anzeigen");
    renderList();
    renderView();
    // aus der Ansicht heraus gewechselt (z. B. in eine eingebettete Datei): am Anfang des neuen Inhalts weitermachen
    const entry = inView && $("#view [data-entry]");
    if (entry) entry.focus({ preventScroll: true });
    $("#main").scrollTop = 0;
  }

  // ---------- Dateisymbole ----------
  // feste Zeichnungen aus dem Programm (nichts aus Dateien), deshalb hier innerHTML
  const FILE_ICONS = {
    image: '<rect x="2.5" y="3.5" width="15" height="13" rx="2"/><circle cx="7" cy="8" r="1.4"/><path d="M3 14.5l4.2-3.8 3 2.6 3.2-3.6 4 4.3"/>',
    video: '<rect x="2.5" y="4.5" width="15" height="11" rx="2"/><path d="M8.4 7.6v4.8l4-2.4z"/>',
    audio: '<path d="M7.5 14.5V4.8l8-1.6v9.6"/><circle cx="5.6" cy="14.5" r="1.9"/><circle cx="13.6" cy="12.8" r="1.9"/>',
    archive: '<rect x="3" y="3.5" width="14" height="13" rx="2"/><path d="M10 3.5v2m0 1.5v2m0 1.5v1.2"/><rect x="8.6" y="11.7" width="2.8" height="2.6" rx=".6"/>',
    other: '<path d="M5 2.5h6.5l4 4v11H5z"/><path d="M11.5 2.5v4h4M7.5 10.5h5.5M7.5 13.5h4"/>',
  };
  const ICON_EXT = [["image", /\.(jpe?g|jfif|png|hei[cf]|webp|gif|avif|tiff?|bmp|svg|dng|cr[23]|nef|arw)$/i],
    ["video", /\.(mov|mp4|m4v|mkv|webm|avi|wmv|mts)$/i], ["audio", /\.(mp3|wav|flac|m4a|ogg|opus|aac|wma)$/i],
    ["archive", /\.(zip|7z|rar|tar|t?gz|iso|cab)$/i]];
  // Art aus der Untersuchung, sonst nach der Endung; preview = kleines Vorschaubild von remmeta
  function fileIcon(name, family, preview) {
    const kind = family === "raw" ? "image" : FILE_ICONS[family] ? family : (ICON_EXT.find(([, re]) => re.test(name)) || ["other"])[0];
    const el = h("span", { class: "ficon", "aria-hidden": "true" });
    if (typeof preview === "string" && preview.startsWith("data:image/jpeg;base64,")) el.append(h("img", { src: preview, alt: "", draggable: "false" }));
    else el.innerHTML = `<svg viewBox="0 0 20 20">${FILE_ICONS[kind]}</svg>`;
    return el;
  }

  // ---------- Dateiliste ----------
  // Einträge werden wiederverwendet und nur bei Änderungen neu gebaut (Ordner mit 2000 Dateien, Fokus bleibt)
  const listItems = new WeakMap();  // Datei → {key, li}
  function listItem(f) {
    const key = [f.status, f.rid, (f.done || []).join(), settings.lang].join("|");
    const old = listItems.get(f);
    if (old && old.key === key) return old.li;
    const badgeOf = (cls, text, title) => h("span", { class: `file-badge ${cls}`, title, role: title ? "img" : null, "aria-label": title, text });
    let badge = null;
      if (f.status === "done") {
        // keine Zählung auffälliger Felder (Gestalt G: keine Hervorhebung); nur „nichts gefunden“ und „unsicher“
        const s = f.report.summary;
        const hints = s.findings.filter((x) => x.level === "warn").length;
        if (s.level === "unsure") badge = badgeOf("unsure", "?", t("Nicht sicher beurteilbar"));
        else if (!countTree(f.report) && !hints) badge = badgeOf("ok", "✓", t("Nichts Auffälliges"));
      } else if (f.status === "error") badge = badgeOf("error", t("Fehler"));
      else if (f.status === "busy") badge = badgeOf("busy", "", t("Wird untersucht"));
      else if (f.status === "wait") badge = badgeOf("", "…", t("Wartet"));
      const done = (f.done || []).map((x) => t(x)).join(" · ");
      const li = h("li", {
        class: "file", role: "option", title: f.path, "data-lid": String(f.lid),
        onclick: () => select(f.lid),
        onkeydown: (e) => onListKey(e, f),
      }, fileIcon(f.name, f.report && f.report.family, f.report && f.report.preview), h("span", { class: "file-name", text: f.name }), badge, h("span", { class: "file-sub", text: listSub(f) }),
        done ? h("span", { class: "file-done", text: done }) : null);
    listItems.set(f, { key, li });
    return li;
  }
  const listSub = (f) => f.status === "done" ? `${f.report.label}, ${fmtSize(f.report.size)}` : f.path;

  function renderList() {
    const list = $("#file-list");
    const active = document.activeElement;
    const focused = active && list.contains(active) ? active.dataset.lid : null;
    state.files.forEach((f, i) => {
      const li = listItem(f), sel = f.lid === state.sel;
      li.hidden = !listMatch(f, listSub(f));
      li.tabIndex = sel ? 0 : -1;
      li.setAttribute("aria-selected", String(sel));
      const at = list.children[i];
      if (at === li) return;
      // geänderter Eintrag ersetzt den alten; sonst (gelöscht, neu) an diese Stelle setzen
      if (at && at.dataset.lid === li.dataset.lid) at.replaceWith(li); else list.insertBefore(li, at || null);
    });
    while (list.children.length > state.files.length) list.lastElementChild.remove();
    if (focused && !list.contains(document.activeElement)) {
      const li = list.querySelector(`.file[data-lid="${focused}"]`);
      if (li && !li.hidden) li.focus({ preventScroll: true });
    }
    // Immer ein Tab-Stopp in der Liste: auch wenn nichts gewählt ist (Verlauf aus „Bereinigen“/„Übertragen“) oder
    // die Suche die gewählte Datei ausblendet
    if (!list.querySelector('.file[tabindex="0"]:not([hidden])')) {
      const first = list.querySelector(".file:not([hidden])");
      if (first) first.tabIndex = 0;
    }
    const n = state.files.length;
    $("#files-count").textContent = `${t("Verlauf")} · ${n === 0 ? t("Keine Dateien") : n === 1 ? t("1 Datei") : t("{n} Dateien", { n: fmtNum(n) })}`;
    $("#clear").hidden = n === 0;
    // Suche im Verlauf: ab zwei Dateien; Trefferzahl darunter
    $("#files-search-row").hidden = n < 2 && !state.listQ;
    const hits = $("#files-hits");
    const shown = list.querySelectorAll(".file:not([hidden])").length;
    hits.hidden = !state.listQ.trim();
    hits.textContent = !state.listQ.trim() ? "" : shown ? t("{n} von {total} Dateien", { n: fmtNum(shown), total: fmtNum(n) })
      : t("Keine Datei passt zu „{q}“", { q: state.listQ.trim() });
    const waiting = state.files.filter((f) => f.status === "wait" || f.status === "busy").length;
    const q = $("#queue-info");
    q.hidden = waiting === 0;
    // replaceChildren macht aus null den Text „null“ (TB1d3) → nur vorhandene Knoten übergeben
    q.replaceChildren(h("span", { text: t("Noch {n} zu untersuchen", { n: fmtNum(waiting) }) }),
      ...(waiting > 1 ? [h("button", { class: "link", text: t("Abbrechen"), onclick: cancelQueue })] : []));
  }
  // Suche im Verlauf: alle Wörter müssen in Name, Typ/Größe oder Pfad vorkommen (ohne Groß/klein und Akzente)
  const fold = (t) => String(t).toLocaleLowerCase(locale()).normalize("NFD").replace(/\p{M}/gu, "");
  function listMatch(f, sub) {
    const words = fold(state.listQ.trim()).split(/\s+/).filter(Boolean);
    if (!words.length) return true;
    const text = fold(`${f.name} ${sub} ${f.path} ${(f.done || []).map((x) => t(x)).join(" ")}`);
    return words.every((w) => text.includes(w));
  }
  const listVisible = () => [...document.querySelectorAll("#file-list .file:not([hidden])")];

  const countTree = (r) => countWarn(r) + r.children.reduce((s, c) => s + countTree(c), 0);
  const countNodes = (r) => 1 + r.children.reduce((s, c) => s + countNodes(c), 0);

  function onListKey(e, f) {
    // nur sichtbare Einträge (Suche im Verlauf)
    const vis = listVisible().map((li) => state.files.find((x) => x.lid === Number(li.dataset.lid))).filter(Boolean);
    const i = vis.indexOf(f);
    let target = null;
    if (e.key === "ArrowDown") target = vis[i + 1];
    else if (e.key === "ArrowUp") {
      if (i === 0 && state.listQ) { e.preventDefault(); $("#files-search").focus(); return; }
      target = vis[i - 1];
    }
    else if (e.key === "Home") target = vis[0];
    else if (e.key === "End") target = vis[vis.length - 1];
    else if (e.key === "Delete") {
      e.preventDefault();
      // der Eintrag mit dem Fokus verschwindet: Fokus in der Liste halten
      removeFile(f).then(() => { const el = $('#file-list .file[tabindex="0"]:not([hidden])'); if (el) el.focus(); });
      return;
    }
    else if (e.key === "Enter") {
      e.preventDefault();
      // in „Bereinigen“/„Übertragen“ oder auf einem nicht gewählten Eintrag: erst öffnen (wie ein Klick)
      if (mode !== "anzeigen" || f.lid !== state.sel) select(f.lid);
      const entry = $("#view [data-entry]");
      if (entry) entry.focus();
      return;
    }
    if (target) {
      e.preventDefault();
      select(target.lid);
      const el = $(`#file-list .file[aria-selected="true"]`);
      if (el) el.focus();
    }
  }

  // ---------- Ansicht ----------
  function renderView() {
    const f = current();
    const view = $("#view");
    $("#empty").hidden = !!f || !$("#start").hidden;
    view.hidden = !f;
    if (!f) { view.replaceChildren(); return; }
    const wrap = h("div", { class: "view" });
    if (f.status === "wait" || f.status === "busy" || f.status === "idle") {
      wrap.append(h("h1", { class: "title", text: f.name, tabindex: "-1", "data-entry": "" }), h("p", { class: "path", text: f.path }),
        f.status === "busy" ? h("p", { class: "loading", text: t("Wird untersucht …") })
          : h("p", { class: "nothing", text: t("Wartet auf Untersuchung …") }));
      redraw(view, wrap);
      return;
    }
    if (f.status === "error") {
      const err = explainError(f.error);
      wrap.append(h("h1", { class: "title", text: f.name }), h("p", { class: "path", text: f.path }),
        h("section", { class: "problem", role: "alert", tabindex: "-1", "data-entry": "" },
          h("p", { class: "problem-title", text: err.title }),
          h("p", { class: "problem-hint", text: err.hint }),
          h("button", { class: "btn", text: t("Erneut versuchen"), onclick: () => { f.status = "wait"; renderList(); renderView(); pump(); } }),
          h("p", { class: "problem-raw", text: t("Technische Meldung: {raw}", { raw: err.raw }) })));
      redraw(view, wrap);
      return;
    }
    const node = currentNode(f);
    const head = h("div", { class: "view-kopf" });
    if (state.path.length) head.append(renderCrumbs(f));
    head.append(renderTitle(f, node));
    wrap.append(head);
    if (state.compareWith) {
      const other = state.files.find((x) => x.lid === state.compareWith);
      if (other && other.status === "done") { wrap.append(renderCompare(f, other)); redraw(view, wrap); return; }
      if (other && (other.status === "wait" || other.status === "busy")) {
        wrap.append(h("p", { class: "loading", text: t("Vergleich mit {name} wird vorbereitet …", { name: other.name }) }));
        redraw(view, wrap);
        return;
      }
      if (other && other.status === "error") {  // z. B. Kopie inzwischen gelöscht (TB1d3): sagen statt verschweigen
        const err = explainError(other.error);
        wrap.append(h("section", { class: "problem", role: "alert" },
          h("p", { class: "problem-title", text: t("Vergleich mit {name} nicht möglich: {why}", { name: other.name, why: err.title }) }),
          h("p", { class: "problem-hint", text: err.hint })));
      }
      state.compareWith = null;
    }
    // Breite Fenster: Zusammenfassung als Spalte rechts, Felder links; schmale: Zusammenfassung oben (app.css, „ansicht“)
    wrap.classList.add("mit-seite");
    wrap.append(renderBefund(node));
    const body = h("div", { class: "view-felder" });
    wrap.append(body);
    if (node.children.length || (node.skipped_children || []).length) body.append(renderTree(f, node));
    body.append(renderTools());
    const groups = h("div", { id: "groups", onkeydown: onRowsKey, onfocusin: onRowFocus });
    fillGroups(groups, node);
    body.append(groups);
    if (node.errors && node.errors.length) {
      body.append(h("div", { class: "errors" }, h("strong", { text: t("Nicht alles ließ sich auswerten:") }),
        h("ul", {}, node.errors.map((e) => h("li", { text: e })))));
    }
    const hexBase = hexBaseFor(node);
    if (hexBase !== null) body.append(renderHex(f, hexBase));
    redraw(view, wrap);
    fillJumps(groups);  // erst jetzt steht die Werkzeugleiste im Dokument
  }

  function renderCrumbs(f) {
    const parts = [h("button", { text: f.report.name, onclick: () => select(f.lid, []) })];
    let node = f.report;
    state.path.forEach((idx, depth) => {
      node = node.children[idx];
      parts.push(h("span", { class: "sep", text: "/" }));
      if (depth === state.path.length - 1) parts.push(h("span", { text: node.name }));
      else {
        const p = state.path.slice(0, depth + 1);
        parts.push(h("button", { text: node.name, onclick: () => select(f.lid, p) }));
      }
    });
    return h("nav", { class: "crumbs", "aria-label": t("Eingebettet in") }, parts);
  }

  function renderTitle(f, node) {
    const top = state.path.length === 0;
    const actions = h("div", { class: "title-actions" });
    if (top) {
      const others = state.files.filter((x) => x.status === "done" && x.lid !== f.lid);
      if (others.length) {
        const sel = h("select", { class: "btn", "aria-label": t("Mit anderer Datei vergleichen"),
          onchange: (e) => { state.compareWith = e.target.value ? Number(e.target.value) : null; renderView(); } },
          h("option", { value: "", text: state.compareWith ? t("Vergleich beenden") : t("Vergleichen mit …") }),
          others.map((o) => h("option", { value: String(o.lid), text: o.name, selected: o.lid === state.compareWith })));
        actions.append(sel);
      }
      actions.append(saveAs(async (kind) => (await api()).export(f.rid, kind)));
    }
    let meta;
    if (top) meta = node.path || f.path;
    else {
      const v = { type: node.label, size: fmtSize(node.size), origin: node.origin };
      meta = node.offset !== null && node.offset !== undefined
        ? t("{type}, {size}; gefunden als {origin} bei {pos}", { ...v, pos: `0x${node.offset.toString(16).toUpperCase()}` })
        : t("{type}, {size}; gefunden als {origin}", v);
    }
    return h("div", {}, h("div", { class: "title-row" }, h("h1", { class: "title", text: node.name }), actions),
      h("p", { class: "path", text: meta }));
  }

  // „Speichern als HTML | JSON | Text“, gleich in allen Bereichen; save(kind) ruft Python auf (dort der Dialog)
  function saveAs(save) {
    const run = (kind) => async () => {
      const res = await save(kind);
      if (!res || res.cancelled) return;
      toast(res.error ? res.error : t("Gespeichert: {path}", { path: res.path }));
    };
    return h("span", { class: "save-as", role: "group", "aria-label": t("Speichern als") },
      h("span", { class: "save-as-text", "aria-hidden": "true", text: t("Speichern als") }),
      h("span", { class: "save-as-btns" },
        h("button", { class: "btn", "aria-label": t("Als HTML speichern"), onclick: run("html"), text: "HTML" }),
        h("button", { class: "btn", "aria-label": t("Als JSON speichern"), onclick: run("json"), text: "JSON" }),
        h("button", { class: "btn", "aria-label": t("Als Text speichern"), onclick: run("txt"), text: t("Text") })));
  }

  // Gestalt G: keine Hervorhebung heikler Werte; das Urteil sagt in Worten, was die Datei verrät
  const verdictNode = (s) => h("p", { class: `verdict ${s.level}`, text: s.verdict });
  const markedValue = (text) => document.createTextNode(text);

  // Vorschaubilder erzeugt remmeta selbst (kleines JPEG); trotzdem nur genau diese Form zulassen
  // Vorschaubild als Knopf: öffnet die Großansicht; loadLarge() liefert (falls möglich) eine größere Fassung
  function previewImg(src, alt, cls, name, loadLarge) {
    if (typeof src !== "string" || !src.startsWith("data:image/jpeg;base64,")) return null;
    return h("button", { type: "button", class: `zoom ${cls}-zoom`, title: t("Groß anzeigen"),
      "aria-label": t("{was} groß anzeigen", { was: alt }), onclick: () => openImage(src, name || alt, loadLarge) },
      h("img", { class: cls, src, alt, draggable: "false" }));
  }

  function renderPairs(pairs) {
    return h("div", { class: "pairs" }, pairs.map((p) => h("figure", { class: "pair" },
      h("div", { class: "pair-imgs" },
        h("div", {}, previewImg(p.main, t("Das Bild selbst"), "pair-img"), h("span", { class: "pair-label", text: t("Bild") })),
        h("div", {}, previewImg(p.other, p.label, "pair-img"), h("span", { class: "pair-label", text: p.label }))),
      h("figcaption", {}, `${p.label} ${p.text}`, p.where ? whereLink(p.where) : null))));
  }

  function renderBefund(node) {
    const s = node.summary;
    const f = current();
    const top = f && f.rid && !state.path.length;
    const img = previewImg(node.preview, node.family === "video" ? t("Einzelbild aus dem Video") : t("Vorschau des Bildes"),
      "befund-preview", node.name, top ? async () => (await api()).preview_large(f.rid) : null);
    const text = h("div", { class: img ? "befund-top" : "" }, verdictNode(s), img);
    const box = h("section", { class: "befund", "aria-label": t("Zusammenfassung"), tabindex: "-1", "data-entry": "" }, text);
    if (s.facts.length) {
      const dl = h("dl", { class: "facts" });
      for (const fact of s.facts) {
        const dd = h("dd", {}, markedValue(fact.value, fact.risk));
        if (fact.link) {
          dd.append(h("span", { class: "fact-actions" }, h("button", { class: "btn", text: t("Im Browser öffnen"), title: fact.link,
            onclick: async () => { const ok = await (await api()).open_link(fact.link); if (!ok) toast(t("Link ließ sich nicht öffnen")); } }),
          h("button", { class: "btn", text: t("Link kopieren"), onclick: () => copyText(fact.link) })));
        }
        if (fact.note) dd.append(h("span", { class: "fact-note", text: fact.note }));
        dl.append(h("dt", { text: fact.label }), dd);
      }
      text.append(dl);
    }
    if (s.pairs && s.pairs.length) box.append(renderPairs(s.pairs));
    if (s.findings.length) box.append(renderFindings(s.findings));
    return box;
  }

  // Hinweise aus derselben eingebetteten Datei unter einer Überschrift bündeln statt „– in …“ zu wiederholen
  function renderFindings(findings) {
    const byWhere = new Map();
    for (const x of findings) if (x.where) byWhere.set(x.where, [...(byWhere.get(x.where) || []), x]);
    const items = findings.filter((x) => !x.where).map((x) => h("li", { class: x.level }, x.text));
    for (const [where, list] of byWhere) {
      if (list.length === 1) items.push(h("li", { class: list[0].level }, list[0].text, whereLink(where)));
      else items.push(h("li", { class: "where-head" }, t("In "), whereButton(where), ":",
        h("ul", {}, list.map((x) => h("li", { class: x.level }, x.text)))));
    }
    return h("ul", { class: "findings", "aria-label": t("Hinweise") }, items);
  }

  function findChild(node, name, path = []) {
    for (let i = 0; i < node.children.length; i++) {
      const c = node.children[i];
      if (c.name === name) return [...path, i];
      const deeper = findChild(c, name, [...path, i]);
      if (deeper) return deeper;
    }
    return null;
  }

  function whereButton(name) {
    const f = current();
    const node = currentNode(f);
    const rel = node && findChild(node, name);
    if (!rel) return h("span", { text: name });
    return h("button", { class: "link", text: name, onclick: () => select(f.lid, [...state.path, ...rel]) });
  }

  function whereLink(name) {
    const f = current();
    const node = currentNode(f);
    const rel = node && findChild(node, name);
    if (!rel) return h("span", { class: "where", text: t(" – in ") + name });
    return h("span", { class: "where" }, t(" – in "),
      h("button", { class: "link", text: name, onclick: () => select(f.lid, [...state.path, ...rel]) }));
  }

  function renderTree(f, node) {
    const build = (n, path) => h("ul", {}, n.children.map((c, i) => {
      const p = [...path, i];
      return h("li", {},
        h("button", { onclick: () => select(f.lid, p), title: c.origin },
          h("span", { class: "t-name" }, c.name),
          h("span", { class: "t-meta", text: `${c.label}, ${fmtSize(c.size)}` })),
        c.children.length ? build(c, p) : null);
    }));
    const tree = build(node, state.path);
    tree.className = "tree";
    const skipped = node.skipped_children || [];
    const direct = node.children.length, deeper = countNodes(node) - 1 - direct;
    return h("section", { class: "tree-wrap" },
      h("h2", { class: "section-title",
        text: deeper ? t("Eingebettete Dateien ({n}, darin {m} weitere)", { n: fmtNum(direct), m: fmtNum(deeper) })
          : t("Eingebettete Dateien ({n})", { n: fmtNum(direct) }) }), tree,
      skipped.length ? h("p", { class: "path", text: skipped.length > 10
        ? t("Nicht untersucht: {list} und {n} weitere", { list: skipped.slice(0, 10).join("; "), n: skipped.length - 10 })
        : t("Nicht untersucht: {list}", { list: skipped.join("; ") }) }) : null);
  }

  function renderTools() {
    const search = h("input", { class: "search", type: "search", placeholder: `${t("Felder durchsuchen")} (${mod()}F)`,
      "aria-label": t("Felder durchsuchen"), "aria-keyshortcuts": "Control+F", value: state.q,
      oninput: (e) => {
        state.q = e.target.value;
        // sehr lange Listen (MakerNotes) erst nach einer kurzen Tipp-Pause neu zeichnen
        clearTimeout(searchTimer);
        const go = () => { refreshGroups(); showHits(tools); };
        if (rowCount > 1500) searchTimer = setTimeout(go, 180); else go();
      } });
    const only = h("input", { type: "checkbox", checked: state.onlyRisk,
      onchange: (e) => { state.onlyRisk = e.target.checked; refreshGroups(); } });
    const raw = h("input", { type: "checkbox", checked: state.rawKeys,
      onchange: (e) => { state.rawKeys = e.target.checked; refreshGroups(); } });
    const tools = h("div", { class: "tools" }, search,
      h("label", { class: "check" }, only, t("Nur Auffälliges")),
      h("label", { class: "check" }, raw, t("Rohschlüssel zeigen")),
      h("nav", { class: "sprung", "aria-label": t("Zu einer Gruppe springen") }));
    // Höhe der Leiste für den mitlaufenden Gruppenkopf (--tools-h)
    new ResizeObserver(() => {
      if (tools.isConnected && tools.offsetHeight) document.documentElement.style.setProperty("--tools-h", `${tools.offsetHeight}px`);
    }).observe(tools);
    return tools;
  }

  // Sprungleiste: ein Knopf je sichtbarer Gruppe mit der Zahl ihrer Felder
  function fillJumps(container) {
    const nav = $(".tools .sprung");
    if (!nav) return;
    nav.replaceChildren(...[...container.querySelectorAll(".group")].map((g) => {
      const name = g.querySelector(".g-name").textContent;
      const total = g.querySelectorAll("tr[data-row]").length;
      return h("button", { type: "button", class: "s-btn", title: `${name}: ${total === 1 ? t("1 Feld") : t("{n} Felder", { n: fmtNum(total) })}`,
        onclick: () => g.scrollIntoView({ block: "start" }) },
        h("span", { class: "s-name", text: name }), h("span", { class: "s-total", text: fmtNum(total) }));
    }));
  }

  let searchTimer = null, rowCount = 0;
  // Steht die Suche weit unten, lägen die Treffer außerhalb des Fensters: Leiste nach oben holen
  function showHits(tools) {
    const felder = tools.closest(".view-felder");  // rollt in breiten Fenstern selbst, sonst rollt #main
    const box = felder && getComputedStyle(felder).overflowY === "auto" ? felder : $("#main");
    const top = tools.getBoundingClientRect().top - box.getBoundingClientRect().top;
    if (top > box.clientHeight * 0.4) box.scrollTop += top;
  }

  function refreshGroups() {
    const el = $("#groups");
    const node = currentNode(current());
    if (el && node) fillGroups(el, node);
  }

  const LONG = 700;

  // Abschnitte nach Bedeutung (Python: inspect/sections.py); ohne Abschnitte wie früher eine Gruppe pro Quelle
  function sectionsOf(node) {
    if (node.sections && node.sections.length) {
      return node.sections.map((s) => ({ title: s.title, parts: s.parts.map((p) => ({
        label: p.label, fields: p.idx.map((i) => node.groups[p.group][i]) })) }));
    }
    return Object.entries(node.groups).map(([g, fields]) => ({ title: g, parts: [{ label: g, fields }] }));
  }

  function fillGroups(container, node) {
    const q = state.q.trim().toLowerCase();
    container.replaceChildren();
    let shown = 0, firstRow = true;
    rowCount = Object.values(node.groups).reduce((s, x) => s + x.length, 0);
    const hit = (f) => f.name.toLowerCase().includes(q) || valueText(f.value).toLowerCase().includes(q) ||
      (f.key || "").toLowerCase().includes(q) || (f.note || "").toLowerCase().includes(q);
    for (const sec of sectionsOf(node)) {
      const sHit = q && sec.title.toLowerCase().includes(q);
      const tbody = h("tbody");
      let total = 0, kept = 0;
      // Quelle als Zwischenzeile, außer der Abschnitt besteht nur aus einer gleichnamigen Gruppe
      const labels = !(sec.parts.length === 1 && sec.parts[0].label === sec.title);
      for (const part of sec.parts) {
        const pHit = sHit || (q && part.label.toLowerCase().includes(q));
        const rows = part.fields.filter((f) => {
          if (state.onlyRisk && f.risk !== "warn") return false;
          return !q || pHit || hit(f);
        });
        total += part.fields.length;
        if (!rows.length) continue;
        kept += rows.length;
        if (labels) tbody.append(h("tr", { class: "src" }, h("th", { colspan: "2", scope: "rowgroup", text: part.label })));
        for (const f of rows) { tbody.append(fieldRow(f, firstRow)); firstRow = false; }
      }
      if (!kept) continue;
      shown++;
      // immer offen: alles auf einen Blick (nur die Hex-Ansicht ist zuschaltbar)
      container.append(h("section", { class: "group" },
        h("h2", { class: "g-head" }, h("span", { class: "g-name", text: sec.title }),
          kept !== total ? h("span", { class: "g-count", text: t("{n} von {total}", { n: fmtNum(kept), total: fmtNum(total) }) }) : null),
        h("table", { class: "rows", "aria-label": sec.title }, tbody)));
    }
    if (!shown) {
      container.append(h("p", { class: "nothing", text: q ? t("Kein Feld enthält „{q}“.", { q: state.q })
        : state.onlyRisk ? t("Keine auffälligen Felder.") : t("Keine Felder.") }));
    }
    fillJumps(container);
  }

  // Alle Zeilen aller Gruppen bilden eine Kette: ein Tab-Stopp, dann Pfeiltasten/Pos1/Ende, Strg+C kopiert den Wert
  function onRowsKey(e) {
    const tr = e.target.closest && e.target.closest("tr[data-row]");
    if (!tr || e.target !== tr) return;
    const all = [...e.currentTarget.querySelectorAll("tr[data-row]")];
    const i = all.indexOf(tr);
    const go = { ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: all.length - 1,
                 PageDown: Math.min(all.length - 1, i + 10), PageUp: Math.max(0, i - 10) }[e.key];
    if (go !== undefined) {
      const t = all[go];
      e.preventDefault();
      if (t) { t.focus(); t.scrollIntoView({ block: "nearest" }); }
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "c" && !String(window.getSelection() || "")) {
      e.preventDefault();
      copyText(tr._copy || "");
    }
  }
  function onRowFocus(e) {
    const tr = e.target.closest && e.target.closest("tr[data-row]");
    if (!tr) return;
    const prev = e.currentTarget.querySelector('tr[data-row][tabindex="0"]');
    if (prev && prev !== tr) prev.tabIndex = -1;
    tr.tabIndex = 0;
  }

  const rowCache = new WeakMap();  // Feld → Zeile: beim Suchen nur umhängen statt neu bauen
  function fieldRow(f, first) {
    const key = `${state.rawKeys}|${settings.lang}`;
    let tr = rowCache.get(f);
    if (!tr || tr._key !== key) { tr = buildRow(f); tr._key = key; rowCache.set(f, tr); }
    tr.tabIndex = first ? 0 : -1;
    return tr;
  }
  function buildRow(f) {
    const text = valueText(f.value);
    const td = h("td", { class: "v" });
    const long = text.length > LONG;
    const span = markedValue(long ? text.slice(0, LONG) + " …" : text, f.risk);
    td.append(span);
    if (long) {
      const more = h("button", { class: "link more", text: t("Ganzen Wert zeigen ({n} Zeichen)", { n: fmtNum(text.length) }),
        onclick: () => { span.replaceWith(markedValue(text, f.risk)); more.remove(); } });
      td.append(" ", more);
    }
    if (f.note) td.append(h("span", { class: "note", text: f.note }));
    td.append(h("button", { class: "copy", text: t("Kopieren"), tabindex: "-1", "aria-hidden": "true",
      title: t("Wert kopieren (oder Zeile wählen und {taste})", { taste: `${mod()}C` }), onclick: () => copyText(text) }));
    const name = h("th", { class: "n", scope: "row", title: f.key || "" }, f.name);
    if (state.rawKeys && f.key) name.append(h("span", { class: "raw-key", text: f.key }));
    const tr = h("tr", { "data-row": "" }, name, td);
    tr._copy = text;
    return tr;
  }

  // ---------- Hex ----------
  function hexBaseFor(node) {
    if (state.path.length === 0) return 0;
    // eingebettete Datei direkt in der obersten Datei: Ausschnitt der obersten Datei an ihrer Position
    if (state.path.length === 1 && node.offset !== null && node.offset !== undefined) return node.offset;
    return null;
  }

  // Überschrift der Hex-Ansicht mit (i): kurze Erklärung, was die Ansicht zeigt und wozu sie dient
  const HEX_INFO = [
    "Die Hex-Ansicht zeigt den rohen Inhalt der Datei, Byte für Byte, so wie er auf dem Datenträger liegt. Links " +
    "steht die Position in der Datei (hexadezimal gezählt), in der Mitte jedes Byte als zweistellige Hexzahl von 00 " +
    "bis FF, rechts dieselben Bytes als Text: lesbare Zeichen erscheinen, alles andere als Punkt.",
    "Wozu: Man sieht, was wirklich in der Datei steht, auch was kein Programm anzeigt, etwa versteckte Texte, Namen " +
    "oder Pfade, Daten hinter dem eigentlichen Dateiende oder den Dateikopf, an dem sich der echte Dateityp erkennen " +
    "lässt. Über das Positionsfeld springst du an eine bestimmte Stelle. Die Datei wird dabei nur gelesen.",
  ];
  function hexTitle(sec) {
    const box = h("div", { class: "info-box", id: "hex-info", hidden: !state.hexInfo }, HEX_INFO.map((x) => h("p", { text: t(x) })));
    const btn = h("button", { type: "button", class: "info-btn", text: "i", "aria-expanded": String(state.hexInfo),
      "aria-controls": "hex-info", "aria-label": t("Was zeigt die Hex-Ansicht?"), title: t("Was zeigt die Hex-Ansicht?"),
      onclick: () => {
        state.hexInfo = !state.hexInfo;
        box.hidden = !state.hexInfo;
        btn.setAttribute("aria-expanded", String(state.hexInfo));
      } });
    return [h("h2", { class: "section-title hex-title" }, t("Hex-Ansicht"), btn), box];
  }

  function renderHex(f, base) {
    const sec = h("section", { class: "hex" });
    const title = hexTitle(sec);
    if (!state.hex) {
      sec.append(...title, h("button", { class: "btn", text: t("Hex-Ansicht öffnen"),
        onclick: () => { state.hex = { offset: base, length: 512 }; loadHex(f, sec, base); } }));
      return sec;
    }
    loadHex(f, sec, base);
    return sec;
  }

  async function loadHex(f, sec, base) {
    const a = await api();
    const res = await a.hexdump(f.rid, state.hex.offset, state.hex.length);
    const title = hexTitle(sec);
    if (res.error) { redraw(sec, ...title, h("p", { class: "errors", role: "alert", text: res.error })); return; }
    const jump = h("input", { "aria-label": t("Position (hex)"), value: res.offset.toString(16).toUpperCase(),
      onkeydown: (e) => { if (e.key === "Enter") go(parseInt(e.target.value, 16)); } });
    const go = (off) => {
      if (Number.isNaN(off)) { toast(t("Position bitte als Hex-Zahl eingeben, z. B. 1A0")); return; }
      state.hex.offset = Math.max(0, Math.min(off, Math.max(0, res.size - 16)));
      loadHex(f, sec, base);
    };
    const end = res.offset + res.length;
    const note = base ? t("Ausschnitt der übergeordneten Datei ab {pos}", { pos: `0x${base.toString(16).toUpperCase()}` }) :
      t("Bytes {a} bis {b} von {total}", { a: fmtNum(res.offset), b: fmtNum(Math.max(res.offset, end - 1)), total: fmtNum(res.size) });
    const opened = sec.contains(document.activeElement) && !$(".hex-bar", sec);
    redraw(sec, ...title,
      h("div", { class: "hex-bar" },
        h("button", { class: "btn", text: t("Zurück"), disabled: res.offset === 0,
          onclick: () => go(Math.max(0, res.offset - state.hex.length)) }),
        h("button", { class: "btn", text: t("Weiter"), disabled: end >= res.size, onclick: () => go(end) }),
        h("label", {}, t("Position 0x"), jump),
        h("button", { class: "btn", text: t("Springen"), onclick: () => go(parseInt(jump.value, 16)) }),
        h("span", { class: "path", text: note })),
      h("pre", { tabindex: "0", "aria-label": t("Hex-Ansicht"), text: res.text || t("(keine Daten)") }));
    if (opened) jump.focus({ preventScroll: true });  // der Knopf „öffnen“ ist jetzt weg
  }

  // ---------- Vergleich ----------
  // Schlüssel: Abschnitt, Feldname mit Quelle (gleich benannte Felder verschiedener Quellen bleiben getrennt)
  function flatFields(report) {
    const out = new Map();
    for (const sec of sectionsOf(report)) {
      const seen = new Map();
      for (const part of sec.parts) {
        for (const f of part.fields) {
          const base = part.label === sec.title ? f.name : `${f.name} · ${part.label}`;
          const n = (seen.get(base) || 0) + 1;
          seen.set(base, n);
          out.set(`${sec.title}\u0000${base}${n > 1 ? ` (${n})` : ""}`, f);
        }
      }
    }
    return out;
  }

  function renderCompare(a, b) {
    const fa = flatFields(a.report), fb = flatFields(b.report);
    // Felder, die nur B hat, in ihrem Abschnitt einsortieren (feste Reihenfolge der Abschnitte aus Python)
    const order = sectionsOf(a.report).map((x) => x.title);
    let pos = -1;
    for (const t of sectionsOf(b.report).map((x) => x.title)) {
      const i = order.indexOf(t);
      if (i >= 0) pos = i; else order.splice(++pos, 0, t);
    }
    const keys = [...new Set([...fa.keys(), ...fb.keys()])].map((k, i) => [k, i])
      .sort((x, y) => (order.indexOf(x[0].split("\u0000")[0]) - order.indexOf(y[0].split("\u0000")[0])) || x[1] - y[1])
      .map((x) => x[0]);
    const tbody = h("tbody");
    let lastGroup = null, rows = 0;
    const cell = (f) => f ? h("td", {}, markedValue(valueText(f.value), f.risk)) : h("td", { class: "absent", text: t("fehlt") });
    for (const k of keys) {
      const [g, name] = k.split("\u0000");
      const x = fa.get(k), y = fb.get(k);
      const same = x && y && valueText(x.value) === valueText(y.value);
      if (state.compareOnlyDiff && same) continue;
      if (g !== lastGroup) { tbody.append(h("tr", { class: "g" }, h("td", { colspan: "3", text: g }))); lastGroup = g; }
      tbody.append(h("tr", {}, h("td", { class: "n", text: name }), cell(x), cell(y)));
      rows++;
    }
    const only = h("input", { type: "checkbox", checked: state.compareOnlyDiff,
      onchange: (e) => { state.compareOnlyDiff = e.target.checked; renderView(); } });
    return h("section", {},
      h("div", { class: "befund", tabindex: "-1", "data-entry": "" },
        h("p", { class: "verdict", text: t("Vergleich mit {name}", { name: b.name }) }),
        h("p", { class: "headline", text: state.compareOnlyDiff ? (rows === 1 ? t("1 unterschiedliches Feld") : t("{n} unterschiedliche Felder", { n: fmtNum(rows) }))
          : rows === 1 ? t("1 Feld") : t("{n} Felder", { n: fmtNum(rows) }) }),
        h("dl", { class: "facts" },
          h("dt", { text: a.name }), h("dd", {}, verdictNode(a.report.summary).textContent),
          h("dt", { text: b.name }), h("dd", {}, verdictNode(b.report.summary).textContent))),
      h("div", { class: "tools" }, h("label", { class: "check" }, only, t("Nur Unterschiede")),
        h("span", { class: "spacer" }),
        h("button", { class: "link", text: t("Vergleich beenden"), onclick: () => { state.compareWith = null; renderView(); } })),
      rows ? h("table", { class: "compare-table" },
        h("colgroup", {}, h("col", { style: "width:26%" }), h("col"), h("col")),
        h("thead", {}, h("tr", {}, h("th", { text: t("Feld") }), h("th", { text: a.name }), h("th", { text: b.name }))),
        tbody) : h("p", { class: "nothing", text: t("Keine Unterschiede.") }));
  }

  // ---------- Großansicht eines Bildes (Zoom, Verschieben) ----------
  const LB = { s: 1, fit: 1, x: 0, y: 0, w: 0, h: 0, fitted: true, drag: null, token: 0 };
  const lb = () => $("#lightbox");
  const lbImg = () => $(".lb-img", lb());
  const lbStage = () => $(".lb-stage", lb());
  function lbApply() {
    lbImg().style.transform = `translate(${LB.x}px, ${LB.y}px) scale(${LB.s})`;
    $(".lb-zoom", lb()).textContent = `${Math.round(LB.s * 100)} %`;
  }
  function lbFit() {
    const st = lbStage();
    if (!LB.w || !LB.h) return;
    // einpassen; kleine Vorschauen höchstens doppelt vergrößern (sonst nur Matsch)
    LB.fit = Math.min(st.clientWidth / LB.w, st.clientHeight / LB.h, 2);
    LB.s = LB.fit;
    LB.x = (st.clientWidth - LB.w * LB.s) / 2;
    LB.y = (st.clientHeight - LB.h * LB.s) / 2;
    LB.fitted = true;
    lbApply();
  }
  function lbZoom(factor, cx, cy) {
    const st = lbStage();
    if (cx === undefined) { cx = st.clientWidth / 2; cy = st.clientHeight / 2; }
    const s = Math.min(Math.max(LB.s * factor, Math.min(LB.fit, 1) / 4), 16);
    LB.x = cx - (cx - LB.x) * (s / LB.s);
    LB.y = cy - (cy - LB.y) * (s / LB.s);
    LB.s = s;
    LB.fitted = false;
    lbApply();
  }
  const lbOne = (cx, cy) => lbZoom(1 / LB.s, cx, cy);
  function openImage(src, name, loadLarge) {
    const d = lb(), img = lbImg();
    const token = ++LB.token;
    $(".lb-name", d).textContent = name || "";
    LB.w = LB.h = 0;
    img.onload = () => {
      const oldW = LB.w;
      LB.w = img.naturalWidth; LB.h = img.naturalHeight;
      if (LB.fitted || !oldW) lbFit();
      else { LB.s *= oldW / LB.w; lbApply(); }  // größere Fassung kam nach: gleiche sichtbare Größe behalten
    };
    img.alt = name || "";
    img.src = src;
    if (!d.open) d.showModal();
    if (loadLarge) {
      loadLarge().then((big) => {
        if (token === LB.token && d.open && typeof big === "string" && big.startsWith("data:image/jpeg;base64,")) img.src = big;
      }).catch(() => {});
    }
  }
  (() => {
    const d = lb(), st = lbStage();
    $(".lb-close", d).addEventListener("click", () => d.close());
    $(".lb-in", d).addEventListener("click", () => lbZoom(1.25));
    $(".lb-out", d).addEventListener("click", () => lbZoom(1 / 1.25));
    $(".lb-fit", d).addEventListener("click", lbFit);
    $(".lb-one", d).addEventListener("click", () => lbOne());
    const at = (e) => { const r = st.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
    st.addEventListener("wheel", (e) => { e.preventDefault(); lbZoom(e.deltaY < 0 ? 1.15 : 1 / 1.15, ...at(e)); }, { passive: false });
    st.addEventListener("dblclick", (e) => { if (LB.fitted) lbOne(...at(e)); else lbFit(); });
    st.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      LB.drag = { px: e.clientX, py: e.clientY, x: LB.x, y: LB.y };
      st.setPointerCapture(e.pointerId);
      st.classList.add("is-dragging");
    });
    st.addEventListener("pointermove", (e) => {
      if (!LB.drag) return;
      LB.x = LB.drag.x + e.clientX - LB.drag.px;
      LB.y = LB.drag.y + e.clientY - LB.drag.py;
      LB.fitted = false;
      lbApply();
    });
    const endDrag = () => { LB.drag = null; st.classList.remove("is-dragging"); };
    st.addEventListener("pointerup", endDrag);
    st.addEventListener("pointercancel", endDrag);
    d.addEventListener("keydown", (e) => {
      if (e.target.closest("button") && (e.key === "Enter" || e.key === " ")) return;
      const step = { ArrowLeft: [40, 0], ArrowRight: [-40, 0], ArrowUp: [0, 40], ArrowDown: [0, -40] }[e.key];
      if (e.key === "+" || e.key === "=") lbZoom(1.25);
      else if (e.key === "-") lbZoom(1 / 1.25);
      else if (e.key === "0") lbFit();
      else if (e.key === "1") lbOne();
      else if (step) { LB.x += step[0]; LB.y += step[1]; LB.fitted = false; lbApply(); }
      else return;
      e.preventDefault();
    });
    window.addEventListener("resize", () => { if (d.open && LB.fitted) lbFit(); });
    d.addEventListener("close", () => { LB.token++; lbImg().removeAttribute("src"); });
  })();

  // ---------- Hineinziehen ----------
  let dragDepth = 0;
  const overlay = () => $("#drop-overlay");
  const hasFiles = (e) => e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files");
  document.addEventListener("dragenter", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    dragDepth++;
    // „Übertragen“ hebt seine beiden Felder selbst hervor
    if (mode !== "uebertragen") {
      overlay().firstElementChild.textContent = mode === "bereinigen" ? t("Loslassen zum Bereinigen") : t("Loslassen zum Untersuchen");
      overlay().hidden = false;
    }
  });
  document.addEventListener("dragover", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();  // sonst öffnet das Fenster die Datei selbst
    e.dataTransfer.dropEffect = "copy";
  });
  document.addEventListener("dragleave", () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) overlay().hidden = true;
  });
  document.addEventListener("drop", (e) => {
    e.preventDefault();  // Pfade kommen über Python (window.py), nicht über den Browser
    dragDepth = 0;
    overlay().hidden = true;
  });
  // Links nie im App-Fenster öffnen
  document.addEventListener("click", (e) => {
    const a = e.target.closest && e.target.closest("a[href]");
    if (a) e.preventDefault();
  });

  // ---------- Start ----------
  async function pick(kind) {
    const a = await api();
    addFiles(kind === "folder" ? await a.pick_folder() : await a.pick_files());
  }
  $("#pick-files").addEventListener("click", () => pick("files"));
  $("#pick-folder").addEventListener("click", () => pick("folder"));
  document.querySelectorAll("[data-action]").forEach((b) => b.addEventListener("click",
    () => pick(b.dataset.action === "pick-folder" ? "folder" : "files")));
  $("#clear").addEventListener("click", clearAll);

  // Verlauf zuklappen (Knopf, Strg+B; bleibt gespeichert, falls das Fenster Speicher hat) und durchsuchen
  const FILES_KEY = "remmeta.verlaufZu";
  function setFilesClosed(closed) {
    const t0 = $("#files-toggle"), active = document.activeElement;
    $(".layout").classList.toggle("files-closed", closed);
    // Fokus in der Liste oder Suche ginge beim Zuklappen verloren (Elemente werden ausgeblendet) → auf den Knopf
    if (closed && active && $(".files").contains(active) && !active.getClientRects().length) t0.focus();
    t0.setAttribute("aria-expanded", String(!closed));
    labelToggle();
    try { localStorage.setItem(FILES_KEY, closed ? "1" : ""); } catch (_) { /* ohne Speicher: nur für diese Sitzung */ }
  }
  function labelToggle() {
    const label = $(".layout").classList.contains("files-closed") ? t("Verlauf einblenden") : t("Verlauf ausblenden");
    $("#files-toggle").setAttribute("aria-label", label);
    $("#files-toggle").title = `${label} (${mod()}B)`;
  }
  let filesClosed = false;
  try { filesClosed = !!localStorage.getItem(FILES_KEY); } catch (_) { filesClosed = false; }
  setFilesClosed(filesClosed);
  $("#files-toggle").addEventListener("click", () => setFilesClosed(!$(".layout").classList.contains("files-closed")));
  const listSearch = $("#files-search");
  listSearch.addEventListener("input", () => { state.listQ = listSearch.value; renderList(); });
  listSearch.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && listSearch.value) {
      e.preventDefault();
      listSearch.value = state.listQ = "";
      renderList();
    } else if (e.key === "ArrowDown" || e.key === "Enter") {
      const first = listVisible()[0];
      if (!first) return;
      e.preventDefault();
      select(Number(first.dataset.lid));
      const el = $(`#file-list .file[aria-selected="true"]`);
      if (el) el.focus();
    }
  });

  // Startbild: die drei Bereiche zur Wahl; verschwindet bei der ersten Wahl oder Datei
  function openStart() {
    $("#start").hidden = false;
    $("#empty").hidden = true;
    document.querySelectorAll(".mode[data-mode]").forEach((b) => { b.classList.remove("is-active"); b.removeAttribute("aria-current"); });
  }
  function closeStart() {
    if (!$("#start").hidden) setMode(mode);
  }
  // Aus dem Startbild gewählt: die Knöpfe dort verschwinden, also am Anfang des Bereichs weitermachen
  function startWith(m) {
    setMode(m);
    const el = [...document.querySelectorAll("#clean [data-entry], #transfer [data-entry], #empty .btn-strong, #view [data-entry]")]
      .find((x) => x.getClientRects().length);
    if (el) el.focus({ preventScroll: true });
  }
  document.querySelectorAll("[data-start]").forEach((b) => b.addEventListener("click", () => startWith(b.dataset.start)));
  // Dateien wählen: in jedem Bereich
  function pickHere() {
    if (mode === "bereinigen") window.remmetaClean.pick();
    else if (mode === "uebertragen") window.remmetaTransfer.pick();
    else pick("files");
  }
  document.addEventListener("keydown", (e) => {
    if ($("#lightbox").open || $("#settings").open) return;  // Großansicht und Einstellungen haben eigene Tasten
    // Verlauf ein-/ausklappen: in allen Bereichen
    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "b") {
      e.preventDefault();
      setFilesClosed(!$(".layout").classList.contains("files-closed"));
      if (!$(".layout").classList.contains("files-closed") && !$("#files-search-row").hidden) listSearch.focus();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "o") { e.preventDefault(); pickHere(); return; }
    if (mode !== "anzeigen") return;
    const inField = e.target.closest && e.target.closest("input, select, textarea");
    if (!$("#start").hidden && !inField && !e.ctrlKey && !e.metaKey && !e.altKey && ["1", "2", "3"].includes(e.key)) {
      e.preventDefault();
      startWith(["anzeigen", "bereinigen", "uebertragen"][Number(e.key) - 1]);
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "f") {
      const s = $(".search");
      if (s) { e.preventDefault(); s.focus(); s.select(); }
    }
  });

  // Unerwarteter Fehler bei einem Aufruf an Python: melden statt still nichts zu tun
  window.addEventListener("unhandledrejection", (e) => {
    const err = explainError((e.reason && e.reason.message) || e.reason);
    toast(`${err.title}. ${err.hint} (${err.raw.slice(0, 200)})`);
  });

  // ---------- Bereiche ----------
  let mode = "anzeigen";
  function setMode(m) {
    mode = m;
    let redraw = false;
    // Startbild schließen und #empty/#view gleich neu setzen, auch wenn ein anderer Bereich gewählt wurde
    // (openStart() blendet #empty aus; sonst bliebe „Anzeigen“ später leer ohne Hinweis zum Hineinziehen)
    if (!$("#start").hidden) { $("#start").hidden = true; redraw = true; }
    // gewählte Datei ist inzwischen veraltet (z. B. Ziel von „Übertragen“): neu untersuchen statt alte Werte zu zeigen
    const cur = m === "anzeigen" ? current() : null;
    if (cur && cur.status === "idle") { cur.status = "wait"; redraw = true; pump(); }
    if (redraw) renderView();
    document.querySelectorAll(".mode[data-mode]").forEach((b) => {
      const on = b.dataset.mode === m;
      b.classList.toggle("is-active", on);
      if (on) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
    });
    // Der Verlauf links bleibt in allen Bereichen; rechts wechselt der Inhalt
    $("#main").hidden = m !== "anzeigen";
    $("#bar-anzeigen").hidden = m !== "anzeigen";
    $("#transfer").hidden = m !== "uebertragen";
    $("#clean").hidden = m !== "bereinigen";
    if (m === "uebertragen" && window.remmetaTransfer) window.remmetaTransfer.show();
    if (m === "bereinigen" && window.remmetaClean) window.remmetaClean.show();
  }
  // Aus einem anderen Bereich zurück zu „Anzeigen“: wieder die leere Fläche für eine neue Datei; die bisherigen
  // stehen im Verlauf. Nur beim Klick auf den Bereich, nicht wenn eine bestimmte Datei geöffnet wird.
  function clickMode(m) {
    if (m === "anzeigen" && mode !== "anzeigen") {
      Object.assign(state, { sel: null, path: [], hex: null, compareWith: null });
      renderList();
      renderView();
      $("#main").scrollTop = 0;
    }
    setMode(m);
  }
  document.querySelectorAll(".mode[data-mode]").forEach((b) => b.addEventListener("click", () => clickMode(b.dataset.mode)));

  // Hineinziehen (Pfade kommen über Python, window.py): je nach Bereich weiterleiten
  function drop(paths, x, y) {
    if (mode === "uebertragen" && window.remmetaTransfer) window.remmetaTransfer.drop(paths, x, y);
    else if (mode === "bereinigen" && window.remmetaClean) window.remmetaClean.drop(paths);
    else addPaths(paths);
  }

  // ---------- Einstellungen: Sprache und Darstellung (gespeichert von Python, core/settings.py) ----------
  // Feste Texte der Seite (index.html) sind deutsch; hier den Urtext merken und jeweils übersetzt einsetzen
  const STATIC = [];
  (() => {
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walk.nextNode(); n; n = walk.nextNode()) {
      if (/^(SCRIPT|STYLE)$/.test(n.parentNode.nodeName) || !/\p{L}{2}/u.test(n.data)) continue;
      const text = n.data.replace(/\s+/g, " ").trim();
      STATIC.push((tr) => { n.data = tr(text); });
    }
    for (const el of document.body.querySelectorAll("[title], [aria-label], [placeholder]")) {
      for (const name of ["title", "aria-label", "placeholder"]) {
        const text = el.getAttribute(name);
        if (text) STATIC.push((tr) => el.setAttribute(name, tr(text)));
      }
    }
  })();
  function translatePage() {
    document.documentElement.lang = settings.lang;
    const tr = (text) => IS_MAC ? t(text).replace(/(Strg|Ctrl)\+/g, "⌘") : t(text);
    for (const set of STATIC) set(tr);
    labelToggle();
    renderList();
  }

  const systemDark = window.matchMedia("(prefers-color-scheme: dark)");
  function applyTheme() {
    const dark = settings.theme === "dark" || (settings.theme === "system" && systemDark.matches);
    document.documentElement.dataset.theme = dark ? "dark" : "light";
  }
  systemDark.addEventListener("change", applyTheme);

  // Berichte entstehen in Python in der gewählten Sprache: offene Datei neu untersuchen, die übrigen beim Anklicken
  async function changeSetting(key, value) {
    const res = await (await api()).settings_set({ [key]: value });
    const newLang = res.lang !== settings.lang;
    Object.assign(settings, { language: res.language, theme: res.theme, lang: res.lang });
    applyTheme();
    if (res.error) toast(t("Einstellung nicht gespeichert ({why}); sie gilt bis zum Beenden.", { why: res.error }));
    if (!newLang) return;
    for (const f of state.files) {
      if (f.status === "done") markStale(f);
      else if (f.status === "busy") f.again = true;
    }
    const cur = mode === "anzeigen" && $("#start").hidden ? current() : null;
    if (cur && cur.status === "idle") cur.status = "wait";
    const cmp = cur && state.files.find((f) => f.lid === state.compareWith);
    if (cmp && cmp.status === "idle") cmp.status = "wait";
    translatePage();
    renderView();
    pump();
    if (window.remmetaClean) window.remmetaClean.relabel();
    if (window.remmetaTransfer) window.remmetaTransfer.relabel();
  }
  (() => {
    const d = $("#settings");
    const sync = () => d.querySelectorAll("input[type=radio]").forEach((r) => { r.checked = settings[r.name] === r.value; });
    $("#open-settings").addEventListener("click", () => { sync(); d.showModal(); });
    $(".set-close", d).addEventListener("click", () => d.close());
    d.addEventListener("click", (e) => { if (e.target === d) d.close(); });  // Klick neben das Fenster
    d.addEventListener("change", (e) => { if (e.target.matches("input[type=radio]")) changeSetting(e.target.name, e.target.value); });
    // Rechtsklick-Menü des Explorers (nur Windows; steht in der Registry des Benutzerkontos, nicht in den Einstellungen)
    const box = $("#shell-menu");
    $("#set-shell").hidden = !settings.shellMenuSupported;
    box.checked = !!settings.shellMenu;
    box.addEventListener("change", async () => {
      const res = await (await api()).shell_menu(box.checked);
      box.checked = !!res.on;
      if (res.error) toast(t("Rechtsklick-Menü nicht geändert: {why}", { why: res.error }));
    });
  })();
  applyTheme();
  translatePage();

  window.remmeta = { addPaths, addFiles, compareFiles, toast, drop, setMode, h, api, fmtSize, copyText, explainError, t, fmtNum, locale, changeSetting, _state: state,
                     noteAction, openImage, openPath, saveAs, fileIcon, redraw, frame, say,
                     mode: () => mode };

  const area = window.__REMMETA_AREA__;
  if (area && area !== "anzeigen" && !window.__REMMETA_SELFTEST__) {
    // aus dem Rechtsklick-Menü: die Skripte der anderen Bereiche laufen erst nach diesem
    setTimeout(() => { setMode(area); drop(window.__REMMETA_START__ || [], null, null); }, 0);
  } else if (Array.isArray(window.__REMMETA_START__) && window.__REMMETA_START__.length
      && !["uebertragen", "bereinigen"].includes(window.__REMMETA_SELFTEST__)) addPaths(window.__REMMETA_START__);
  else if (!window.__REMMETA_SELFTEST__) openStart();

  // Selbsttest (nur `remmeta app --selbsttest`): prüft die Oberfläche im echten Fenster und meldet an Python
  let selftestSent = false;
  async function selftestCheck() {
    if (!window.__REMMETA_SELFTEST__ || selftestSent) return;
    if (["uebertragen", "bereinigen"].includes(window.__REMMETA_SELFTEST__)) return;  // melden selbst
    if (!state.files.length || state.files.some((f) => f.status === "wait" || f.status === "busy")) return;
    selftestSent = true;
    const f = state.files[0];
    const result = { files: state.files.length, statuses: state.files.map((x) => x.status) };
    try {
      if (f.status === "done") {
        select(f.lid);
        result.verdict = $(".verdict") ? $(".verdict").textContent : null;
        result.groups = document.querySelectorAll(".group").length;
        result.facts = document.querySelectorAll(".facts dt").length;
        const hex = await (await api()).hexdump(f.rid, 0, 64);
        result.hex = !!(hex && hex.text);
        state.q = "zzzz_nicht_vorhanden";
        refreshGroups();
        result.searchEmpty = !!$(".nothing");
        state.q = "";
        refreshGroups();
      }
      result.ok = state.files.every((x) => x.status === "done") && !!result.verdict && result.groups > 0 && result.hex
        && result.searchEmpty;
    } catch (e) {
      result.ok = false;
      result.error = String(e);
    }
    (await api()).selftest_done(result);
  }
})();
