#!/usr/bin/env bash
# A megosztási kép renderelése fej nélküli Chrome-mal: design/og.html → static/og-hu.png, static/og-en.png (1200×630).
set -euo pipefail
cd "$(dirname "$0")/.."
CHROME="${CHROME:-google-chrome}"
N=$(python3 -c "import ast,sys;t=ast.parse(open('webui.py').read());print(next(len(n.value.elts) for n in ast.walk(t) if isinstance(n,ast.Assign) and getattr(n.targets[0],'id','')=='ADATBAZISOK'))")
for lang in hu en; do
  "$CHROME" --headless=new --disable-gpu --hide-scrollbars --force-device-scale-factor=1 \
    --window-size=1200,630 --virtual-time-budget=8000 \
    --screenshot="static/og-$lang.png" "file://$PWD/design/og.html?lang=$lang&n=$N" >/dev/null 2>&1
  echo "static/og-$lang.png"
done
