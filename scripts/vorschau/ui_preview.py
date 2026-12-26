"""Vorschau der Oberfläche im normalen Browser, ohne pywebview. Nur für die Entwicklung (nicht Teil der App).

Setzt die Seite mit ``build_html()`` zusammen und ersetzt ``pywebview.api`` durch eine Attrappe, die feste
Beispieldaten aus ``scripts/vorschau/ui_preview_data.json`` liefert (erfunden, siehe ``scripts/vorschau/ui_preview_data.py``).

    python scripts/vorschau/ui_preview.py                    # Server auf 127.0.0.1, endet nach 10 Minuten von selbst
    python scripts/vorschau/ui_preview.py --minuten 3
    python scripts/vorschau/ui_preview.py --html AUSGABE.html  # nur die Seite schreiben (z. B. für impeccable detect)

Zustand über ``?z=…``: aendern, google, viele-ziele, leer, liste (Standard), viele, ohne, archiv, unbekannt, fehler, laden, hex,
uebertragen-leer, uebertragen-laden, uebertragen, uebertragen-ergebnis, uebertragen-fehler, uebertragen-schreibt,
bereinigen-leer, bereinigen, bereinigen-laeuft, bereinigen-ergebnis, bereinigen-vergleich. Dazu ``&sprache=en`` und ``&thema=dark``
(oder ``light``) und ``&sicherung=off``; alles lässt sich auch in den Einstellungen der Seite umschalten (hier nichts gespeichert; die
erfundenen Berichte von „Bereinigen“ bleiben deutsch).

**Mit echten Dateien** (TB1d3): ``python scripts/vorschau/ui_preview.py --echt AUSGABEORDNER`` reicht die Aufrufe an die echte
Python-Seite (``ui/api.py``) weiter. Dateien über „Dateien wählen“/„Ordner wählen“ (Auswahlfenster des Systems über
tkinter, erscheint vor dem Browser) oder in der Browser-Konsole: ``remmeta.addPaths([…])``
(Anzeigen), ``remmeta.setMode("bereinigen"); remmetaClean.drop([…])``, ``remmetaTransfer.setFile("source", …)``.
Bereinigte Kopien landen immer im AUSGABEORDNER. Jeder Aufruf braucht ein zufälliges
Zeichen im Pfad, das nur die Seite kennt (keine fremde Webseite kann so Dateien lesen oder schreiben lassen).

Der Server lauscht nur auf 127.0.0.1 mit einem zufälligen freien Port und beendet sich nach der angegebenen Zeit
(oder mit Strg+C). Hineinziehen geht in der Vorschau nicht (der Browser liefert keinen Pfad).

**Gestaltungsentwürfe** (Phase D): ``--entwurf design/entwuerfe/A.css`` hängt die CSS-Datei nach ``app.css`` an (die echte App
bleibt unverändert). Schriften darin (``url("fonts/x.ttf")``, relativ zur CSS-Datei) werden als ``data:`` eingebettet;
nur dafür erlaubt die Vorschau ``font-src data:``. Liegt daneben ``A.js``, läuft es nach den Skripten der App (für
Entwürfe, die den Aufbau ändern). Geht mit Beispieldaten und mit ``--echt``.
"""

from __future__ import annotations

import argparse
import base64
import http.server
import re
import json
import secrets
import sys
import threading
from pathlib import Path

DATA = Path(__file__).with_name("ui_preview_data.json")

from remmeta.ui.window import build_html

ZUSTAENDE = ["leer", "liste", "viele", "ohne", "archiv", "unbekannt", "fehler", "laden", "hex",
             "uebertragen-leer", "uebertragen-laden", "uebertragen", "uebertragen-ergebnis", "uebertragen-fehler", "uebertragen-schreibt",
             "aendern", "google", "viele-ziele", "bereinigen-leer", "bereinigen", "bereinigen-ergebnis",
             "bereinigen-vergleich", "bereinigen-laeuft"]

