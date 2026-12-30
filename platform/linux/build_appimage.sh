#!/usr/bin/env bash
# Run in a clean Ubuntu 22.04 checkout with CPython 3.11 and Tk.
set -Eeuo pipefail
trap 'echo "AppImage build failed at line $LINENO: $BASH_COMMAND" >&2' ERR
cd "$(dirname "$0")/../.."
[[ $(uname -m) == x86_64 && $(getconf GNU_LIBC_VERSION) == 'glibc 2.35' ]]
python3 -c 'import sys, tkinter; assert sys.version_info[:2] == (3,11)'
sudo apt-get update -qq
sudo apt-get install -y --no-install-recommends libportaudio2 binutils unzip desktop-file-utils \
    gcc make pkg-config libxft-dev libxcursor1 appstream

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
fetch() {
    local url=$1 hash=$2 file=$3
    echo "Fetching $url"
    curl --proto '=https' --proto-redir '=https' -fsSL --retry 4 -o "$file" "$url"
    printf '%s  %s\n' "$hash" "$file" | sha256sum --check -
}

# Use tagged releases including a month-end FFmpeg archive (daily builds expire).
fetch https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage \
    ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0 "$work/appimagetool"
fetch https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64 \
    2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d "$work/runtime"
fetch https://github.com/yt-dlp/yt-dlp/releases/download/2026.12.12/yt-dlp_linux \
    57fb976d662123be366065e364f0f4a8924007c2988c7b1ca3b309201333cc7a "$work/yt-dlp"
fetch https://github.com/denoland/deno/releases/download/v2.9.9/deno-x86_64-unknown-linux-gnu.zip \
    96d071a7efe3104f3aab665ea4cfd7be8268a9b0e1ecdb4648b0108da91dd909 "$work/deno.zip"
ff_url=https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2026-11-30-12-45/ffmpeg-n8.1.3-1018-g945159fc5b-linux64-gpl-8.1.tar.xz
fetch "$ff_url" 3bd3f0fbc19de29dc1ab395ca8539cd4f202d6a95be6a7ff7a8e2ddb966f92da "$work/ffmpeg.tar.xz"
fetch https://www.x.org/releases/individual/lib/libXft-2.3.9.tar.xz \
    60a25b78945ed6932635b3bb1899a517d31df7456e69867ffba27f89ff3976f5 "$work/libXft.tar.xz"
chmod +x "$work/appimagetool"
unzip -q "$work/deno.zip" deno -d "$work"
mkdir "$work/ff"
tar -xJf "$work/ffmpeg.tar.xz" --strip-components=1 -C "$work/ff"
# Ubuntu 22.04 has libXft 2.3.4. It sends an emoji in full size, which the X server refuses; Tk 8.6.12 then
# writes to a dead stack frame and the program ends. It also measures variable fixed-width fonts too wide.
mkdir "$work/xft"
tar -xJf "$work/libXft.tar.xz" --strip-components=1 -C "$work/xft"
(cd "$work/xft" && ./configure --quiet --disable-static --prefix="$work/xft/out" && make -s install)

python3 tools/kirinki/release.py test "$work/deno" "$work/ff/bin/ffmpeg"
python3 -m venv "$work/env"
py=$work/env/bin/python
"$py" -m pip install --only-binary=:all: --require-hashes --force-reinstall -r platform/linux/appimage-requirements.txt
"$py" -m pip check
"$py" -c 'import av, bidi, ctranslate2, faster_whisper, onnxruntime, sherpa_onnx, sounddevice, _pywhispercpp'
"$py" -m PyInstaller --clean --workpath "$work/freeze" platform/linux/whisper_project_linux.spec

