# remmeta

**See what your files reveal about you, and remove it.** Photos, videos and documents often contain your name, location
and device. remmeta shows this and creates clean copies. Everything runs on your computer; your files are not uploaded.

**[⬇ Download for Windows](../../releases/latest)** · [Deutsch](README.de.md)

![remmeta showing what a photo reveals](bilder/anzeigen-en.png)

| Clean | Transfer |
|---|---|
| ![Cleaned files](bilder/bereinigen-en.png) | ![Transferring the capture date](bilder/uebertragen-en.png) |
| Creates a copy without personal metadata. The original stays unchanged. | Copies date, location and device to other files, or changes them by hand. This edits the chosen files directly. |

## What you can set

- **Clean:** where copies are saved, neutral file names, neutral file dates, extra-thorough mode for images
- **Transfer:** which details are copied
- **App:** English or German, light or dark, right-click menu in Explorer

## Install (Windows 10 or 11)

1. [Download the ZIP file](../../releases/latest).
2. Right-click it → **Properties** → tick **Unblock** → **OK**.
3. Extract it and double-click `remmeta.bat`.

macOS and Linux versions are planned.

---

## More details

<details>
<summary><b>Why do I have to tick “Unblock”?</b></summary>

remmeta is not digitally signed yet. Windows marks downloaded files, and **Smart App Control** then refuses to open
`remmeta.bat`. "Unblock" removes that mark for this one ZIP file. You do not have to turn off Smart App Control, and you
should not.

Only do this with a file from this page. To check your download, run this in PowerShell and compare the result with the
`.sha256` file next to the download:

```powershell
Get-FileHash .\remmeta-0.1.0-windows-x64.zip
```

Smart App Control may still block individual bundled programs. remmeta then tells you which part of the result is missing.

</details>

<details>
<summary><b>Supported file types</b></summary>

| | Clean |
|---|---|
| Images | JPEG, PNG, WebP, GIF, HEIC/HEIF, AVIF |
| Video | MP4, M4V, MOV, MKV, WebM |
| Audio | MP3, M4A, AAC, WAV, FLAC, OGG/Opus |
| Documents | PDF, Word, Excel and PowerPoint (DOCX, XLSX, PPTX), OpenDocument (ODT, ODS, ODP), text files |

**View** can read many more, including archives, emails, e-books, fonts and programs.

</details>

<details>
<summary><b>What remmeta cannot do</b></summary>

- remmeta removes metadata, not content. Faces, voices, visible text and landmarks stay in the file.
- Check the result before you share something sensitive. If remmeta is not sure, it says "Please check".
- Files can only be cleaned if their type is listed under "Supported file types".

</details>

<details>
<summary><b>Requirements and removal</b></summary>

You need 64-bit Windows 10 or 11 with the Microsoft Edge WebView2 Runtime, which Windows 11 already includes. remmeta has
been tested on Windows 11 only so far.

To remove remmeta, turn off the right-click menu in the settings if you enabled it, then delete the folder.

</details>

<details>
<summary><b>Command line</b></summary>

```
python\python.exe -m remmeta clean photo.jpg
python\python.exe -m remmeta --help
```

</details>

<details>
<summary><b>Run from source</b></summary>

You need Python 3.13 or newer.

```
python -m venv .venv
.venv\Scripts\python -m pip install -e .[dev]
.venv\Scripts\python scripts/fetch_tools.py
.venv\Scripts\python -m remmeta
```

Tests: `.venv\Scripts\python -m pytest`. Windows package: `.venv\Scripts\python scripts/bauen/windows.py`. The code comments
are in German; some mention internal notes (`PLAN.md` and similar) that are not part of this repository.

</details>

## License

[MIT](LICENSE). remmeta includes other programs and libraries under their own licenses, among them ExifTool, FFmpeg,
MediaInfo and Siegfried; see [third_party/LICENSES.md](third_party/LICENSES.md) (in German).
