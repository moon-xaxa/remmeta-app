"""Bedient das echte Fenster unter macOS wie ein Nutzer: Einstellungen, Ordnerauswahl, Speichern, Hineinziehen aus einem anderen Programm.

    PROGRAMMORDNER/pruefung/python scripts/pruefung/mac_bedienung.py AUSGABEORDNER

Nur für einen Testrechner (.github/workflows/macos.yml): Das Skript bewegt die Maus und macht Bildschirmfotos.
"""

import json
import os
import subprocess
import sys
import threading
import time
import unicodedata
from pathlib import Path

OUT = Path(sys.argv[1]).resolve()

if len(sys.argv) > 2:  # zweiter Prozess: kleines Fenster, aus dem sich eine Datei ziehen lässt (wie der Finder)
    import AppKit
    from PyObjCTools import AppHelper

    class Source(AppKit.NSView):
        def drawRect_(self, rect):
            AppKit.NSColor.orangeColor().set()
            AppKit.NSRectFill(rect)

        def acceptsFirstMouse_(self, event):
            return True

        def mouseDown_(self, event):
            url = AppKit.NSURL.fileURLWithPath_(sys.argv[2])
            item = AppKit.NSDraggingItem.alloc().initWithPasteboardWriter_(url)
            item.setDraggingFrame_contents_(self.bounds(), AppKit.NSImage.alloc().initWithSize_((40, 40)))
            self.beginDraggingSessionWithItems_event_source_([item], event, self)

        def draggingSession_sourceOperationMaskForDraggingContext_(self, session, context):
            return AppKit.NSDragOperationCopy

    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(1)
    top = AppKit.NSScreen.mainScreen().frame().size.height
    win = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(((0, top - 130), (80, 80)), 0, 2, False)
    win.setLevel_(AppKit.NSStatusWindowLevel)
    win.setContentView_(Source.alloc().initWithFrame_(((0, 0), (80, 80))))
    win.orderFrontRegardless()
    AppHelper.runEventLoop()
    sys.exit()

os.environ["REMMETA_CONFIG_DIR"] = str(OUT / "einstellungen")
import AppKit  # noqa: E402
import Quartz  # noqa: E402
import webview  # noqa: E402
from PyObjCTools import AppHelper  # noqa: E402

from remmeta.ui import window as ui  # noqa: E402

results: dict[str, object] = {}
created = {}
original = webview.create_window


def create(*args, **kwargs):
    created["w"] = original(*args, **kwargs)
    created["w"].events.loaded += lambda: threading.Thread(target=scenario, daemon=True).start()
    return created["w"]


webview.create_window = create


def shot(name: str) -> None:
    subprocess.run(["screencapture", "-x", str(OUT / f"{name}.png")], check=False)


def mouse(kind: int, x: float, y: float) -> None:
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateMouseEvent(None, kind, (x, y), 0))
    time.sleep(0.03)


def drag(file: Path, x1: float, y1: float) -> None:
    source = subprocess.Popen([sys.executable, __file__, str(OUT), str(file)])
    time.sleep(2.5)
    x0, y0 = 40, 90
    mouse(Quartz.kCGEventMouseMoved, x0, y0)
    mouse(Quartz.kCGEventLeftMouseDown, x0, y0)
    for i in range(1, 31):
        mouse(Quartz.kCGEventLeftMouseDragged, x0 + (x1 - x0) * i / 30, y0 + (y1 - y0) * i / 30)
    time.sleep(0.5)
    shot("ziehen")
    mouse(Quartz.kCGEventLeftMouseUp, x1, y1)
    time.sleep(4)
    source.terminate()


def scenario() -> None:
    w = created["w"]
    js = w.evaluate_js
    try:
        time.sleep(1.5)
        start = js("document.documentElement.dataset.theme")
        want = "dark" if start == "light" else "light"
        js("document.querySelector('#open-settings').click()")
        js(f"document.querySelector('input[name=theme][value={want}]').click()")
        js("document.querySelector('input[name=language][value=en]').click()")
        js("document.querySelector('#set-backup').click()")
        time.sleep(1.5)
        results["darstellung"] = js("document.documentElement.dataset.theme") == want
        results["sprache"] = js("document.querySelector('#set-title').textContent") == "Settings"
        saved = json.loads((OUT / "einstellungen" / "settings.json").read_text("utf-8"))
        results["gespeichert"] = saved == {"language": "en", "theme": want, "backup": "off"}
        shot("einstellungen")
        js("document.querySelector('.set-close').click()")

        js("window.__pick = 'offen'; window.remmeta.api().then(a => a.pick_folder()).then(r => { window.__pick = JSON.stringify(r); })")
        time.sleep(3)
        shot("ordnerauswahl")
        results["ordnerauswahl_offen"] = AppKit.NSApplication.sharedApplication().modalWindow() is not None
        AppHelper.callAfter(AppKit.NSApplication.sharedApplication().abortModal)
        time.sleep(1.5)
        results["ordnerauswahl_zurueck"] = js("window.__pick") != "offen"

        zerlegt = unicodedata.normalize("NFD", "Übung 100% ä.png")  # so liegen ältere Dateien auf dem Datenträger
        (OUT / zerlegt).write_bytes((OUT / "bild.png").read_bytes())
        for name, area in (("bild.png", "anzeigen"), ("Größe ö 1.png", "bereinigen"), (zerlegt, "bereinigen")):
            js(f"window.remmeta.setMode('{area}')")
            drag(OUT / name, w.x + w.width / 2 + 120, w.y + w.height / 2)
            results[f"gezogen_{len(results)}"] = unicodedata.normalize("NFC", name) in js("document.body.innerText")
            shot(f"nach_ziehen_{len(results)}")

        # Speichern in „Anzeigen“, auf Deutsch (Dateifilter mit Bindestrich lehnte pywebview ab): Dialog mit OK beenden
        js("window.remmeta.changeSetting('language', 'de')")
        js("window.remmeta.openPath(window.remmeta._state.files[0].path)")
        time.sleep(4)
        for i, ext in enumerate(("html", "json", "txt")):
            js(f"document.querySelectorAll('#view .save-as button')[{i}].click()")
            time.sleep(2.5)
            shot(f"speichern_{ext}")
            results[f"speichern_{ext}_offen"] = AppKit.NSApplication.sharedApplication().modalWindow() is not None
            AppHelper.callAfter(AppKit.NSApplication.sharedApplication().stopModalWithCode_, 1)
            time.sleep(1.5)
            toast = js("document.querySelector('#toast').textContent") or ""
            target = Path(toast.removeprefix("Gespeichert: "))
            results[f"speichern_{ext}"] = target.suffix == f".{ext}" and target.is_file() and target.stat().st_size > 500
            if not results[f"speichern_{ext}"]:
                results["fehler"] = f"Speichern {ext}: {toast}"
    except Exception as e:  # noqa: BLE001 - Testskript: Fehler ins Ergebnis
        results["fehler"] = repr(e)
    w.destroy()


ui.run([])
print(json.dumps(results, ensure_ascii=False))
sys.exit(0 if results and "fehler" not in results and all(results.values()) else 1)
