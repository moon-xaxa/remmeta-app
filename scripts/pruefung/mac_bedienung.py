"""Bedient das echte Fenster unter macOS wie ein Nutzer: Einstellungen, Ordnerauswahl, Speichern, Hineinziehen aus einem anderen Programm,
„Übertragen“ auf Quelle und Ziel, „Im Ordner zeigen“ und Fortschritt bei einer großen Datei.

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


def wait_for(check, seconds: float = 20):
    """Ergebnis von ``check``, sobald es stimmt, sonst das letzte."""
    end = time.time() + seconds
    while not (value := check()) and time.time() < end:
        time.sleep(0.3)
    return value


def finder_windows() -> set[int]:
    found = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID) or []
    return {x["kCGWindowNumber"] for x in found if x.get("kCGWindowOwnerName") == "Finder" and x.get("kCGWindowLayer") == 0}


def close_finder_windows() -> None:
    subprocess.run(["killall", "Finder"], check=False)  # Testrechner; der Finder startet von selbst neu, ohne Fenster
    wait_for(lambda: not finder_windows())
    time.sleep(2)


def transfer_and_reveal(w) -> None:
    """Quelle und Ziel mit der Maus auf ihre Felder ziehen, übertragen, Sicherung und bereinigte Kopie im Finder zeigen."""
    from PIL import Image

    js = w.evaluate_js
    exif = Image.Exif()
    exif.get_ifd(0x8769)[0x9003] = "2024:05:06 07:08:09"
    source, target = OUT / "quelle.jpg", OUT / "ziel ö.jpg"
    Image.new("RGB", (64, 48), (40, 120, 200)).save(source, exif=exif)
    Image.new("RGB", (64, 48), (40, 120, 200)).save(target)
    js("window.remmeta.changeSetting('backup', 'on')")
    js("window.remmeta.setMode('uebertragen')")
    time.sleep(1)
    bar = w.height - js("window.innerHeight")
    for file, zone in ((source, "source"), (target, "target")):
        x, y = json.loads(js(f"(() => {{ const r = document.querySelector('[data-zone={zone}]').getBoundingClientRect();"
                             " return JSON.stringify([r.x + r.width / 2, r.y + r.height / 2]); })()"))
        drag(file, w.x + x, w.y + bar + y)
        name = js(f"(window.remmetaTransfer._state.{zone} || {{}}).name") or ""
        results[f"uebertragen_{zone}"] = unicodedata.normalize("NFC", name) == file.name
    wait_for(lambda: js("!!document.querySelector('#transfer .tr-foot .btn-strong:not([disabled])')"))
    shot("uebertragen_vorher")
    js("document.querySelector('#transfer .tr-foot .btn-strong').click()")
    wait_for(lambda: js("!!document.querySelector('#transfer .tr-result')"))
    shot("uebertragen_nachher")
    results["uebertragen_datum"] = Image.open(target).getexif().get_ifd(0x8769).get(0x9003) == "2024:05:06 07:08:09"
    results["uebertragen_sicherung"] = (OUT / "ziel ö_remmeta-backup.jpg").is_file()

    press = "[...document.querySelectorAll('{0} button')].find(b => b.textContent === '{1}').click()"
    for area, label in (("#transfer", "Sicherung im Ordner zeigen"), ("#clean", "Im Ordner zeigen")):
        if area == "#clean":
            js("window.remmeta.setMode('bereinigen')")
            js("document.querySelector('#clean .tr-foot .btn-strong').click()")
            wait_for(lambda: js("!!document.querySelector('.cl-result')"), 40)
        close_finder_windows()
        js(press.format(area, label))
        results[f"finder_{area[1:]}"] = bool(wait_for(finder_windows))
        time.sleep(1.5)
        shot(f"finder_{area[1:]}")
    close_finder_windows()


def big_file(w) -> None:
    """Fortschritt innerhalb einer großen Datei: Die Abfrage muss neben der laufenden Untersuchung durchkommen."""
    js = w.evaluate_js
    big = OUT / "gross.bin"
    with open(big, "wb") as fh:
        for _ in range(60):
            fh.write(os.urandom(10_000_000))
    js("window.remmeta.setMode('anzeigen')")
    js(f"window.remmeta.openPath({json.dumps(str(big))})")
    seen: list[str] = []
    for _ in range(100):
        text = js("(document.querySelector('#view [data-progress]:not([hidden])') || {}).textContent || ''")
        if text and text not in seen:
            seen.append(text)
        if js("window.remmeta._state.files.some(f => f.name === 'gross.bin' && f.status === 'done')"):
            break
        time.sleep(0.3)
    results["fortschritt"] = len(seen) >= 2
    print("Fortschritt:", seen)
    big.unlink()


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
        transfer_and_reveal(w)
        big_file(w)
    except Exception as e:  # noqa: BLE001 - Testskript: Fehler ins Ergebnis
        results["fehler"] = repr(e)
    w.destroy()


ui.run([])
print(json.dumps(results, ensure_ascii=False))
sys.exit(0 if results and "fehler" not in results and all(results.values()) else 1)
