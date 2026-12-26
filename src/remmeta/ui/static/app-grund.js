// remmeta – Oberfläche „Anzeigen“: Hilfen, Sprache, Neuzeichnen, Fehlertexte, Verbindung zu Python.
// Teil eines gemeinsamen Blocks: window.py (APP_SCRIPTS) legt die Teile in fester Reihenfolge zusammen.
// Alle Werte aus Dateien sind nicht vertrauenswürdig: nur als Text einsetzen (textContent), nie als HTML.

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
  const settings = Object.assign({ language: "system", theme: "system", backup: "on", lang: "de", systemLang: "de" }, window.__REMMETA_SETTINGS__);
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

  // ---------- Fortschritt innerhalb einer Datei ----------
  // Python nennt den Anteil auf Nachfrage (core/progress.py). Er erscheint erst, wenn eine Datei länger dauert und ihr Umfang
  // bekannt ist. Die Anzeige ändert sich an Ort und Stelle, ohne die Ansicht neu zu zeichnen.
  const share = {};  // Bereich → Anteil oder null
  function paintProgress(el) {
    const p = share[el.getAttribute("data-progress")] ?? null;
    el.hidden = p === null;
    if (p === null) return;
    const [text, bar] = el.children;
    text.textContent = p.toLocaleString(locale(), { style: "percent" });
    bar.children[0].style.width = `${Math.round(p * 100)}%`;
  }
  function progressMark(area) {
    const el = h("span", { class: "fs", "data-progress": area }, h("span", { class: "fs-zahl" }),
      h("span", { class: "cl-bar fs-bar", "aria-hidden": "true" }, h("span")));
    paintProgress(el);
    return el;
  }
  // Nachfragen, bis die zurückgegebene Funktion aufgerufen wird
  function trackProgress(area) {
    let on = true, said = Date.now();
    const show = (p) => {
      share[area] = p;
      document.querySelectorAll(`[data-progress="${area}"]`).forEach(paintProgress);
    };
    const ask = async () => {
      let p = null;
      try { p = await (await api()).progress(area); } catch (_) { return; }
      if (!on) return;
      show(p);
      if (p !== null && Date.now() - said > 15000) { say(p.toLocaleString(locale(), { style: "percent" })); said = Date.now(); }
      setTimeout(ask, 400);
    };
    setTimeout(() => { if (on) ask(); }, 800);
    return () => { on = false; show(null); };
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
