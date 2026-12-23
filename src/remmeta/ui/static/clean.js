// remmeta – Bereich „Bereinigen“ (PLAN.md Abschnitt 7). Legt bereinigte Kopien an; die Originale werden nur
// gelesen. Werte aus Dateien nur als Text einsetzen (textContent über h()), nie als HTML.
(() => {
  "use strict";
  const R = window.remmeta;
  const { h, api, toast, fmtSize, t, fmtNum } = R;
  const $ = (sel, root = document) => root.querySelector(sel);

  const C = {
    files: [],         // {path, rel, name, label, supported, size, status: "wait"|"busy"|"done", report}
    out: null,         // Zielordner; null = neben dem Original
    rename: false,
    fixedTime: false,
    paranoid: false,
    running: false,
    loading: false,    // Dateien werden gerade aufgelistet
    stop: false,       // „Abbrechen“: nach der laufenden Datei anhalten
    done: false,       // Durchlauf abgeschlossen
    skipped: 0,
    open: new Set(),   // aufgeklappte Zeilen (Pfad)
  };
  const root = () => $("#clean");
  const STATUS = {
    sauber: ["✓", "st-ok", "Sauber"],
    hinweise: ["◐", "st-partial", "Bitte prüfen"],
    uebersprungen: ["–", "dim", "Schon bereinigt"],
    nicht_unterstuetzt: ["–", "dim", "Nicht unterstützt"],
    fehler: ["✗", "st-fail", "Fehler"],
  };

  // ---------- Dateien ----------
  async function add(paths) {
    if (!paths || !paths.length || C.running) return;
    if (C.done) reset(false);
    C.loading = true;
    render();
    let res;
    try { res = await (await api()).clean_list(paths); } finally { C.loading = false; render(); }
    const known = new Set(C.files.map((f) => f.path));
    for (const f of res.files || []) if (!known.has(f.path)) C.files.push(Object.assign(f, { status: "wait" }));
    C.skipped += res.skipped || 0;
    if (res.skipped) toast(t("{n} weitere Dateien ausgelassen (höchstens {max} auf einmal)", { n: fmtNum(res.skipped), max: fmtNum(2000) }));
    render();
  }

  async function pick(kind) {
    const a = await api();
    const res = kind === "folder" ? await a.pick_folder() : await a.pick_files();
    if (res && res.files && res.files.length) await add(res.files);
  }

  async function pickOut() {
    const p = await (await api()).clean_pick_out();
    if (p) C.out = p;
    render();  // abgebrochen: Auswahl springt zurück
  }

  function reset(doRender = true) {
    C.files = []; C.done = false; C.stop = false; C.skipped = 0; C.open.clear();
    api().then((a) => a.clean_reset());
    if (doRender) render();
  }

  // ---------- Bereinigen ----------
  async function run() {
    const todo = C.files.filter((f) => f.status === "wait");
    if (!todo.length) return;
    C.running = true;
    C.stop = false;
    R.say(t("Wird bereinigt … {k} von {n}", { k: 0, n: C.files.length }));
    let drawn = 0, said = Date.now();
    await (await api()).clean_reset();
    const options = { out: C.out, rename: C.rename, fixed_time: C.fixedTime, paranoid: C.paranoid };
    let index = 0;
    for (const f of C.files) {
      index++;
      if (C.stop) break;
      f.status = "busy";
      // bei vielen Dateien höchstens viermal je Sekunde neu zeichnen
      if (C.files.length < 50 || Date.now() - drawn > 250) { render(); drawn = Date.now(); }
      if (Date.now() - said > 15000) { R.say(t("Wird bereinigt … {k} von {n}", { k: index - 1, n: C.files.length })); said = Date.now(); }
      try {
        f.report = JSON.parse(await (await api()).clean_one(f.path, f.rel, index, options));
        // im Verlauf vermerken (nur wenn eine Kopie entstanden ist)
        if (f.report.output && f.report.status !== "uebersprungen") R.noteAction(f.path, f.report.status === "hinweise" ? "bereinigt (mit Hinweisen)" : "bereinigt");
      } catch (e) {
        f.report = { status: "fehler", error: String(e), removed: [], removed_entries: [], warnings: [], after: {}, before: {} };
      }
      f.status = "done";
    }
    C.running = false;
    C.done = true;
    render();
    const banner = $(".cl-result", root());
    if (banner) banner.focus();
  }

  async function exportReport(kind) {
    const res = await (await api()).clean_export(kind);
    if (res && res.path) toast(t("Bericht gespeichert: {path}", { path: res.path }));
    else if (res && res.error) toast(res.error);
  }

  async function reveal(path) {
    if (!await (await api()).clean_reveal(path)) toast(t("Die Kopie ist nicht mehr da oder der Ordner lässt sich nicht öffnen."));
  }

  // Vorschaubilder von Original und Kopie: erst beim Aufklappen holen, dann im Bericht merken
  async function loadPreviews(f) {
    if (f.previews || !f.report.output) return;
    f.previews = { loading: true };
    try {
      f.previews = await (await api()).clean_previews(f.report.source, f.report.output) || {};
    } catch (e) {
      f.previews = {};
    }
    render();
  }

  // ---------- Darstellung ----------
  function stopRun() {
    C.stop = true;
    render();
    R.say(t("Wird nach dieser Datei angehalten …"));
  }

  function dropZone() {
    const has = C.files.length > 0;
    return h("div", { class: `zone cl-drop ${has ? "has-file" : ""}` },
      has ? null : h("p", { class: "zone-empty", text: t("Dateien oder Ordner hierher ziehen") }),
      h("p", { class: "zone-actions" },
        h("button", { class: has ? "link" : "btn", disabled: C.running, onclick: () => pick("files"),
          text: has ? t("Weitere Dateien") : t("Dateien wählen") }),
        h("button", { class: has ? "link" : "btn", disabled: C.running, onclick: () => pick("folder"),
          text: has ? t("Weiterer Ordner") : t("Ordner wählen") }),
        has ? h("button", { class: "link", disabled: C.running, onclick: () => reset(), text: t("Liste leeren") }) : null));
  }

  // Beim Spiegeln in einen Zielordner bleiben Ordnernamen auch mit neutralen Dateinamen stehen
  function folderNote() {
    const names = [...new Set(C.files.flatMap((f) => (f.rel || "").split(/[\\/]/)).filter((x) => x && x !== "."))];
    if (!C.rename || !C.out || !names.length) return "";
    const shown = names.slice(0, 5).join(", ") + (names.length > 5 ? " …" : "");
    return t("Ordnernamen bleiben erhalten und können etwas verraten: {names}", { names: shown });
  }

  function options() {
    const dis = C.running;
    const note = h("p", { class: "tr-hint cl-folders", role: "status", text: folderNote(), hidden: !folderNote() });
    const radio = (val, label, extra) => h("label", { class: "cl-opt" },
      h("input", { type: "radio", name: "cl-out", checked: (val === "next") === !C.out, disabled: dis,
        onchange: () => { if (val === "next") { C.out = null; render(); } else pickOut(); } }),
      " ", label, extra || null);
    return h("fieldset", { class: "cl-options" },
      h("legend", { text: t("Kopien speichern") }),
      radio("next", t("neben dem Original"), h("span", { class: "cl-note", text: t(" (foto.jpg → foto_clean.jpg)") })),
      radio("dir", t("in einem Ordner"), C.out
        ? h("span", { class: "cl-note" }, ": ", h("span", { class: "cl-path", text: C.out, title: C.out }), " ",
          h("button", { class: "link", disabled: dis, onclick: pickOut, text: t("Ändern") }))
        : h("span", { class: "cl-note", text: t(" (Unterordner werden nachgebildet)") })),
      h("label", { class: "cl-opt" }, h("input", { type: "checkbox", checked: C.rename, disabled: dis,
        onchange: (e) => { C.rename = e.target.checked; note.textContent = folderNote(); note.hidden = !note.textContent; } }),
        " ", t("Dateinamen neutralisieren"), h("span", { class: "cl-note", text: t(" (datei_0001.jpg …; Namen wie IMG_20250101 verraten das Datum)") })),
      note,
      h("label", { class: "cl-opt" }, h("input", { type: "checkbox", checked: C.fixedTime, disabled: dis,
        onchange: (e) => { C.fixedTime = e.target.checked; } }),
        " ", t("Datei-Zeitstempel auf 01.01.2000 setzen"), h("span", { class: "cl-note", text: t(" (sonst: Zeitpunkt des Bereinigens)") })),
      h("label", { class: "cl-opt" }, h("input", { type: "checkbox", checked: C.paranoid, disabled: dis,
        onchange: (e) => { C.paranoid = e.target.checked; } }),
        " ", t("Paranoid-Modus: Bilder neu kodieren"), h("span", { class: "cl-note", text: t(" (entfernt auch Unbekanntes; " +
          "JPEG, AVIF und verlustbehaftetes WebP verlieren etwas Qualität; HEIC wird nur normal bereinigt)") })));
  }

  function resultCell(f) {
    if (f.status === "busy") return h("td", { class: "cl-res dim", text: t("wird bereinigt …") });
    if (f.status === "wait") {
      return f.supported ? h("td", { class: "cl-res dim", text: "–" })
        : h("td", { class: "cl-res dim", text: t("Kommt später (noch nicht unterstützt)") });
    }
    const r = f.report;
    const [sym, cls, label] = STATUS[r.status] || STATUS.fehler;
    let text = t(label);
    if (r.status === "sauber" || r.status === "hinweise") {
      if (!removedFields(r) && !(r.removed || []).length) text += " · " + t("nichts gefunden");
    } else if (r.status === "uebersprungen") {
      text += (r.warnings || []).length ? " · " + t("bitte prüfen") : "";
    } else if (r.error) {
      text = `${t(label)}: ${r.error}`;
    }
    return h("td", { class: `cl-res ${cls}` }, h("span", { class: "st-sym", "aria-hidden": "true", text: sym }), " ", text);
  }

  // „10 Felder und 9 Teile entfernt“: Felder wie in der Vergleichstabelle, Dateiteile (EXIF-Block …) getrennt (TB1d3)
  function removedText(n, parts) {
    const fields = n === 1 ? t("1 Feld") : t("{n} Felder", { n: fmtNum(n) });
    const pieces = parts === 1 ? t("1 Teil") : t("{n} Teile", { n: fmtNum(parts) });
    return n && parts ? t("{a} und {b} entfernt", { a: fields, b: pieces })
      : n || parts ? t("{a} entfernt", { a: n ? fields : pieces }) : t("nichts gefunden");
  }

  // Zahl der Metadaten-Felder vorher/nachher; ohne Kopie (Fehler, nicht unterstützt, selbst eine Kopie) „–“
  function countCells(f) {
    const r = f.report && f.report.output ? f.report : null;
    const cell = (x) => h("td", { class: r ? "cl-num" : "cl-num dim", text: r ? fmtNum(Object.keys(x || {}).length) : "–" });
    return [cell(r && r.before), cell(r && r.after)];
  }

  function removedFields(r) {
    const after = r.after || {};
    return Object.keys(r.before || {}).filter((k) => !(k in after)).length;
  }

  function partList(items) {
    if (!items.length) return null;
    return h("div", { class: "cl-block" }, h("p", { class: "cl-block-title", text: t("Entfernte Teile der Datei") }),
      h("ul", { class: "cl-list" }, ...items.map((x) => h("li", { class: "cl-part", text: x }))));
  }

  function previewPair(f) {
    const p = f.previews;
    if (!p || p.loading) return null;
    if (!p.before && !p.after) {
      // HEIC: kein Dekoder ohne GPL (PLAN.md Abschnitt 17); ohne Hinweis wirkt das wie ein Fehler (TB1d3)
      return f.report.kind === "heic" ? h("p", { class: "cl-note", text: t("Keine Vorschau: HEIC-Bilder kann remmeta " +
        "nicht anzeigen. Die Bilddaten werden nicht verändert, nur die Metadaten entfernt.") }) : null;
    }
    // Bild anklicken: Großansicht mit Zoom (größere Fassung kommt aus Python nach)
    const r = f.report;
    const fig = (src, cap, which) => h("figure", { class: "cl-fig" },
      src ? h("button", { type: "button", class: "zoom", title: t("Groß anzeigen"), "aria-label": t("{was} groß anzeigen", { was: cap }),
        onclick: () => R.openImage(src, `${cap}: ${which === "after" ? r.output : r.source}`,
          async () => (await api()).clean_preview_large(r.source, r.output, which)) }, h("img", { src, alt: cap }))
        : h("span", { class: "cl-noimg", text: t("keine Vorschau") }),
      h("figcaption", { text: cap }));
    return h("div", { class: "cl-figs" }, fig(p.before, t("Vorher (Original)"), "before"), fig(p.after, t("Nachher (Kopie)"), "after"));
  }

  // Metadaten nebeneinander: Feld | Vorher | Nachher. Entfernt = in der Kopie nicht mehr vorhanden.
  function compareTable(r) {
    const before = r.before || {}, after = r.after || {};
    const keys = [...Object.keys(before), ...Object.keys(after).filter((k) => !(k in before))];
    if (!keys.length) return null;
    const residual = new Set(r.residual || []);
    const removed = keys.filter((k) => !(k in after)).length;
    const rows = keys.map((k) => {
      const key = h("span", { class: "cl-key", text: k });
      const b = k in before ? h("td", { class: "cl-val", text: before[k] }) : h("td", { class: "absent", text: t("fehlt") });
      const a = k in after ? h("td", { class: `cl-val ${k in before && before[k] !== after[k] ? "is-changed" : ""}`, text: after[k] })
        : h("td", { class: "cl-gone", text: t("entfernt") });
      // unerwartet übrig: als Text dazuschreiben (keine farbige Hervorhebung)
      return h("tr", { class: k in after ? "" : "is-gone" }, h("td", { class: "n" }, key,
        residual.has(k) ? h("span", { class: "cl-residual", text: t("unerwartet übrig, bitte prüfen") }) : null), b, a);
    });
    const kept = keys.length - removed;
    return h("div", { class: "cl-block" },
      h("p", { class: "cl-block-title", text: residual.size
        ? t("Metadaten vorher und nachher: {n} entfernt, {k} übrig, davon {u} unerwartet", { n: removed, k: kept, u: residual.size })
        : t("Metadaten vorher und nachher: {n} entfernt, {k} übrig", { n: removed, k: kept }) }),
      h("table", { class: "compare-table cl-compare" },
        h("colgroup", {}, h("col", { style: "width:30%" }), h("col"), h("col")),
        h("thead", {}, h("tr", {}, h("th", { text: t("Feld") }), h("th", { text: t("Vorher (Original)") }), h("th", { text: t("Nachher (Kopie)") }))),
        h("tbody", {}, ...rows)),
      h("p", { class: "cl-note", text: t("Ohne rein technische Angaben (Bildgröße, Codec …). Alles, auch Dateizeiten und " +
        "Dateiname, zeigt der ausführliche Vergleich.") }));
  }

  function detail(f) {
    const r = f.report;
    const parts = [];
    if (r.output) {
      loadPreviews(f);
      parts.push(h("p", { class: "cl-out" }, t("Kopie: "), h("span", { class: "cl-path", text: r.output, title: r.output })));
      parts.push(h("p", { class: "cl-actions" },
        h("button", { class: "btn", onclick: () => R.compareFiles(r.source, r.output), text: t("Ausführlich vergleichen") }),
        h("button", { class: "btn", onclick: () => reveal(r.output), text: t("Im Ordner zeigen") }),
        h("span", { class: "cl-note", text: t(" Original und Kopie nebeneinander in „Anzeigen“, mit allen Feldern") })));
    }
    for (const w of r.warnings || []) parts.push(h("p", { class: "cl-warn", text: w }));
    parts.push(previewPair(f));
    parts.push(partList(r.removed || []));
    parts.push(compareTable(r));
    if (!parts.some(Boolean)) parts.push(h("p", { class: "dim", text: t("Keine weiteren Angaben.") }));
    return h("tr", { class: "cl-detail" }, h("td", { colspan: "5" }, ...parts));
  }

  const rowCache = new WeakMap();  // Datei → {key, row}: unveränderte Zeilen wiederverwenden
  function row(f) {
    const key = [f.status, C.open.has(f.path), C.running || C.done, !!(f.previews && f.previews.before), f.label, f.report && f.report.status, document.documentElement.lang].join("|");
    const old = rowCache.get(f);
    if (old && old.key === key && old.report === f.report) return old.row;
      const can = f.status === "done";
      const isOpen = can && C.open.has(f.path);
      const name = can
        ? h("button", { class: "tr-expand cl-name", "data-fk": `zeile:${f.path}`, "aria-expanded": String(isOpen),
          onclick: () => { if (isOpen) C.open.delete(f.path); else C.open.add(f.path); render(); },
          text: `${isOpen ? "▾" : "▸"}\u00a0${f.name}`, title: f.path })
        : h("span", { class: "cl-name", text: f.name, title: f.path });
      const tr = h("tr", { class: `cl-row ${f.supported ? "" : "is-dis"}` },
        h("td", {}, h("div", { class: "cl-file" }, R.fileIcon(f.name, "", f.previews && f.previews.before),
          h("div", {}, name, f.rel && f.rel !== "." ? h("span", { class: "tr-note", text: f.rel }) : null))),
        h("td", { class: "dim", text: [f.label, f.size != null ? fmtSize(f.size) : ""].filter(Boolean).join(" · ") }),
        ...(C.running || C.done ? countCells(f) : []), resultCell(f));
    rowCache.set(f, { key, report: f.report, row: tr });
    return tr;
  }

  function table() {
    const rows = C.files.flatMap((f) => f.status === "done" && C.open.has(f.path) ? [row(f), detail(f)] : [row(f)]);
    return h("table", { class: "tr-table cl-table" },
      h("thead", {}, h("tr", {}, h("th", { text: t("Datei") }), h("th", { text: t("Typ") }),
        ...(C.running || C.done ? [h("th", { class: "cl-num", text: t("Vorher"), title: t("Metadaten-Felder im Original") }),
          h("th", { class: "cl-num", text: t("Nachher"), title: t("Metadaten-Felder in der Kopie") })] : []),
        h("th", { text: t("Ergebnis") }))),
      h("tbody", {}, ...rows));
  }

  function footer() {
    const n = C.files.filter((f) => f.supported).length;
    const later = C.files.length - n;
    if (C.running) {
      const k = C.files.filter((f) => f.status === "done").length;
      return h("div", { class: "tr-foot" }, h("p", { class: "tr-foot-text", text: C.stop ? t("Wird nach dieser Datei angehalten …")
        : t("Wird bereinigt … {k} von {n}", { k, n: C.files.length }) }),
        h("button", { class: "btn", disabled: C.stop, onclick: stopRun, text: t("Abbrechen") }));
    }
    return h("div", { class: "tr-foot" },
      h("p", { class: "tr-foot-text" }, n
        ? [n === 1 ? t("1 Datei wird als bereinigte Kopie gespeichert.") : t("{n} Dateien werden als bereinigte Kopie gespeichert.", { n }),
          later ? (later === 1 ? t("1 wird noch nicht unterstützt.") : t("{n} werden noch nicht unterstützt.", { n: later })) : "",
          t("Die Originale bleiben unverändert."), t("Schon Bereinigtes wird übersprungen, solange es unverändert ist.")].filter(Boolean).join(" ")
        : t("Keine der Dateien wird bisher unterstützt (Bilder: JPEG, PNG, WebP, GIF, HEIC, AVIF; Audio: MP3, AAC, WAV, FLAC, OGG/Opus, M4A; Video: MP4, MOV, M4V, MKV, WebM; Dokumente: PDF, Word, Excel, PowerPoint, OpenDocument, Text).")),
      h("button", { class: "btn btn-strong", disabled: !n, onclick: run, text: t("Bereinigen") }));
  }

  function resultBanner() {
    const reps = C.files.map((f) => f.report).filter(Boolean);
    const ok = reps.filter((r) => r.status === "sauber" || r.status === "hinweise").length;
    const hints = reps.filter((r) => r.status === "hinweise").length;
    const fail = reps.filter((r) => r.status === "fehler").length;
    const skipped = reps.filter((r) => r.status === "uebersprungen");
    const left = C.files.filter((f) => f.status !== "done").length;  // abgebrochen
    const total = reps.length - skipped.length + left;
    const check = skipped.filter((r) => (r.warnings || []).length).length;
    const done = reps.filter((r) => r.status === "sauber" || r.status === "hinweise");
    const fields = done.reduce((s, r) => s + removedFields(r), 0);
    const parts = done.reduce((s, r) => s + (r.removed || []).length, 0);
    const first = done.find((r) => r.output) || skipped.find((r) => r.output);
    const cls = fail ? "fail" : left || hints || check || ok < total ? "partial" : "ok";
    return h("div", { class: `tr-result cl-result ${cls}`, tabindex: "-1", role: "status" },
      h("p", { class: "tr-result-msg", text: !total ? t("Nichts zu tun: alles ist schon bereinigt und unverändert.")
        : total === 1 ? t("{k} von 1 Datei bereinigt", { k: ok }) : t("{k} von {n} Dateien bereinigt", { k: fmtNum(ok), n: fmtNum(total) }) }),
      total ? h("div", { class: "cl-bar", "aria-hidden": "true" }, h("span", { style: `width:${Math.round(100 * ok / total)}%` })) : null,
      ok ? h("p", { text: removedText(fields, parts) }) : null,
      left ? h("p", { text: left === 1 ? t("Abgebrochen: 1 Datei wurde nicht mehr bereinigt.")
        : t("Abgebrochen: {n} Dateien wurden nicht mehr bereinigt.", { n: fmtNum(left) }) }) : null,
      total && skipped.length ? h("p", { class: "tr-result-note", text: t("{n} übersprungen (schon bereinigt und unverändert).", { n: fmtNum(skipped.length) }) }) : null,
      check ? h("p", { class: "tr-result-note", text: t("{n} schon bereinigte mit Hinweisen: Zeile aufklappen und prüfen.", { n: fmtNum(check) }) }) : null,
      folderNote() ? h("p", { class: "tr-result-note", text: folderNote() }) : null,
      hints ? h("p", { class: "tr-result-note", text: t("{n} mit Hinweisen: bitte die aufgeklappten Zeilen ansehen.", { n: hints }) }) : null,
      fail ? h("p", { class: "tr-result-err", text: t("{n} mit Fehler; von diesen gibt es keine Kopie.", { n: fail }) }) : null,
      h("p", { class: "tr-result-note", text: t("Die Originale sind unverändert. Der Bericht enthält die entfernten Werte; " +
        "nur speichern, wenn du ihn behalten willst.") }),
      h("p", { class: "tr-result-actions" },
        h("button", { class: "btn btn-strong", onclick: () => reset(), text: t("Neue Dateien") }),
        first ? h("button", { class: "btn", onclick: () => reveal(first.output), text: t("Im Ordner zeigen") }) : null,
        h("button", { class: "btn", onclick: () => exportReport("txt"), text: t("Bericht speichern (Text)") }),
        h("button", { class: "btn", onclick: () => exportReport("json"), text: t("Bericht speichern (JSON)") })));
  }

  function render() {
    const el = root();
    if (!el || el.hidden) return;
    const keepScroll = el.scrollTop;
    // Zeilen mit Hinweis oder Fehler nach dem Durchlauf gleich aufgeklappt zeigen
    if (C.done) for (const f of C.files) {
      if (f.report && !f.opened && (f.report.status === "hinweise" || f.report.status === "fehler")) { C.open.add(f.path); f.opened = true; }
    }
    const parts = [
      h("header", { class: "tr-head" },
        h("h1", { class: "tr-title", tabindex: "-1", "data-entry": "", text: t("Metadaten entfernen") }),
        h("p", { class: "tr-lead", text: t("remmeta legt von jeder Datei eine bereinigte Kopie an: ohne Autor, Ort, Gerät, " +
          "Zeiten und Bearbeitungsspuren. Das Original wird nur gelesen und bleibt unverändert.") })),
      dropZone(),
    ];
    if (C.loading) parts.push(h("p", { class: "tr-busy", text: t("Dateien werden geprüft …") }));
    const list = [];
    if (C.files.length) {
      if (!C.done) parts.push(options());
      list.push(table());
      if (!C.done) list.push(footer());
    }
    list.push(h("p", { class: "tr-empty-note", text: t("Entfernt Metadaten, nicht den Inhalt (Text im Bild, Gesichter, Stimmen).") }));
    R.redraw(el, R.frame(parts, C.files.length && C.done ? resultBanner() : null, list));
    el.scrollTop = keepScroll;
  }

  // Sprache gewechselt: Typen und Berichte (Python) in der neuen Sprache holen
  async function relabel() {
    if (C.files.length) {
      const res = await (await api()).clean_translated(C.files.map((f) => f.path));
      const reports = new Map(JSON.parse(res.reports).map((r) => [r.source, r]));
      for (const f of C.files) {
        f.label = res.labels[f.path] || f.label;
        if (f.report && reports.has(f.report.source)) f.report = reports.get(f.report.source);
      }
    }
    render();
  }

  window.remmetaClean = { show: render, drop: add, relabel, pick: () => { if (!C.running && !C.loading) pick("files"); }, _state: C };

  // ---------- Selbsttest (`remmeta app --selbsttest-bereinigen DATEI …`) ----------
  if (window.__REMMETA_SELFTEST__ === "bereinigen" && Array.isArray(window.__REMMETA_START__)) {
    (async () => {
      const result = {};
      try {
        R.setMode("bereinigen");
        await add(window.__REMMETA_START__);
        result.listed = C.files.length;
        await run();
        result.statuses = C.files.map((f) => f.report && f.report.status);
        result.outputs = C.files.map((f) => f.report && f.report.output);
        result.banner = !!$(".cl-result");
        result.detail = document.querySelectorAll(".cl-name").length;
        // M6b: erste Zeile aufklappen → Tabelle vorher/nachher, Vorschaubilder, ausführlicher Vergleich
        const until = async (cond, ms = 60000) => {
          for (const t0 = Date.now(); !cond(); ) {
            if (Date.now() - t0 > ms) return false;
            await new Promise((r) => setTimeout(r, 50));
          }
          return true;
        };
        const first = C.files[0];
        const name = $("button.cl-name", root());
        name.focus();
        name.click();
        if (!C.open.has(first.path)) $("button.cl-name", root()).click();
        result.focusKept = document.activeElement === $("button.cl-name", root());  // D4: Fokus überlebt das Neuzeichnen
        result.compareRows = document.querySelectorAll(".cl-compare tbody tr").length;
        result.gone = document.querySelectorAll(".cl-compare .cl-gone").length;
        result.figs = (await until(() => document.querySelectorAll(".cl-fig img").length === 2, 20000)) ? 2 : 0;
        const btn = [...document.querySelectorAll("#clean .cl-actions .btn")].find((b) => b.textContent === t("Ausführlich vergleichen"));
        btn.click();
        result.viewerCompare = await until(() => !!document.querySelector("#view .compare-table"));
        result.ok = result.banner && result.statuses.length > 0 && result.statuses.every((s) => s === "sauber")
          && result.compareRows > 0 && result.gone > 0 && result.focusKept && result.figs === 2 && result.viewerCompare;
      } catch (e) {
        result.ok = false;
        result.error = String(e);
      }
      (await api()).selftest_done(result);
    })();
  }
})();
