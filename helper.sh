#!/bin/bash
# Shrink helper installer for Mac. No admin password needed; everything goes in ~/ShrinkHelper.
# Install:  curl -fsSL https://voodoovid.github.io/Shrink/helper.sh | bash
# Remove:   curl -fsSL https://voodoovid.github.io/Shrink/helper.sh | bash -s remove
main() {
  set -u
  local SITE="${SHRINK_SITE:-https://voodoovid.github.io/Shrink/}" APP="$HOME/ShrinkHelper"
  local NAME=com.shrink.helper URL=http://127.0.0.1:8130/ i
  local PLIST="$HOME/Library/LaunchAgents/$NAME.plist"
  ok()  { printf '\033[32m● PASS\033[0m  %s\n' "$1"; }
  bad() { printf '\033[31m● FAIL\033[0m  %s\n' "$1"; exit 1; }

  if [ "${1:-}" = remove ]; then
    launchctl bootout "gui/$(id -u)/$NAME" 2>/dev/null
    rm -f "$PLIST"; rm -rf "$APP"
    ok "Shrink helper removed"; return
  fi
  [ "$(uname)" = Darwin ] || bad "This installer is for a Mac"
  echo "Setting up the Shrink helper (about a minute)…"
  mkdir -p "$APP/bin" "$HOME/Library/LaunchAgents" || bad "Couldn't create $APP"
  export UV_PYTHON_INSTALL_DIR="$APP/python" UV_CACHE_DIR="$APP/cache"

  if [ ! -x "$APP/bin/uv" ]; then
    curl -fsSL https://astral.sh/uv/install.sh | env UV_UNMANAGED_INSTALL="$APP/bin" sh >/dev/null 2>&1
  fi
  [ -x "$APP/bin/uv" ] || bad "Installer tool (uv) didn't download. Check the internet connection"
  ok "Installer tool"
  [ -x "$APP/venv/bin/python" ] || "$APP/bin/uv" venv -q --managed-python --python 3.13 "$APP/venv" </dev/null || bad "Python didn't install"
  ok "Python (private copy, only for the helper)"
  "$APP/bin/uv" pip install -q --python "$APP/venv/bin/python" -U "yt-dlp[default,curl-cffi]" deno imageio-ffmpeg </dev/null || bad "The YouTube and MP3 engines didn't install"
  date +%s > "$APP/engine-checked"
  ok "YouTube and MP3 engines"
  curl -fsSL "${SITE}helper.py" -o "$APP/helper.new" && mv "$APP/helper.new" "$APP/helper.py" || bad "The helper didn't download"

  cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>$NAME</string>
<key>ProgramArguments</key><array><string>$APP/venv/bin/python</string><string>$APP/helper.py</string></array>
<key>EnvironmentVariables</key><dict><key>PYTHONUTF8</key><string>1</string><key>UV_PYTHON_INSTALL_DIR</key><string>$APP/python</string><key>UV_CACHE_DIR</key><string>$APP/cache</string></dict>
<key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
<key>StandardOutPath</key><string>$APP/log.txt</string><key>StandardErrorPath</key><string>$APP/log.txt</string>
</dict></plist>
EOF
  launchctl bootout "gui/$(id -u)/$NAME" 2>/dev/null; sleep 1
  launchctl bootstrap "gui/$(id -u)" "$PLIST" || bad "macOS wouldn't start the helper"
  for i in $(seq 1 40); do
    curl -fs -m 2 -H 'X-Shrink: 1' "${URL}api/hello" >/dev/null 2>&1 && break
    [ "$i" = 40 ] && bad "The helper didn't answer. Details are in $APP/log.txt"
    sleep .5
  done
  ok "Helper is running (it starts by itself when you log in)"
  echo "Opening Shrink…"
  open "${URL}?test=1"
}
main "$@"
