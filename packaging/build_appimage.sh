#!/bin/bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

echo "=== Building DucksDrive AppImage ==="

# Check dependencies
for cmd in pip curl unzip; do
    if ! command -v "$cmd" &> /dev/null; then
        echo "Error: '$cmd' is required."
        exit 1
    fi
done

# Detect Python environment
PYTHON_BIN="python3"
if [ -x "$HOME/.local/share/ducksdrive/venv/bin/python3" ]; then
    PYTHON_BIN="$HOME/.local/share/ducksdrive/venv/bin/python3"
elif [ -x "/usr/share/ducksdrive/venv/bin/python3" ]; then
    PYTHON_BIN="/usr/share/ducksdrive/venv/bin/python3"
fi

# Ensure PyInstaller is installed
if ! "$PYTHON_BIN" -m PyInstaller --version &> /dev/null; then
    echo "Installing PyInstaller..."
    "$PYTHON_BIN" -m pip install pyinstaller || pip install --user pyinstaller || pip install --user pyinstaller --break-system-packages
fi

# Clean previous build artifacts
rm -rf build dist AppDir

# Run PyInstaller
echo "Running PyInstaller..."
"$PYTHON_BIN" -m PyInstaller --name ducksdrive --windowed --icon=ducksdrive/assets/icon.svg --add-data "ducksdrive/assets/icon.svg:ducksdrive/assets" --paths . --hidden-import PySide6.QtSvg --hidden-import PySide6.QtDBus --noconfirm ducksdrive/__main__.py

# Create AppDir
echo "Creating AppDir structure..."
mkdir -p AppDir/usr/bin
mkdir -p AppDir/usr/lib
mkdir -p AppDir/usr/share/applications
mkdir -p AppDir/usr/share/metainfo
mkdir -p AppDir/usr/share/icons/hicolor/scalable/apps
mkdir -p AppDir/usr/share/icons/hicolor/256x256/apps

