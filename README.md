# <img src="src/remmeta/ui/icon/remmeta.svg" width="32" height="32" alt=""> remmeta

**See what your files reveal about you, and remove it.** Photos, videos and documents often contain your name, location
and device. remmeta shows this and creates clean copies. Everything runs on your computer; your files are not uploaded.

**[⬇ Download for Windows, macOS or Linux](../../releases/latest)** · [Deutsch](README.de.md)

![remmeta showing what a photo reveals](bilder/anzeigen-en.png)

| Clean | Transfer |
|---|---|
| ![Cleaned files](bilder/bereinigen-en.png) | ![Transferring the capture date](bilder/uebertragen-en.png) |
| Creates a copy without personal metadata. The original stays unchanged. | Copies date, location and device to other files, or changes them by hand. This edits the chosen files directly; a backup is saved next to them first. |

## What you can set

- **Clean:** where copies are saved, neutral file names, neutral file dates, extra-thorough mode for images
- **Transfer:** which details are copied, backup beforehand on or off
- **App:** English or German, light or dark, right-click menu in Explorer (Windows)
- **Reports:** save them as HTML, JSON or text in every section

## Install

[Download the file for your system](../../releases/latest), then:

**Windows 10 or 11** (`…windows-x64.zip`)

1. Right-click it → **Properties** → tick **Unblock** → **OK**.
2. Extract it and double-click `remmeta.bat`.

**macOS 15 or newer, Mac with Apple chip** (`…macos-arm64.zip`)

1. Extract it and double-click `remmeta`. macOS blocks the first start.
2. **System Settings** → **Privacy & Security** → **Open Anyway** at the bottom.

**Linux, 64-bit** (`…linux-x64.tar.xz`)

1. Extract it and run `./remmeta` in the folder.

---

## More details

<details>
<summary><b>Why do I have to choose “Unblock” or “Open Anyway”?</b></summary>

remmeta is not digitally signed yet. That is why **macOS** asks on the first start. **Windows** marks downloaded files, and **Smart App Control** then refuses to open
`remmeta.bat`. "Unblock" removes that mark for this one ZIP file. You do not have to turn off Smart App Control, and you
should not.

Only do this with a file from this page. To check your download, compare its checksum with the `.sha256` file next to
the download:

```
Windows (PowerShell):  Get-FileHash .\remmeta-0.1.4-windows-x64.zip
macOS:                 shasum -a 256 remmeta-0.1.4-macos-arm64.zip
Linux:                 sha256sum remmeta-0.1.4-linux-x64.tar.xz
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

- **Windows** 10 or 11 (64-bit) with the Microsoft Edge WebView2 Runtime, which Windows 11 already includes. Tested on
  Windows 11 only.
- **macOS** 15 or newer on a Mac with Apple chip (M1 or newer). Intel Macs are not supported.
- **Linux** x86-64 with glibc 2.34 or newer (for example Ubuntu 22.04, Debian 12) and Perl, which is usually already
  installed. Tested automatically on Ubuntu, Debian, Fedora, Arch Linux and openSUSE (X11 and
  Wayland), but not yet in everyday use.

To remove remmeta, delete the folder or the app. On Windows, first turn off the right-click menu in the settings if you
enabled it.

</details>

<details>
<summary><b>Command line</b></summary>

```
Windows:  python\python.exe -m remmeta clean photo.jpg
macOS:    remmeta.app/Contents/MacOS/remmeta clean photo.jpg
Linux:    ./remmeta clean photo.jpg
```

`--help` lists all commands.

</details>

<details>
<summary><b>Run from source</b></summary>

You need Python 3.13 or newer. The commands are for Windows; on macOS and Linux use `.venv/bin/python`.

```
python -m venv .venv
.venv\Scripts\python -m pip install -e .[dev]
.venv\Scripts\python scripts/fetch_tools.py
.venv\Scripts\python -m remmeta
```

Tests: `.venv\Scripts\python -m pytest`. The packages are built by `scripts/bauen/windows.py`,
`macos.py` and `linux.py`. The code comments are in German; some mention internal notes (`PLAN.md` and similar) that are not part of this repository.

</details>

## License

[MIT](LICENSE). remmeta includes other programs and libraries under their own licenses, among them ExifTool, FFmpeg,
MediaInfo and Siegfried; see [third_party/LICENSES.md](third_party/LICENSES.md) (in German).
