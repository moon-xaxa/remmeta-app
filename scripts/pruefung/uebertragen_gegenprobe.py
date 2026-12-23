"""Gegenprobe „Übertragen“ mit echten Dateipaaren (TB1d2), unabhängig von der Nachprüfung in remmeta.

Je Paar wird das Ziel in den Ausgabeordner kopiert (das Original bleibt unberührt), dann überträgt remmeta wie die CLI
(``build_plan`` + ``apply_plan``). Danach prüft das Skript selbst:

1. **Spurdaten unverändert:** ffmpeg ``streamhash`` (MD5 je Spur, Bild und Ton) und ExifTools ``ImageDataHash``
   vorher/nachher; dazu Spurenzahl und Dauer laut ffprobe.
2. **Aufnahmedatum:** Zeitpunkt der Quelle (eigene Ableitung) gegen jedes Datumsfeld, das im Ziel danach steht.
3. **Ort und Gerät:** GPS (``Composite:GPSLatitude/Longitude``) und ``Make``/``Model`` der Quelle im Ziel.
4. **Nichts verloren:** Felder des Ziels, die vorher da waren und danach fehlen.
5. **Was andere Programme sehen:** MediaInfo (General-Spur) vorher/nachher bei Video und Audio.

Aufruf: ``python scripts/pruefung/uebertragen_gegenprobe.py PAARE.json AUSGABEORDNER``. ``PAARE.json`` ist eine Liste von
``{"name", "quelle", "ziel", "preset"[, "zweimal": true]}`` (Pfade relativ zur JSON-Datei oder absolut). Die Liste
liegt bei den Testdateien, nicht im Repo (TESTLISTE.md Abschnitt 1.2). Ausgabe: Kurzbericht auf der Konsole und
``ergebnis.json`` im Ausgabeordner.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from remmeta.core import mediainfo, tools  # noqa: E402
from remmeta.core.exiftool import ExifTool, ExifToolError  # noqa: E402
from remmeta.transfer import apply_plan, build_plan  # noqa: E402

READ = ("-j", "-a", "-G1", "-api", "QuickTimeUTC", "-api", "LargeFileSupport=1")
SKIP = re.compile(r"^(System|File|ExifTool|Composite)(:|$)")
DATUMSFELD = re.compile(r"(CreateDate|CreationDate|DateTimeOriginal|DateCreated|RecordingTime|ContentCreateDate|"
                        r"^Date$|DateUTC|DateRecorded|DateTimeDigitized)$", re.I)
ZEIT = re.compile(r"^(\d{4})[:-](\d\d)[:-](\d\d)[ T](\d\d):(\d\d)(?::(\d\d))?(?:\.\d+)?\s*(Z|[+-]\d\d:?\d\d)?$")
MI_FELD = re.compile(r"date|xyz|location|iso6709|make|model|title|comment|description|artist|performer|copyright|"
                     r"encoded_library|writing_application|software", re.I)
# Quell-Felder für den Aufnahmezeitpunkt, beste zuerst (eigene Liste, nicht die von remmeta)
QUELL_DATUM = ("Keys:CreationDate", "ExifIFD:DateTimeOriginal", "XMP-exif:DateTimeOriginal",
               "XMP-photoshop:DateCreated", "ItemList:ContentCreateDate", "Vorbis:Date", "ID3v2_4:RecordingTime",
               "RIFF:DateCreated", "QuickTime:CreateDate", "Matroska:DateTimeOriginal")


def zeit(v) -> tuple[dt.datetime, bool] | None:
    """(Zeitpunkt, hat_Zone). Ohne Zone: naive Ortszeit."""
    m = ZEIT.match(str(v).strip())
    if not m or m.group(1) == "0000":
        return None
    y, mo, d, h, mi, s, z = m.groups()
    t = dt.datetime(int(y), int(mo), int(d), int(h), int(mi), int(s or 0))
    if z:
        if z == "Z":
            tz = dt.timezone.utc
        else:
            z = z.replace(":", "")
            sign = 1 if z[0] == "+" else -1
            tz = dt.timezone(sign * dt.timedelta(hours=int(z[1:3]), minutes=int(z[3:5])))
        return t.replace(tzinfo=tz), True
    return t, False


def quell_zeit(src: dict) -> tuple[str, dt.datetime, bool] | None:
    for k in QUELL_DATUM:
        if k in src and (z := zeit(src[k])):
            t, zone = z
            if k == "ExifIFD:DateTimeOriginal" and not zone and (off := src.get("ExifIFD:OffsetTimeOriginal")):
                z2 = zeit(f"{src[k]}{off}")
                if z2:
                    t, zone = z2
            return k, t, zone
    return None


def gleiche_zeit(q: tuple[dt.datetime, bool], z: tuple[dt.datetime, bool]) -> bool:
    (tq, zq), (tz, zz) = q, z
    if zq and zz:
        return abs((tq - tz).total_seconds()) < 1.5
    # eine Seite ohne Zone: Ortszeit vergleichen
    a = tq.replace(tzinfo=None) if not zq else tq.replace(tzinfo=None)
    b = tz.replace(tzinfo=None)
    return abs((a - b).total_seconds()) < 61  # ID3v2.3/Minuten-Genauigkeit


def ffmpeg_hashes(path: Path) -> dict[str, str] | str:
    try:
        r = tools.run("ffmpeg", ["-v", "error", "-i", str(path), "-map", "0:v?", "-map", "0:a?", "-c", "copy",
                                 "-f", "streamhash", "-hash", "md5", "-"], timeout=600)
    except Exception as e:  # gesperrt (Smart App Control) o. ä.
        return f"ffmpeg nicht nutzbar: {e}"
    out = {}
    for line in r.stdout.decode(errors="replace").splitlines():
        parts = line.split(",")
        if len(parts) >= 3:
            out[f"{parts[0]},{parts[1]}"] = parts[2]
    return out or f"ffmpeg ohne Ergebnis: {r.stderr.decode(errors='replace')[-200:]}"


def ffprobe_info(path: Path) -> dict | str:
    try:
        r = tools.run("ffprobe", ["-v", "error", "-show_entries", "format=duration:stream=codec_type,codec_name",
                                  "-of", "json", str(path)], timeout=120)
        d = json.loads(r.stdout or b"{}")
    except Exception as e:
        return f"ffprobe nicht nutzbar: {e}"
    return {"spuren": [f"{s.get('codec_type')}/{s.get('codec_name')}" for s in d.get("streams", [])],
            "dauer": round(float(d.get("format", {}).get("duration", 0) or 0), 2)}


def mi_general(path: Path) -> dict:
    try:
        data = mediainfo.read(path)
    except Exception as e:
        return {"fehler": str(e)}
    for t in data.get("tracks", []):
        if t.get("track_type") == "General":
            return {k: str(v)[:80] for k, v in t.items() if MI_FELD.search(k) and not k.startswith("other_")
                    and "file_" not in k}
    return {}


def lies(et: ExifTool, p: Path, numeric: bool = False) -> dict:
    try:
        return et.read(p, args=READ, numeric=numeric)
    except ExifToolError as e:
        return {"_fehler": str(e)}


def bild_hash(et: ExifTool, p: Path) -> str | None:
    try:
        d = et.read(p, args=("-j", "-G1", "-api", "ImageHashType=MD5", "-ImageDataHash"))
    except ExifToolError:
        return None
    return next((v for k, v in d.items() if k.endswith("ImageDataHash")), None)


BILDCODEC = re.compile(r"/(mjpeg|png|hevc|av1|webp|gif|tiff|bmp)$")


def ist_av(info) -> bool:
    """Echtes Video/Audio: Dauer > 0 (Einzelbilder liest ffmpeg auch als Spur, die ganze Datei als ein Paket)."""
    return isinstance(info, dict) and bool(info["spuren"]) and info["dauer"] > 0 and not all(
        BILDCODEC.search(s) for s in info["spuren"])


def pruefe(et: ExifTool, paar: dict, basis: Path, aus: Path) -> dict:
    src = (basis / paar["quelle"]).resolve()
    orig = (basis / paar["ziel"]).resolve()
    ordner = aus / paar["name"]
    ordner.mkdir(parents=True, exist_ok=True)
    ziel = ordner / orig.name
    shutil.copy2(orig, ziel)
    e: dict = {"name": paar["name"], "quelle": src.name, "ziel": orig.name, "preset": paar["preset"], "befunde": []}
    bef = e["befunde"]

    s_disp, s_num = lies(et, src), lies(et, src, True)
    vorher = lies(et, ziel)
    probe_v = ffprobe_info(ziel)
    av = ist_av(probe_v)
    hash_v = ffmpeg_hashes(ziel) if av else None
    bh_v = bild_hash(et, ziel)
    mi_v = mi_general(ziel) if av else None
    groesse_v = ziel.stat().st_size

    durchgaenge = 2 if paar.get("zweimal") else 1
    for i in range(durchgaenge):
        plan = build_plan(src, ziel, preset=paar["preset"])
        if plan.error:
            e["remmeta"] = f"Fehler: {plan.error}"
            return e
        res = apply_plan(plan, et=et, recent_seconds=0)
        if i == 0:
            groesse_1 = ziel.stat().st_size
    e["remmeta"] = res.message
    if res.errors and not res.ok:
        bef.append(f"nichts übertragen: {res.errors[0][:120]}")
    e["remmeta_fehler"] = res.errors
    e["remmeta_warnungen"] = res.warnings
    e["hinweise"] = plan.hints
    e["zeilen"] = [{"feld": r.label, "status": r.status, "quelle": r.source_text[:70], "ergebnis": r.result[:90]}
                   for r in plan.rows if r.selected]
    nicht = [f"{r.label}: {r.reason}" for r in plan.rows if r.available and not r.writable and not r.fs_which]
    e["nicht_speicherbar"] = nicht
    if durchgaenge == 2:
        e["groesse"] = [groesse_v, groesse_1, ziel.stat().st_size]
        if ziel.stat().st_size != groesse_1:
            bef.append(f"zweites Übertragen ändert die Größe ({groesse_1} → {ziel.stat().st_size})")

    nachher, nachher_num = lies(et, ziel), lies(et, ziel, True)
    if "_fehler" in nachher:
        bef.append(f"Ziel danach nicht lesbar: {nachher['_fehler']}")
        return e

    # 1. Spurdaten
    if av:
        probe_n = ffprobe_info(ziel)
        if probe_n != probe_v:
            bef.append(f"ffprobe: vorher {probe_v}, nachher {probe_n}")
        hash_n = ffmpeg_hashes(ziel)
        if isinstance(hash_v, str) or isinstance(hash_n, str):
            e["spurdaten"] = hash_v if isinstance(hash_v, str) else hash_n
        elif hash_v != hash_n:
            bef.append(f"Spurdaten geändert: {hash_v} → {hash_n}")
            e["spurdaten"] = "GEÄNDERT"
        else:
            e["spurdaten"] = f"gleich ({len(hash_v)} Spuren)"
    bh_n = bild_hash(et, ziel)
    if bh_v and bh_n != bh_v:
        bef.append("ImageDataHash geändert")
    e["image_data_hash"] = "gleich" if bh_v and bh_v == bh_n else ("–" if not bh_v else "GEÄNDERT")

    # 2. Aufnahmedatum
    qz = quell_zeit(s_disp)
    e["datum_quelle"] = f"{qz[0]} = {s_disp[qz[0]]}" if qz else "–"
    daten = {}
    for k, v in nachher.items():
        if SKIP.match(k) or not DATUMSFELD.search(k.split(":", 1)[-1]):
            continue
        z = zeit(v)
        if not z:
            continue
        neu = vorher.get(k) != v
        ok = gleiche_zeit((qz[1], qz[2]), z) if qz else None
        daten[k] = {"wert": v, "neu": neu, "passt": ok}
    e["datum_ziel"] = daten
    if qz and "datum" in paar["preset"] + "alles":
        falsch = [f"{k}={d['wert']}" for k, d in daten.items() if d["neu"] and d["passt"] is False]
        if falsch:
            bef.append("Datum weicht ab: " + "; ".join(falsch))
        if not any(d["passt"] for d in daten.values()):
            bef.append("kein Datumsfeld im Ziel trägt den Aufnahmezeitpunkt der Quelle")
        alt = [f"{k}={d['wert']}" for k, d in daten.items() if not d["neu"] and d["passt"] is False]
        if alt:
            e["datum_alt_geblieben"] = alt

    # 3. Ort und Gerät
    lat, lon = s_num.get("Composite:GPSLatitude"), s_num.get("Composite:GPSLongitude")
    if lat is not None and lon is not None and paar["preset"] in ("datum-ort", "alles"):
        tl, tlo = nachher_num.get("Composite:GPSLatitude"), nachher_num.get("Composite:GPSLongitude")
        if tl is None:
            e["gps"] = "fehlt im Ziel"
        else:
            d = max(abs(float(tl) - float(lat)), abs(float(tlo) - float(lon)))
            e["gps"] = f"Abweichung {d:.6f}°"
            if d > 1e-4:
                bef.append(f"GPS weicht ab: Quelle {lat},{lon} Ziel {tl},{tlo}")
    if paar["preset"] == "alles":
        for feld in ("Make", "Model"):
            sv = {v for k, v in s_disp.items() if k.endswith(":" + feld) and not SKIP.match(k)}
            tv = {v for k, v in nachher.items() if k.endswith(":" + feld) and not SKIP.match(k)}
            if sv:
                e[feld.lower()] = "übernommen" if sv & tv else f"fehlt (Quelle {len(sv)} Wert(e))"

    # 4. Verloren
    weg = sorted(k for k in vorher if k not in nachher and not SKIP.match(k) and k != "SourceFile")
    if weg:
        bef.append(f"{len(weg)} Felder des Ziels fehlen danach: {', '.join(weg[:12])}")
    e["neue_felder"] = len([k for k in nachher if k not in vorher and not SKIP.match(k)])

    # 5. MediaInfo
    if av:
        mi_n = mi_general(ziel)
        e["mediainfo"] = {k: [mi_v.get(k), mi_n.get(k)] for k in sorted(set(mi_v) | set(mi_n))
                          if mi_v.get(k) != mi_n.get(k)}
    return e


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("paare", type=Path)
    ap.add_argument("ausgabe", type=Path)
    ap.add_argument("--nur", help="nur Paare, deren Name damit beginnt")
    a = ap.parse_args()
    paare = json.loads(a.paare.read_text(encoding="utf-8"))
    a.ausgabe.mkdir(parents=True, exist_ok=True)
    ergebnisse = []
    with ExifTool() as et:
        for p in paare:
            if a.nur and not p["name"].startswith(a.nur):
                continue
            try:
                r = pruefe(et, p, a.paare.parent, a.ausgabe)
            except Exception as ex:  # noqa: BLE001 - Gegenprobe soll weiterlaufen
                r = {"name": p["name"], "absturz": f"{type(ex).__name__}: {ex}", "befunde": ["ABSTURZ"]}
            ergebnisse.append(r)
            mark = "OK " if not r["befunde"] else "!! "
            print(f"{mark}{r['name']:28} {r.get('remmeta', r.get('absturz', ''))}")
            for b in r["befunde"]:
                print(f"     - {b}")
    (a.ausgabe / "ergebnis.json").write_text(json.dumps(ergebnisse, ensure_ascii=False, indent=1, default=str),
                                             encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
