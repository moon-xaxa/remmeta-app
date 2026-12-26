// remmeta – Oberfläche „Anzeigen“: Bericht einer Datei mit Suche und Hex-Ansicht.
// Teil eines gemeinsamen Blocks: window.py (APP_SCRIPTS) legt die Teile in fester Reihenfolge zusammen.
// Alle Werte aus Dateien sind nicht vertrauenswürdig: nur als Text einsetzen (textContent), nie als HTML.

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
        f.status === "busy" ? h("p", { class: "loading" }, t("Wird untersucht …"), progressMark("anzeigen"))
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
