# remmeta

**Sieh nach, was deine Dateien über dich verraten, und entferne es.** In Fotos, Videos und Dokumenten stecken oft dein Name,
dein Standort und dein Gerät. remmeta zeigt das und legt saubere Kopien an. Alles läuft auf deinem Rechner, deine Dateien
werden nicht hochgeladen.

**[⬇ Für Windows herunterladen](../../releases/latest)** · [English](README.md)

![remmeta zeigt, was ein Foto verrät](bilder/anzeigen-de.png)

| Bereinigen | Übertragen |
|---|---|
| ![Bereinigte Dateien](bilder/bereinigen-de.png) | ![Aufnahmedatum übertragen](bilder/uebertragen-de.png) |
| Legt eine Kopie ohne persönliche Metadaten an. Das Original bleibt unverändert. | Kopiert Datum, Ort und Gerät auf andere Dateien oder ändert sie von Hand. Die gewählten Dateien werden dabei direkt verändert. |

## Was du einstellen kannst

- **Bereinigen:** Speicherort der Kopien, neutrale Dateinamen, neutrales Dateidatum, besonders gründlicher Modus für Bilder
- **Übertragen:** welche Angaben kopiert werden
- **Programm:** Deutsch oder Englisch, hell oder dunkel, Rechtsklick-Menü im Explorer

## Installieren (Windows 10 oder 11)

1. [ZIP-Datei herunterladen](../../releases/latest).
2. Rechtsklick darauf → **Eigenschaften** → Haken bei **Zulassen** → **OK**.
3. Entpacken und `remmeta.bat` doppelklicken.

Versionen für macOS und Linux sind geplant.

---

## Mehr Details

<details>
<summary><b>Warum muss ich „Zulassen“ anhaken?</b></summary>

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

</details>

<details>
<summary><b>Unterstützte Dateitypen</b></summary>

| | Bereinigen |
|---|---|
| Bilder | JPEG, PNG, WebP, GIF, HEIC/HEIF, AVIF |
| Video | MP4, M4V, MOV, MKV, WebM |
| Audio | MP3, M4A, AAC, WAV, FLAC, OGG/Opus |
| Dokumente | PDF, Word, Excel und PowerPoint (DOCX, XLSX, PPTX), OpenDocument (ODT, ODS, ODP), Textdateien |

**Anzeigen** kann viele weitere lesen, zum Beispiel Archive, E-Mails, E-Books, Schriften und Programme.

</details>

<details>
<summary><b>Was remmeta nicht kann</b></summary>

- remmeta entfernt Metadaten, nicht den Inhalt. Gesichter, Stimmen, sichtbarer Text und bekannte Orte bleiben in der Datei.
- Sieh dir das Ergebnis an, bevor du etwas Heikles teilst. Ist sich remmeta nicht sicher, steht dort „Bitte prüfen“.
- Bereinigen geht nur mit den unter „Unterstützte Dateitypen“ genannten.

</details>

<details>
<summary><b>Voraussetzungen und Entfernen</b></summary>

Du brauchst Windows 10 oder 11 (64 Bit) mit der Microsoft Edge WebView2 Runtime; in Windows 11 ist sie schon enthalten.
Getestet ist remmeta bisher nur unter Windows 11.

Zum Entfernen schaltest du zuerst das Rechtsklick-Menü in den Einstellungen aus, falls du es eingeschaltet hast, und
löschst dann den Ordner.

</details>

<details>
<summary><b>Kommandozeile</b></summary>

```
python\python.exe -m remmeta clean foto.jpg
python\python.exe -m remmeta --help
```

</details>

<details>
<summary><b>Aus dem Quelltext starten</b></summary>

Du brauchst Python 3.13 oder neuer.

```
python -m venv .venv
.venv\Scripts\python -m pip install -e .[dev]
.venv\Scripts\python scripts/fetch_tools.py
.venv\Scripts\python -m remmeta
```

Tests: `.venv\Scripts\python -m pytest`. Windows-Paket: `.venv\Scripts\python scripts/bauen/windows.py`. Manche Kommentare im
Code verweisen auf interne Notizen (`PLAN.md` u. a.), die nicht in diesem Repo liegen.

</details>

## Lizenz

[MIT](LICENSE). remmeta enthält andere Programme und Bibliotheken mit eigenen Lizenzen, darunter ExifTool, FFmpeg,
MediaInfo und Siegfried; siehe [third_party/LICENSES.md](third_party/LICENSES.md).
