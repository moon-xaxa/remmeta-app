# Mitgelieferte Programme und Bibliotheken

remmeta selbst steht unter der MIT-Lizenz (`LICENSE`). Diese Liste nennt alles, was mitgeliefert wird; abgeglichen mit dem
Windows-Paket am 23.12.2026. Versionen: `scripts/fetch_tools.py` und `scripts/bauen/windows-pakete.txt`.

**Wo die Lizenztexte liegen:** bei den Python-Paketen in `lib/<paket>.dist-info/`, bei Python in `python/LICENSE.txt`, bei
FFmpeg in `vendor/…/ffmpeg/LICENSE.txt`, bei ExifTool und Strawberry Perl in `vendor/…/exiftool/exiftool_files/` (`LICENSE`,
`Licenses_Strawberry_Perl.zip`), bei MediaInfo in `lib/pymediainfo/License.html`. In der macOS-App liegt alles unter
`remmeta.app/Contents/Resources/`, die Lizenz von Python dort in `python/lib/python3.14/LICENSE.txt`. Texte, die den Paketen
fehlen, liegen in `third_party/licenses/`: Siegfried, WebView2, proxy_tools, pyobjc, die Bibliotheken im Python für macOS und
Linux, dazu LGPL 3.0 (FFmpeg, Qt) und GPL 3.0, auf der sie aufbaut. Im Linux-Programm liegt die Lizenz von Python in
`python/lib/python3.14/LICENSE.txt`.

**Quelltexte** der LGPL-, GPL- und MPL-Bestandteile, alle unverändert übernommen:
- FFmpeg für macOS: https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz, Bauanleitung `scripts/bauen/macos_ffmpeg.sh` im Repo
- FFmpeg für Windows und Linux: https://github.com/FFmpeg/FFmpeg/commit/b19b76de55; Bauanleitung mit den Quellen aller eingebauten Bibliotheken:
  https://github.com/FFmpeg-Builds/FFmpeg-Builds (Stand `autobuild-2026-11-30-12-45`)
- ExifTool: liegt als Quelltext bei (Perl), auch unter https://github.com/exiftool/exiftool; Strawberry Perl:
  https://strawberryperl.com
- py7zr, pyppmd, pybcj, inflate64, multivolumefile, pycdlib und pikepdf: Quellpakete der genannten Versionen auf
  https://pypi.org

## Externe Programme (`scripts/fetch_tools.py` → `vendor/`)

| Name | Version | Lizenz | Quelle | Plattformen |
|---|---|---|---|---|
| ExifTool | 13.68 | Perl Artistic License oder GPL (wie Perl) | https://exiftool.org (Downloads über SourceForge) | Windows (exe), macOS und Linux (Perl-Tarball) |
| Archive::Zip (Perl-Modul für ExifTool) | 1.70 | Perl Artistic License oder GPL (wie Perl) | https://metacpan.org/dist/Archive-Zip | Linux (in Windows und macOS schon bei Perl dabei) |
| Strawberry Perl (im Windows-Paket von ExifTool) | 5.32.1 | Perl Artistic License oder GPL; Startprogramm von Oliver Betz: CC0 | https://strawberryperl.com | Windows |
| FFmpeg (ffmpeg, ffprobe) | n9.1-7-gb19b76de55, Build 2026-11-30 | LGPL 3.0 oder später (`--enable-version3`, ohne GPL/nonfree) | Builds von BtbN, geladen von https://github.com/FFmpeg-Builds/FFmpeg-Builds (win64-lgpl, statisch; linux64-lgpl-shared) | Windows, Linux |
| FFmpeg (ffmpeg, ffprobe) | 9.1 | LGPL 2.1 oder später (ohne GPL/nonfree) | https://ffmpeg.org, selbst gebaut mit `scripts/bauen/macos_ffmpeg.sh` | macOS |
| dav1d (im FFmpeg für macOS enthalten) | 1.5.5 | BSD-2-Clause (Text in `ffmpeg/LICENSE.txt`) | https://code.videolan.org/videolan/dav1d | macOS |
| Siegfried (sf) | 1.11.9 (static, mit PRONOM-Signaturen) | Apache License 2.0; PRONOM-Daten der National Archives (UK): Open Government Licence 3.0 | https://github.com/richardlehane/siegfried | Windows, macOS, Linux |
| Python (Windows: „embeddable package“ von python.org) | 3.14.11 | PSF-2.0 (`python\LICENSE.txt` im Programm; enthält u. a. OpenSSL: Apache-2.0, SQLite: Public Domain) | https://www.python.org | Windows |
| Python (python-build-standalone 20261215) | 3.14.11 | PSF-2.0; Bibliotheken darin (OpenSSL, SQLite, libffi u. a.): `licenses/python-bibliotheken-LICENSES.txt` | https://github.com/astral-sh/python-build-standalone | macOS, Linux |
| libxcb-Zusatzbibliotheken (cursor, icccm, image, keysyms, render-util, shape, util) | aus Ubuntu 22.04 | MIT/X11 (`licenses/xcb-LICENSES.txt` im Linux-Programm) | https://xcb.freedesktop.org | Linux |