# Attrappe für window.pywebview.api; Methoden und Rückgaben wie in src/remmeta/ui/api.py
MOCK = r"""
(() => {
  const query = new URLSearchParams(location.search);
  const S = window.__REMMETA_SETTINGS__;
  Object.assign(S, { language: query.get("sprache") || "de", theme: query.get("thema") || "system",
    backup: query.get("sicherung") || "on" });
  S.lang = S.language;
  const D = window.__PREVIEW__;
  const teil = (name) => new Proxy({}, { get: (_, k) => (S.lang === "en" ? window.__PREVIEW_EN__ : D)[name][k] });
  const A = teil("anzeigen"), T = teil("uebertragen");
  const z = query.get("z") || "liste";
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const never = () => new Promise(() => {});
  const saved = (p) => p.replace(/(\.\w+)$/, "_remmeta-backup$1");
  const clone = (x) => JSON.parse(JSON.stringify(x));
  // Bereinigen: erfundene Dateien und Berichte (wie src/remmeta/ui/api.py clean_list/clean_one)
  const B = "C:\\Users\\Beispiel\\Bilder\\";
  const CL = [
    { path: B + "IMG_2047.JPG", rel: "", name: "IMG_2047.JPG", label: "JPEG-Bild", supported: true, size: 3481233 },
    { path: B + "Bildschirmfoto 2026-11-02 um 10.14.33.png", rel: "", name: "Bildschirmfoto 2026-11-02 um 10.14.33.png",
      label: "PNG-Bild", supported: true, size: 812004 },
    { path: B + "Urlaub\\IMG_3001.HEIC", rel: "Bilder\\Urlaub", name: "IMG_3001.HEIC", label: "HEIC/HEIF-Bild", supported: true, size: 2210450 },
    { path: B + "Brief.rtf", rel: "", name: "Brief.rtf", label: "RTF-Dokument", supported: false, size: 120331 },
  ];
  const rep = (f, o) => Object.assign({ source: f.path, kind: "", kind_label: f.label, output: null, removed: [],
    before: {}, after: {}, residual: [], warnings: [], error: null, removed_entries: [] }, o);
  const CR = {
    [CL[0].path]: rep(CL[0], { status: "sauber", status_text: "Sauber", output: B + "IMG_2047_clean.JPG",
      removed: ["EXIF (APP1)", "XMP (APP1)", "MPF (Mehrbild: Tiefenkarte/Gain-Map/Vorschau) (APP2)", "Daten nach dem Bildende (812 Bytes)"],
      before: { "IFD0:Make": "Beispielhersteller", "IFD0:Model": "Kamera X1", "ExifIFD:DateTimeOriginal": "2024:05:06 07:08:09",
        "GPS:GPSLatitude": "47 deg 7' 24.24\" N", "GPS:GPSLongitude": "19 deg 34' 4.08\" E", "ExifIFD:SerialNumber": "A1B2C3",
        "IFD0:Orientation": "Rotate 90 CW" },
      removed_entries: ["IFD0:Make", "IFD0:Model", "ExifIFD:DateTimeOriginal", "GPS:GPSLatitude", "GPS:GPSLongitude", "ExifIFD:SerialNumber"],
      after: { "IFD0:Orientation": "Rotate 90 CW", "ICC_Profile:ProfileDescription": "Display P3" } }),
    [CL[1].path]: rep(CL[1], { status: "hinweise", status_text: "Sauber mit Hinweisen", output: B + "Bildschirmfoto 2026-11-02 um 10.14.33_clean.png",
      removed: ["EXIF (eXIf)", "Text „XML:com.adobe.xmp“ (iTXt)", "Gerätedaten im Farbprofil (z. B. Seriennummer des Bildschirms, Kalibrierung, Datum)"],
      before: { "XMP-exif:UserComment": "Screenshot", "IFD0:Software": "Beispiel-System 15.1" },
      removed_entries: ["XMP-exif:UserComment", "IFD0:Software"],
      residual: ["PNG:Beispielfeld"],
      warnings: ["Nach dem Bereinigen noch vorhanden (bitte prüfen): PNG:Beispielfeld = unbekannter Wert"],
      after: { "ICC_Profile:ProfileDescription": "Display", "PNG:Beispielfeld": "unbekannter Wert" } }),
    [CL[2].path]: rep(CL[2], { status: "sauber", status_text: "Sauber", output: B + "Urlaub\\IMG_3001_clean.HEIC",
      removed: ["EXIF (Eintrag)", "XMP (Eintrag)"],
      before: { "IFD0:Make": "Beispielhersteller", "GPS:GPSLatitude": "52 deg 31' 12.00\" N" },
      removed_entries: ["IFD0:Make", "GPS:GPSLatitude"], after: { "ICC_Profile:ProfileDescription": "Display P3" } }),
    [CL[3].path]: rep(CL[3], { status: "nicht_unterstuetzt", status_text: "Nicht unterstützt", error: "RTF-Dokument wird noch nicht unterstützt (kommt später)" }),
  };
  const cell = (before, after, reason = "") => ({ before, after, reason, clears: false });
  const BA = [["IMG_3001.jpg", "11.07.2024 09:11:00", "11.07.2024 15:11:00", "", "47.1371, 19.5754"],
    ["IMG_3002.jpg", "12.07.2024 09:12:00", "12.07.2024 15:12:00", "52.52, 13.405", "47.1371, 19.5754"],
    ["IMG_3003.jpg", "", null, "", "47.1371, 19.5754"]].map(([name, d0, d1, o0, o1], i) => ({ path: B + name, name, label: "JPEG-Bild", error: "",
    hints: i === 1 ? ["Der Ortsname in der Datei bleibt und passt vielleicht nicht mehr: Budapest"] : [], date_now: d0, place_now: o0, file_now: "22.12.2026 10:00:00",
    date: cell(d0, d1, d1 ? "" : "kein Aufnahmedatum in der Datei"), place: cell(o0, o1), description: null, todo: d1 ? 2 : 1, todo_fs: d1 ? 2 : 0 }));
  window.pywebview = { api: {
    clean_list: async () => ({ files: clone(CL).map((f) => Object.assign(f, S.lang === "en" ? {
      label: f.label.replace("-Bild", " image").replace("-Dokument", " document") } : {})), skipped: 0 }),
    progress: async () => 0.42,
    clean_one: async (p) => { if (z === "bereinigen-laeuft") return never(); await sleep(120); return JSON.stringify(clone(CR[p])); },
    clean_reset: async () => null,
    clean_pick_out: async () => "D:\\Bereinigt",
    clean_previews: async (src) => {
      if (src.endsWith(".HEIC")) return { before: "", after: "" };  // wie echt: HEIC ohne Vorschau
      const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="240" height="160"><rect width="240" height="160" fill="#9cc3e4"/>' +
        '<circle cx="190" cy="40" r="18" fill="#f4d35e"/><path d="M0 160 L70 80 L120 130 L170 70 L240 160 Z" fill="#4f7c5a"/></svg>';
      const url = "data:image/svg+xml;base64," + btoa(svg);
      return { before: url, after: url };
    },
    clean_export: async () => ({ path: "C:\\Users\\Beispiel\\Dokumente\\bereinigt.remmeta.txt" }),
    transfer_export: async (kind, table) => { window.__TABLE__ = table; return { path: "C:\\Users\\Beispiel\\Dokumente\\übertragen.remmeta." + kind }; },
    version: async () => D.remmeta,
    settings_set: async (c) => {
      Object.assign(S, c);
      if (c.language) S.lang = c.language === "system" ? S.systemLang : c.language;
      return { language: S.language, theme: S.theme, backup: S.backup, lang: S.lang };
    },
    clean_translated: async () => ({ labels: {}, reports: "[]" }),
    transfer_translated: async () => JSON.stringify(clone(Object.assign({}, T.plan, T.result))),
    expand: async (paths) => ({ files: paths, skipped: 0 }),
    inspect: async (p) => {
      if (A.laden.includes(p)) return never();
      await sleep(80);
      return JSON.stringify(A.files[p] || { error: "FileNotFoundError: Datei nicht gefunden" });
    },
    forget: async () => null,
    hexdump: async () => A.hex,
    preview_large: async () => "",          // Beispieldaten: Großansicht zeigt die kleine Vorschau
    clean_preview_large: async () => "",
    export: async () => ({ path: "C:\\Users\\Beispiel\\Dokumente\\bericht.remmeta.html" }),
    open_link: async () => true,
    pick_files: async () => ({ files: [], skipped: 0 }),
    pick_folder: async () => ({ files: [], skipped: 0 }),
    pick_one: async () => null,
    selftest_done: async () => null,
    transfer_info: async (p) => T.info[p],
    transfer_order: async (ps) => ps,
    transfer_plan: async () => {
      if (z === "uebertragen-laden") return never();
      await sleep(150);
      return JSON.stringify(clone(T.plan));
    },
    // Viele Dateien (transfer/batch.py): erfundene Zeilen; Eingaben ändern nur, ob „bereit“ gemeldet wird
    batch_add: async (paths) => ({ files: paths.map((p) => ({ path: p, name: p.split("\\").pop(), label: "JPEG-Bild", writable: true, size: 3481233 })), skipped: 0, backups: 0 }),
    batch_scan: async (p) => ({ files: BA.map((x) => ({ path: x.path, name: x.name, label: "JPEG-Bild", writable: true, size: 3481233 })), folder: p, skipped: 0,
      without: ["Collage.jpg"], without_count: 1 }),
    batch_preview: async (mode, paths, p) => {
      const ready = mode !== "aendern" || !!(p.shift || p.date || p.place);
      return JSON.stringify({ ready, errors: {}, rows: paths.map((x, i) => Object.assign({}, BA[i % BA.length], { path: x, name: x.split("\\").pop() },
        ready ? {} : { date: null, place: null, todo: 0, todo_fs: 0 })) });
    },
    batch_apply: async (mode, path, p) => { await sleep(150); return JSON.stringify(Object.assign({}, BA.find((x) => x.path === path) || BA[0], { status: "ok", problems: [], notes: [], backup: p.backup ? saved(path) : "" })); },
    pick_dir: async () => B + "Takeout",
    clean_reveal: async () => true,
    transfer_reveal: async () => true,
    shell_menu: async (on) => ({ on }),
    transfer_fs_mode: async (key, mode) => Object.assign(clone(T.plan.rows.find((r) => r.key === key)), { fs_mode: mode }),
    transfer_apply: async (sel) => {
      if (z === "uebertragen-schreibt") return never();
      await sleep(400);
      if (z === "uebertragen-fehler")
        return JSON.stringify({ error: "PermissionError: [Errno 13] Permission denied: 'C:\\Users\\Beispiel\\Videos\\IMG_4711 klein.mp4'" });
      const out = clone(T.result);
      out.result.backup = sel.backup ? saved(Object.keys(T.info)[1]) : "";
      return JSON.stringify(out);
    },
  }};

  const pick = { viele: "IMG_2047.JPG", ohne: "Scan_0012.png", archiv: "Urlaub 2024.zip", unbekannt: "export.dat",
                 fehler: "Steuer 2023.xlsx", laden: "Familienfeier.mp4", hex: "IMG_2047.JPG" }[z];
  if (!z.startsWith("uebertragen") && !z.startsWith("bereinigen") && !["leer", "aendern", "google", "viele-ziele"].includes(z)) window.__REMMETA_START__ = A.liste;

  window.addEventListener("load", async () => {
    const R = window.remmeta;
    if (z.startsWith("bereinigen")) {
      R.setMode("bereinigen");
      if (z === "bereinigen-leer") return;
      await window.remmetaClean.drop([B]);
      if (z === "bereinigen") return;
      document.querySelector("#clean .tr-foot .btn-strong").click();
      if (z === "bereinigen-vergleich") {
        while (!document.querySelector(".cl-result")) await sleep(50);
        document.querySelector("#clean .cl-name").click();
      }
      return;
    }
    if (["aendern", "google", "viele-ziele"].includes(z)) {
      R.setMode("uebertragen");
      const X = window.remmetaTransfer, list = BA.map((x) => x.path);
      if (z === "viele-ziele") { await X.setFile("source", Object.keys(T.info)[0]); await X.setTargets(list); return; }
      X.setTab(z);
      await X.drop(z === "google" ? [B + "Takeout"] : list, null, null);
      if (z === "google") return;
      document.querySelector('[data-fk="ba-how-schieben"]').click();
      document.querySelector('[data-fk="ba-where-fest"]').click();
      for (const [k, v] of [["ba-hours", "6"], ["ba-place", "47.1371, 19.5754"]]) {
        const el = document.querySelector(`[data-fk="${k}"]`);
        el.value = v;
        el.dispatchEvent(new Event("input", { bubbles: true }));
      }
      return;
    }
    if (z.startsWith("uebertragen")) {
      R.setMode("uebertragen");
      if (z === "uebertragen-leer") return;
      const [s, t] = Object.keys(T.info);
      await window.remmetaTransfer.setFile("source", s);
      const done = window.remmetaTransfer.setFile("target", t);
      if (["uebertragen-ergebnis", "uebertragen-fehler", "uebertragen-schreibt"].includes(z)) { await done; document.querySelector(".tr-foot .btn-strong").click(); }
      return;
    }
    if (!pick) return;
    for (let i = 0; i < 200; i++) {  // warten, bis die Datei untersucht ist (bzw. läuft)
      const f = R._state.files.find((x) => x.name === pick);
      if (f && f.status !== "wait") {
        const li = [...document.querySelectorAll("#file-list .file")].find((el) => el.title === f.path);
        if (li) li.click();
        if (z === "hex") { await sleep(50); const b = [...document.querySelectorAll(".hex .btn")][0]; if (b) b.click(); }
        return;
      }
      await sleep(25);
    }
  });
})();
"""


