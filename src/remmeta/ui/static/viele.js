// remmeta – Bereich „Übertragen“ mit vielen Dateien (PLAN-UEBERTRAGEN.md Abschnitt 18): eine Quelle auf viele Ziele,
// Datum und Ort von Hand ändern, Google-Fotos-Export. transfer.js zeichnet den Rahmen und bindet view() ein.
// Werte aus Dateien nur als Text einsetzen (textContent über h()), nie als HTML.
(() => {
  "use strict";
  const R = window.remmeta;
  const { h, api, toast, t, fmtNum, copyText, locale } = R;
  const CHUNK = 20;

  const fresh = () => ({ files: [], ready: false, errors: {}, loading: "", reading: false, running: false, stop: false,
    done: false, token: 0, error: "", failed: false, folder: "", without: [], withoutCount: 0 });
  const M = {
    viele: Object.assign(fresh(), { params: { source: "", preset: "datum", clear_empty: false } }),
    aendern: Object.assign(fresh(), { how: "bleibt", where: "bleibt", sign: "+", days: "", hours: "", minutes: "", date: "",
      zone: "", place: "", fileTimes: true }),
    google: Object.assign(fresh(), { prefer: false }),
  };

  function params(mode) {
    const s = M[mode];
    if (mode === "viele") return s.params;
    if (mode === "google") return { prefer: s.prefer };
    const n = (x) => Math.abs(parseInt(x, 10)) || 0;
    const shift = n(s.days) || n(s.hours) || n(s.minutes) ? `${s.sign}${n(s.days)}d ${n(s.hours)}h ${n(s.minutes)}m` : "";
    return { date: s.how === "fest" ? s.date : "", zone: s.zone, shift: s.how === "schieben" ? shift : "",
      place: s.where === "fest" ? s.place : "", file_times: s.fileTimes };
  }

  // ---------- Dateien ----------
  async function add(mode, paths) {
    const s = M[mode];
    if (!paths || !paths.length || s.running) return;
    if (s.done) reset(mode, false);
    if (mode === "google") return scan(paths);
    s.loading = t("Dateien werden geprüft …");
    draw();
    try {
      const res = await (await api()).batch_add(paths);
      const known = new Set(s.files.map((f) => f.path));
      for (const f of res.files || []) if (!known.has(f.path)) s.files.push(f);
      if (res.skipped) toast(t("{n} weitere Dateien ausgelassen (höchstens {max} auf einmal)", { n: fmtNum(res.skipped), max: fmtNum(2000) }));
      else if (res.backups) toast(res.backups === 1 ? t("1 frühere Sicherung ausgelassen") : t("{n} frühere Sicherungen ausgelassen", { n: fmtNum(res.backups) }));
    } finally { s.loading = ""; }
    draw();
    await refresh(mode);
  }

  async function scan(paths) {
    const s = M.google;
    if (paths.length !== 1) { toast(t("Bitte einen einzelnen Ordner hineinziehen (den entpackten Export).")); return; }
    s.loading = t("Ordner wird durchsucht …");
    s.error = "";
    draw();
    let res;
    try { res = await (await api()).batch_scan(paths[0]); } catch (e) { res = { error: String(e) }; }
    s.loading = "";
    if (res.error) { s.error = res.error; draw(); return; }
    Object.assign(s, { files: res.files, folder: res.folder, without: res.without, withoutCount: res.without_count });
    if (!res.files.length) s.error = t("In diesem Ordner liegen keine Fotos mit JSON-Dateien von Google Fotos.");
    if (res.skipped) toast(t("{n} weitere Dateien ausgelassen (höchstens {max} auf einmal)", { n: fmtNum(res.skipped), max: fmtNum(2000) }));
    draw();
    await refresh("google");
  }

  async function pick(mode, kind = "files") {
    const a = await api();
    if (mode === "google") {
      const p = await a.pick_dir();
      if (p) await scan([p]);
      return;
    }
    if (kind === "folder") {  // als Ordner weitergeben: darin zählen frühere Sicherungen nicht mit
      const p = await a.pick_dir();
      if (p) await add(mode, [p]);
      return;
    }
    const res = await a.pick_files();
    if (res && res.files && res.files.length) await add(mode, res.files);
  }

  function reset(mode, doDraw = true) {
    const s = M[mode];
    Object.assign(s, fresh(), { token: s.token + 1 });
    if (doDraw) draw();
  }

  // ---------- Vorschau: stückweise, eine neue Eingabe bricht die alte ab ----------
  async function refresh(mode) {
    const s = M[mode];
    if (s.running || s.done) return;
    const token = ++s.token;
    const p = params(mode);
    const hadError = s.failed;
    if (hadError) Object.assign(s, { failed: false, error: "" });
    s.reading = true;
    if (hadError) draw();  // die alte Meldung steht außerhalb der Liste
    let drawn = 0;
    const paths = s.files.map((f) => f.path);
    for (let i = 0; i === 0 || i < paths.length; i += CHUNK) {
      let res;
      try { res = JSON.parse(await (await api()).batch_preview(mode, paths.slice(i, i + CHUNK), p)); } catch (e) { res = { error: String(e) }; }
      if (token !== s.token) return;
      if (res.error) {  // die Meldung steht über der Liste: alles neu zeichnen
        Object.assign(s, { error: res.error, failed: true, ready: false, reading: false });
        draw();
        return;
      }
      s.ready = res.ready;
      s.errors = res.errors || {};
      res.rows.forEach((row, k) => { s.files[i + k].row = row; });
      if (i === 0) showErrors(s);
      if (Date.now() - drawn > 250) { drawList(mode); drawn = Date.now(); }
    }
    s.reading = false;
    drawList(mode);
  }
  let timer = 0;
  const later = (mode) => { clearTimeout(timer); timer = setTimeout(() => refresh(mode), 350); };

  const todo = (f) => f.row && !f.row.error ? (f.row.todo || 0) + (f.row.todo_fs || 0) : 0;

  // ---------- Schreiben ----------
  async function run(mode) {
    const s = M[mode];
    clearTimeout(timer);
    s.token++;
    const p = { ...params(mode), backup: R.wantsBackup() }, transfer = mode === "viele";  // Kopie: gilt für alle Dateien dieses Laufs
    const work = s.files.filter((f) => todo(f));
    if (!work.length) return;
    Object.assign(s, { running: true, stop: false, reading: false });
    R.say(t("Wird geändert … {k} von {n}", { k: 0, n: fmtNum(work.length) }));
    let drawn = 0;
    draw();
    for (const f of work) {
      if (s.stop) break;
      f.busy = true;
      if (Date.now() - drawn > 250) { drawList(mode); drawn = Date.now(); }
      let res;
      const stop = R.trackProgress("uebertragen");
      try { res = JSON.parse(await (await api()).batch_apply(mode, f.path, p)); } catch (e) { res = { error: String(e) }; } finally { stop(); }
      f.busy = false;
      if (res.error) res = Object.assign({}, f.row, { status: "fail", problems: [R.explainError(res.error).title + ": " + res.error] });
      f.result = res;
      if (res.status !== "ok" && res.status !== "partial") continue;
      if (transfer) R.noteAction(f.path, "Daten übertragen", true);
      else R.noteAction(f.path, "Datum/Ort geändert", true);
    }
    s.running = false;
    s.done = true;
    draw();
    const banner = document.querySelector("#transfer .tr-result");
    if (banner) banner.focus();
  }

  function copyBefore(mode) {
    const lines = [[t("Datei"), t("Aufnahmedatum vorher"), t("Ort vorher"), t("Datei geändert am (vorher)")].join("\t")];
    for (const f of M[mode].files) if (f.result && f.row) lines.push([f.path, f.row.date_now || "–", f.row.place_now || "–", f.row.file_now || "–"].join("\t"));
    copyText(lines.join("\n"));
  }
  // Aufbau: ui/reports.py. „nachher“ = neuer Wert nur, wenn er geschrieben wurde; sonst der alte
  function resultTable(mode) {
    const done = M[mode].files.filter((f) => f.result && f.row);
    const after = (c, before) => {
      if (!c || !["ok", "partial"].includes(c.status)) return before || "–";
      return (c.clears ? t("gelöscht") : c.after || "–") + (c.status === "partial" ? ` (${t("teilweise")})` : "");
    };
    const word = (r) => [RESULT(r.status)[2], ...(r.problems || []), ...(r.notes || []),
      ...(r.backup ? [t("Sicherung: {name}", { name: baseName(r.backup) })] : [])].join("; ");
    return { name: mode === "aendern" ? t("geändert") : t("übertragen"), title: mode === "aendern" ? t("Datum/Ort geändert") : t("Übertragen"),
      info: [...(mode === "viele" ? [["quelle", t("Quelle"), M.viele.params.source]] : []), ["ergebnis", t("Ergebnis"), summary(mode)]],
      columns: [["datei", t("Datei")], ["aufnahmedatum_vorher", t("Aufnahmedatum vorher")], ["aufnahmedatum_nachher", t("Aufnahmedatum nachher")],
        ["ort_vorher", t("Ort vorher")], ["ort_nachher", t("Ort nachher")], ["dateidatum_vorher", t("Datei geändert am (vorher)")], ["ergebnis", t("Ergebnis")]],
      rows: done.map((f) => [f.path, f.row.date_now || "–", after(f.result.date, f.row.date_now), f.row.place_now || "–", after(f.result.place, f.row.place_now), f.row.file_now || "–", word(f.result)]) };
  }

  // ---------- Sicherung (Einstellung; hier direkt umschaltbar) ----------
  function backupLine(bytes, one) {
    const on = R.wantsBackup(), size = bytes ? { size: R.fmtSize(bytes) } : null;
    const text = !on ? t("Es wird keine Sicherung angelegt.")
      : one ? t("Vorher legt remmeta daneben eine Sicherung an ({size}).", size || { size: "0 B" })
        : size ? t("Vorher legt remmeta neben jeder Datei eine Sicherung an (zusammen {size}).", size)
          : t("Vorher legt remmeta neben jeder Datei eine Sicherung an.");
    return h("p", { class: "tr-foot-backup" }, text, " ", h("button", { class: "link", "data-fk": "sicherung",
      onclick: () => R.changeSetting("backup", on ? "off" : "on"), text: on ? t("Sicherung ausschalten") : t("Sicherung einschalten") }));
  }
  async function reveal(path) {
    if (!await (await api()).transfer_reveal(path)) toast(t("Die Sicherung ist nicht mehr da oder der Ordner lässt sich nicht öffnen."));
  }
  const baseName = (path) => String(path).split(/[\\/]/).pop();

  // ---------- Darstellung ----------
  function change(before, cell) {
    if (cell && cell.clears) return [h("span", { class: "ba-old", text: before || "–" }), h("span", { class: "ba-new", text: "→ " + t("wird gelöscht") })];
    if (cell && cell.after) {
      return cell.after === before ? [h("span", { text: before })]
        : [h("span", { class: "ba-old", text: before || "–" }), h("span", { class: "ba-new", text: "→ " + cell.after.replace(/ m$/, "\u00a0m") })];
    }
    return [h("span", { class: before ? "" : "dim", text: before || "–" }),
      cell && cell.reason ? h("span", { class: "tr-note", text: cell.reason }) : null];
  }

  const RESULT = (status) => ({ ok: ["✓", "st-ok", t("übernommen")], partial: ["◐", "st-partial", t("teilweise")],
    none: ["–", "dim", t("nichts zu ändern")] }[status] || ["✗", "st-fail", t("nicht geändert")]);
  function resultCell(f, s) {
    if (f.busy) return h("td", { class: "dim" }, t("wird geändert …"), R.progressMark("uebertragen"));
    const r = f.result;
    if (r) {
      const [sym, cls, text] = RESULT(r.status);
      return h("td", { class: cls }, h("span", { class: "st-sym", "aria-hidden": "true", text: sym }), " ", text,
        ...(r.problems || []).map((x) => h("span", { class: "tr-note", text: x })), ...(r.notes || []).map((x) => h("span", { class: "tr-note", text: x })),
        r.backup ? h("span", { class: "tr-note", title: r.backup, text: t("Sicherung: {name}", { name: baseName(r.backup) }) }) : null);
    }
    if (!f.row) return h("td", { class: "dim", text: "…" });
    if (f.row.error) return h("td", { class: "st-fail", text: f.row.error });
    if (!s.ready) return h("td", { class: "dim", text: "–" });
    if (!todo(f)) return h("td", { class: "dim", text: t("nichts zu ändern") });
    return h("td", { class: "dim", text: f.row.todo ? "–" : t("nur das Datei-Datum") });
  }

  const cache = new WeakMap();  // Datei → {row, result, busy, ready, tr}: unveränderte Zeilen wiederverwenden
  function row(f, s) {
    const c = cache.get(f), lang = document.documentElement.lang;
    if (c && c.row === f.row && c.result === f.result && c.busy === !!f.busy && c.ready === s.ready && c.lang === lang) return c.tr;
    const r = f.row || {};
    const tr = h("tr", {},
      h("td", {}, h("div", { class: "cl-file" }, R.fileIcon(f.name), h("div", {}, h("span", { class: "cl-name", text: f.name, title: f.path }),
        ...(r.hints || []).map((x) => h("span", { class: "tr-note", text: x })),
        r.description && r.description.after ? h("span", { class: "tr-note", text: t("Beschreibung: {text}", { text: r.description.after }) }) : null))),
      h("td", {}, ...change(r.date_now, r.date)), h("td", {}, ...change(r.place_now, r.place)), resultCell(f, s));
    cache.set(f, { row: f.row, result: f.result, busy: !!f.busy, ready: s.ready, lang, tr });
    return tr;
  }

  const counts = (s) => {
    const did = s.files.filter((f) => f.result);
    return { did, ok: did.filter((f) => f.result.status === "ok").length, left: s.files.filter((f) => !f.result && todo(f)).length };
  };
  function summary(mode) {
    const { did, ok, left } = counts(M[mode]), n = did.length + left;
    return n === 1 ? t("{k} von 1 Datei geändert", { k: ok }) : t("{k} von {n} Dateien geändert", { k: fmtNum(ok), n: fmtNum(n) });
  }
  function banner(mode) {
    const { did, ok, left } = counts(M[mode]);
    const bad = did.filter((f) => f.result.status === "fail" || f.result.status === "partial").length;
    const saved = did.filter((f) => f.result.backup).map((f) => f.result.backup);
    return h("div", { class: `tr-result ${bad && !ok ? "fail" : bad || left ? "partial" : "ok"}`, tabindex: "-1", role: "status" },
      h("p", { class: "tr-result-msg", text: summary(mode) }),
      bad ? h("p", { class: "tr-result-err", text: t("{n} mit Problemen, siehe Spalte „Ergebnis“.", { n: fmtNum(bad) }) }) : null,
      left ? h("p", { text: t("Abgebrochen: {n} noch nicht geändert.", { n: fmtNum(left) }) }) : null,
      saved.length ? h("p", { text: saved.length === 1 ? t("Eine Sicherung liegt neben der Datei: {name}", { name: baseName(saved[0]) })
        : t("{n} Sicherungen liegen neben den Dateien, erkennbar an „_remmeta-backup“ im Namen.", { n: fmtNum(saved.length) }) })
        : h("p", { class: "tr-result-note", text: t("Die Werte von vorher stehen nur noch in der Tabelle. Zum Aufbewahren kopieren oder speichern.") }),
      h("p", { class: "tr-result-actions" },
        h("button", { class: "btn btn-strong", onclick: () => reset(mode), text: t("Neue Dateien") }),
        saved.length ? h("button", { class: "btn", onclick: () => reveal(saved[0]), text: t("Sicherung im Ordner zeigen") }) : null,
        h("button", { class: "btn", onclick: () => copyBefore(mode), text: t("Vorher-Werte kopieren") }),
        R.saveAs(async (kind) => (await api()).transfer_export(kind, resultTable(mode)))));
  }

  function footer(mode) {
    const s = M[mode];
    if (s.running) {
      const k = s.files.filter((f) => f.result).length, n = s.files.filter((f) => f.result || todo(f)).length;
      return h("div", { class: "tr-foot" }, h("p", { class: "tr-foot-text", text: s.stop ? t("Wird nach dieser Datei angehalten …")
        : t("Wird geändert … {k} von {n}", { k: fmtNum(k), n: fmtNum(n) }) }),
      h("button", { class: "btn", disabled: s.stop, onclick: () => { s.stop = true; drawList(mode); }, text: t("Abbrechen") }));
    }
    const n = s.files.filter(todo).length;
    const text = s.reading ? t("Dateien werden gelesen …")
      : !s.ready ? (mode === "aendern" ? t("Oben ein neues Datum oder einen Ort angeben.") : "")
        : !n ? t("Nichts zu ändern.")
          : n === 1 ? t("1 Datei wird direkt verändert.") : t("{n} Dateien werden direkt verändert.", { n: fmtNum(n) });
    const bytes = s.ready && !s.reading ? s.files.filter(todo).reduce((sum, f) => sum + (f.size || 0), 0) : 0;
    return h("div", { class: "tr-foot" }, h("div", {}, h("p", { class: "tr-foot-text", role: "status", text }), backupLine(bytes)),
      h("button", { class: "btn btn-strong", disabled: !s.ready || !n || s.reading || !!s.loading, onclick: () => run(mode),
        text: mode === "viele" ? t("Übertragen") : mode === "google" ? t("Eintragen") : t("Ändern") }));
  }

  function listNodes(mode) {
    const s = M[mode];
    if (!s.files.length) return [];
    return [
      h("table", { class: "tr-table ba-table" },
        h("thead", {}, h("tr", {}, h("th", { text: t("Datei") }), h("th", { text: t("Aufnahmedatum") }), h("th", { text: t("Ort") }), h("th", { text: t("Ergebnis") }))),
        h("tbody", {}, ...s.files.map((f) => row(f, s)))),
      s.done ? null : footer(mode)].filter(Boolean);
  }
  function drawList(mode) {
    const el = document.querySelector(`#transfer .ba-list[data-mode="${mode}"]`);
    if (el) R.redraw(el, ...listNodes(mode));
  }
  const draw = () => window.remmetaTransfer.show();

  // ---------- Eingaben ----------
  function dropZone(mode) {
    const s = M[mode], has = s.files.length > 0, dis = s.running;
    const google = mode === "google";
    return h("div", { class: `zone cl-drop ${has ? "has-file" : ""}` },
      has ? (google ? h("p", { class: "zone-folder", text: s.folder, title: s.folder }) : null)
        : h("p", { class: "zone-empty", text: google ? t("Ordner des Exports hierher ziehen") : t("Dateien oder Ordner hierher ziehen") }),
      h("p", { class: "zone-actions" },
        google ? h("button", { class: has ? "link" : "btn", disabled: dis, onclick: () => pick(mode), text: has ? t("Anderer Ordner") : t("Ordner wählen") })
          : [h("button", { class: has ? "link" : "btn", disabled: dis, onclick: () => pick(mode), text: has ? t("Weitere Dateien") : t("Dateien wählen") }),
            h("button", { class: has ? "link" : "btn", disabled: dis, onclick: () => pick(mode, "folder"), text: has ? t("Weiterer Ordner") : t("Ordner wählen") })],
        has ? h("button", { class: "link", disabled: dis, onclick: () => reset(mode), text: t("Liste leeren") }) : null));
  }

  const err = (s, ...keys) => h("p", { class: "ba-error", role: "alert", "data-err": keys.join(" "), text: keys.map((k) => s.errors[k]).filter(Boolean).join(" ") });
  function showErrors(s) {
    document.querySelectorAll("#transfer [data-err]").forEach((el) => {
      el.textContent = el.dataset.err.split(" ").map((k) => s.errors[k]).filter(Boolean).join(" ");
    });
  }

  function form() {
    const s = M.aendern, dis = s.running;
    const radio = (group, val, label, extra) => h("div", { class: "ba-opt" },
      h("label", { class: "cl-opt" }, h("input", { type: "radio", name: `ba-${group}`, "data-fk": `ba-${group}-${val}`, checked: s[group] === val, disabled: dis,
        onchange: () => { s[group] = val; draw(); refresh("aendern"); } }), " ", label),
      s[group] === val && extra ? extra : null);
    const text = (key, attrs) => h("input", Object.assign({ class: "ba-input", value: s[key], disabled: dis, "data-fk": `ba-${key}`,
      oninput: (e) => { s[key] = e.target.value; later("aendern"); } }, attrs));
    const number = (key, label, max) => h("label", { class: "ba-num" }, text(key, { type: "number", min: "0", max, inputmode: "numeric", placeholder: "0" }), " ", label);
    const select = (key, label, options) => h("select", { class: "ba-input", "data-fk": `ba-${key}`, "aria-label": label, disabled: dis,
      onchange: (e) => { s[key] = e.target.value; refresh("aendern"); } },
    ...options.map(([v, l]) => h("option", { value: v, selected: s[key] === v, text: l })));
    const zones = [["", t("Zeitzone dieses Rechners")]];
    for (let m = -12 * 60; m <= 14 * 60; m += 60) {
      for (const x of { 180: [m, m + 30], 240: [m, m + 30], 300: [m, m + 30, m + 45], 360: [m, m + 30], 540: [m, m + 30], [-240]: [m, m + 30] }[m] || [m]) {
        const a = Math.abs(x), z = `${x < 0 ? "-" : "+"}${String(Math.floor(a / 60)).padStart(2, "0")}:${String(a % 60).padStart(2, "0")}`;
        zones.push([z, `UTC${z}`]);
      }
    }
    return h("div", { class: "ba-form" },
      h("fieldset", { class: "cl-options" }, h("legend", { text: t("Aufnahmedatum") }),
        radio("how", "bleibt", t("bleibt")),
        radio("how", "schieben", t("verschieben (Kamera-Uhr ging falsch, andere Zeitzone)"), h("div", { class: "ba-fields" },
          select("sign", t("Richtung"), [["+", t("später (+)")], ["-", t("früher (−)")]]),
          number("days", t("Tage"), "9999"), number("hours", t("Stunden"), "999"), number("minutes", t("Minuten"), "9999"), err(s, "shift"))),
        radio("how", "fest", t("für alle festlegen"), h("div", { class: "ba-fields" },
          text("date", { type: "datetime-local", step: "1", "aria-label": t("Neues Aufnahmedatum") }), select("zone", t("Zeitzone"), zones), err(s, "date")))),
      h("fieldset", { class: "cl-options" }, h("legend", { text: t("Ort") }),
        radio("where", "bleibt", t("bleibt")),
        radio("where", "fest", t("für alle festlegen"), h("div", { class: "ba-fields" },
          text("place", { type: "text", spellcheck: "false", class: "ba-input ba-place", placeholder: "47.1371, 19.5754", "aria-label": t("Neuer Ort") }), err(s, "place"),
          h("p", { class: "cl-note", text: t("Koordinaten oder ein Karten-Link, der sie enthält. In Google Maps kopiert ein Rechtsklick auf den Ort die Koordinaten.") })))),
      h("label", { class: "check" }, h("input", { type: "checkbox", "data-fk": "ba-fs", checked: s.fileTimes, disabled: dis,
        onchange: (e) => { s.fileTimes = e.target.checked; refresh("aendern"); } }), t("„Erstellt“ und „Geändert“ der Datei auf das Aufnahmedatum setzen")));
  }

  function googleOptions() {
    const s = M.google;
    const names = s.without.slice(0, 8).join(", ") + (s.withoutCount > 8 ? " …" : "");
    return [
      h("label", { class: "check ba-prefer" }, h("input", { type: "checkbox", "data-fk": "ba-prefer", checked: s.prefer, disabled: s.running,
        onchange: (e) => { s.prefer = e.target.checked; refresh("google"); } }),
      t("Abweichendes Datum und abweichenden Ort in den Fotos ersetzen")),
      h("p", { class: "cl-note", text: t("Sonst wird nur eingetragen, was im Foto fehlt. Google speichert den Zeitpunkt ohne Zeitzone; es gilt die dieses Rechners.") }),
      s.withoutCount ? h("p", { class: "tr-hint", text: t("{n} ohne passende JSON-Datei, bleiben unverändert: {names}", { n: fmtNum(s.withoutCount), names }) }) : null];
  }

  // Ohne Sicherung haben diese beiden Wege kein Rückgängig: gleich beim Öffnen sagen, nicht erst in der Fußleiste
  function warning() {
    if (R.wantsBackup()) {
      return h("p", { class: "tr-hint ba-warn", text: t("Die gewählten Dateien werden direkt verändert. Vorher legt remmeta neben jeder Datei eine Sicherung an.") });
    }
    return h("p", { class: "tr-hint ba-warn" }, h("strong", { text: t("Achtung:") }), " ",
      t("Die gewählten Dateien werden direkt verändert, es gibt kein Rückgängig. Am besten zuerst mit Kopien ausprobieren."));
  }

  function view(mode) {
    const s = M[mode];
    const out = [];
    if (mode !== "viele" && !s.done) out.push(warning());
    if (mode !== "viele") out.push(dropZone(mode));
    if (s.loading) out.push(h("p", { class: "tr-busy", text: s.loading }));
    if (s.error) out.push(h("p", { class: "tr-error", role: "alert", text: s.error }));
    if (s.files.length && !s.done) {
      if (mode === "aendern") out.push(form());
      if (mode === "google") out.push(...googleOptions());
    }
    return { top: out, result: s.files.length && s.done ? banner(mode) : null,
      list: [h("div", { class: "ba-list", "data-mode": mode }, ...listNodes(mode))] };
  }

  // Sprache gewechselt: Vorschau neu holen (fertige Ergebnisse bleiben, wie sie sind)
  async function relabel(mode) {
    const s = M[mode];
    if (!s.files.length || s.running || s.done) return;
    const res = await (await api()).batch_add(s.files.map((f) => f.path));
    const labels = new Map((res.files || []).map((f) => [f.path, f.label]));
    for (const f of s.files) f.label = labels.get(f.path) || f.label;
    await refresh(mode);
  }

  window.remmetaBatch = { view, add, pick, reset, refresh, relabel, backupLine, reveal, baseName, busy: () => Object.values(M).some((s) => s.running), _state: M };
})();
