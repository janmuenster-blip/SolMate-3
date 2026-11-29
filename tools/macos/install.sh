#!/bin/bash
# SolMate OS auf einem (zugeklappten) Mac als Dauerdienst einrichten.
#
#   ./tools/macos/install.sh              einrichten bzw. aktualisieren
#   ./tools/macos/install.sh --uninstall  Dienst entfernen, Ruhezustand wieder normal
#
# Was passiert:
#  1. Python-Umgebung (.venv) im Projektordner anlegen und SolMate OS installieren
#  2. ~/.config/solmate-os/env für Passwörter und Schlüssel anlegen (nur für Sie lesbar)
#  3. Hintergrunddienst (launchd) einrichten: startet beim Hochfahren, auch ohne Anmeldung,
#     und nach einem Absturz neu
#  4. Ruhezustand abschalten, damit der Mac auch zugeklappt weiterläuft (pmset)
# Für Schritt 3 und 4 fragt macOS nach Ihrem Mac-Passwort (sudo).
set -euo pipefail

LABEL="de.solmate-os"
PLIST="/Library/LaunchDaemons/$LABEL.plist"
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
USER_NAME="$(id -un)"
CONF_DIR="$HOME/.config/solmate-os"
ENV_FILE="$CONF_DIR/env"
RUN_SCRIPT="$CONF_DIR/run.sh"
LOG="$HOME/Library/Logs/solmate-os.log"

if [ "$(uname)" != "Darwin" ]; then
  echo "Dieses Skript ist für macOS. Für Linux/Raspberry Pi siehe README (systemd)." >&2
  exit 1
fi

if [ "${1:-}" = "--uninstall" ]; then
  echo "Entferne Dienst …"
  sudo launchctl bootout "system/$LABEL" 2>/dev/null || true
  sudo rm -f "$PLIST"
  sudo pmset -a disablesleep 0
  echo "Fertig. Der Mac schläft beim Zuklappen wieder normal. Daten und config.toml bleiben erhalten."
  exit 0
fi

# --- 1. Python ------------------------------------------------------------------------------------
PY=""
# Stabile Versionen bevorzugen; Vorabversionen (z. B. 3.15.0a2) überspringen – damit läuft nicht einmal pip.
for c in python3.13 python3.12 python3.14 python3.11 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; v = sys.version_info; sys.exit(v < (3, 11) or v.releaselevel != "final")' 2>/dev/null; then
    PY="$(command -v "$c")"
    break
  fi
done
if [ -z "$PY" ]; then
  echo "Keine passende Python-Version gefunden (3.11 oder neuer, keine Test-/Vorabversion)."
  if command -v python3 >/dev/null 2>&1; then echo "Gefunden: $(python3 --version 2>&1)"; fi
  echo "Bitte von https://www.python.org/downloads/macos/ unter \"Stable Releases\" Python 3.13 laden"
  echo "(\"macOS 64-bit universal2 installer\"),"
  echo "installieren und dieses Skript erneut starten."
  exit 1
fi
echo "Python: $PY ($("$PY" --version))"

# Python von python.org bringt keine CA-Zertifikate mit → HTTPS (EET, EcoFlow, Wetter, Müllkalender)
# scheitert mit CERTIFICATE_VERIFY_FAILED. Der mitgelieferte Befehl richtet sie ein.
PYVER="$("$PY" -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
CERT_CMD="/Applications/Python $PYVER/Install Certificates.command"
if ! "$PY" -c 'import ssl, urllib.request; urllib.request.urlopen("https://api.open-meteo.com", timeout=10)' >/dev/null 2>&1; then
  if [ -f "$CERT_CMD" ]; then
    echo "Richte Zertifikate für Python $PYVER ein …"
    bash "$CERT_CMD" >/dev/null 2>&1 || echo "Hinweis: Bitte einmal ausführen: \"$CERT_CMD\""
  fi
fi

cd "$REPO"
"$PY" -m venv --clear .venv   # --clear: alte/kaputte Umgebung (andere Python-Version) ersetzen
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet .
echo "SolMate OS installiert."

if [ ! -f config.toml ]; then
  cp config.example.toml config.toml
  echo "config.toml aus der Vorlage angelegt – bitte anpassen."
fi

# --- 2. Geheimnisse -------------------------------------------------------------------------------
if [ -d "$HOME/.config" ] && [ ! -w "$HOME/.config" ]; then
  echo "Der Ordner ~/.config gehört nicht Ihrem Benutzer (oft nach einer Installation mit sudo)."
  echo "Bitte einmal ausführen und danach dieses Skript erneut starten:"
  echo "   sudo chown \"\$(whoami)\" ~/.config"
  exit 1
fi
mkdir -p "$CONF_DIR"
if [ ! -f "$ENV_FILE" ]; then
  cat > "$ENV_FILE" <<'ENV'