# Echt-Modus: pywebview.api → POST /api/<schlüssel>/<methode> mit den Argumenten als JSON-Liste
ECHT = r"""
(() => {
  const K = window.__ECHT_KEY__;
  window.pywebview = { api: new Proxy({}, { get: (_, name) => name === "then" ? undefined : async (...args) => {
    const r = await fetch(`/api/${K}/${String(name)}`, { method: "POST", body: JSON.stringify(args) });
    if (!r.ok) throw new Error(await r.text());
    return r.json();
  } }) };
})();
"""
ECHT_ERLAUBT = {"version", "expand", "inspect", "forget", "hexdump", "transfer_info", "transfer_order",
                "transfer_plan", "transfer_fs_mode", "transfer_apply", "clean_list", "clean_one", "clean_previews",
                "clean_reset", "clean_pick_out", "selftest_done", "pick_files", "pick_folder", "pick_one",
                "preview_large", "clean_preview_large", "settings_set", "batch_add", "batch_scan", "batch_preview", "batch_apply", "pick_dir",
                "clean_reveal", "transfer_reveal", "shell_menu", "clean_translated", "transfer_translated"}


def entwurf_teile(css_paths: list[Path] | None) -> tuple[str, str]:
    """(zusätzlicher <head>, zusätzliches Skript) für Gestaltungsentwürfe (in dieser Reihenfolge); Schriften als data:."""
    heads, jss = [], []
    for css_path in css_paths or []:
        h, j = _entwurf_teil(css_path)
        heads.append(h)
        jss.append(j)
    return "\n".join(heads), "\n".join(j for j in jss if j)


