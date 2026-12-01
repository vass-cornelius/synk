#!/bin/bash
# Builds Synk.app — a double-clickable macOS app that runs the Synk desktop UI
# from this checkout (using ../venv). Every person builds it on their own Mac;
# the result can't be copied to another Mac. Re-run it after moving the folder.
#
#   ./app/build_macos_app.sh            # builds app/dist/Synk.app
#   ./app/build_macos_app.sh --install  # ...and copies it to ~/Applications
#
# Set PYTHON=/path/to/python3 to choose the interpreter used for a new venv.
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(dirname "$APP_DIR")"
VENV="$ROOT_DIR/venv"
DIST="$APP_DIR/dist"
BUNDLE="$DIST/Synk.app"
PY="${PYTHON:-python3}"
PIP=("$VENV/bin/python" -m pip --disable-pip-version-check)

echo "▶ Preparing Python environment in $VENV"
if ! "$VENV/bin/python" -c 'import sys' >/dev/null 2>&1; then
  if ! command -v "$PY" >/dev/null 2>&1; then
    echo "❌ '$PY' was not found. Install Python 3 from https://www.python.org/downloads/ and run this again."
    exit 1
  fi
  if [ -e "$VENV" ]; then
    echo "  The existing venv is broken (was its Python removed or upgraded?) — recreating it."
    "$PY" -m venv --clear "$VENV"
  else
    "$PY" -m venv "$VENV"
  fi
fi

if ! "$VENV/bin/python" -c 'import sys; sys.exit(sys.version_info < (3, 9))'; then
  echo "❌ Synk needs Python 3.9 or newer (venv has $("$VENV/bin/python" -V 2>&1))."
  echo "   Install a newer Python from https://www.python.org/downloads/, delete $VENV and run this again."
  exit 1
fi
echo "  Using $("$VENV/bin/python" -V 2>&1)"

# Old pip versions (e.g. 21.x in venvs made from macOS's built-in Python 3.9)
# pick a broken pyobjc source package instead of a prebuilt wheel. Always upgrade.
if ! "${PIP[@]}" install --quiet --upgrade pip; then
  echo "  ⚠️  Could not upgrade pip (offline?). Continuing with $("${PIP[@]}" --version | cut -d' ' -f1-2)."
fi

if ! "${PIP[@]}" install --quiet -r "$ROOT_DIR/requirements.txt"; then
  echo "❌ Installing Synk's dependencies failed (see the pip output above)."
  exit 1
fi

if ! "${PIP[@]}" install --quiet -r "$APP_DIR/requirements.txt"; then
  echo "  ⚠️  Installing pywebview failed (see the pip output above)."
  echo "     Synk.app will still work, but opens in your web browser instead of its own window."
fi

echo "▶ Building $BUNDLE"
rm -rf "$BUNDLE"
mkdir -p "$BUNDLE/Contents/MacOS" "$BUNDLE/Contents/Resources" "$APP_DIR/.state"

# Launcher: runs the app with this checkout's venv; logs go to app/.state/app.log.
# If the folder was moved or the venv broke, it says so instead of failing silently.
{
  echo '#!/bin/bash'
  printf 'export ROOT=%q\n' "$ROOT_DIR"
  printf 'PYTHON=%q\n' "$VENV/bin/python"
  cat <<'LAUNCHER'
if ! cd "$ROOT" 2>/dev/null || ! "$PYTHON" -c 'import sys' >/dev/null 2>&1; then
  /usr/bin/osascript -e 'display alert "Synk can’t start" message "Synk was built for the folder " & (system attribute "ROOT") & ", which is missing or has no working Python environment.\n\nOpen Terminal in your synk folder and run:\n./app/build_macos_app.sh --install" as critical' >/dev/null 2>&1
  exit 1
fi
mkdir -p "$ROOT/app/.state"
exec "$PYTHON" "$ROOT/app/main.py" "$@" >>"$ROOT/app/.state/app.log" 2>&1
LAUNCHER
} > "$BUNDLE/Contents/MacOS/Synk"
chmod +x "$BUNDLE/Contents/MacOS/Synk"

# The version comes from app/version.py (also shown in the window title).
VERSION="$("$VENV/bin/python" "$APP_DIR/version.py")"
cat > "$BUNDLE/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Synk</string>
  <key>CFBundleDisplayName</key><string>Synk</string>
  <key>CFBundleIdentifier</key><string>local.synk.app</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>Synk</string>
  <key>CFBundleIconFile</key><string>Synk</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>LSApplicationCategoryType</key><string>public.app-category.productivity</string>
</dict>
</plist>
PLIST

echo "▶ Rendering icon"
if ! "$VENV/bin/python" "$APP_DIR/tools/make_icon.py" "$BUNDLE/Contents/Resources/Synk.icns"; then
  echo "  (icon generation failed — the app still works, just with a generic icon)"
fi
touch "$BUNDLE"

if [ "${1:-}" = "--install" ]; then
  INSTALLED="$HOME/Applications/Synk.app"
  LSREGISTER=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister
  mkdir -p "$HOME/Applications"
  rm -rf "$INSTALLED"
  # Move (not copy) the bundle, so Spotlight finds a single Synk.app instead of
  # one in ~/Applications and a second one in app/dist.
  "$LSREGISTER" -u "$BUNDLE" >/dev/null 2>&1 || true
  mv "$BUNDLE" "$INSTALLED"
  rmdir "$DIST" 2>/dev/null || true
  # Tell Launch Services and Spotlight about it right away, rather than whenever they notice.
  "$LSREGISTER" -f "$INSTALLED" >/dev/null 2>&1 || true
  mdimport "$INSTALLED" >/dev/null 2>&1 || true
  echo "✅ Installed to ~/Applications/Synk.app (find it with ⌘-Space → Synk)"
else
  echo "✅ Built $BUNDLE"
  echo "   Open it with:  open \"$BUNDLE\"   (or run again with --install)"
fi
