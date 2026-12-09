#!/usr/bin/env bash
# A megosztási kép renderelése fej nélküli Chrome-mal: design/og.html → static/og-hu.png, static/og-en.png (1200×630).
set -euo pipefail
cd "$(dirname "$0")/.."
CHROME="${CHROME:-google-chrome}"
for lang in hu en; do
  "$CHROME" --headless=new --disable-gpu --hide-scrollbars --force-device-scale-factor=1 \
    --window-size=1200,630 --virtual-time-budget=8000 \
    --screenshot="static/og-$lang.png" "file://$PWD/design/og.html?lang=$lang" >/dev/null 2>&1
  echo "static/og-$lang.png"
done
