# remmeta

*[English version](README.md)*

Sieh nach, was deine Dateien über dich verraten, und entferne es. remmeta ist ein Programm für den Desktop und läuft
vollständig auf deinem Rechner. Es lädt deine Dateien nicht hoch.

![remmeta zeigt die Metadaten eines Fotos](bilder/anzeigen-de.png)

## Was es kann

- **Anzeigen:** zeigt alles, was sich in einer Datei finden lässt: Namen, Ort, Gerät, Seriennummern, Zeiten,
  Bearbeitungsverlauf, eingebettete Dateien und versteckte Reste.
- **Bereinigen:** legt eine Kopie ohne persönliche Metadaten an und prüft sie danach. Das Original bleibt unverändert.
- **Übertragen:** kopiert Aufnahmedatum, Ort und Gerät von einem Original auf andere Dateien, zum Beispiel auf ein
  verkleinertes Video. Du kannst Datum und Ort auch von Hand ändern oder die Angaben aus einem Google-Fotos-Export
  übernehmen. Dabei werden die gewählten Dateien direkt verändert.

Die Oberfläche gibt es auf Deutsch und Englisch.

![Bereinigte Dateien mit Zahlen vorher und nachher](bilder/bereinigen-de.png)

![Aufnahmedatum auf ein verkleinertes Video übertragen](bilder/uebertragen-de.png)

## Unterstützte Dateitypen

| | Bereinigen |
|---|---|
| Bilder | JPEG, PNG, WebP, GIF, HEIC/HEIF, AVIF |
| Video | MP4, M4V, MOV, MKV, WebM |
| Audio | MP3, M4A, AAC, WAV, FLAC, OGG/Opus |
| Dokumente | PDF, Word, Excel und PowerPoint (DOCX, XLSX, PPTX), OpenDocument (ODT, ODS, ODP), Textdateien |

**Anzeigen** kann viele weitere lesen, zum Beispiel Archive, E-Mails, E-Books, Schriften und Programme.

## Herunterladen und starten (Windows)

Du brauchst Windows 10 oder 11 (64 Bit) mit der Microsoft Edge WebView2 Runtime; in Windows 11 ist sie schon enthalten.
Getestet ist remmeta bisher nur unter Windows 11. Versionen für macOS und Linux sind geplant.

1. Lade die ZIP-Datei unter [Releases](../../releases/latest) herunter.
2. **Vor dem Entpacken:** Rechtsklick auf die ZIP-Datei → **Eigenschaften** → Haken bei **Zulassen** → **OK**.
3. Entpacke die ZIP-Datei.
4. Doppelklicke `remmeta.bat`.

Eine Installation ist nicht nötig. Zum Entfernen schaltest du zuerst das Rechtsklick-Menü in den Einstellungen aus, falls du
es eingeschaltet hast, und löschst dann den Ordner.

### Warum Schritt 2?

remmeta ist noch nicht digital signiert. Windows markiert heruntergeladene Dateien, und **Smart App Control** weigert sich
dann, `remmeta.bat` zu öffnen. „Zulassen“ entfernt diese Markierung nur für diese eine ZIP-Datei. Smart App Control musst
und solltest du dafür nicht ausschalten.

Mach das nur mit einer Datei von dieser Seite. Zum Prüfen führst du dies in PowerShell aus und vergleichst das Ergebnis mit
der `.sha256`-Datei neben dem Download:

```powershell
Get-FileHash .\remmeta-0.1.0-windows-x64.zip
```

Smart App Control kann trotzdem einzelne mitgelieferte Programme sperren. remmeta sagt dir dann, welcher Teil des
Ergebnisses fehlt.

## Grenzen

- remmeta entfernt Metadaten, nicht den Inhalt. Gesichter, Stimmen, sichtbarer Text und bekannte Orte bleiben in der Datei.
- Sieh dir das Ergebnis an, bevor du etwas Heikles teilst. Ist sich remmeta nicht sicher, steht dort „Bitte prüfen“.
- Bereinigen geht nur mit den oben genannten Dateitypen.

## Kommandozeile

```
python\python.exe -m remmeta clean foto.jpg
python\python.exe -m remmeta --help
```

## Aus dem Quelltext starten

Du brauchst Python 3.13 oder neuer.

```
python -m venv .venv
.venv\Scripts\python -m pip install -e .[dev]
.venv\Scripts\python scripts/fetch_tools.py
.venv\Scripts\python -m remmeta
```

Tests: `.venv\Scripts\python -m pytest`. Windows-Paket: `.venv\Scripts\python scripts/bauen/windows.py`. Manche Kommentare im
Code verweisen auf interne Notizen (`PLAN.md` u. a.), die nicht in diesem Repo liegen.

## Lizenz

[MIT](LICENSE). remmeta enthält andere Programme und Bibliotheken mit eigenen Lizenzen, darunter ExifTool, FFmpeg,
MediaInfo und Siegfried; siehe [third_party/LICENSES.md](third_party/LICENSES.md).
