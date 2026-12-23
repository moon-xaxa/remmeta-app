#!/bin/bash
# Prüft das gebaute Linux-Programm auf einem unsichtbaren Bildschirm (Xvfb): die drei Selbsttests im echten Fenster und ein
# Bildschirmfoto nach dem Start wie beim Nutzer. Aufruf: linux_fenster.sh PROGRAMMORDNER       Ergebnis: dist/fenster/
set -u
P=$(cd "$1" && pwd); cd "$(dirname "$0")/../.."
OUT=$PWD/dist/fenster; mkdir -p "$OUT"
SCREEN="-screen 0 1400x950x24"
echo "Namensräume gesperrt (AppArmor): $(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null)"
LD_LIBRARY_PATH= ldd "$P"/lib/PySide6/Qt/libexec/QtWebEngineProcess "$P"/lib/PySide6/Qt/lib/*.so.? \
    "$P"/lib/PySide6/Qt/plugins/{platforms,xcbglintegrations}/*.so | grep "not found" | sort | uniq -c
cp tests/fixtures/0123456789abcdef0123456789abcdef.png "$OUT/bild.png"

export REMMETA_CONFIG_DIR=$(mktemp -d)
REMMETA_LANG=de xvfb-run -a -s "$SCREEN" bash -c '"$0/remmeta" app "$1/bild.png" >"$1/start.txt" 2>&1 & p=$!; sleep 12
    import -window root "$1/fenster.png"; kill $p' "$P" "$OUT"
echo "== Meldungen beim Start"; tail -c 2500 "$OUT/start.txt"

echo "== Selbsttests"
PYWEBVIEW_GUI=qt QT_API=pyside6 xvfb-run -a -s "$SCREEN" .venv/bin/python scripts/pruefung/fenster_selbsttests.py "$P"
