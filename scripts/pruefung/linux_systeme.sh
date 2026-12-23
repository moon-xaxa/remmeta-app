#!/bin/bash
# Prüft das fertige Linux-Archiv auf einem frischen System wie beim Nutzer: entpacken, fehlende Bibliotheken, Kommandozeile,
# Fenster unter X11 und Wayland. Als root auf einem Wegwerfrechner oder im Container: linux_systeme.sh ARCHIV
# Installiert nur, was ein Desktop ohnehin hat (Grafik, Ton, Schrift), dazu Xvfb und Weston als unsichtbare Bildschirme.
set -u
. /etc/os-release; echo "== $PRETTY_NAME"
HERE=$(cd "$(dirname "$0")/../.." && pwd)
{
if command -v apt-get; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y --no-install-recommends xvfb xauth weston perl xz-utils libegl1 libgl1 libgl1-mesa-dri libnss3 libdbus-1-3 libgssapi-krb5-2 \
        libfontconfig1 libxkbcommon-x11-0 libxcomposite1 libxdamage1 libxrandr2 libxtst6 libxkbfile1 fonts-dejavu-core
    apt-get install -y libasound2t64 libglib2.0-0t64 || apt-get install -y libasound2 libglib2.0-0
elif command -v dnf; then
    dnf install -y xorg-x11-server-Xvfb xorg-x11-xauth weston perl-interpreter xz tar nss alsa-lib dbus-libs fontconfig glib2 \
        libxkbcommon-x11 libXcomposite libXdamage libXrandr libXtst libxkbfile mesa-libEGL mesa-libGL mesa-dri-drivers dejavu-sans-fonts
elif command -v pacman; then
    pacman -Syu --noconfirm xorg-server-xvfb xorg-xauth weston perl xz nss alsa-lib dbus fontconfig glib2 libxkbcommon-x11 \
        libxcomposite libxdamage libxrandr libxtst libxkbfile mesa ttf-dejavu
elif command -v zypper; then
    zypper -n install xvfb-run xorg-x11-server-Xvfb xauth weston perl xz tar gzip mozilla-nss libasound2 libdbus-1-3 fontconfig \
        libglib-2_0-0 libgthread-2_0-0 libxkbcommon-x11-0 libXcomposite1 libXdamage1 libXrandr2 libXtst6 libxkbfile1 Mesa-libEGL1 \
        Mesa-libGL1 Mesa-dri dejavu-fonts
fi
} >/tmp/pakete.txt 2>&1 || { echo "Pakete:"; tail -15 /tmp/pakete.txt; }

id pruefer >/dev/null 2>&1 || useradd -m pruefer
H=$(eval echo ~pruefer)/"Mein Ordner ö"
mkdir -p "$H"; tar -xf "$1" -C "$H"
cp "$HERE"/tests/fixtures/0123456789abcdef0123456789abcdef.png "$H/Größe 1.png"
chown -R pruefer "$H"
cat >/tmp/lauf.sh <<'L'
cd "$1" || exit 1
export LANG=C.UTF-8 REMMETA_CONFIG_DIR=$PWD/einstellungen XDG_RUNTIME_DIR=$(mktemp -d)
P=$(echo "$PWD"/remmeta-*-linux-x64); rc=0
melde() { if [ "$1" = 0 ]; then echo "ok      $2"; else echo "FEHLER  $2 (rc=$1)"; tail -c 1500 aus.txt; rc=1; fi; }
LD_LIBRARY_PATH= ldd "$P"/lib/PySide6/Qt/libexec/QtWebEngineProcess "$P"/lib/PySide6/Qt/lib/*.so.? \
    "$P"/lib/PySide6/Qt/plugins/{platforms,xcbglintegrations}/*.so 2>/dev/null | grep "not found" | sort | uniq -c
"$P/remmeta" --version
"$P/remmeta" clean "Größe 1.png" >aus.txt 2>&1; r=$?; [ -f "Größe 1_clean.png" ] || r=99; melde $r "Kommandozeile bereinigt"
timeout 100 xvfb-run -a -s "-screen 0 1400x950x24" "$P/remmeta" app --selbsttest "Größe 1.png" >aus.txt 2>&1; melde $? "Fenster unter X11"
weston --backend=headless-backend.so --socket=pruefung --width=1400 --height=950 --idle-time=0 >weston.txt 2>&1 & w=$!
for i in $(seq 20); do [ -S "$XDG_RUNTIME_DIR/pruefung" ] && break; sleep 0.5; done
[ -S "$XDG_RUNTIME_DIR/pruefung" ] || { echo "Weston:"; tail -5 weston.txt; }
env -u DISPLAY WAYLAND_DISPLAY=pruefung XDG_SESSION_TYPE=wayland timeout 100 "$P/remmeta" app --selbsttest "Größe 1.png" >aus.txt 2>&1
melde $? "Fenster unter Wayland"
kill $w
exit $rc
L
chmod 755 /tmp/lauf.sh
echo "Namensräume gesperrt (AppArmor): $(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null || echo -)"
su pruefer -s /bin/bash -c "bash /tmp/lauf.sh '$H'"