# Stage standalone tools after freezing. In particular, never rewrite yt-dlp's
# own PyInstaller archive or include a developer's local bin/ directory.
appdir=$work/WhisperTranscriberSuite.AppDir
payload=dist/WhisperTranscriberSuite
tools=$payload/bin
mkdir -p "$tools" "$appdir/usr" "$payload/notices"
# Share the platform-independent ONNX downloads and verified hashes.
"$py" tools/fetch_windows_build_deps.py --root "$payload" --select diarization-segmentation --select diarization-embedding
cp THIRD_PARTY_NOTICES.md "$payload/"
touch "$payload/no_voice_clone.flag"
test -s "$payload/libportaudio.so.2"
test -s "$payload/libXft.so.2"
test -s "$payload/libXcursor.so.1"  # drag and drop needs it
install -m755 -s "$work/xft/out/lib/libXft.so.2" "$payload/libXft.so.2"
cp "$work/xft/COPYING" "$payload/notices/libXft.txt"
install -m755 "$work/ff/bin/ffmpeg" "$work/ff/bin/ffprobe" "$work/yt-dlp" "$work/deno" "$tools/"
cp "$work/ff/LICENSE.txt" "$payload/notices/"
cp /usr/share/common-licenses/GPL-3 "$payload/COPYING.GPLv3.txt"
cp /usr/share/doc/libportaudio2/copyright "$payload/notices/PortAudio.txt"
# PyInstaller drops most licence files: add those of every Python package ...
"$py" - "$payload/notices/python" <<'PY'
import re, sys, sysconfig
from importlib.metadata import distributions
from pathlib import Path
out = Path(sys.argv[1])
for dist in distributions():
    for file in dist.files or ():
        if re.match(r"(licen[cs]e|copying|notice|authors)", file.name, re.I) and file.suffix not in (".py", ".pyc"):
            target = out / dist.metadata["Name"] / "-".join(file.parts[-2:])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(Path(dist.locate_file(file)).read_bytes())
text = Path(sysconfig.get_path("stdlib"), "LICENSE.txt")
(out / "CPython.txt").write_bytes(text.read_bytes())
PY
# ... and of every Ubuntu library beside the program (Tcl/Tk, OpenSSL, JACK, X11 ...).
mkdir -p "$payload/notices/ubuntu"
for lib in "$payload"/lib*.so*; do
    pkg=$(dpkg -S "*/$(basename "$lib")" 2>/dev/null | head -n1 | cut -d: -f1) || true
    [[ -n $pkg && -f /usr/share/doc/$pkg/copyright ]] || continue
    cp "/usr/share/doc/$pkg/copyright" "$payload/notices/ubuntu/$pkg.txt"
done
test -s "$payload/notices/python/CPython.txt"
test -s "$payload/notices/ubuntu/libjack-jackd2-0.txt"
# GNU Readline (GPL) must stay out: the image carries neither its notice nor its source.
test -z "$(find "$payload" -name "*readline*.so*")"
{
    echo "FFmpeg and FFprobe from $ff_url"
    echo "Build scripts and source references at https://github.com/BtbN/FFmpeg-Builds"
    "$tools/ffmpeg" -L
    "$tools/ffprobe" -L
} > "$payload/notices/FFmpeg.txt"
"$tools/ffmpeg" -hide_banner -filters | grep -w subtitles
"$tools/yt-dlp" --version
"$tools/deno" --version
cp -a "$payload" "$appdir/usr/bin"
cp assets/whisper.png "$appdir/whisper.png"
ln -s whisper.png "$appdir/.DirIcon"
cat > "$appdir/io.github.Milomilo777.WhisperTranscriberSuite.desktop" <<'DESKTOP'
[Desktop Entry]
Type=Application
Name=Whisper Transcriber Suite
Exec=WhisperTranscriberSuite %F
Icon=whisper
MimeType=audio/mpeg;audio/x-wav;audio/flac;audio/ogg;audio/mp4;video/mp4;video/webm;video/x-matroska;video/quicktime;
StartupWMClass=Whispertranscribersuite
Categories=AudioVideo;Audio;
Terminal=false
DESKTOP
desktop-file-validate "$appdir/io.github.Milomilo777.WhisperTranscriberSuite.desktop"
meta=io.github.Milomilo777.WhisperTranscriberSuite.metainfo.xml
install -Dm644 "platform/linux/$meta" "$appdir/usr/share/metainfo/$meta"
appstreamcli validate --no-net "$appdir/usr/share/metainfo/$meta"
cat > "$appdir/AppRun" <<'RUN'
#!/bin/sh
export CUDA_VISIBLE_DEVICES=${CUDA_VISIBLE_DEVICES-}
exec "$(dirname "$0")/usr/bin/WhisperTranscriberSuite" "$@"
RUN
chmod +x "$appdir/AppRun"
version=$("$py" -c 'from core import __version__; print(__version__)')
# Published images only offer an update whose file has this name (core/updates.py).
image="dist/WhisperTranscriberSuite-v${version}-linux-x86_64.AppImage"
update='gh-releases-zsync|Milomilo777|whisper-transcriber-suite|latest|WhisperTranscriberSuite-v*-linux-x86_64.AppImage.zsync'
# The pinned tool writes the zsync file in its working directory.
(cd dist && ARCH=x86_64 "$work/appimagetool" --appimage-extract-and-run --runtime-file "$work/runtime" -u "$update" "$appdir" "${image##*/}")
test -x "$image"
test -s "$image.zsync"
test "$("$image" --appimage-updateinformation)" = "$update"
