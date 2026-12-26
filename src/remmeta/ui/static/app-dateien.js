// remmeta – Oberfläche „Anzeigen“: Zustand, Verlauf, Dateien hinzufügen und untersuchen, Dateiliste.
// Teil eines gemeinsamen Blocks: window.py (APP_SCRIPTS) legt die Teile in fester Reihenfolge zusammen.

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
        const stop = trackProgress("anzeigen");
        try { res = JSON.parse(await a.inspect(f.path)); } catch (e) { res = { error: String(e) }; } finally { stop(); }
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
