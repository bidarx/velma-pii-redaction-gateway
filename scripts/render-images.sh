#!/usr/bin/env bash
# Render docs/images/src/*.html to docs/images/*.png with headless Chrome (2x),
# sized to the content so the images carry no extra margin.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -z "${CHROME:-}" ]; then
  for c in "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" google-chrome-stable google-chrome chromium chromium-browser; do
    if command -v "$c" >/dev/null 2>&1; then CHROME=$(command -v "$c"); break; fi
  done
fi
[ -n "${CHROME:-}" ] || { echo "Chrome or Chromium not found. Set CHROME to its path." >&2; exit 1; }
chrome() { "$CHROME" --headless=new --disable-gpu --hide-scrollbars "$@" 2>/dev/null; }
render() { # name width selector
  local url="file://$PWD/docs/images/src/$1.html"
  local h
  h=$(chrome --window-size="$2,3000" --virtual-time-budget=2000 --dump-dom "$url" | grep -o 'data-h="[0-9]*"' | head -1 | tr -dc 0-9)
  chrome --force-device-scale-factor=2 --window-size="$2,$h" --virtual-time-budget=2000 --screenshot="$PWD/docs/images/$1.png" "$url" >/dev/null
}
render banner 1920
render pipeline 1200
render replay 1100
render leaktest 1100