# Copy PyInstaller output to AppDir
cp -r dist/ducksdrive/* AppDir/usr/bin/

# Bundle non-excludelist XCB/XKB shared libraries required by Qt's xcb platform plugin
echo "Bundling Qt XCB/XKB runtime libraries..."
QXCB_SO="$(find AppDir/usr/bin -name 'libqxcb.so' -print -quit || true)"
if [ -n "$QXCB_SO" ]; then
    while IFS= read -r libpath; do
        [ -f "$libpath" ] || continue
        libname="$(basename "$libpath")"
        case "$libname" in
            libxcb.so.1|libxcb-dri2.so.0|libxcb-dri3.so.0)
                continue
                ;;
            libxkbcommon*.so*|libxcb-*.so*)
                if [ ! -e "AppDir/usr/bin/_internal/$libname" ] && [ ! -e "AppDir/usr/lib/$libname" ]; then
                    cp -L "$libpath" "AppDir/usr/lib/$libname"
                fi
                ;;
        esac
    done < <(LD_LIBRARY_PATH="AppDir/usr/bin/_internal:${LD_LIBRARY_PATH:-}" ldd "$QXCB_SO" | awk '/=> \//{print $3}')
fi

# Copy rclone statically to the AppDir so it runs anywhere
echo "Downloading rclone static binary for AppImage..."
RCLONE_VERSION="v1.76.1"
RCLONE_SHA256="76e009a1d5d9325eeec3f9e0f6140c48f7b06a8cc66cec4d8ce8f1024ffa6c31"
curl -fsSLO "https://downloads.rclone.org/${RCLONE_VERSION}/rclone-${RCLONE_VERSION}-linux-amd64.zip"
echo "${RCLONE_SHA256}  rclone-${RCLONE_VERSION}-linux-amd64.zip" | sha256sum -c -
unzip -j "rclone-${RCLONE_VERSION}-linux-amd64.zip" "rclone-${RCLONE_VERSION}-linux-amd64/rclone" -d AppDir/usr/bin/
rm "rclone-${RCLONE_VERSION}-linux-amd64.zip"
chmod +x AppDir/usr/bin/rclone

# Copy icons (scalable SVG + 256x256 PNG for .DirIcon and thumbnails)
cp ducksdrive/assets/icon.svg AppDir/usr/share/icons/hicolor/scalable/apps/ducksdrive.svg
cp ducksdrive/assets/icon.svg AppDir/ducksdrive.svg

ICON_PNG="AppDir/usr/share/icons/hicolor/256x256/apps/ducksdrive.png"
if command -v rsvg-convert &> /dev/null; then
    rsvg-convert -w 256 -h 256 ducksdrive/assets/icon.svg -o "$ICON_PNG"
else
    "$PYTHON_BIN" -c "
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication
import sys
app = QApplication(sys.argv)
renderer = QSvgRenderer('ducksdrive/assets/icon.svg')
img = QImage(256, 256, QImage.Format.Format_ARGB32)
img.fill(0)
painter = QPainter(img)
renderer.render(painter)
painter.end()
img.save('$ICON_PNG')
"
fi
cp "$ICON_PNG" AppDir/ducksdrive.png
cp "$ICON_PNG" AppDir/.DirIcon

# Create RDNS desktop file matching AppStream metainfo
DESKTOP_ID="io.github.patopatetico2_lab.ducksdrive.desktop"
cat << 'DESKTOP' > "AppDir/usr/share/applications/${DESKTOP_ID}"
[Desktop Entry]
Name=DucksDrive
Comment=Manage cloud drives with Rclone
Exec=ducksdrive
Icon=ducksdrive
Terminal=false
Type=Application
Categories=Network;FileTransfer;
StartupNotify=false
StartupWMClass=ducksdrive
DESKTOP
cp "AppDir/usr/share/applications/${DESKTOP_ID}" "AppDir/${DESKTOP_ID}"

# Include AppStream metainfo compatible with both AppStream 0.15 (Ubuntu 22.04) and 1.0+
"$PYTHON_BIN" -c '
import re
with open("packaging/flatpak/io.github.patopatetico2_lab.ducksdrive.metainfo.xml", encoding="utf-8") as f:
    xml = f.read()
xml = re.sub(r"<developer[^>]*>\s*<name>(.*?)</name>\s*</developer>", r"<developer_name>\1</developer_name>", xml, flags=re.S)
xml = re.sub(r"\s*<url type=\"vcs-browser\">.*?</url>\n?", "\n", xml)
with open("AppDir/usr/share/metainfo/io.github.patopatetico2_lab.ducksdrive.appdata.xml", "w", encoding="utf-8") as f:
    f.write(xml)
'

if command -v desktop-file-validate &> /dev/null; then
    desktop-file-validate "AppDir/${DESKTOP_ID}"
fi
if command -v appstreamcli &> /dev/null; then
    appstreamcli validate-tree --no-net AppDir
fi

# Create AppRun
cat << 'APPRUN' > AppDir/AppRun
#!/bin/bash
HERE="$(dirname "$(readlink -f "${0}")")"
export PATH="${HERE}/usr/bin:${PATH}"
export LD_LIBRARY_PATH="${HERE}/usr/lib:${LD_LIBRARY_PATH:-}"
exec "${HERE}/usr/bin/ducksdrive" "$@"
APPRUN
chmod +x AppDir/AppRun

# Download modern appimagetool (uses type2-runtime without host libfuse2 dependency)
echo "Downloading appimagetool..."
curl -fsSLO https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage
chmod +x appimagetool-x86_64.AppImage

# Build AppImage
echo "Building AppImage..."
AS_VALIDATE_NONET=1 ARCH=x86_64 ./appimagetool-x86_64.AppImage --appimage-extract-and-run --no-appstream AppDir DucksDrive-x86_64.AppImage

echo "=== Done! AppImage created as DucksDrive-x86_64.AppImage ==="