## Mitgelieferte Schrift (`src/remmeta/ui/static/fonts/`)

| Name | Version | Lizenz | Quelle |
|---|---|---|---|
| Inter | 4.001 (variabel, Achsen `wght` und `opsz`; als lateinische Teilmenge) | SIL Open Font License 1.1 (`OFL-Inter.txt` liegt daneben) | https://github.com/rsms/inter |

Die OFL erlaubt Weitergabe mit Software und geänderte Fassungen (auch Teilmengen); die Schrift darf nicht allein
verkauft werden, und der Lizenztext muss mitkommen. `OFL-Inter.txt` nennt keinen „Reserved Font Name“, die Teilmenge
darf also „Inter“ heißen.

## Python-Bibliotheken (werden mit der App ausgeliefert)

| Name | Version | Lizenz | Quelle |
|---|---|---|---|
| pymediainfo | 7.0.1 | MIT | https://github.com/sbraz/pymediainfo |
| MediaInfoLib (in pymediainfo enthalten) | 24.12 | BSD-2-Clause | https://mediaarea.net |
| Pillow | 13.0.0 | MIT-CMU (HPND) | https://python-pillow.org |
| pywebview | 6.2.1 | BSD-3-Clause | https://github.com/r0x0r/pywebview |
| bottle (von pywebview) | 0.13.5 | MIT | https://bottlepy.org |
| WebView2 SDK (in pywebview enthalten, Windows) | 1.0.3856.49 | BSD-3-Clause (Microsoft; mit `webview2-NOTICE.txt`) | https://www.nuget.org/packages/Microsoft.Web.WebView2 |
| proxy_tools (von pywebview) | 0.1.0 | BSD (laut Quelltext und Lizenzdatei; die Paketangabe „MIT“ stimmt nicht) | https://github.com/jtushman/proxy_tools |
| pythonnet (von pywebview, Windows) | 3.2.1 | MIT | https://github.com/pythonnet/pythonnet |
| clr_loader (von pythonnet) | 0.3.1 | MIT | https://github.com/pythonnet/clr-loader |
| cffi (von clr_loader) | 2.1.1 | MIT-0 | https://github.com/python-cffi/cffi |
| pycparser (von cffi) | 3.12 | BSD-3-Clause | https://github.com/eliben/pycparser |
| pyobjc: Core, Cocoa, Quartz, Security, UniformTypeIdentifiers, WebKit (von pywebview, macOS) | 13.1 | MIT | https://github.com/ronaldoussoren/pyobjc |
| PySide6 und Qt 6 (Essentials, Addons, WebEngine), shiboken6 (von pywebview, Linux) | 6.12.1 | LGPL-3.0 (als eigene, austauschbare Bibliotheken; Quelltext: https://download.qt.io/official_releases/) | https://www.qt.io/qt-for-python |
| Chromium (in Qt WebEngine enthalten, Linux) | laut Qt 6.12.1 | BSD-3-Clause, LGPL-2.1 u. a.; Liste: https://doc.qt.io/qt-6/qtwebengine-licensing.html | https://www.chromium.org |
| QtPy (von pywebview, Linux) | 2.4.3 | MIT | https://github.com/spyder-ide/qtpy |
| typing_extensions (von pywebview) | 4.16.0 | PSF-2.0 | https://github.com/python/typing_extensions |
| pikepdf | 10.18.4 | MPL-2.0 (Datei-bezogenes Copyleft: nur Änderungen an pikepdf selbst wären offenzulegen) | https://github.com/pikepdf/pikepdf |
| qpdf (in pikepdf enthalten) | 12.4.2 | Apache-2.0 | https://github.com/qpdf/qpdf |
| weitere Bibliotheken in pikepdf (libjpeg-turbo, zlib, MSVC-Laufzeit u. a.) | laut Paket | IJG/BSD-3-Clause, zlib, Microsoft-Weitergabelizenz; Zuordnung in `pikepdf-*.dist-info/licenses/third-party-licenses/README.md` | https://github.com/pikepdf/pikepdf |
| lxml (von pikepdf, auch direkt genutzt) | 6.2.1 | BSD-3-Clause (enthält libxml2/libxslt: MIT) | https://lxml.de |
| packaging (von pikepdf) | 26.4 | Apache-2.0 oder BSD-2-Clause | https://github.com/pypa/packaging |
| olefile | 0.47 | BSD-2-Clause | https://github.com/decalage2/olefile |
| pefile | 2024.8.26 | MIT | https://github.com/erocarrera/pefile |
| pyelftools | 0.33 | Public Domain (Unlicense-Text) | https://github.com/eliben/pyelftools |
| construct 2.5 (in pyelftools enthalten) | 2.5.3 | MIT | https://github.com/eliben/pyelftools/tree/main/elftools/construct |
| py7zr | 1.1.4 | LGPL-2.1-or-later | https://github.com/miurahr/py7zr |
| pyppmd (von py7zr) | 1.3.3 | LGPL-2.1-or-later | https://github.com/miurahr/pyppmd |
| pybcj (von py7zr) | 1.0.8 | LGPL-2.1-or-later | https://github.com/miurahr/pybcj |
| inflate64 (von py7zr) | 1.0.4 | LGPL-2.1-or-later | https://github.com/miurahr/inflate64 |
| multivolumefile (von py7zr) | 0.2.3 | LGPL-2.1-or-later | https://github.com/miurahr/multivolume |
| backports.zstd (von py7zr, nur Python < 3.14, also nicht in den fertigen Programmen; auch für .zst genutzt) | 1.9.0 | PSF-2.0 (enthält zstd: BSD-3-Clause, `LICENSE_zstd.txt`) | https://github.com/Rogdham/backports.zstd |
| pycryptodomex (von py7zr) | 3.24.2 | BSD-2-Clause und Public Domain | https://www.pycryptodome.org |
| brotli (von py7zr) | 1.2.1 | MIT | https://github.com/google/brotli |
| psutil (von py7zr) | 7.2.2 | BSD-3-Clause | https://github.com/giampaolo/psutil |
| texttable (von py7zr) | 1.7.6 | MIT | https://github.com/foutaise/texttable |
| rarfile | 4.5 | ISC | https://github.com/markokr/rarfile |
| pycdlib | 1.23.0 | LGPL-2.1-only | https://github.com/clalancette/pycdlib |
| LnkParse3 | 1.7.0 | MIT | https://github.com/Matmaus/LnkParse |
| PyYAML (von LnkParse3) | 6.0.5 | MIT | https://github.com/yaml/pyyaml |
| fontTools | 4.69.1 | MIT | https://github.com/fonttools/fonttools |
| asn1crypto | 1.5.1 | MIT | https://github.com/wbond/asn1crypto |

**LGPL-Bibliotheken (V6b, 13.12.2026):** py7zr mit pyppmd/pybcj/inflate64/multivolumefile und pycdlib stehen unter der
LGPL. Das erlaubt die Weitergabe mit remmeta, solange sie als eigene, austauschbare Pakete beiliegen (nicht in den
Programmcode einkompiliert) und ihre Lizenztexte mitkommen; beim Bauen darauf achten.

**Nicht mitgeliefert, sondern vom System genutzt:** bsdtar (libarchive, BSD-2-Clause) zum Entpacken von RAR und CAB –
eingebaut in Windows 10/11 (`C:\Windows\System32\tar.exe`) und macOS (`/usr/bin/tar`). Dadurch braucht remmeta weder
7-Zip noch unRAR (dessen Lizenz verbietet u. a. das Nachbauen des RAR-Packers) mitzuliefern.

**Bewusst nicht verwendet (13.12.2026):** oletools (BSD) zieht `pcodedmp` mit, und das steht unter **GPL-3**. Mit
ausgeliefert würde das remmeta selbst unter die GPL zwingen. Makros liest remmeta deshalb selbst mit olefile nach
Microsofts Spezifikation [MS-OVBA] (`inspect/special/vba.py`); RTF-Objekte ebenfalls selbst (`special/rtf.py`).

**Nicht nötig (13.12.2026):** macholib (MIT). Mach-O-Programme liest remmeta selbst (`special/programs.py`), weil die
Apple-Code-Signatur ohnehin eigens zerlegt werden muss; dasselbe gilt für .DS_Store, Lesezeichen/Alias und das
Snappy-Format von iWork (`special/applefiles.py`).

Nur für die Entwicklung (nicht ausgeliefert): ruff 0.17.8 (MIT), pytest 9.2.0 (MIT) mit iniconfig (MIT), pluggy (MIT), Pygments
(BSD-2-Clause) und colorama (BSD-3-Clause, nur Windows).
