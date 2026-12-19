#!/bin/bash
# Gathers what goes inside Shrink Studio.app, on a Mac (CI runs this on each kind of Mac):
#   engine/  a private Python with yt-dlp, Deno and ffmpeg (VideoToolbox), plus uv for the daily engine update
#   web/     the Shrink page as it is in this repo (the helper fetches newer ones by itself)
#   helper.py
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=..
[ "$(uname)" = Darwin ] || { echo "prepare.sh runs on a Mac"; exit 1; }
rm -rf engine web build-tmp helper.py
mkdir -p engine web build-tmp

curl -fsSL https://astral.sh/uv/install.sh | env UV_UNMANAGED_INSTALL="$PWD/build-tmp/uv" INSTALLER_NO_MODIFY_PATH=1 sh
UV="$PWD/build-tmp/uv/uv"
export UV_PYTHON_INSTALL_DIR="$PWD/build-tmp/py" UV_CACHE_DIR="$PWD/build-tmp/cache"
"$UV" python install 3.13
PY=$(find build-tmp/py -maxdepth 1 -type d -name "cpython-3.13.*-macos-*" | head -1)   # the real folder, not the 3.13 shortcut
[ -n "$PY" ] && [ ! -L "$PY" ] || { echo "Python folder not found"; exit 1; }
mv "$PY" engine/python
rm -f engine/python/lib/python3.13/EXTERNALLY-MANAGED   # the helper updates yt-dlp here every day
"$UV" pip install -q --python engine/python/bin/python3 "yt-dlp[default,curl-cffi]" deno imageio-ffmpeg
cp "$UV" engine/uv

P=engine/python/bin/python3
"$P" -c "import yt_dlp, curl_cffi, certifi, imageio_ffmpeg; print('yt-dlp', yt_dlp.version.__version__); print('ffmpeg', imageio_ffmpeg.get_ffmpeg_exe())"
"$(dirname "$P")/deno" --version | head -1
"$("$P" -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())')" -hide_banner -encoders 2>/dev/null | grep h264_videotoolbox || echo "WARNING: no h264_videotoolbox"
find engine -name '__pycache__' -type d -prune -exec rm -rf {} +
date -u +%Y%m%d%H%M%S > engine/stamp

for f in index.html version.json manifest.json apple-touch-icon.png favicon-32.png icon-192.png icon-512.png; do cp "$ROOT/$f" web/; done
cp "$ROOT/helper.py" helper.py
rm -rf build-tmp
du -sh engine
