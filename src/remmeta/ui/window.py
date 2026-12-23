"""App-Fenster (pywebview): lädt die Oberfläche als HTML-Text, ohne HTTP-Server und ohne offenen Port.

Windows: Edge WebView2, macOS: WKWebView. Beim Hineinziehen liefert pywebview den vollen Pfad
(``pywebviewFullPath``); die Dateien werden direkt vom Datenträger gelesen.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import threading
import unicodedata
from importlib import resources
from pathlib import Path

from .. import __version__, i18n
from ..core import settings, shellmenu
from .api import Api

TITLE = "remmeta"
ICONS = Path(__file__).with_name("icon")  # erzeugt von scripts/bauen/icon.py
# Skripte der Seite in dieser Reihenfolge. APP_SCRIPTS bilden zusammen einen Block mit gemeinsamen Namen
APP_SCRIPTS = ("app-grund.js", "app-dateien.js", "app-bericht.js", "app-vergleich.js", "app.js")
AREA_SCRIPTS = ("viele.js", "transfer.js", "clean.js")


def _boot_js() -> str:
    """Einstellungen und englische Texte für die Seite (``app-grund.js``, Abschnitt „Sprache“)."""
    data = settings.load() | {"lang": i18n.language(), "systemLang": i18n.system_language(),
                              "shellMenu": shellmenu.enabled(), "shellMenuSupported": shellmenu.supported()}
    return (f"window.__REMMETA_SETTINGS__ = {_script_json(data)};\n"
            f"window.__REMMETA_EN__ = {_script_json(i18n.ui_catalog())};\n"
            # hell/dunkel schon vor dem ersten Zeichnen setzen (danach app.js, applyTheme)
            "(() => { const s = window.__REMMETA_SETTINGS__.theme; document.documentElement.dataset.theme = s === 'dark' || "
            "(s === 'system' && matchMedia('(prefers-color-scheme: dark)').matches) ? 'dark' : 'light'; })();")


def build_html(extra_head: str = "", extra_js: str = "") -> str:
    """index.html mit eingebettetem CSS und JS (eine Seite, keine nachgeladenen Dateien)."""
    static = resources.files("remmeta.ui") / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    if sys.platform != "win32":
        # pywebview ruft die Seite über eval() auf. Qt und WebKit (macOS) unterwerfen das den Regeln der Seite, WebView2
        # nicht. Ohne die Ausnahme erreicht die Oberfläche Python nicht: keine Dateien, keine Einstellungen.
        # Netzwerk und fremde Skriptdateien bleiben auch hier gesperrt (default-src 'none').
        html = html.replace("script-src 'unsafe-inline'", "script-src 'unsafe-inline' 'unsafe-eval'", 1)
    css = (static / "app.css").read_text(encoding="utf-8")
    # Mitgelieferte Schrift (Inter, OFL, fonts/OFL-Inter.txt) als data: einbetten: die Seite lädt keine Dateien nach
    css = re.sub(r'url\("(fonts/[\w.-]+\.ttf)"\)', lambda m: 'url("data:font/ttf;base64,' +
                 base64.b64encode((static / m.group(1)).read_bytes()).decode("ascii") + '")', css)
    app, areas = ("\n".join((static / name).read_text(encoding="utf-8") for name in names)
                  for names in (APP_SCRIPTS, AREA_SCRIPTS))
    js = f'(() => {{\n  "use strict";\n\n{app}}})();\n\n{areas}'
    # Erst die festen Platzhalter, zuletzt die Skripte: so werden Platzhalter-Texte in Dateipfaden (extra_js) nicht
    # ersetzt.
    icon = (ICONS / "remmeta.svg").read_text(encoding="utf-8").strip().replace("<svg ", '<svg aria-hidden="true" ', 1)
    html = html.replace("<!--__ICON__-->", icon)
    html = html.replace("__VERSION__", __version__).replace("<!--__HEAD__-->", f"<script>{_boot_js()}</script>{extra_head}")
    return html.replace("/*__CSS__*/", css).replace("/*__JS__*/", extra_js + "\n" + js)


def _script_json(value) -> str:
    """JSON zum Einbetten in ``<script>``: ``<`` maskieren, sonst beendet ein Pfad wie ``…/</script>/…`` den Block
    (``<!--<script>`` verschluckt ihn)."""
    return json.dumps(value).replace("<", "\\u003c")


def system_dark() -> bool:
    """Steht Windows auf dunkel? (nur für Fensterrahmen und Hintergrund vor dem Laden; die Seite fragt selbst)"""
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def is_dark(theme: str) -> bool:
    return theme == "dark" or (theme == "system" and system_dark())


def apply_title_bar(window, theme: str) -> None:
    """Titelleiste passend zur gewählten Darstellung (Windows; sonst richtet sie sich nach dem System)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        hwnd = ctypes.c_void_p(window.native.Handle.ToInt64())
        on = ctypes.c_int(int(is_dark(theme)))
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(on), 4)  # DWMWA_USE_IMMERSIVE_DARK_MODE
    except Exception:  # noqa: BLE001 - nur Aussehen; „native“ wirft je nach Zustand des Fensters auch .NET-Fehler
        pass


