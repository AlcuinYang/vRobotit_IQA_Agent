#!/usr/bin/env bash
# Render all IQAgent 16:9 HTML diagrams to 2x Retina PNGs using headless Google Chrome.
# Usage: bash docs/assets/src/render.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
OUT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

if [ ! -x "$CHROME" ]; then
  echo "Error: Google Chrome not found at $CHROME" >&2
  exit 1
fi

render_one() {
  local html_name="$1"
  local png_name="$2"
  echo "Rendering $html_name -> $png_name ..."
  "$CHROME" \
    --headless=new \
    --disable-gpu \
    --hide-scrollbars \
    --force-device-scale-factor=2 \
    --window-size=1344,756 \
    --screenshot="$OUT_DIR/$png_name" \
    "file://$SCRIPT_DIR/$html_name" \
    2>/dev/null
}

render_one "01-capabilities.html" "01-capabilities-16x9.png"
render_one "02-architecture.html" "02-architecture-16x9.png"
render_one "03-workflow.html"     "03-workflow-16x9.png"
render_one "04-model-plug.html"   "04-model-plug-16x9.png"

echo "Done. Rendered files:"
ls -lh "$OUT_DIR"/*.png