def _entwurf_teil(css_path: Path) -> tuple[str, str]:
    css = css_path.read_text(encoding="utf-8")

    def inline(m: re.Match) -> str:
        f = (css_path.parent / m.group(1)).resolve()
        mime = {"ttf": "font/ttf", "otf": "font/otf", "woff2": "font/woff2", "woff": "font/woff"}[f.suffix[1:].lower()]
        return f'url("data:{mime};base64,{base64.b64encode(f.read_bytes()).decode()}")'

    css = re.sub(r'url\("([^"]+\.(?:ttf|otf|woff2?))"\)', inline, css)
    js_path = css_path.with_suffix(".js")
    js = js_path.read_text(encoding="utf-8") if js_path.exists() else ""
    head = f'<style data-entwurf="{css_path.stem}">{css.replace("</", "<\\/")}</style>'
    return head, (f"window.addEventListener('DOMContentLoaded', () => {{\n{js}\n}});" if js else "")


def mit_entwurf(html: str, entwurf: tuple[str, str]) -> str:
    head, js = entwurf
    if not head:
        return html
    html = html.replace("</head>", head + "\n</head>", 1)
    if js:
        html = html.replace("</body>", f"<script>{js}</script>\n</body>", 1)
    return html if "font-src data:" in html else html.replace("default-src 'none'", "default-src 'none'; font-src data:", 1)


