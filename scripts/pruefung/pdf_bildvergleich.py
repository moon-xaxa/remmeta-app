"""PDF bereinigen und Original und Kopie als Bild vergleichen (nur Windows: zeichnet mit dem eingebauten Windows.Data.Pdf).

    python scripts/pruefung/pdf_bildvergleich.py ORDNER … [--seiten 4] [--prozesse 6] [--bilder ORDNER]

Schreibt nur in einen Temp-Ordner; ``--bilder`` legt abweichende Seiten (vorher, nachher) dort ab.
Abweichungen sind erwartet, wo sichtbare Anmerkungen entfernt wurden (Textfelder, Stempel, Formulare).
"""

from __future__ import annotations

import argparse
import base64
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

RENDER = r"""
$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
[void][Windows.Data.Pdf.PdfDocument,Windows.Data.Pdf,ContentType=WindowsRuntime]
$m = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 }
$op = $m | Where-Object { $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
$act = $m | Where-Object { $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' } | Select-Object -First 1
function Wait-Op($o, $t) { $x = $op.MakeGenericMethod($t).Invoke($null, @($o)); $x.Wait(); $x.Result }
$dir = $env:PDF_DIR
foreach ($name in 'vorher','nachher') {
  try {
    $f = Wait-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync("$dir\$name.pdf")) ([Windows.Storage.StorageFile])
    $d = Wait-Op ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($f)) ([Windows.Data.Pdf.PdfDocument])
    [IO.File]::WriteAllText("$dir\$name.txt", [string]$d.PageCount)
    for ($i = 0; $i -lt [Math]::Min($d.PageCount, [int]$env:PDF_PAGES); $i++) {
      $p = $d.GetPage($i)
      $s = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
      $act.Invoke($null, @($p.RenderToStreamAsync($s))).Wait()
      $r = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($s.GetInputStreamAt(0))
      $o = [IO.File]::Create("$dir\$name-$i.png"); $r.CopyTo($o); $o.Close(); $p.Dispose()
    }
  } catch { [IO.File]::WriteAllText("$dir\$name.fehler", $_.Exception.ToString()) }
}
"""


def one(job: tuple[str, int, str | None]) -> tuple[str, str, str]:
    from PIL import Image, ImageChops, ImageStat

    from remmeta.core.pipeline import CleanOptions, clean_file

    path, pages, keep = job
    with tempfile.TemporaryDirectory(prefix="remmeta-pdfbild-", ignore_cleanup_errors=True) as td:
        d = Path(td)
        rep = clean_file(Path(path), CleanOptions(out_dir=d / "a"))
        if not (rep.ok and rep.output):
            return path, "nicht bereinigt", rep.error or rep.status
        shutil.copyfile(path, d / "vorher.pdf")
        shutil.copyfile(rep.output, d / "nachher.pdf")
        import os
        env = os.environ | {"PDF_DIR": str(d), "PDF_PAGES": str(pages)}
        p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                            base64.b64encode(RENDER.encode("utf-16-le")).decode()], env=env, capture_output=True, text=True,
                           errors="replace", timeout=120)
        err = {n: (d / f"{n}.fehler").read_text("utf-8")[:200] for n in ("vorher", "nachher") if (d / f"{n}.fehler").exists()}
        if "vorher" in err:
            return path, "Original nicht darstellbar", ("Kopie auch nicht" if "nachher" in err else "Kopie schon")
        if "nachher" in err:
            return path, "KOPIE NICHT DARSTELLBAR", err["nachher"]
        if not (d / "vorher.txt").exists():
            return path, "Zeichnen gescheitert", p.stderr[:300]
        if (d / "vorher.txt").read_text() != (d / "nachher.txt").read_text():
            return path, "ANDERE SEITENZAHL", ""
        notes, n = [], 0
        for a in sorted(d.glob("vorher-*.png")):
            b, n = d / a.name.replace("vorher", "nachher"), n + 1
            x, y = Image.open(a).convert("RGB"), Image.open(b).convert("RGB")
            if x.size != y.size:
                notes.append(f"{a.stem}: Größe {x.size} statt {y.size}")
            elif (box := (diff := ImageChops.difference(x, y)).getbbox()):
                share = 100 * sum(1 for v in diff.convert("L").tobytes() if v > 8) / (x.width * x.height)
                notes.append(f"Seite {a.stem[7:]}: {share:.2f} % der Punkte, Bereich {box}, Mittel {max(ImageStat.Stat(diff).mean):.2f}")
            else:
                continue
            if keep:
                for q in (a, b):
                    shutil.copyfile(q, Path(keep) / f"{Path(path).stem}-{q.name}")
        info = "; ".join(notes) + (" | Hinweise: " + " / ".join(rep.warnings) if notes and rep.warnings else "")
        return path, "abweichend" if notes else "gleich", info or f"{n} Seiten"


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("pfade", nargs="+")
    ap.add_argument("--seiten", type=int, default=4)
    ap.add_argument("--prozesse", type=int, default=6)
    ap.add_argument("--bilder")
    a = ap.parse_args()
    if a.bilder:
        Path(a.bilder).mkdir(parents=True, exist_ok=True)
    files = sorted({str(f.resolve()) for p in a.pfade for f in ([Path(p)] if Path(p).is_file() else Path(p).rglob("*.pdf"))})
    t0, count = time.time(), {}
    with ProcessPoolExecutor(a.prozesse) as pool:
        for path, what, info in pool.map(one, [(f, a.seiten, a.bilder) for f in files]):
            count[what] = count.get(what, 0) + 1
            if what != "gleich":
                print(f"{what}: {Path(path).name}: {info}")
    print(count, f"{len(files)} Dateien in {time.time() - t0:.0f} s")


if __name__ == "__main__":
    main()
