#!/bin/bash
# Fertige Python-Pakete für Intel-Macs verweisen teils auf Homebrew-Bibliotheken (/usr/local/opt/…), die es ohne
# Homebrew nicht gibt – z. B. deebot-client (Ecovacs) auf liblzma. macOS bringt liblzma selbst mit (/usr/lib):
# Verweis umbiegen und die Datei neu signieren. Ändert nur Dateien in der .venv; ohne Treffer passiert nichts.
#   tools/macos/fix-libs.sh [Pfad/zur/.venv]
set -uo pipefail
VENV="${1:-$(cd "$(dirname "$0")/../.." && pwd)/.venv}"
[ "$(uname)" = "Darwin" ] || exit 0
command -v otool >/dev/null 2>&1 || exit 0
PY="$VENV/bin/python"; [ -x "$PY" ] || PY=/usr/bin/python3
find "$VENV/lib" -name '*.so' -path '*deebot_client*' 2>/dev/null | while read -r so; do
  otool -L "$so" | awk 'NR>1 {print $1}' | while read -r dep; do
    case "$dep" in
      /usr/local/opt/*/lib/liblzma.5.dylib|/opt/homebrew/opt/*/lib/liblzma.5.dylib)
        [ -e "$dep" ] && continue   # Homebrew ist doch da – nichts tun
        # /usr/lib/liblzma.5.dylib liegt seit macOS 11 nur im System-Cache (keine Datei) – deshalb per dlopen prüfen
        if "$PY" -c 'import ctypes; ctypes.CDLL("/usr/lib/liblzma.5.dylib")' 2>/dev/null; then
          install_name_tool -change "$dep" /usr/lib/liblzma.5.dylib "$so" 2>/dev/null
          codesign --force -s - "$so" >/dev/null 2>&1
          echo "Bibliothek angepasst: $(basename "$so") → /usr/lib/liblzma.5.dylib"
        fi ;;
    esac
  done
done
exit 0
