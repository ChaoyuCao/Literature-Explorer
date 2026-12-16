#!/usr/bin/env bash
set -euo pipefail

# Build a native macOS LiteratureExplorer.app bundle + standalone `literature` CLI + DMG/ZIP.
# Run on macOS (Apple Silicon arm64 or Intel x86_64) with Python 3.11+.

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "Error: scripts/build_macos.sh must be run on macOS (Darwin)." >&2
  exit 1
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PYTHON_BIN="${PYTHON_BIN:-python3}"
ARCH="$(uname -m)"
VERSION="$("$PYTHON_BIN" -c 'import literature; print(literature.__version__)')"
OUT_DIR="${1:-$ROOT/dist/macos-${VERSION}-${ARCH}}"
WORK_DIR="$ROOT/build/macos-${ARCH}"

echo "==> Building Literature Explorer ${VERSION} for macOS (${ARCH})"
mkdir -p "$OUT_DIR" "$WORK_DIR"
OUT_DIR="$(cd "$OUT_DIR" && pwd)"

VENV_DIR="$WORK_DIR/venv"
if [[ ! -d "$VENV_DIR" ]]; then
  "$PYTHON_BIN" -m venv "$VENV_DIR"
fi

"$VENV_DIR/bin/python" -m pip install --upgrade pip
"$VENV_DIR/bin/python" -m pip install -r requirements-release.txt pywebview

echo "==> Running automated unit test suite"
"$VENV_DIR/bin/python" -m unittest discover -s tests

echo "==> Generating macOS app icon (.icns)"
ICON_PATH="$WORK_DIR/LiteratureExplorer.icns"
"$VENV_DIR/bin/python" -m scripts.generate_icon --output "$ICON_PATH"

echo "==> Building standalone terminal CLI binary: literature"
"$VENV_DIR/bin/python" -m PyInstaller \
  --noconfirm --clean --onefile --console --noupx \
  --name literature \
  --paths "$ROOT" \
  --distpath "$OUT_DIR" \
  --workpath "$WORK_DIR/pyinstaller-cli" \
  --specpath "$WORK_DIR" \
  --collect-data certifi \
  --add-data "$ROOT/literature/dashboard.html:literature" \
  --add-data "$ROOT/literature/explorer.js:literature" \
  --add-data "$ROOT/literature/studio.html:literature" \
  --add-data "$ROOT/literature/studio.css:literature" \
  --add-data "$ROOT/literature/studio.js:literature" \
  "$ROOT/scripts/release_entry.py"

echo "==> Building macOS desktop app bundle: LiteratureExplorer.app"
"$VENV_DIR/bin/python" -m PyInstaller \
  --noconfirm --clean --onedir --windowed --noupx \
  --name LiteratureExplorer \
  --osx-bundle-identifier "io.github.chaoyucao.literature-explorer" \
  --icon "$ICON_PATH" \
  --paths "$ROOT" \
  --distpath "$OUT_DIR" \
  --workpath "$WORK_DIR/pyinstaller-app" \
  --specpath "$WORK_DIR" \
  --collect-data certifi \
  --add-data "$ROOT/literature/dashboard.html:literature" \
  --add-data "$ROOT/literature/explorer.js:literature" \
  --add-data "$ROOT/literature/studio.html:literature" \
  --add-data "$ROOT/literature/studio.css:literature" \
  --add-data "$ROOT/literature/studio.js:literature" \
  "$ROOT/scripts/gui_entry.py"

APP_BUNDLE="$OUT_DIR/LiteratureExplorer.app"
echo "==> Embedding literature CLI inside LiteratureExplorer.app/Contents/MacOS/"
cp "$OUT_DIR/literature" "$APP_BUNDLE/Contents/MacOS/literature"
chmod +x "$APP_BUNDLE/Contents/MacOS/literature"

# Ensure Retina crispness and version metadata in Info.plist
PLIST="$APP_BUNDLE/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString ${VERSION}" "$PLIST" 2>/dev/null || \
  /usr/libexec/PlistBuddy -c "Add :CFBundleShortVersionString string ${VERSION}" "$PLIST"
/usr/libexec/PlistBuddy -c "Set :NSHighResolutionCapable true" "$PLIST" 2>/dev/null || \
  /usr/libexec/PlistBuddy -c "Add :NSHighResolutionCapable bool true" "$PLIST"

# Ad-hoc code sign for local Apple Silicon execution
codesign --force --deep --sign - "$APP_BUNDLE" || true

# Create convenient CLI installer script
STAGE="$WORK_DIR/dmg-stage"
rm -rf "$STAGE"
mkdir -p "$STAGE"
cp -R "$APP_BUNDLE" "$STAGE/"
cp "$OUT_DIR/literature" "$STAGE/literature"
cp "$ROOT/README.md" "$ROOT/LICENSE" "$ROOT/literature-config.example.json" "$STAGE/"
ln -s /Applications "$STAGE/Applications"

cat > "$STAGE/install-cli.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
TARGET_DIR="${1:-/usr/local/bin}"
SRC="/Applications/LiteratureExplorer.app/Contents/MacOS/literature"
if [[ ! -x "$SRC" ]]; then
  SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/literature"
fi
mkdir -p "$TARGET_DIR"
ln -sf "$SRC" "$TARGET_DIR/literature"
echo "Installed 'literature' CLI symlink at $TARGET_DIR/literature"
"$TARGET_DIR/literature" --version
EOF
chmod +x "$STAGE/install-cli.sh"

DMG_NAME="LiteratureExplorer-${VERSION}-macos-${ARCH}.dmg"
ZIP_NAME="LiteratureExplorer-${VERSION}-macos-${ARCH}.zip"

echo "==> Creating DMG disk image: $DMG_NAME"
hdiutil create -volname "Literature Explorer ${VERSION}" \
  -srcfolder "$STAGE" \
  -ov -format UDZO \
  "$OUT_DIR/$DMG_NAME"

echo "==> Creating portable ZIP archive: $ZIP_NAME"
(cd "$STAGE" && ditto -c -k --sequesterRsrc --keepParent LiteratureExplorer.app "$OUT_DIR/$ZIP_NAME")

echo "==> Verifying CLI binary"
"$OUT_DIR/literature" --version
"$OUT_DIR/literature" journals --preset cns >/dev/null
"$OUT_DIR/literature" sources >/dev/null

echo "==> Writing SHA256SUMS.txt"
(cd "$OUT_DIR" && shasum -a 256 "$DMG_NAME" "$ZIP_NAME" literature > SHA256SUMS.txt)

echo "==> Done! Artifacts in: $OUT_DIR"
ls -lh "$OUT_DIR"
