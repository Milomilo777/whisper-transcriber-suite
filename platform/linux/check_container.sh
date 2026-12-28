#!/usr/bin/env bash
# Run inside a fresh Ubuntu, Debian, Mint or Fedora container without Python, FUSE or the checkout.
set -euo pipefail
source /etc/os-release
system=${VERSION_CODENAME:-$ID$VERSION_ID}  # Fedora has no code name
export system
if command -v apt-get >/dev/null; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    # Ubuntu 24.04 and Debian 13 renamed these packages (64-bit time_t).
    renamed() { if apt-cache show "$1t64" >/dev/null 2>&1; then echo "$1t64"; else echo "$1"; fi; }
    audio=$(renamed libasound2)
    gtk=$(renamed libgtk-3-0)
    apt-get install -y --no-install-recommends xvfb xauth xdotool imagemagick fonts-dejavu-core \
      libgl1 libxft2 libxss1 libxext6 libxrender1 libxinerama1 libxrandr2 libxcomposite1 \
      libxcursor1 libxfixes3 libxdamage1 libxi6 "$gtk" "$audio" libpulse0 ca-certificates \
      libstdc++6 libgcc-s1 libx11-6 libfontconfig1 libfreetype6 libexpat1 libuuid1 zlib1g
    add_tk="apt-get install -y -qq --no-install-recommends tk"
else
    dnf install -y -q xorg-x11-server-Xvfb xorg-x11-xauth xdotool ImageMagick findutils \
      default-fonts-core-sans default-fonts-core-mono google-noto-sans-mono-vf-fonts \
      mesa-libGL gtk3 pulseaudio-libs ca-certificates \
      alsa-lib libX11 fontconfig freetype expat libuuid zlib libstdc++
    add_tk="dnf install -y -q tk"
fi
export add_tk
# Whatever a file of the image needs of the libraries it leaves to the desktop has to be there.
left_out=$(grep -v '^#' /host_libraries.txt | grep .)
needs=$(find /bundle/usr/bin -name '*.so*' -type f -exec env LD_LIBRARY_PATH=/bundle/usr/bin ldd {} + 2>&1 || true)
grep -q 'libportaudio.so.2:' <<< "$needs"  # the check has looked at the image
if grep 'not found' <<< "$needs" | grep -F "$left_out"; then
    echo "The libraries above are neither in the image nor on this system" >&2
    exit 1
fi
export WTS_PROFILE_DIR=/tmp/wts-profile
save_logs() {
    mkdir -p "/out/$system-logs"
    install -m644 "$WTS_PROFILE_DIR"/logs/*.log* "/out/$system-logs/"
}
trap save_logs EXIT
/suite --appimage-extract-and-run --help
cat > /tmp/digit.tcl <<'TCL'
# An older libXft measures a variable fixed-width font three times too wide, on Fedora for example.
wm withdraw .
foreach app [winfo interps] {
    if {$app eq [tk appname] || [catch {send $app {
        list [font measure TkFixedFont 0] [font metrics TkFixedFont -linespace]
    }} size]} continue
    lassign $size digit line
    puts "A digit is $digit px wide, a line $line px high"
    exit [expr {$digit < 1 || $digit >= $line}]
}
puts "The app did not answer"
exit 1
TCL
xvfb-run -a bash -eu <<'GUI'
/bundle/AppRun &
pid=$!
trap 'kill "$pid" || true' EXIT
# Not --sync: that ends in BadWindow when a window closes while it looks.
timeout 150 bash -c 'until xdotool search --onlyvisible --name "Whisper Transcriber Suite v"; do sleep 1; done'
sleep 5
# The class that StartupWMClass in the .desktop file names.
xdotool search --onlyvisible --class '^Whispertranscribersuite$'
import -window root "/out/$system.png"
kill -0 "$pid"
# Only now: the Tcl files of the system would hide one that the image lacks.
$add_tk
wish /tmp/digit.tcl
GUI
