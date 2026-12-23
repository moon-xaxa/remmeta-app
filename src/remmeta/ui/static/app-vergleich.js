// remmeta – Oberfläche „Anzeigen“: Vergleich zweier Dateien und Großansicht eines Bildes.
// Teil eines gemeinsamen Blocks: window.py (APP_SCRIPTS) legt die Teile in fester Reihenfolge zusammen.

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
