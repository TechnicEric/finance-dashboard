#!/usr/bin/env bash
# Build "Finance Dashboard.app" - a launcher that runs desktop.py from this repo.
#
# Uses py2app alias mode (see setup_app.py): the app has a real executable, so the Dock
# shows its name and icon, but holds no copy of the code. It runs desktop.py from this
# repo with the .venv interpreter, so code changes / git pulls take effect on the next
# launch with no rebuild. Re-run this script only if the repo or .venv moves, or the
# icon or desktop requirements change.
#
# Usage: bash deploy/macos/build_app.sh [install-dir]   (default: ~/Applications)
set -euo pipefail

APP_NAME="Finance Dashboard"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
INSTALL_DIR="${1:-$HOME/Applications}"
APP="$INSTALL_DIR/$APP_NAME.app"
VENV_PY="$REPO/.venv/bin/python"

if [[ "$(uname)" != "Darwin" ]]; then
  echo "This builds a macOS app; run it on a Mac." >&2
  exit 1
fi

# 1. Python environment: the repo's .venv with the desktop extras.
if [[ ! -x "$VENV_PY" ]]; then
  echo "Creating .venv..."
  python3 -m venv "$REPO/.venv"
fi
echo "Installing desktop requirements into .venv..."
"$VENV_PY" -m pip install -q --disable-pip-version-check -r "$REPO/requirements-desktop.txt"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# 2. Icon: SVG -> transparent 1024px PNG (AppKit) -> iconset (sips) -> .icns (iconutil).
SRC_PNG="$WORK/icon.png"
"$VENV_PY" "$REPO/deploy/macos/render_icon.py" "$REPO/deploy/macos/icon.svg" "$SRC_PNG"
ICONSET="$WORK/AppIcon.iconset"
mkdir -p "$ICONSET"
for size in 16 32 128 256 512; do
  sips -z "$size" "$size" "$SRC_PNG" --out "$ICONSET/icon_${size}x${size}.png" >/dev/null
  double=$((size * 2))
  sips -z "$double" "$double" "$SRC_PNG" --out "$ICONSET/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$WORK/AppIcon.icns"

# 3. Alias-mode bundle, built in a temp dir so build/ and dist/ never land in the repo.
echo "Building app bundle..."
(
  cd "$WORK"
  FINANCE_APP_ICNS="$WORK/AppIcon.icns" "$VENV_PY" "$REPO/deploy/macos/setup_app.py" \
    py2app -A --dist-dir "$WORK/dist" --bdist-base "$WORK/build" >"$WORK/py2app.log" 2>&1
) || { cat "$WORK/py2app.log" >&2; exit 1; }

# 4. Install, register with Finder/Dock, and drop a Desktop shortcut.
mkdir -p "$INSTALL_DIR"
rm -rf "$APP"
mv "$WORK/dist/$APP_NAME.app" "$APP"
# Alias mode symlinks resources instead of copying them, and the icon's source is in
# $WORK, which is deleted on exit - so swap the link for a real copy.
ICNS="$APP/Contents/Resources/AppIcon.icns"
rm -f "$ICNS"
cp "$WORK/AppIcon.icns" "$ICNS"
touch "$APP"
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$APP" >/dev/null 2>&1 || true
ln -sfn "$APP" "$HOME/Desktop/$APP_NAME"

echo "Built: $APP"
echo "Desktop shortcut: ~/Desktop/$APP_NAME (drag the app to the Dock too, if you like)"
echo "Logs: $REPO/data/desktop.log"
