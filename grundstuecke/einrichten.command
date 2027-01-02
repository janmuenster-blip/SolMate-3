#!/bin/bash
# Grundstücks-App auf dem Mac einrichten und starten.
#   ./einrichten.command              einrichten bzw. aktualisieren; startet künftig nach der Anmeldung von selbst
#   ./einrichten.command --entfernen  Autostart entfernen (Merkliste bleibt erhalten)
# Läuft unabhängig von SolMate OS: eigene Python-Umgebung, eigener Port (8090), kein Administrator nötig.
set -euo pipefail
cd "$(dirname "$0")"
ORDNER="$(pwd)"
NAME="de.grundstuecke-app"
PLIST="$HOME/Library/LaunchAgents/$NAME.plist"
LOG="$HOME/Library/Logs/grundstuecke-app.log"
PORT=8090

[ "$(uname)" = "Darwin" ] || { echo "Dieses Skript ist für macOS. Sonst siehe README.md."; exit 1; }
launchctl bootout "gui/$(id -u)/$NAME" 2>/dev/null || true
if [ "${1:-}" = "--entfernen" ]; then
  rm -f "$PLIST"; echo "Autostart entfernt."; exit 0
fi

PY=""
for c in python3.13 python3.12 python3.14 python3.11 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; v = sys.version_info; sys.exit(v < (3, 11) or v.releaselevel != "final")' 2>/dev/null; then
    PY="$(command -v "$c")"; break
  fi
done
[ -n "$PY" ] || { echo "Python 3.11 oder neuer fehlt: https://www.python.org/downloads/macos/"; exit 1; }
"$PY" -m venv --clear .venv
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet --editable .

mkdir -p "$(dirname "$PLIST")" "$(dirname "$LOG")"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$NAME</string>
  <key>ProgramArguments</key><array><string>$ORDNER/.venv/bin/python</string><string>-m</string><string>grundstuecke_app</string><string>--port</string><string>$PORT</string></array>
  <key>WorkingDirectory</key><string>$ORDNER</string>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/><key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$LOG</string><key>StandardErrorPath</key><string>$LOG</string>
</dict></plist>
PL
plutil -lint "$PLIST" >/dev/null
sleep 1
launchctl bootstrap "gui/$(id -u)" "$PLIST" || { sleep 3; launchctl bootstrap "gui/$(id -u)" "$PLIST"; }
for _ in 1 2 3 4 5 6 7 8 9 10; do curl -s -o /dev/null "http://127.0.0.1:$PORT/" && break; sleep 1; done
if curl -s -o /dev/null "http://127.0.0.1:$PORT/"; then
  RECHNER="$(scutil --get LocalHostName 2>/dev/null || hostname -s)"
  echo "Läuft. Auf iPhone oder iPad im Heimnetz öffnen: http://$RECHNER.local:$PORT"
  open "http://127.0.0.1:$PORT/" 2>/dev/null || true
else
  echo "Startet nicht. Protokoll: $LOG"; exit 1
fi
