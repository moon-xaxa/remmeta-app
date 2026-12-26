// remmeta – Oberfläche „Anzeigen“: Hineinziehen, Start, Wechsel der Bereiche, Einstellungen.
// Teil eines gemeinsamen Blocks: window.py (APP_SCRIPTS) legt die Teile in fester Reihenfolge zusammen.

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

  // ---------- Einstellungen: Sprache, Darstellung, Sicherung (gespeichert von Python, core/settings.py) ----------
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

  const wantsBackup = () => settings.backup === "on";
  // Berichte entstehen in Python in der gewählten Sprache: offene Datei neu untersuchen, die übrigen beim Anklicken
  async function changeSetting(key, value) {
    const res = await (await api()).settings_set({ [key]: value });
    const newLang = res.lang !== settings.lang;
    Object.assign(settings, { language: res.language, theme: res.theme, backup: res.backup, lang: res.lang });
    applyTheme();
    if (res.error) toast(t("Einstellung nicht gespeichert ({why}); sie gilt bis zum Beenden.", { why: res.error }));
    if (key === "backup") window.remmetaTransfer.show();  // dort steht, ob gesichert wird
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
    const backup = $("#set-backup");
    backup.addEventListener("change", () => changeSetting("backup", backup.checked ? "on" : "off"));
    $("#open-settings").addEventListener("click", () => { sync(); backup.checked = wantsBackup(); d.showModal(); });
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

  window.remmeta = { addPaths, addFiles, compareFiles, toast, drop, setMode, h, api, fmtSize, copyText, explainError, t, fmtNum, locale, changeSetting, wantsBackup, _state: state,
                     noteAction, openImage, openPath, saveAs, fileIcon, redraw, frame, say, trackProgress, progressMark,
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
