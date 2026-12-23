# remmeta

*[Deutsche Anleitung](README.de.md)*

See what your files reveal about you, and remove it. remmeta is a desktop app that runs entirely on your
computer. It does not upload your files.

![remmeta showing the metadata of a photo](bilder/anzeigen-en.png)

## What it does

- **View:** shows everything that can be found in a file: names, location, device, serial numbers, times, editing
  history, embedded files and hidden leftovers.
- **Clean:** creates a copy without personal metadata and checks the copy afterwards. The original stays unchanged.
- **Transfer:** copies capture date, location and device from an original to other files, for example to a video you made
  smaller. You can also change date and location by hand or apply the data from a Google Photos export.
  This changes the selected files directly.

The app is available in English and German.

![Cleaned files with before and after counts](bilder/bereinigen-en.png)

![Transferring the capture date to a smaller video](bilder/uebertragen-en.png)

## Supported file types

| | Clean |
|---|---|
| Images | JPEG, PNG, WebP, GIF, HEIC/HEIF, AVIF |
| Video | MP4, M4V, MOV, MKV, WebM |
| Audio | MP3, M4A, AAC, WAV, FLAC, OGG/Opus |
| Documents | PDF, Word, Excel and PowerPoint (DOCX, XLSX, PPTX), OpenDocument (ODT, ODS, ODP), text files |

**View** can read many more, including archives, emails, e-books, fonts and programs.

## Download and start (Windows)

You need 64-bit Windows 10 or 11 with the Microsoft Edge WebView2 Runtime, which Windows 11 already includes. remmeta has
been tested on Windows 11 only so far. macOS and Linux versions are planned.

1. Download the ZIP file from [Releases](../../releases/latest).
2. **Before extracting it:** right-click the ZIP file → **Properties** → tick **Unblock** → **OK**.
3. Extract the ZIP file.
4. Double-click `remmeta.bat`.

No installation is needed. To remove remmeta, turn off the right-click menu in the settings if you enabled it, then delete
the folder.

### Why step 2?

remmeta is not digitally signed yet. Windows marks downloaded files, and **Smart App Control** then refuses to open
`remmeta.bat`. "Unblock" removes that mark for this one ZIP file. You do not have to turn off Smart App Control, and you
should not.

Only do this with a file from this page. To check your download, run this in PowerShell and compare the result with the
`.sha256` file next to the download:

```powershell
Get-FileHash .\remmeta-0.1.0-windows-x64.zip
```

Smart App Control may still block individual bundled programs. remmeta then tells you which part of the result is missing.

## Limits

- remmeta removes metadata, not content. Faces, voices, visible text and landmarks stay in the file.
- Check the result before you share something sensitive. If remmeta is not sure, it says "Please check".
- Files can only be cleaned if their type is listed above.

## Command line

```
python\python.exe -m remmeta clean photo.jpg
python\python.exe -m remmeta --help
```

## Run from source

You need Python 3.13 or newer.

```
python -m venv .venv
.venv\Scripts\python -m pip install -e .[dev]
.venv\Scripts\python scripts/fetch_tools.py
.venv\Scripts\python -m remmeta
```

Tests: `.venv\Scripts\python -m pytest`. Windows package: `.venv\Scripts\python scripts/bauen/windows.py`. The code comments
are in German; some mention internal notes (`PLAN.md` and similar) that are not part of this repository.

## License

[MIT](LICENSE). remmeta includes other programs and libraries under their own licenses, among them ExifTool, FFmpeg,
MediaInfo and Siegfried; see [third_party/LICENSES.md](third_party/LICENSES.md) (in German).