def page_echt(key: str) -> str:
    html = build_html(extra_js=f"window.__ECHT_KEY__ = {json.dumps(key)};\n{ECHT}")
    # nur hier: Aufrufe an den eigenen Server erlauben (die App selbst braucht kein Netz)
    return html.replace("default-src 'none'", "default-src 'none'; connect-src 'self'", 1)


def echt_api(out: Path):
    from remmeta.ui.api import Api

    from remmeta.ui.api import expand_paths

    api = Api()
    api.clean_pick_out = lambda: str(out)  # kein Dialog: immer der Ausgabeordner
    api.pick_files = lambda: expand_paths(_dialog("files"))
    api.pick_folder = lambda: expand_paths(_dialog("folder"))
    api.pick_dir = lambda: next(iter(_dialog("folder")), None)
    api.pick_one = lambda: next(iter(_dialog("one")), None)
    return api


_DIALOG_LOCK = threading.Lock()


def _dialog(art: str) -> list[str]:
    """Dateiauswahl des Systems (tkinter) statt pywebview; erscheint vor dem Browser."""
    import tkinter
    from tkinter import filedialog

    with _DIALOG_LOCK:
        root = tkinter.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            if art == "folder":
                res = filedialog.askdirectory(parent=root, title="Ordner wählen")
                return [res] if res else []
            if art == "one":
                res = filedialog.askopenfilename(parent=root, title="Datei wählen")
                return [res] if res else []
            return list(filedialog.askopenfilenames(parent=root, title="Dateien wählen"))
        finally:
            root.destroy()


