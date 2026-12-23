"""Robustheitstest (TA2): kaputte Varianten vieler Dateien durch „Anzeigen“ schicken.

Aufruf:
    python scripts/pruefung/robustheit.py KORPUS AUSGABE [--workers 4] [--timeout 90] [--langsam 15] [--nur MUSTER]

KORPUS ist ein Ordner mit heilen Beispieldateien, z. B. alle Testdateien der Suite:
    pytest -q --basetemp=<ordner> -p no:cacheprovider
Aus jeder Datei (≤ 8 MB, doppelte Inhalte einmal) entstehen Varianten: heil (Gegenprobe), leer, nur Kopf, halb, fast ganz,
Kopf verfälscht, verrauscht, falsche Endung, ohne Endung. Jede Variante läuft in einem eigenen Arbeitsprozess
(mit ExifTool usw.); hängt einer länger als --timeout, wird er beendet und als „hängt“ gemeldet.

Ausgabe: AUSGABE/ergebnis.jsonl (eine Zeile je Variante) und eine Zusammenfassung auf der Konsole:
Abstürze, Hänger, langsame Dateien, Fehler aus Analysemodulen (nach Modul und Ausnahme gruppiert).
Die Varianten bleiben in AUSGABE/varianten liegen, damit sich Funde nachstellen lassen.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import queue
import random
import subprocess
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path

MAX_SIZE = 8 * 1024 * 1024


def _variants(data: bytes, ext: str, other_ext: str, seed: int) -> dict[str, tuple[bytes, str]]:
    rnd = random.Random(seed)
    n = len(data)
    out: dict[str, tuple[bytes, str]] = {"heil": (data, ext)}  # Gegenprobe: keine Fehler, kein Schadenshinweis
    if n > 16:
        out["kopf16"] = (data[:16], ext)
        out["haelfte"] = (data[:n // 2], ext)
        out["fast"] = (data[:max(17, n - max(1, n // 50))], ext)
        head = bytearray(data)
        for i in range(4, min(n, 600)):  # Signatur (4 Byte) bleibt, damit der passende Leser drankommt
            if rnd.random() < 0.15:
                head[i] = rnd.randrange(256)
        out["kopf_kaputt"] = (bytes(head), ext)
        noisy = bytearray(data)
        for _ in range(max(4, n // 200)):
            i = rnd.randrange(4, n)
            noisy[i] = rnd.randrange(256)
        out["verrauscht"] = (bytes(noisy), ext)
    out["falsche_endung"] = (data, other_ext)
    out["ohne_endung"] = (data, "")
    return out


def build(korpus: Path, ziel: Path, muster: str | None) -> list[dict]:
    files: dict[str, Path] = {}
    for p in sorted(korpus.rglob("*")):
        if not p.is_file() or p.stat().st_size > MAX_SIZE or (muster and muster not in p.name):
            continue
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        files.setdefault(digest, p)
    exts = sorted({p.suffix.lower() for p in files.values() if p.suffix})
    jobs: list[dict] = []
    for ext in exts:  # leere Datei je Endung einmal
        d = ziel / "varianten" / f"leer{ext}"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"leer{ext}").write_bytes(b"")
        jobs.append({"quelle": f"(leer){ext}", "variante": "leer", "pfad": str(d / f"leer{ext}")})
    for i, (digest, p) in enumerate(files.items()):
        ext = p.suffix.lower()
        other = exts[(exts.index(ext) + len(exts) // 2) % len(exts)] if ext in exts else ".pdf"
        data = p.read_bytes()
        for name, (content, e) in _variants(data, ext, other, int(digest[:8], 16)).items():
            d = ziel / "varianten" / f"{i:04d}_{name}"
            d.mkdir(parents=True, exist_ok=True)
            out = d / (p.stem + e)
            out.write_bytes(content)
            jobs.append({"quelle": str(p.relative_to(korpus)), "variante": name, "pfad": str(out)})
    return jobs


# --- Arbeitsprozess -------------------------------------------------------------------------------

def worker() -> None:
    """Liest Pfade von stdin, schreibt je Pfad eine JSON-Zeile nach stdout."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
    import traceback

    from remmeta.inspect.render import render_text
    from remmeta.inspect.runner import inspect_path
    from remmeta.inspect.summary import summarize
    from remmeta.ui.api import report_payload

    for line in sys.stdin:
        path = line.strip()
        if not path:
            continue
        t0 = time.perf_counter()
        res: dict = {"pfad": path}
        try:
            r = inspect_path(path)
            render_text(r, full=True)  # Darstellung muss auch klappen
            json.dumps(report_payload(r))  # Daten fürs App-Fenster
            s = summarize(r)
            from remmeta.inspect.summary import damage_hints
            res["schaden"] = damage_hints(r)[:3]
            hinweise = [str(fl.value) for fs in r.groups.values() for fl in fs if fl.name == "Hinweis"]
            res.update(art=r.kind, label=r.label, fehler=[e for x in r.walk() for e in x.errors],
                       warnungen=r.warnings[:12], hinweise=hinweise[:12], befund=s.verdict, stufe=s.level,
                       kinder=sum(1 for _ in r.walk()) - 1)
        except Exception as e:  # noqa: BLE001
            res["absturz"] = f"{type(e).__name__}: {e}"
            res["trace"] = traceback.format_exc()[-1500:]
        res["sek"] = round(time.perf_counter() - t0, 2)
        print(json.dumps(res, ensure_ascii=False), flush=True)


