#!/bin/bash
# Baut ffmpeg und ffprobe für macOS (Apple Silicon) aus dem offiziellen Quelltext: LGPL 2.1, ohne GPL/nonfree.
# Fertige LGPL-Bauten für macOS gibt es nicht. Schlank: alle eingebauten Decoder, dazu dav1d (AV1, BSD); ohne Netzwerk.
#
# Aufruf:  scripts/bauen/macos_ffmpeg.sh ARBEITSORDNER
# Braucht: Xcode oder dessen Befehlszeilenwerkzeuge, dazu meson, ninja und pkg-config im PATH (gibt es alle über pip:
#          meson, ninja, pkgconf). Ergebnis: vendor/macos-arm64/ffmpeg/. Es wird nichts im System installiert.
set -euo pipefail

FFMPEG=9.1    # Prüfsumme nach Kontrolle der Signatur von ffmpeg.org übernommen (Schlüssel FCF986EA…D67658D8)
FFMPEG_SHA=1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433
DAV1D=1.5.5   # Prüfsumme von downloads.videolan.org
DAV1D_SHA=ca96b1d0ba3f01f55de7231d775892b64994ba061aaeeaaa4f662a390b3abf9e

[ "$(uname -sm)" = "Darwin arm64" ] || { echo "Nur auf einem Mac mit Apple-Chip"; exit 1; }
[ $# -eq 1 ] || { sed -n 2,9p "$0"; exit 1; }
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
mkdir -p "$1"; W=$(cd "$1" && pwd)
DEST=$ROOT/vendor/macos-arm64/ffmpeg
JOBS=${JOBS:-$(sysctl -n hw.perflevel0.logicalcpu)}
export MACOSX_DEPLOYMENT_TARGET=11.0

fetch() {  # URL SHA256
    local f=$W/${1##*/}
    [ -f "$f" ] || curl -fsSL -o "$f" "$1"
    echo "$2  $f" | shasum -a 256 -c -
    tar -xf "$f" -C "$W"
}
fetch "https://downloads.videolan.org/pub/videolan/dav1d/$DAV1D/dav1d-$DAV1D.tar.xz" $DAV1D_SHA
fetch "https://ffmpeg.org/releases/ffmpeg-$FFMPEG.tar.xz" $FFMPEG_SHA

# Keine Pfade dieses Rechners ins Programm (Präfixe nur gedacht bzw. ersetzt).
MAP="-ffile-prefix-map=$W=."
cd "$W/dav1d-$DAV1D"
[ -d build ] || CFLAGS="$MAP" meson setup build --buildtype release --default-library static --prefix "$W/lib" \
    -Denable_tools=false -Denable_tests=false >"$W/dav1d.log"
ninja -C build -j "$JOBS" install >>"$W/dav1d.log"

cd "$W/ffmpeg-$FFMPEG"
export PKG_CONFIG_PATH=$W/lib/lib/pkgconfig
CC="clang $MAP" ./configure --prefix=/remmeta --cc=clang --enable-static --disable-shared --disable-debug --disable-doc \
    --disable-ffplay --disable-network --disable-autodetect --enable-zlib --enable-bzlib --enable-iconv \
    --extra-libs=-liconv --enable-videotoolbox --enable-libdav1d --pkg-config=pkg-config --pkg-config-flags=--static >"$W/ffmpeg.log"
make -j "$JOBS" CC="clang $MAP" ffmpeg ffprobe >>"$W/ffmpeg.log" 2>&1

./ffmpeg -hide_banner -L | grep -q "GNU Lesser General Public" || { echo "Kein LGPL-Bau"; exit 1; }
if strings - ffmpeg ffprobe | grep -F "$W" | head -3 | grep .; then echo "Pfade dieses Rechners im Programm"; exit 1; fi
if otool -L ffmpeg ffprobe | grep -E "^\s" | grep -vE "/usr/lib/|/System/Library/"; then echo "Fremde Bibliothek"; exit 1; fi

mkdir -p "$DEST/bin"
cp ffmpeg ffprobe "$DEST/bin/"
{ echo "FFmpeg $FFMPEG (https://ffmpeg.org), unverändert, gebaut mit scripts/bauen/macos_ffmpeg.sh"; echo
  cat COPYING.LGPLv2.1
  printf '\n\n===== dav1d %s (https://code.videolan.org/videolan/dav1d) =====\n\n' "$DAV1D"
  cat "$W/dav1d-$DAV1D/COPYING"; } >"$DEST/LICENSE.txt"
printf '{"name": "ffmpeg", "version": "%s", "url": "https://ffmpeg.org/releases/ffmpeg-%s.tar.xz", "sha256": "%s"}\n' \
    "$FFMPEG" "$FFMPEG" "$FFMPEG_SHA" >"$DEST/.remmeta-tool.json"
ls -l "$DEST/bin"