def _englisch(data: dict) -> dict:
    """Beispieldaten durch denselben Übersetzer wie in der App (Zahlen bleiben deutsch geschrieben)."""
    from remmeta import i18n

    data = json.loads(json.dumps(data))
    before = i18n.language()
    i18n.set_language("en")
    try:
        for f in data["anzeigen"]["files"].values():
            if "report" in f:
                i18n.tr_report(f["report"])
        t = data["uebertragen"]
        for info in t["info"].values():
            info["label"] = i18n.tr(info.get("label"))
        i18n.tr_plan(t["plan"])
        i18n.tr_plan(t["result"])
    finally:
        i18n.set_language(before)
    return data


def page() -> str:
    data = json.loads(DATA.read_text(encoding="utf-8"))
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    english = json.dumps(_englisch(data), ensure_ascii=False).replace("</", "<\\/")
    return build_html(extra_js=f"window.__PREVIEW__ = {payload};\nwindow.__PREVIEW_EN__ = {english};\n{MOCK}")


def serve(html: str, minutes: float, api=None, key: str = "", oeffnen: bool = False) -> None:
    body = html.encode("utf-8")

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            parts = self.path.split("/")
            if api is None or len(parts) != 4 or parts[1] != "api" or not secrets.compare_digest(parts[2], key) \
                    or parts[3] not in ECHT_ERLAUBT:
                self.send_error(404)
                return
            args = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"[]")
            try:
                res = json.dumps(getattr(api, parts[3])(*args), ensure_ascii=False, default=str).encode("utf-8")
            except Exception as e:  # noqa: BLE001 - als Fehler an die Seite
                self.send_error(500, f"{type(e).__name__}: {e}"[:200])
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(res)))
            self.end_headers()
            self.wfile.write(res)

        def do_GET(self):  # noqa: N802
            if self.path.split("?")[0] not in ("/", "/index.html"):
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{srv.server_port}/"
    print(f"Vorschau: {base}  (endet nach {minutes:g} Minuten, Strg+C beendet sofort)")
    for z in ([] if api else ZUSTAENDE):
        print(f"  {base}?z={z}")
    sys.stdout.flush()
    if oeffnen:
        import webbrowser

        webbrowser.open(base + ("?start=1" if api else ""))
    timer = threading.Timer(minutes * 60, srv.shutdown)
    timer.daemon = True
    timer.start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        timer.cancel()
        srv.server_close()
    print("Vorschau beendet.")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--html", metavar="DATEI", help="nur die Seite in DATEI schreiben, keinen Server starten")
    ap.add_argument("--minuten", type=float, default=10, help="Laufzeit des Servers (Standard 10)")
    ap.add_argument("--echt", metavar="AUSGABEORDNER", type=Path,
                    help="echte Python-Seite statt Beispieldaten; bereinigte Kopien kommen in AUSGABEORDNER")
    ap.add_argument("--entwurf", metavar="DATEI.css", type=Path, action="append",
                    help="Gestaltungsentwurf: CSS nach app.css anhängen (dazu DATEI.js, falls vorhanden); mehrfach möglich")
    ap.add_argument("--oeffnen", action="store_true", help="die Vorschau gleich im Standardbrowser öffnen")
    args = ap.parse_args()
    entwurf = entwurf_teile(args.entwurf)
    if args.echt:
        args.echt.mkdir(parents=True, exist_ok=True)
        from remmeta.core import settings

        settings.apply_language()  # wie die App; Einstellungen landen im echten Ordner (REMMETA_CONFIG_DIR ändert ihn)
        key = secrets.token_urlsafe(16)
        serve(mit_entwurf(page_echt(key), entwurf), args.minuten, echt_api(args.echt.resolve()), key, args.oeffnen)
        return 0
    if not DATA.exists():
        print(f"{DATA.name} fehlt: zuerst python scripts/vorschau/ui_preview_data.py", file=sys.stderr)
        return 1
    html = mit_entwurf(page(), entwurf)
    if args.html:
        Path(args.html).write_text(html, encoding="utf-8")
        print(args.html)
        return 0
    serve(html, args.minuten, oeffnen=args.oeffnen)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
