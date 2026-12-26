// remmeta – Bereich „Übertragen“ (PLAN-UEBERTRAGEN.md Abschnitt 4). Metadaten von einer Quelle in ein Ziel
// schreiben. Werte aus Dateien nur als Text einsetzen (textContent über h()), nie als HTML.
(() => {
  "use strict";
  const R = window.remmeta;
  const { h, api, toast, fmtSize, copyText, explainError, t, locale } = R;
  const $ = (sel, root = document) => root.querySelector(sel);

  const T = {
    source: null,     // {path, name, folder, label, size}
    target: null,
    plan: null,       // Antwort von transfer_plan
    result: null,     // Ergebnis von transfer_apply
    busy: "",         // Text während des Lesens/Schreibens
    writing: false,   // transfer_apply läuft: Quelle und Ziel stehen fest
    preset: "datum",  // gemerkte Schnellauswahl
    clearEmpty: false, // „Auch leere Felder im Ziel löschen“ (bleibt für das nächste Paar)
    custom: null,     // gemerkte eigene Auswahl: {keys: Set, off: Map(key → Set(targets))}
    open: new Set(),  // aufgeklappte Zeilen
    showRest: false,
    showDis: false,   // „Nicht übertragbar“ aufgeklappt
    error: "",        // bleibende Fehlermeldung (Datei nicht verwendbar)
    applyError: "",   // Übertragen ist mit einer Ausnahme abgebrochen
    backup: false,    // wurde beim letzten Übertragen gesichert?
  };
  const root = () => $("#transfer");
  // Reiter: von Datei zu Datei (eine Quelle, ein oder viele Ziele), Datum/Ort ändern, Google-Fotos-Export (viele.js)
  let tab = "datei";
  const B = () => window.remmetaBatch;
  const many = () => B()._state.viele.files.length > 0;
  // Während geschrieben wird, bleiben Quelle und Ziel, wie sie sind (sonst zeigt das Ergebnis die falsche Datei)
  const locked = () => T.writing || B().busy();

  async function setTargets(paths) {
    if (locked()) return;
    const list = paths.filter((p) => !T.source || p !== T.source.path);
    if (list.length === 1 && !many()) { await setFile("target", list[0]); return; }
    T.target = null; T.plan = null; T.result = null; T.applyError = "";
    T.custom = null;
    syncMany();
    await B().add("viele", list);
  }
  function syncMany() {
    Object.assign(B()._state.viele.params, { source: T.source ? T.source.path : "", preset: T.preset, clear_empty: T.clearEmpty });
  }

  // ---------- Dateien festlegen ----------
  async function setFile(zone, path) {
    const a = await api();
    const info = await a.transfer_info(path);
    if (locked()) return;
    if (info.error) { T.error = info.error; render(); return; }
    T.error = "";
    T.applyError = "";
    if (T.result) resetPair(false);
    T[zone] = info;
    T.plan = null;
    if (zone === "source" && many()) {
      syncMany();
      render();
      await B().refresh("viele");
      return;
    }
    render();
    if (T.source && T.target) await loadPlan();
  }

  function zoneAt(x, y) {
    if (x === null || y === null || x === undefined) return null;
    const el = document.elementFromPoint(x, y);
    const z = el && el.closest && el.closest("[data-zone]");
    return z ? z.dataset.zone : null;
  }

  async function drop(paths, x, y) {
    if (!paths || !paths.length || locked()) return;
    if (tab !== "datei") { await B().add(tab, paths); return; }
    if (T.source && !T.result && (paths.length > 1 || many())) {
      if (paths.length === 1 && zoneAt(x, y) === "source") await setFile("source", paths[0]);
      else await setTargets(paths);
      return;
    }
    if (paths.length > 2) { toast(t("Bitte zuerst die Quelle hineinziehen, danach die Ziele.")); return; }
    if (paths.length === 2) {
      if (T.result) resetPair(false);
      const order = await (await api()).transfer_order(paths);
      if (locked()) return;
      T.source = null; T.target = null;
      await setFile("source", order[0]);
      await setFile("target", order[1]);
      toast(t("Die ältere Datei ist als Quelle eingesetzt. Falls falsch: Tauschen."));
      return;
    }
    let zone = zoneAt(x, y);
    if (!zone) zone = !T.source || T.result ? "source" : "target";
    await setFile(zone, paths[0]);
  }

  async function pickInto(zone) {
    if (zone === "target") {  // ein Ziel oder mehrere
      const res = await (await api()).pick_files();
      if (res && res.files && res.files.length) await setTargets(res.files);
      return;
    }
    const p = await (await api()).pick_one();
    if (p) await setFile(zone, p);
  }

  function clearZone(zone) {
    if (locked()) return;
    if (many()) {
      if (zone === "target") { B().reset("viele"); return; }
      B().reset("viele", false);
    }
    T[zone] = null;
    T.plan = null;
    T.result = null;
    T.error = "";
    T.applyError = "";
    render();
  }

  async function swap() {
    if (locked()) return;
    [T.source, T.target] = [T.target, T.source];
    T.plan = null;
    T.result = null;
    T.applyError = "";
    render();
    if (T.source && T.target) await loadPlan();
  }

  function resetPair(doRender = true) {
    T.source = null; T.target = null; T.plan = null; T.result = null; T.open.clear();
    T.error = ""; T.applyError = "";
    if (doRender) render();
  }

  // ---------- Feldliste ----------
  let planRun = 0;
  async function loadPlan() {
    const run = ++planRun, { source, target } = T;
    T.busy = t("Dateien werden gelesen …");
    R.say(T.busy);
    render();
    let res;
    try {
      res = JSON.parse(await (await api()).transfer_plan(source.path, target.path, T.preset, "quelle", T.clearEmpty));
    } catch (e) { res = { error: String(e) }; }
    if (run !== planRun) return;  // inzwischen läuft eine neuere Anfrage
    T.busy = "";
    const same = (a, b) => a && a.path === b.path;
    if (!same(T.source, source) || !same(T.target, target)) { render(); return; }  // Datei inzwischen entfernt oder gewechselt
    T.plan = res;
    if (!res.error) {
      if (T.custom) applyCustom(); else applyPreset(T.preset);
    }
    render();
  }

  const usable = (r) => r.available && r.writable;
  const rows = () => (T.plan && T.plan.rows) || [];

  function applyPreset(p) {
    T.preset = p;
    T.custom = null;
    const groups = new Set((T.plan.presets || {})[p] || []);
    for (const r of rows()) {
      r.selected = usable(r) && groups.has(r.group);
      for (const a of r.actions) a.selected = r.selected;
    }
  }

  function applyCustom() {
    for (const r of rows()) {
      r.selected = usable(r) && T.custom.keys.has(r.key);
      const off = T.custom.off.get(r.key) || new Set();
      for (const a of r.actions) a.selected = r.selected && !off.has(a.target);
    }
  }

  function rememberCustom() {
    const keys = new Set(), off = new Map();
    for (const r of rows()) {
      if (r.selected) keys.add(r.key);
      const o = r.actions.filter((a) => !a.selected).map((a) => a.target);
      if (o.length && r.selected) off.set(r.key, new Set(o));
    }
    T.custom = { keys, off };
  }

  function toggleRow(r, on) {
    r.selected = on;
    for (const a of r.actions) a.selected = on;
    rememberCustom();
    render();
  }

  function toggleAction(r, a, on) {
    a.selected = on;
    r.selected = r.actions.some((x) => x.selected);
    rememberCustom();
    render();
  }

  async function setFsMode(r, m) {
    const upd = await (await api()).transfer_fs_mode(r.key, m);
    if (upd && !upd.error) Object.assign(r, { source_text: upd.source_text, fs_mode: upd.fs_mode, fs_suggest: upd.fs_suggest });
    render();
  }

  const selectedRows = () => rows().filter((r) => r.selected && usable(r));

  // ---------- Übertragen ----------
  async function doTransfer() {
    const sel = {};
    for (const r of rows()) {
      sel[r.key] = { selected: !!r.selected, off: r.actions.filter((a) => !a.selected).map((a) => a.target) };
    }
    T.busy = t("Wird übertragen … Große Videos werden dabei einmal vollständig umkopiert.");
    T.writing = true;
    T.backup = R.wantsBackup();  // gilt für diesen Vorgang, auch wenn die Einstellung währenddessen wechselt
    R.say(T.busy);
    render();
    let res;
    const stop = R.trackProgress("uebertragen");
    try { res = JSON.parse(await (await api()).transfer_apply({ rows: sel, backup: T.backup })); } catch (e) { res = { error: String(e) }; } finally { stop(); }
    T.busy = "";
    T.writing = false;
    // Abbruch mit Ausnahme: bleibende Meldung an der Stelle des Ergebnisses (das Ziel wird direkt verändert)
    T.applyError = res.error && !res.result ? res.error : "";
    if (!T.applyError) {
      T.plan = Object.assign(T.plan, { rows: res.rows, hints: res.hints });
      T.result = res.result;
      // im Verlauf vermerken: Ziel verändert, Quelle nur gelesen
      if (T.result && (T.result.exit === 0 || T.result.exit === 1) && T.source && T.target) {
        R.noteAction(T.source.path, "Quelle für Übertragen");
        R.noteAction(T.target.path, T.result.exit === 0 ? "Daten übertragen" : "Daten teilweise übertragen", true);
      }
    }
    render();
    const banner = $(".tr-result", root());
    if (banner) banner.focus();
  }

  // Ziel neu einlesen (es kann sich verändert haben), Auswahl beibehalten, dann noch einmal schreiben
  async function retryTransfer() {
    T.applyError = "";
    await loadPlan();
    if (T.plan && !T.plan.error) await doTransfer();
  }

  // Die alten Werte des Ziels stehen nur in der Tabelle: zum Aufbewahren als Text kopieren oder speichern
  const resultRows = () => selectedRows().map((r) => [r.label, r.target_before || "–",
    r.status === "ok" ? (r.target_text || r.source_text || t("übernommen")) : (r.result || r.status || "")]);
  function copyBefore() {
    copyText([t("remmeta – Übertragen in {name} ({zeit})", { name: T.target ? T.target.name : "?", zeit: new Date().toLocaleString(locale()) }),
      [t("Feld"), t("Ziel vorher"), t("Ergebnis")].join("\t"), ...resultRows().map((r) => r.join("\t"))].join("\n"));
  }
  // Aufbau: ui/reports.py
  function resultTable() {
    const r = T.result, list = (key, name, xs) => (xs || []).map((x) => [key, name, x]);
    return { name: t("übertragen"), title: t("Übertragen"),
      info: [["quelle", t("Quelle"), T.source ? T.source.path : "?"], ["ziel", t("Ziel"), T.target ? T.target.path : "?"],
        ["ergebnis", t("Ergebnis"), r.message], ...list("fehler", t("Fehler"), r.errors),
        ...(r.backup ? [["sicherung", t("Sicherung"), r.backup]] : []),
        ...list("warnungen", "ExifTool", r.warnings), ...list("hinweise", t("Hinweis"), r.notes)],
      columns: [["feld", t("Feld")], ["vorher", t("Ziel vorher")], ["ergebnis", t("Ergebnis")]], rows: resultRows() };
  }

  // Python-Ausnahmen („TypeError: …“) verständlich machen; eigene Meldungen bleiben, wie sie sind
  function problem(msg, cls = "tr-error") {
    const raw = String(msg || "");
    if (!/^\w+(Error|Exception): /.test(raw)) return h("p", { class: cls, role: "alert", text: raw });
    const e = explainError(raw);
    return h("div", { class: cls, role: "alert" }, h("p", { text: `${e.title}. ${e.hint}` }),
      h("p", { class: "problem-raw", text: t("Technische Meldung: {raw}", { raw }) }));
  }

  // Ziel frisch einlesen: es steht nach dem Übertragen schon im Verlauf (addPaths würde nur „schon in der Liste“
  // melden und die Datei nicht öffnen) und kann seit einer früheren Untersuchung verändert sein
  function openInViewer() {
    const p = T.target && T.target.path;
    if (!p) return;
    R.openPath(p, true);
  }

  // ---------- Darstellung ----------
  function fmtDuration(s) {
    const n = Number(s);
    if (!isFinite(n) || n <= 0) return "";
    const total = Math.round(n), m = Math.floor(total / 60), sec = total % 60;
    return m >= 60 ? `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}:${String(sec).padStart(2, "0")} h`
      : `${m}:${String(sec).padStart(2, "0")} min`;
  }

  function manyZone() {
    const s = B()._state.viele, n = s.files.length;
    return h("div", { class: "zone has-file zone-target", "data-zone": "target" },
      h("p", { class: "zone-title" }, h("strong", { text: t("Ziele") }), " ",
        h("span", {}, t("bekommen die Daten, "), h("span", { class: "zone-alter", text: t("werden direkt verändert") }))),
      h("p", { class: "zone-name", text: n === 1 ? t("1 Datei") : t("{n} Dateien", { n: R.fmtNum(n) }) }),
      s.running || s.done ? null : h("p", { class: "zone-actions" },
        h("button", { class: "link", onclick: () => pickInto("target"), text: t("Weitere Dateien") }),
        h("button", { class: "link", onclick: () => clearZone("target"), text: t("Entfernen") })));
  }

  function zone(kind) {
    if (kind === "target" && many()) return manyZone();
    const f = T[kind];
    const side = T.plan && T.plan[kind];
    const isSource = kind === "source";
    const title = isSource ? t("Quelle") : t("Ziel");
    const sub = isSource ? h("span", { text: t("Original, wird nur gelesen") })
      : h("span", {}, t("bekommt die Daten, "), h("span", { class: "zone-alter", text: t("wird direkt verändert") }));
    const body = f
      ? [
        h("p", { class: "zone-name", text: f.name, title: f.path }),
        h("p", { class: "zone-folder", text: f.folder, title: f.folder }),
        h("p", { class: "zone-meta", text: [f.label, f.size != null ? fmtSize(f.size) : "",
          side ? fmtDuration(side.duration) : "", side ? side.dims : ""].filter(Boolean).join(" · ") }),
        side && side.error ? h("p", { class: "zone-warn", text: t("Nicht vollständig lesbar: {why}", { why: side.error }) }) : null,
        !isSource && side && !side.writable
          ? h("p", { class: "zone-warn", text: t("Dieser Dateityp kann keine Metadaten speichern; nur die Dateidaten gehen.") })
          : null,
        h("p", { class: "zone-actions" },
          h("button", { class: "link", disabled: locked(), onclick: () => pickInto(kind), text: t("Andere wählen") }),
          h("button", { class: "link", disabled: locked(), onclick: () => clearZone(kind), text: t("Entfernen") })),
      ]
      : [
        h("p", { class: "zone-empty", text: isSource ? t("Datei hierher ziehen") : t("Eine oder mehrere Dateien hierher ziehen") }),
        h("p", { class: "zone-actions" }, h("button", { class: "btn", disabled: locked(), onclick: () => pickInto(kind), text: isSource ? t("Datei wählen") : t("Dateien wählen") })),
      ];
    return h("div", { class: `zone ${f ? "has-file" : ""} zone-${kind}`, "data-zone": kind },
      h("p", { class: "zone-title" }, h("strong", { text: title }), " ", sub),
      ...body);
  }

  function presetBar() {
    const labels = T.plan.preset_labels || {};
    return h("div", { class: "tr-presets", role: "group", "aria-label": t("Schnellauswahl") },
      h("span", { class: "tr-presets-label", text: t("Schnellauswahl") }),
      h("div", { class: "seg" },
        ...Object.keys(labels).map((p) => h("button", { "data-fk": `wahl:${p}`,
          class: `seg-btn ${!T.custom && T.preset === p ? "is-on" : ""}`, "aria-pressed": String(!T.custom && T.preset === p),
          onclick: () => { applyPreset(p); render(); }, text: labels[p],
        })),
        T.custom ? h("span", { class: "seg-btn is-on is-static", text: t("Eigene") }) : null),
      h("label", { class: "check tr-clear" },
        h("input", { type: "checkbox", checked: T.clearEmpty, disabled: !!T.busy,
          onchange: (e) => { T.clearEmpty = e.target.checked; loadPlan(); } }),
        t("Auch leere Felder im Ziel löschen")),
      h("span", { class: "tr-presets-note", text: t("Einzelne Felder lassen sich unten an- und abwählen; die Auswahl bleibt für das nächste Paar. " +
        "„Auch leere Felder löschen“: Hat die Quelle z. B. keinen Ort, wird ein alter Ort im Ziel entfernt.") }));
  }

  const labels = () => [["datum", t("Nur Datum")], ["datum-ort", t("Datum + Ort")], ["ort", t("Nur Ort")], ["alles", t("Alles Übertragbare")]];
  function manyPresets() {
    const s = B()._state.viele, dis = s.running;
    const set = (key, v) => { T[key] = v; syncMany(); render(); B().refresh("viele"); };
    return h("div", { class: "tr-presets", role: "group", "aria-label": t("Schnellauswahl") },
      h("span", { class: "tr-presets-label", text: t("Schnellauswahl") }),
      h("div", { class: "seg" }, ...labels().map(([p, l]) => h("button", { "data-fk": `wahl:${p}`, class: `seg-btn ${T.preset === p ? "is-on" : ""}`,
        "aria-pressed": String(T.preset === p), disabled: dis, onclick: () => set("preset", p), text: l }))),
      h("label", { class: "check tr-clear" }, h("input", { type: "checkbox", checked: T.clearEmpty, disabled: dis,
        onchange: (e) => set("clearEmpty", e.target.checked) }), t("Auch leere Felder im Ziel löschen")));
  }

  function tabs() {
    const list = [["datei", t("Von Datei zu Datei")], ["aendern", t("Datum und Ort ändern")], ["google", t("Google-Fotos-Export")]];
    return h("div", { class: "seg tr-tabs", role: "group", "aria-label": t("Art") }, ...list.map(([k, l]) => h("button", { "data-fk": `reiter:${k}`,
      class: `seg-btn ${tab === k ? "is-on" : ""}`, "aria-pressed": String(tab === k), disabled: B().busy() && tab !== k,
      onclick: () => { tab = k; render(); }, text: l })));
  }
  const head = () => ({
    datei: [t("Metadaten übertragen"), t("Aufnahmedatum, Ort, Gerät und Dateidaten von einem Original auf andere Dateien kopieren, z. B. auf die mit " +
      "HandBrake verkleinerte Fassung eines Videos. Namen und Ordner dürfen verschieden sein.")],
    aendern: [t("Datum und Ort ändern"), t("Aufnahmedatum verschieben oder festlegen und den Ort setzen, für ein Foto oder Video oder für viele auf einmal.")],
    google: [t("Google-Fotos-Export"), t("Beim Export aus Google Fotos (Takeout) stehen Datum, Ort und Beschreibung oft nur in JSON-Dateien neben den Fotos. " +
      "remmeta trägt sie wieder in die Fotos und Videos ein. Namen von Personen werden nicht übernommen.")],
  })[tab];

  function cellValue(text) {  // Gestalt G: keine Hervorhebung heikler Werte
    if (!text) return h("span", { class: "dim", text: "–" });
    return document.createTextNode(text);
  }

  function statusCell(r) {
    const sym = { ok: "✓", partial: "◐", fail: "✗" }[r.status] || "";
    const cls = { ok: "st-ok", partial: "st-partial", fail: "st-fail" }[r.status] || "";
    let text = r.result || "";
    if (r.status === "ok") text = r.fs_which ? (r.target_text || t("übernommen")) : t("übernommen");
    return h("td", { class: `tr-after ${cls}` }, sym ? h("span", { class: "st-sym", text: sym, "aria-hidden": "true" }) : null,
      h("span", { text: (sym ? " " : "") + text }));
  }

  function afterCell(r) {
    if (!usable(r)) return h("td", { class: "tr-after dim", text: r.reason || "" });
    if (!r.selected) return h("td", { class: "tr-after dim", text: r.target_before ? t("bleibt") : "–" });
    if (r.clears) return h("td", { class: "tr-after will", text: t("wird gelöscht") });
    return h("td", { class: "tr-after will" }, cellValue(r.source_text, r.risk, true));
  }

  function fieldRow(r) {
    const done = !!T.result;
    const can = usable(r) && !done;
    const id = `tr-${r.key.replace(/[^a-z0-9]/gi, "_")}`;
    const multi = r.actions.length > 1 && usable(r);
    const isOpen = T.open.has(r.key);
    const label = h("td", { class: "tr-label" },
      h("label", { for: id, text: r.label }),
      multi ? h("button", {
        class: "tr-expand", "data-fk": `auf:${r.key}`, "aria-expanded": String(isOpen), title: t("Einzelne Einträge zeigen"),
        onclick: () => { if (isOpen) T.open.delete(r.key); else T.open.add(r.key); render(); },
        text: `${isOpen ? "▾" : "▸"} ${r.actions.filter((a) => a.selected).length}/${r.actions.length} ${t("Einträge")}`,
      }) : null,
      r.fs_which && usable(r) && T.plan.create && !done
        ? h("select", { class: "tr-fsmode", "data-fk": `modus:${r.key}`, "aria-label": t("{feld}: Herkunft", { feld: r.label }), onchange: (e) => setFsMode(r, e.target.value) },
          h("option", { value: "quelle", selected: r.fs_mode !== "aufnahme", text: t("aus der Quelle") }),
          h("option", { value: "aufnahme", selected: r.fs_mode === "aufnahme", text: t("= Aufnahmedatum") }))
        : null,
      r.fs_suggest && !done ? h("span", { class: "tr-suggest", text: r.fs_suggest }) : null,
      r.note && !r.fs_which ? h("span", { class: "tr-note", text: r.note }) : null);
    const tr = h("tr", { class: `tr-row ${usable(r) ? "" : "is-dis"} ${r.selected ? "is-on" : ""}` },
      h("td", { class: "tr-check" }, h("input", {
        type: "checkbox", id, checked: !!r.selected && usable(r), disabled: !can,
        onchange: (e) => toggleRow(r, e.target.checked),
      })),
      label,
      h("td", { class: "tr-src" }, cellValue(r.source_text, r.risk, r.selected)),
      h("td", { class: "tr-now" }, cellValue(r.target_before, "", false)),
      done && r.selected && usable(r) ? statusCell(r) : afterCell(r));
    const out = [tr];
    if (multi && isOpen) {
      for (const a of r.actions) {
        out.push(h("tr", { class: `tr-sub ${a.selected ? "is-on" : ""}` },
          h("td", { class: "tr-check" }, h("input", {
            type: "checkbox", "data-fk": `teil:${r.key}:${a.target}`, checked: !!a.selected, disabled: !can, "aria-label": a.target,
            onchange: (e) => toggleAction(r, a, e.target.checked),
          })),
          h("td", { class: "tr-label" }, h("code", { text: a.target }),
            a.source_key && a.source_key !== a.target ? h("span", { class: "tr-note", text: t("aus {feld}", { feld: a.source_key }) }) : null),
          h("td", { class: "tr-src", text: a.value && a.conv !== "copy" ? a.value : (a.source_text || "") }),
          h("td", { class: "tr-now", text: a.target_text || "" }),
          done && a.status ? h("td", { class: `tr-after ${a.status === "ok" ? "st-ok" : "st-fail"}`,
            text: a.status === "ok" ? "✓" : `✗ ${a.reason || ""}` }) : h("td", { class: "tr-after" })));
      }
    }
    return out;
  }

  function table() {
    // Nicht übertragbare Zeilen stehen gesammelt unten statt ausgegraut zwischen den anderen
    const main = rows().filter((r) => r.group !== "weitere" && usable(r));
    const dis = rows().filter((r) => r.group !== "weitere" && !usable(r));
    const rest = rows().filter((r) => r.group === "weitere");
    const restOn = rest.filter((r) => r.selected).length;
    const head = h("thead", {}, h("tr", {},
      h("th", { class: "tr-check" }, h("span", { class: "sr", text: t("Übertragen") })),
      h("th", { text: t("Feld") }), h("th", { text: t("Quelle") }), h("th", { text: T.result ? t("Ziel vorher") : t("Ziel jetzt") }),
      h("th", { text: T.result ? t("Ergebnis") : t("Ziel danach") })));
    const body = h("tbody", {}, ...main.flatMap(fieldRow));
    if (rest.length) {
      body.append(h("tr", { class: "tr-restbar" }, h("td", { colspan: "5" }, h("button", {
        class: "tr-expand", "data-fk": "weitere", "aria-expanded": String(T.showRest), onclick: () => { T.showRest = !T.showRest; render(); },
        text: `${T.showRest ? "▾" : "▸"} ${t("Weitere Felder ({n}, davon {k} gewählt) – nur bei „Alles Übertragbare“ vorausgewählt", { n: rest.length, k: restOn })}`,
      }))));
      if (T.showRest) for (const r of rest) body.append(...fieldRow(r));
    }
    if (dis.length) {
      body.append(h("tr", { class: "tr-restbar" }, h("td", { colspan: "5" }, h("button", {
        class: "tr-expand", "data-fk": "nicht", "aria-expanded": String(T.showDis), onclick: () => { T.showDis = !T.showDis; render(); },
        text: `${T.showDis ? "▾" : "▸"} ${t("Nicht übertragbar ({n}) – fehlt in der Quelle oder kann im Ziel nicht gespeichert werden", { n: dis.length })}`,
      }))));
      if (T.showDis) for (const r of dis) body.append(...fieldRow(r));
    }
    return h("table", { class: "tr-table" }, head, body);
  }

  // „A, B und C“
  function markedList(labels) {
    const out = [];
    labels.forEach((l, i) => {
      if (i) out.push(i === labels.length - 1 ? t(" und ") : ", ");
      out.push(l);
    });
    return out;
  }

  function footer() {
    const sel = selectedRows();
    const n = sel.length;
    const name = T.target ? T.target.name : "";
    const risky = sel.filter((r) => r.risk === "warn" && !r.clears).map((r) => r.label);
    const cleared = sel.filter((r) => r.clears).length;
    return h("div", { class: "tr-foot" }, h("div", {},
      h("p", { class: "tr-foot-text" }, n
        ? [n === 1 ? t("1 Feld wird geschrieben in ") : t("{n} Felder werden geschrieben in ", { n }), h("strong", { text: name }),
          ...(cleared ? [cleared === 1 ? t(" (eines davon wird dort gelöscht)") : t(" ({n} davon werden dort gelöscht)", { n: cleared })] : []),
          ...(risky.length ? [t(", darunter "), ...markedList(risky), t(". Wer die Datei später bekommt, kann das sehen")] : []),
          t(". Die Datei wird direkt verändert.")]
        : t("Nichts ausgewählt.")), T.writing ? null : B().backupLine(T.target ? T.target.size : 0, true)),
      h("button", { class: "btn btn-strong", disabled: !n || !!T.busy, onclick: doTransfer, text: t("Übertragen") }));
  }

  function resultBanner() {
    const r = T.result;
    const cls = r.exit === 0 ? "ok" : r.exit === 1 ? "partial" : "fail";
    return h("div", { class: `tr-result ${cls}`, tabindex: "-1", role: "status" },
      h("p", { class: "tr-result-msg", text: r.message }),
      ...(r.errors || []).map((e) => h("p", { class: "tr-result-err", text: e })),
      ...(r.warnings || []).map((w) => h("p", { class: "tr-result-note", text: "ExifTool: " + w })),
      ...(r.notes || []).map((n) => h("p", { class: "tr-result-note", text: n })),
      r.backup ? h("p", { title: r.backup, text: t("Eine Sicherung liegt neben der Datei: {name}", { name: B().baseName(r.backup) }) })
        : h("p", { class: "tr-result-note", text: t("Die Spalte „Ziel vorher“ ist die einzige Aufzeichnung der überschriebenen " +
        "Werte. „Nächstes Paar“ verwirft sie; zum Aufbewahren vorher kopieren oder speichern.") }),
      h("p", { class: "tr-result-actions" },
        h("button", { class: "btn btn-strong", onclick: () => resetPair(), text: t("Nächstes Paar") }),
        r.backup ? h("button", { class: "btn", onclick: () => B().reveal(r.backup), text: t("Sicherung im Ordner zeigen") }) : null,
        h("button", { class: "btn", onclick: copyBefore, text: t("Vorher-Werte kopieren") }),
        h("button", { class: "btn", onclick: openInViewer, text: t("Ziel in „Anzeigen“ öffnen") }),
        R.saveAs(async (kind) => (await api()).transfer_export(kind, resultTable()))));
  }

  function applyErrorBox() {
    const e = explainError(T.applyError);
    return h("div", { class: "tr-result fail", tabindex: "-1", role: "alert" },
      h("p", { class: "tr-result-msg", text: t("Übertragen abgebrochen") }),
      h("p", { text: `${e.title}. ${e.hint}` }),
      h("p", { class: "tr-result-note", text: t("Das Ziel kann schon teilweise verändert sein. Zum Prüfen das Ziel in " +
        "„Anzeigen“ öffnen; „Erneut versuchen“ liest es vorher neu ein.") }),
      T.backup ? h("p", { class: "tr-result-note", text: t("Wurde schon eine Sicherung angelegt, liegt sie neben dem Ziel, erkennbar an „_remmeta-backup“ im Namen.") }) : null,
      h("p", { class: "tr-result-actions" },
        h("button", { class: "btn btn-strong", onclick: retryTransfer, text: t("Erneut versuchen") }),
        h("button", { class: "btn", onclick: openInViewer, text: t("Ziel in „Anzeigen“ öffnen") })),
      h("p", { class: "problem-raw", text: t("Technische Meldung: {raw}", { raw: e.raw }) }));
  }

  function render() {
    const el = root();
    if (!el || el.hidden) return;
    const keepScroll = el.scrollTop;
    const parts = [
      h("header", { class: "tr-head" },
        h("h1", { class: "tr-title", tabindex: "-1", "data-entry": "", text: head()[0] }),
        h("p", { class: "tr-lead", text: head()[1] })),
      tabs(),
    ];
    if (tab !== "datei") {
      const v = B().view(tab);
      R.redraw(el, R.frame([...parts, ...v.top], v.result, v.list));
      el.scrollTop = keepScroll;
      return;
    }
    parts.push(
      h("div", { class: "tr-pair" }, zone("source"),
        h("button", { class: "tr-swap btn", onclick: swap, disabled: !(T.source || T.target) || !!T.busy || many(),
          title: t("Quelle und Ziel tauschen"), "aria-label": t("Quelle und Ziel tauschen"), text: "⇄" }),
        zone("target")));
    if (T.error) parts.push(problem(T.error));
    if (T.busy) parts.push(h("p", { class: "tr-busy" }, T.busy, T.writing ? R.progressMark("uebertragen") : null));
    if (many()) {
      if (!T.source) parts.push(h("p", { class: "tr-hint", text: t("Jetzt noch die Quelle wählen.") }));
      else if (!B()._state.viele.done) parts.push(manyPresets());
      const v = B().view("viele");
      R.redraw(el, R.frame([...parts, ...v.top], v.result, v.list));
      el.scrollTop = keepScroll;
      return;
    }
    let result = null;
    const list = [];
    if (T.plan && T.plan.error) parts.push(problem(T.plan.error));
    if (T.plan && !T.plan.error) {
      for (const hint of T.plan.hints || []) parts.push(h("p", { class: "tr-hint", text: hint }));
      if (T.result) result = resultBanner();
      else if (T.applyError) result = applyErrorBox();
      else parts.push(presetBar());
      list.push(table());
      if (!result) list.push(footer());
    } else if (!T.busy && !(T.source && T.target)) {
      parts.push(h("p", { class: "tr-empty-note", text: t("Tipp: Zwei Dateien auf einmal hineinziehen – die ältere wird Quelle.") }));
    }
    R.redraw(el, R.frame(parts, result, list));
    el.scrollTop = keepScroll;
  }

  // Hervorhebung des Feldes unter dem Mauszeiger beim Hineinziehen
  function markZone(e) {
    if (R.mode() !== "uebertragen") return;
    const z = e.target && e.target.closest && e.target.closest("[data-zone]");
    document.querySelectorAll(".zone.is-over").forEach((x) => { if (x !== z) x.classList.remove("is-over"); });
    if (z) z.classList.add("is-over");
  }
  document.addEventListener("dragover", markZone);
  ["drop", "dragend"].forEach((ev) => document.addEventListener(ev, () =>
    document.querySelectorAll(".zone.is-over").forEach((x) => x.classList.remove("is-over"))));
  document.addEventListener("dragleave", (e) => { if (!e.relatedTarget) markZone({ target: null }); });

  // Sprache gewechselt: Texte aus Python (Feldnamen, Hinweise, Ergebnis) in der neuen Sprache holen
  async function relabel() {
    for (const m of ["viele", "aendern", "google"]) B().relabel(m);
    if (T.busy) return;
    const a = await api();
    for (const z of ["source", "target"]) {
      if (!T[z]) continue;
      const info = await a.transfer_info(T[z].path);
      if (!info.error) T[z] = info;
    }
    if (T.result) {
      const res = JSON.parse(await a.transfer_translated());
      if (res.result) {
        const old = new Map(rows().map((r) => [r.key, r]));
        for (const r of res.rows) r.selected = !!(old.get(r.key) || {}).selected;
        T.plan = Object.assign(T.plan, res);
        T.result = res.result;
      }
    } else if (T.plan) { await loadPlan(); return; }  // liest neu und behält die Auswahl
    render();
  }

  // Strg+O: das nächste leere Feld füllen (nach einem Durchlauf beginnt ein neues Paar)
  const pickNext = () => { if (locked()) return; if (tab !== "datei") B().pick(tab); else if (!T.busy) pickInto(!T.source || T.result ? "source" : "target"); };
  window.remmetaTransfer = { show: render, drop, setFile, setTargets, relabel, pick: pickNext, setTab: (x) => { tab = x; render(); }, _state: T };

  // ---------- Selbsttest (`remmeta app --selbsttest-uebertragen QUELLE ZIEL`) ----------
  if (window.__REMMETA_SELFTEST__ === "uebertragen" && Array.isArray(window.__REMMETA_START__)) {
    (async () => {
      const result = {};
      try {
        R.setMode("uebertragen");
        const [s, t] = window.__REMMETA_START__;
        await setFile("source", s);
        await setFile("target", t);
        result.rows = rows().length;
        applyPreset("datum-ort");
        render();
        result.checked = document.querySelectorAll(".tr-row input:checked").length;
        await doTransfer();
        result.message = T.result && T.result.message;
        result.statuses = selectedRows().map((r) => `${r.key}:${r.status}`);
        result.banner = !!$(".tr-result");
        result.ok = !!T.result && T.result.exit === 0 && result.banner && result.checked > 0;
      } catch (e) {
        result.ok = false;
        result.error = String(e);
      }
      (await api()).selftest_done(result);
    })();
  }
})();
