"""V2: deutsche Zahlen, Zusammenfassung, HTML/JSON-Export, Schnittstelle der Oberfläche, App-Fenster."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import make_fixtures as fx
from conftest import make_png
from remmeta.cli import main as cli_main
from remmeta.inspect import fmt, inspect_path
from remmeta.inspect.export_html import render_html
from remmeta.inspect.model import Field, Report
from remmeta.inspect.summary import _Tags, gps, summarize
from remmeta.ui.api import Api, expand_paths, export_json
from remmeta.ui.window import build_html

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
EXAMPLE = FIXTURES / "0123456789abcdef0123456789abcdef.png"


@pytest.fixture(scope="module")
def fixtures(tmp_path_factory):
    return fx.make_all(tmp_path_factory.mktemp("fx2"))


def fake(groups: dict[str, dict[str, object]]) -> Report:
    r = Report(name="x", size=1, kind="png", family="image", label="PNG-Bild", mime="image/png")
    r.groups = {g: [Field(k, v) for k, v in d.items()] for g, d in groups.items()}
    return r


# --- Zahlen ---------------------------------------------------------------------------------------------------

def test_german_numbers():
    assert fmt.num(7.97, 2) == "7,97"
    assert fmt.num(1354436) == "1.354.436"
    assert fmt.num(2.50, 2, strip=True) == "2,5"
    assert fmt.size(1354436) == "1,3 MB (1.354.436 B)"
    assert fmt.size(1354436, exact=False) == "1,3 MB"
    assert fmt.size(512) == "512 B"
    assert fmt.duration(0.1) == "0,1 s"
    assert fmt.duration(75) == "1:15 min"
    assert fmt.duration(3725) == "1:02:05 h"
    assert fmt.date("2024:05:06 07:08:09") == "06.05.2024 07:08:09"
    assert fmt.date("2024-05-06 07:08:09+02:00") == "06.05.2024 07:08:09 +02:00"
    assert fmt.date("2024:05:06 07:08:09Z") == "06.05.2024 07:08:09 UTC"
    assert fmt.date("kein Datum") == "kein Datum"


def test_own_output_uses_german_numbers():
    r = inspect_path(EXAMPLE, )
    assert "," in r.field("Entropie", "Gesamt").value and "." not in r.field("Entropie", "Gesamt").value.split()[0]
    assert r.field("Datei", "Größe").value == "230,2 KB (235.718 B)"


# --- GPS ------------------------------------------------------------------------------------------------------

def test_gps_formats():
    dms = fake({"ExifTool: Composite": {"GPSPosition": "47 deg 7' 24.24\" N, 19 deg 34' 4.08\" W"}})
    lat, lon = gps(_Tags(dms))
    assert round(lat, 4) == 47.1234 and round(lon, 4) == -19.5678
    iso = fake({"ffprobe: Container": {"Tag location": "+47.1234+019.5678/"}})
    assert gps(_Tags(iso)) == (47.1234, 19.5678)
    assert gps(_Tags(fake({"ExifTool: GPS": {"GPSVersionID": "2.3.0.0"}}))) is None


# --- Zusammenfassung ------------------------------------------------------------------------------------------

def test_summary_example_png():
    s = summarize(inspect_path(EXAMPLE))
    assert s.level == "ok"
    assert s.headline == "PNG-Bild, 1.200 × 1.202 Pixel, 230,2 KB"
    labels = {f.label: f for f in s.facts}
    assert "Abmessungen" not in labels  # steht bei den Metadaten, nicht doppelt in der Zusammenfassung
    assert labels["Herkunft laut Dateiname"].link.startswith("https://i.pinimg.com/originals/01/23/45/")


def test_summary_jpeg_with_canaries(fixtures):
    s = summarize(inspect_path(fixtures["jpeg"]))
    assert s.level == "warn"
    assert s.verdict.startswith("Verrät Standort, Namen")
    assert "Standort" in s.marks
    facts = {f.label: f for f in s.facts}
    assert facts["Standort"].value == "47,12340° N, 19,56780° O"
    assert facts["Standort"].link.startswith("https://www.openstreetmap.org/?mlat=47.123400")
    assert "RMCANARY_ARTIST" in facts["Personen"].value
    assert facts["Zeitpunkt laut Metadaten"].value == "06.05.2024 07:08:09"
    assert facts["Seriennummer/Kennung"].value == "RMCANARY_SERIAL123"
    texts = [f.text for f in s.findings]
    assert "Standortangaben (GPS/Ort) vorhanden" not in texts  # steht schon als Eckdatum oben
    assert any(f.where == "versteckt/notiz.txt" for f in s.findings)


def test_summary_audio_video(fixtures):
    wav = summarize(inspect_path(fixtures["wav"]))
    assert "0,1 s" in wav.headline and not any(f.label in ("Audio", "Dauer") for f in wav.facts)
    mov = summarize(inspect_path(fixtures["mov"]))
    assert not any(f.label == "Video" for f in mov.facts)
    assert any(f.label == "Standort" for f in mov.facts)


def test_summary_only_children(fixtures):
    s = summarize(inspect_path(fixtures["zip"]))
    assert s.level == "warn" and s.verdict.startswith("Eingebettete Dateien verraten")


# --- Export ---------------------------------------------------------------------------------------------------

def test_html_export_escapes_untrusted_values(tmp_path):
    p = make_png(tmp_path / "x.png", {"Comment": "<script>alert(1)</script>", "Author": "<b>RMCANARY</b>"})
    html = render_html(inspect_path(p))
    assert "<script" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "&lt;b&gt;RMCANARY&lt;/b&gt;" in html


def test_json_export_has_summaries(fixtures):
    data = json.loads(export_json(inspect_path(fixtures["jpeg"])))
    assert data["bericht"]["summary"]["level"] == "warn"
    assert all("summary" in c for c in data["bericht"]["children"])


def test_cli_html(fixtures, tmp_path, capsys):
    out = tmp_path / "bericht.html"
    assert cli_main(["inspect", str(fixtures["wav"]), "--html", str(out)]) == 0
    assert "RMCANARY_ARTIST" in out.read_text(encoding="utf-8")
    assert capsys.readouterr().out.startswith("Zusammenfassung")


# --- Schnittstelle der Oberfläche -----------------------------------------------------------------------------

def test_api_inspect_hexdump_forget(fixtures):
    api = Api()
    res = json.loads(api.inspect(str(fixtures["jpeg"])))
    assert res["report"]["summary"]["level"] == "warn"
    hx = api.hexdump(res["id"], 0, 32)
    assert hx["text"].startswith("00000000  ff d8") and hx["size"] == fixtures["jpeg"].stat().st_size
    api.forget(res["id"])
    assert "error" in api.hexdump(res["id"])


def test_api_inspect_error_is_reported(tmp_path):
    res = json.loads(Api().inspect(str(tmp_path / "fehlt.png")))
    assert "error" in res


def test_expand_paths(tmp_path):
    (tmp_path / "a").mkdir()
    for name in ("a/1.txt", "a/2.txt", "3.txt"):
        (tmp_path / name).write_text("x")
    res = expand_paths([str(tmp_path), str(tmp_path / "3.txt")], limit=2)
    assert len(res["files"]) == 2 and res["skipped"] == 1


def test_open_link_rejects_non_http():
    api = Api()
    assert api.open_link("file:///C:/Windows") is False
    assert api.open_link("javascript:alert(1)") is False
    assert api.open_link("https://example.com/a b") is False


def test_build_html_complete():
    html = build_html(extra_js="window.__X__ = 1;")
    assert "/*__" not in html and "<!--__" not in html and "__VERSION__" not in html
    assert "window.__X__ = 1;" in html and "Content-Security-Policy" in html


@pytest.mark.skipif(sys.platform not in ("win32", "darwin") or os.environ.get("REMMETA_NO_GUI") == "1",
                    reason="Selbsttest im App-Fenster: nur Windows/macOS mit Bildschirm, aus mit REMMETA_NO_GUI=1")
def test_window_selftest(fixtures):
    """Öffnet das echte Fenster kurz, lässt die Oberfläche zwei Dateien untersuchen und prüft das Ergebnis."""
    proc = subprocess.run([sys.executable, "-m", "remmeta", "app", "--selbsttest", str(fixtures["jpeg"]),
                           str(EXAMPLE)], capture_output=True, text=True, encoding="utf-8", timeout=180)
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert proc.returncode == 0, result
    assert result["statuses"] == ["done", "done"] and result["verdict"].startswith("Verrät")


# --- Ehrliches Urteil und Klartext ----------------------------------------------------------------------------

def test_summary_unknown_type_is_not_clean(tmp_path):
    p = tmp_path / "export.dat"
    p.write_bytes(os.urandom(6000))
    from remmeta.inspect.render import render_summary

    report = inspect_path(p)
    s = summarize(report)
    assert s.level == "unsure" and "nicht sicher beurteilbar" in s.verdict.lower()
    assert render_summary(report)[0].startswith("? ")  # Kommandozeile: kein ✓


def test_plain_findings():
    from remmeta.inspect.summary import plain
    assert plain("2 eingebettete Datei(en) per Signatur gefunden") == "In der Datei stecken 2 weitere Dateien"
    assert plain("1 eingebettete Datei(en) per Signatur gefunden") == "In der Datei steckt eine weitere Datei"
    assert plain("212 B Daten nach dem regulären Dateiende (ZIP-Archiv)").startswith("Hinter dem Ende")
    assert "Zone.Identifier" not in plain("Datei ist als Download markiert (Zone.Identifier)")
    assert plain("ID3: Kaufdaten eingetragen (OWNE)") == "Kaufdaten eingetragen"
    assert plain("Etwas anderes") == "Etwas anderes"