# --- Steuerung ------------------------------------------------------------------------------------

def _supervise(jobs: list[dict], timeout: float, results: list[dict], lock: threading.Lock) -> None:
    i = 0
    while i < len(jobs):
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        proc = subprocess.Popen([sys.executable, "-X", "utf8", __file__, "--worker"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, text=True,
                                encoding="utf-8")
        q: queue.Queue = queue.Queue()
        threading.Thread(target=lambda proc=proc, q=q: [q.put(x) for x in proc.stdout] + [q.put(None)], daemon=True).start()
        while i < len(jobs):
            job = jobs[i]
            proc.stdin.write(job["pfad"] + "\n")
            proc.stdin.flush()
            try:
                line = q.get(timeout=timeout)
            except queue.Empty:
                line = None
                res = {"haengt": True, "sek": timeout}
            else:
                res = json.loads(line) if line else {"absturz": "Arbeitsprozess beendet", "sek": 0}
            with lock:
                results.append({**job, **res})
                print(f"[{len(results)}] {job['variante']:14} {res.get('sek', 0):6.1f}s  {job['quelle']}",
                      flush=True)
            i += 1
            if line is None or "absturz" in res and res["absturz"] == "Arbeitsprozess beendet":
                break
        proc.kill()
        proc.wait()


def main() -> None:
    if "--worker" in sys.argv:
        worker()
        return
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("korpus", type=Path)
    ap.add_argument("ziel", type=Path)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--timeout", type=float, default=90)
    ap.add_argument("--langsam", type=float, default=15)
    ap.add_argument("--nur", help="nur Dateien, deren Name dies enthält")
    a = ap.parse_args()
    jobs = build(a.korpus, a.ziel, a.nur)
    print(f"{len(jobs)} Varianten", flush=True)
    results: list[dict] = []
    lock = threading.Lock()
    threads = [threading.Thread(target=_supervise, args=(jobs[k::a.workers], a.timeout, results, lock))
               for k in range(a.workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with open(a.ziel / "ergebnis.jsonl", "w", encoding="utf-8") as fh:
        for r in results:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    report(results, a.langsam)


def _silent(r: dict) -> bool:
    """Abgeschnittene Datei ohne jeden Hinweis auf die Beschädigung?"""
    if r["variante"] not in ("kopf16", "haelfte") or "absturz" in r or r.get("haengt"):
        return False
    return not r.get("schaden") and not r.get("fehler")


def report(results: list[dict], langsam: float) -> None:
    crash = [r for r in results if "absturz" in r]
    hang = [r for r in results if r.get("haengt")]
    slow = sorted((r for r in results if r.get("sek", 0) > langsam and not r.get("haengt")),
                  key=lambda r: -r["sek"])
    errs: dict[str, list[str]] = defaultdict(list)
    for r in results:
        for e in r.get("fehler", []):
            mod, _, rest = e.partition(": ")
            key = f"{mod}: {rest.split(':', 1)[0]}"
            errs[key].append(f"{r['variante']} {r['quelle']} – {rest[:160]}")
    print(f"\n=== {len(results)} Varianten, {len(crash)} Abstürze, {len(hang)} Hänger, {len(slow)} langsam, "
          f"{sum(len(v) for v in errs.values())} Modulfehler ===")
    for r in crash:
        print(f"ABSTURZ {r['variante']} {r['quelle']}: {r['absturz']}\n{r.get('trace', '')}")
    for r in hang:
        print(f"HÄNGT {r['variante']} {r['quelle']}  ({r['pfad']})")
    for r in slow[:30]:
        print(f"LANGSAM {r['sek']:.1f}s {r['variante']} {r['quelle']}")
    healthy = [r for r in results if r["variante"] == "heil" and (r.get("schaden") or r.get("fehler"))]
    print(f"\nHeile Dateien mit Schadenshinweis oder Modulfehler ({len(healthy)}):")
    for r in healthy:
        print(f"   {r['quelle']}: {(r.get('schaden') or r.get('fehler'))[0][:200]}")
    silent: dict[str, list[str]] = defaultdict(list)
    for r in results:
        if _silent(r):
            silent[r.get("art", "?")].append(f"{r['variante']} {r['quelle']}")
    print(f"\nAbgeschnitten ohne Hinweis ({sum(map(len, silent.values()))}), nach erkannter Art:")
    for art, items in sorted(silent.items(), key=lambda kv: -len(kv[1])):
        print(f"   {art}: {len(items)}  z. B. {items[0]}")
    for key, items in sorted(errs.items(), key=lambda kv: -len(kv[1])):
        print(f"\n{key}  ({len(items)}×)")
        for x in items[:4]:
            print(f"   {x}")


if __name__ == "__main__":
    main()