def window_icon() -> str | None:
    """Symbol für Fenster und Taskleiste. macOS nimmt das der App (``remmeta.icns``)."""
    if sys.platform == "darwin":
        return None
    return str(ICONS / ("remmeta.ico" if sys.platform == "win32" else "remmeta.png"))


def _own_taskbar_entry() -> None:
    """Windows: sonst gilt das Fenster in der Taskleiste als Python und wird mit anderen Python-Programmen gruppiert."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("moon-xaxa.remmeta")
    except (OSError, AttributeError):  # nur Aussehen
        pass


def _bind_drop(window, api: Api) -> None:
    from webview.dom import DOMEventHandler

    def on_drop(e):
        files = (e.get("dataTransfer") or {}).get("files") or []
        paths = [f.get("pywebviewFullPath") for f in files if f.get("pywebviewFullPath")]
        if sys.platform == "darwin":
            # macOS liefert „ö“ zerlegt („o“ + Punkte); so stünde es auch im Namen der Kopie und störte unter Windows
            paths = [unicodedata.normalize("NFC", p) for p in paths]
        if paths:
            # Position mitgeben: im Bereich „Übertragen“ entscheidet sie, ob Quelle oder Ziel gemeint ist
            x, y = e.get("clientX"), e.get("clientY")
            pos = f"{float(x)}, {float(y)}" if isinstance(x, (int, float)) and isinstance(y, (int, float)) else "null, null"
            window.evaluate_js(f"window.remmeta && window.remmeta.drop({json.dumps(paths)}, {pos})")
        elif files:
            window.evaluate_js("window.remmeta && window.remmeta.toast(window.remmeta.t("
                               "'Pfad der Datei nicht erhalten. Bitte „Dateien wählen“ benutzen.'))")

    window.dom.document.events.drop += DOMEventHandler(on_drop, prevent_default=True, stop_propagation=True)


def _stop_waiting_after(closed: threading.Event) -> None:
    """macOS und Linux: Schließt man das Fenster, während pywebview auf eine Antwort der Seite wartet, kommt sie nie, und remmeta
    bliebe unsichtbar offen. Dieses Warten endet deshalb mit dem Fenster; alles andere (z. B. Schreiben) läuft zu Ende."""
    gui = sys.modules.get("webview.platforms.qt") or sys.modules.get("webview.platforms.cocoa")
    if gui is None:
        return

    class Waiting(threading.Semaphore):
        def acquire(self, blocking=True, timeout=None):
            if not blocking or timeout is not None:
                return super().acquire(blocking, timeout)
            while not super().acquire(timeout=0.5):
                if closed.is_set():
                    return False
            return True

    gui.Semaphore = Waiting


def run(paths: list[str] | None = None, *, debug: bool = False, selftest: str | None = None,
        area: str | None = None) -> int:
    """Öffnet das Fenster und blockiert, bis es geschlossen wird. ``paths`` werden sofort geladen, im Bereich
    ``area`` (Standard: „Anzeigen“)."""
    import webview

    settings.apply_language()
    theme = settings.load()["theme"]
    api = Api()
    start = _script_json([str(Path(p).absolute()) for p in paths or []])
    extra = f"window.__REMMETA_START__ = {start};"
    if area:
        extra += f"window.__REMMETA_AREA__ = {_script_json(area)};"
    if selftest:
        extra += f"window.__REMMETA_SELFTEST__ = {_script_json(selftest)};"
    _own_taskbar_entry()
    window = webview.create_window(TITLE, html=build_html(extra_js=extra), js_api=api, width=1280, height=840,
                                   min_size=(820, 560), background_color="#151517" if is_dark(theme) else "#F6F6F7", text_select=True)
    api._window = window

    closed = threading.Event()

    def on_loaded():
        _stop_waiting_after(closed)
        _bind_drop(window, api)
        apply_title_bar(window, settings.load()["theme"])

    window.events.loaded += on_loaded
    if selftest:
        api._selftest = {}

    # private_mode: keine Cookies/Speicher auf der Platte; kein http_server (Seite kommt als HTML-Text)
    webview.start(debug=debug, private_mode=True, storage_path=None, icon=window_icon())
    closed.set()
    try:
        from ..core.exiftool import shared

        shared().close()
    except (OSError, ValueError, RuntimeError):  # beim Beenden: der Prozess endet ohnehin mit dem Programm
        pass
    if selftest:
        print(json.dumps(api._selftest, ensure_ascii=False))
        return 0 if api._selftest.get("ok") else 1
    return 0


def main() -> int:
    return run(sys.argv[1:], debug=bool(os.environ.get("REMMETA_DEBUG")))