# Passwörter und Schlüssel für SolMate OS. Nur für Ihren Benutzer lesbar.
# Zeilen ohne # werden beim Start gesetzt. Werte mit Sonderzeichen in 'einfache Anführungszeichen'.
# Nach Änderungen neu starten: sudo launchctl kickstart -k system/de.solmate-os
# SOLMATE_PASSWORD=Passwort-aus-der-SolMate-App
# ECOFLOW_ACCESS_KEY=...
# ECOFLOW_SECRET_KEY=...
# SHELLY_PASSWORD=...
ENV
  echo "Vorlage für Passwörter angelegt: $ENV_FILE"
fi
chmod 600 "$ENV_FILE"

cat > "$RUN_SCRIPT" <<RUN
#!/bin/bash
set -a
[ -f "$ENV_FILE" ] && . "$ENV_FILE"
set +a
cd "$REPO"
exec "$REPO/.venv/bin/solmate-os" -c "$REPO/config.toml" run
RUN
chmod 700 "$RUN_SCRIPT"

# --- 3. Hintergrunddienst -------------------------------------------------------------------------
TMP_PLIST="$(mktemp)"
cat > "$TMP_PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>UserName</key><string>$USER_NAME</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$RUN_SCRIPT</string></array>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
PL
plutil -lint "$TMP_PLIST" >/dev/null
echo "Richte Hintergrunddienst ein (macOS fragt nach Ihrem Passwort) …"
sudo launchctl bootout "system/$LABEL" 2>/dev/null || true
# Warten, bis der alte Dienst wirklich beendet ist (sonst: „Bootstrap failed: 5: Input/output error“)
for _ in 1 2 3 4 5 6 7 8 9 10; do
  sudo launchctl print "system/$LABEL" >/dev/null 2>&1 || break
  sleep 1
done
sudo cp "$TMP_PLIST" "$PLIST"
rm -f "$TMP_PLIST"
sudo chown root:wheel "$PLIST"
sudo chmod 644 "$PLIST"
if ! sudo launchctl bootstrap system "$PLIST" 2>/dev/null; then
  sleep 3
  sudo launchctl bootout "system/$LABEL" 2>/dev/null || true
  sleep 2
  sudo launchctl bootstrap system "$PLIST" || sudo launchctl kickstart -k "system/$LABEL"
fi

# --- 3b. Firewall: Python eingehende Verbindungen erlauben (iPad/iPhone, auch über Tailscale) -----
# Nach jedem Neuanlegen der Python-Umgebung fragt macOS sonst erneut – auf einem zugeklappten Mac
# sieht diese Frage niemand, und die HOME-App ist von anderen Geräten aus nicht erreichbar.
FW=/usr/libexec/ApplicationFirewall/socketfilterfw
if [ -x "$FW" ] && "$FW" --getglobalstate 2>/dev/null | grep -q "enabled"; then
  PY_REAL="$("$REPO/.venv/bin/python" -c 'import os, sys; print(os.path.realpath(sys.executable))')"
  PY_APP="$(dirname "$(dirname "$PY_REAL")")/Resources/Python.app/Contents/MacOS/Python"
  for b in "$PY_REAL" "$PY_APP"; do
    if [ -e "$b" ]; then
      sudo "$FW" --add "$b" >/dev/null 2>&1 || true
      sudo "$FW" --unblockapp "$b" >/dev/null 2>&1 || true
    fi
  done
  echo "Firewall: Python für eingehende Verbindungen freigegeben."
fi

# --- 4. Zugeklappt wach bleiben -------------------------------------------------------------------
sudo pmset -a disablesleep 1          # auch zugeklappt nicht schlafen
sudo pmset -a sleep 0                 # kein Ruhezustand nach Zeit
sudo pmset -a displaysleep 2          # Bildschirm darf ausgehen
sudo pmset -a autorestart 1 2>/dev/null || true   # nach Stromausfall starten (nicht jedes Modell)

# --- Ergebnis -------------------------------------------------------------------------------------
sleep 8
NAME="$(scutil --get LocalHostName 2>/dev/null || hostname -s)"
IP="$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || true)"
IP="${IP:-<IP-des-Mac>}"
PORT="$(sed -n 's/^port *= *\([0-9]*\).*/\1/p' config.toml | head -1)"
PORT="${PORT:-8080}"
echo
if curl -s -o /dev/null "http://127.0.0.1:$PORT/haus"; then
  echo "✅ SolMate OS läuft."
else
  echo "⚠️  Dienst noch nicht erreichbar – Protokoll ansehen: tail -50 $LOG"
fi
echo
echo "Auf dem iPad in Safari öffnen und "Zum Home-Bildschirm" hinzufügen:"
echo "   http://$NAME.local:$PORT/haus"
echo "   (oder http://$IP:$PORT/haus)"
echo
echo "Protokoll:   tail -f $LOG"
echo "Neu starten: sudo launchctl kickstart -k system/$LABEL"
echo "Entfernen:   ./tools/macos/install.sh --uninstall"
