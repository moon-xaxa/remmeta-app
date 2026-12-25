# <img src="src/remmeta/ui/icon/remmeta.svg" width="32" height="32" alt=""> remmeta

**Sieh nach, was deine Dateien über dich verraten, und entferne es.** In Fotos, Videos und Dokumenten stecken oft dein Name,
dein Standort und dein Gerät. remmeta zeigt das und legt saubere Kopien an. Alles läuft auf deinem Rechner, deine Dateien
werden nicht hochgeladen.

**[⬇ Für Windows, macOS oder Linux herunterladen](../../releases/latest)** · [English](README.md)

![remmeta zeigt, was ein Foto verrät](bilder/anzeigen-de.png)

| Bereinigen | Übertragen |
|---|---|
| ![Bereinigte Dateien](bilder/bereinigen-de.png) | ![Aufnahmedatum übertragen](bilder/uebertragen-de.png) |
| Legt eine Kopie ohne persönliche Metadaten an. Das Original bleibt unverändert. | Kopiert Datum, Ort und Gerät auf andere Dateien oder ändert sie von Hand. Die gewählten Dateien werden dabei direkt verändert; vorher wird daneben eine Sicherung angelegt. |

## Was du einstellen kannst

- **Bereinigen:** Speicherort der Kopien, neutrale Dateinamen, neutrales Dateidatum, besonders gründlicher Modus für Bilder
- **Übertragen:** welche Angaben kopiert werden, vorher sichern an oder aus
- **Programm:** Deutsch oder Englisch, hell oder dunkel, Rechtsklick-Menü im Explorer (Windows)
- **Berichte:** in jedem Bereich als HTML, JSON oder Text speichern

## Installieren

[Passende Datei herunterladen](../../releases/latest), dann:

**Windows 10 oder 11** (`…windows-x64.zip`)

1. Rechtsklick darauf → **Eigenschaften** → Haken bei **Zulassen** (englisches Windows: **Unblock**) → **OK**.
2. Entpacken und `remmeta.bat` doppelklicken.

**macOS 15 oder neuer, Mac mit Apple-Chip** (`…macos-arm64.zip`)

1. Entpacken und `remmeta` doppelklicken. macOS blockiert den ersten Start.
2. **Systemeinstellungen** → **Datenschutz & Sicherheit** → unten **Dennoch öffnen**.

**Linux, 64 Bit** (`…linux-x64.tar.xz`)

1. Entpacken und im Ordner `./remmeta` starten.

---

## Mehr Details

<details>
<summary><b>Warum muss ich „Zulassen“ oder „Dennoch öffnen“ wählen?</b></summary>

remmeta ist noch nicht digital signiert. **macOS** fragt deshalb beim ersten Start nach. **Windows** markiert heruntergeladene Dateien, und **Smart App Control** weigert sich
dann, `remmeta.bat` zu öffnen. „Zulassen“ entfernt diese Markierung nur für diese eine ZIP-Datei. Smart App Control musst
und solltest du dafür nicht ausschalten.

Mach das nur mit einer Datei von dieser Seite. Zum Prüfen vergleichst du die Prüfsumme mit der `.sha256`-Datei neben dem
Download:

```
Windows (PowerShell):  Get-FileHash .\remmeta-0.1.4-windows-x64.zip
macOS:                 shasum -a 256 remmeta-0.1.4-macos-arm64.zip
Linux:                 sha256sum remmeta-0.1.4-linux-x64.tar.xz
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

- **Windows** 10 oder 11 (64 Bit) mit der Microsoft Edge WebView2 Runtime; in Windows 11 ist sie schon enthalten. Getestet
  nur unter Windows 11.
- **macOS** 15 oder neuer auf einem Mac mit Apple-Chip (M1 oder neuer). Intel-Macs gehen nicht.
- **Linux** x86-64 mit glibc 2.34 oder neuer (zum Beispiel Ubuntu 22.04, Debian 12) und Perl, das meist schon installiert
  ist. Automatisch getestet unter Ubuntu, Debian, Fedora, Arch Linux und openSUSE (X11 und Wayland), aber noch nicht im
  Alltag.

Zum Entfernen löschst du den Ordner oder die App. Hast du unter Windows das Rechtsklick-Menü eingeschaltet, schalte es
vorher in den Einstellungen aus.

</details>

<details>
<summary><b>Kommandozeile</b></summary>

```
Windows:  python\python.exe -m remmeta clean foto.jpg
macOS:    remmeta.app/Contents/MacOS/remmeta clean foto.jpg
Linux:    ./remmeta clean foto.jpg
```

Alle Befehle zeigt `--help`.

</details>

<details>
<summary><b>Aus dem Quelltext starten</b></summary>

Du brauchst Python 3.13 oder neuer. Die Befehle gelten für Windows; unter macOS und Linux heißt es `.venv/bin/python`.

```
python -m venv .venv
.venv\Scripts\python -m pip install -e .[dev]
.venv\Scripts\python scripts/fetch_tools.py
.venv\Scripts\python -m remmeta
```

Tests: `.venv\Scripts\python -m pytest`. Die Pakete bauen
`scripts/bauen/windows.py`, `macos.py` und `linux.py`. Manche Kommentare im Code verweisen auf interne Notizen (`PLAN.md` u. a.), die nicht in diesem Repo liegen.

</details>

## Lizenz

[MIT](LICENSE). remmeta enthält andere Programme und Bibliotheken mit eigenen Lizenzen, darunter ExifTool, FFmpeg,
MediaInfo und Siegfried; siehe [third_party/LICENSES.md](third_party/LICENSES.md).
