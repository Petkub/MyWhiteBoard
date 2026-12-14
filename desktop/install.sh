#!/usr/bin/env bash
# Build + install the MyWhiteBoard desktop app for this user (no sudo, no Brave).
#
#   desktop/install.sh              build from this repo and install / update
#   desktop/install.sh --vendor     also re-snapshot the CDN libs (after a version bump)
#   desktop/install.sh --uninstall  remove the app (notebooks are kept)
#
# Result: a self-contained Electron app in ~/.local/opt/mywhiteboard (the repo
# can move or be deleted afterwards), app-menu entry, icon, *.whiteboard file
# type, "Open with" for PDFs/images, and `mywhiteboard` in ~/.local/bin.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(dirname "$HERE")"
DEST="$HOME/.local/opt/mywhiteboard"
SHARE="${XDG_DATA_HOME:-$HOME/.local/share}"
DESKTOP="$SHARE/applications/mywhiteboard.desktop"
MIMEXML="$SHARE/mime/packages/mywhiteboard.xml"
ICONS="$SHARE/icons/hicolor"
BIN="$HOME/.local/bin/mywhiteboard"

refresh_caches() {
  command -v update-desktop-database >/dev/null && update-desktop-database "$SHARE/applications" 2>/dev/null || true
  command -v update-mime-database >/dev/null && update-mime-database "$SHARE/mime" >/dev/null 2>&1 || true
  command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t "$ICONS" 2>/dev/null || true
}

if [ "${1:-}" = "--uninstall" ]; then
  rm -rf "$DEST" "$DESKTOP" "$MIMEXML" "$BIN"
  rm -f "$ICONS"/*/apps/mywhiteboard.png
  refresh_caches
  echo "MyWhiteBoard removed."
  echo "Kept: notebooks in ~/Documents/MyWhiteBoard, app data in ~/.config/MyWhiteBoard"
  exit 0
fi

cd "$HERE"
[ -x node_modules/.bin/electron ] || npm install --no-audit --no-fund
if [ "${1:-}" = "--vendor" ] || [ ! -f vendor/manifest.json ]; then node vendor.mjs; fi
[ -f icon.png ] || convert -background none -density 512 "$REPO/icon.svg" -resize 512x512 icon.png

# ---- assemble: Electron runtime + resources/app/{main,preload,vendor,web} ----
STAGE="$HOME/.local/opt/.mywhiteboard-stage"
rm -rf "$STAGE"; mkdir -p "$(dirname "$DEST")"
cp -a node_modules/electron/dist "$STAGE"
mv "$STAGE/electron" "$STAGE/mywhiteboard"           # -> app.isPackaged, own process name
rm -f "$STAGE/resources/default_app.asar"
APPDIR="$STAGE/resources/app"
mkdir -p "$APPDIR/web"
cp -a main.cjs preload.cjs package.json icon.png vendor "$APPDIR/"
cp -a "$REPO/index.html" "$REPO/icon.svg" "$REPO/manifest.webmanifest" "$REPO/css" "$REPO/js" "$REPO/assets" "$APPDIR/web/"

# swap in atomically-ish (the app may be running from DEST: close it first)
if pgrep -f "^$DEST/mywhiteboard" >/dev/null; then
  echo "MyWhiteBoard is running — close it, then run this again."; rm -rf "$STAGE"; exit 1
fi
rm -rf "$DEST.old"; [ -d "$DEST" ] && mv "$DEST" "$DEST.old"
mv "$STAGE" "$DEST"; rm -rf "$DEST.old"

# ---- icons, file type, menu entry, CLI ----
for s in 512 256 128 64 48 32; do
  mkdir -p "$ICONS/${s}x${s}/apps"
  convert icon.png -resize "${s}x${s}" "$ICONS/${s}x${s}/apps/mywhiteboard.png"
done

mkdir -p "$(dirname "$MIMEXML")"
cat > "$MIMEXML" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<mime-info xmlns="http://www.freedesktop.org/standards/shared-mime-info">
  <mime-type type="application/x-mywhiteboard">
    <comment>MyWhiteBoard notebook</comment>
    <glob pattern="*.whiteboard"/>
    <icon name="mywhiteboard"/>
  </mime-type>
</mime-info>
EOF

mkdir -p "$(dirname "$DESKTOP")"
cat > "$DESKTOP" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=MyWhiteBoard
GenericName=Handwriting Notebook
Comment=Handwriting notebooks — works offline
Exec="$DEST/mywhiteboard" %F
Icon=mywhiteboard
Terminal=false
Categories=Office;
Keywords=whiteboard;notes;notebook;handwriting;pdf;
MimeType=application/x-mywhiteboard;application/pdf;image/png;image/jpeg;image/webp;image/gif;
StartupNotify=true
StartupWMClass=mywhiteboard
EOF

mkdir -p "$(dirname "$BIN")"
ln -sf "$DEST/mywhiteboard" "$BIN"

refresh_caches
command -v xdg-mime >/dev/null && xdg-mime default mywhiteboard.desktop application/x-mywhiteboard || true

echo "Installed MyWhiteBoard -> $DEST ($(du -sh "$DEST" | cut -f1))"
echo "Launch it from the app menu, or run: mywhiteboard"
