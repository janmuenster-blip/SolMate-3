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
#  4. Ruhezustand abschalten, damit der Mac auch zugeklappt weiterläuft (pmset), und die
#     automatische Abmeldung bei Inaktivität ausschalten
#  5. Automatisches Update von GitHub (Branch main) alle 10 Minuten – mit Tests vorab und
#     Rücksprung auf den alten Stand, falls etwas nicht startet (tools/macos/update.sh)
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
  sudo launchctl bootout "system/$LABEL.awake" 2>/dev/null || true
  sudo launchctl bootout "system/$LABEL.update" 2>/dev/null || true
  sudo rm -f "$PLIST" "/Library/LaunchDaemons/$LABEL.awake.plist" "/Library/LaunchDaemons/$LABEL.update.plist"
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
# Zusatzpakete fürs Smart Home, z. B. SOLMATE_PIP_EXTRAS=ecovacs in ~/.config/solmate-os/env
EXTRAS="$(sed -n 's/^SOLMATE_PIP_EXTRAS=["'\'']*\([a-z,]*\).*/\1/p' "$ENV_FILE" 2>/dev/null | tail -1)"
SPEC="."; [ -n "$EXTRAS" ] && SPEC=".[$EXTRAS]"
"$PY" -m venv --clear .venv   # --clear: alte/kaputte Umgebung (andere Python-Version) ersetzen
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet "$SPEC"
bash "$REPO/tools/macos/fix-libs.sh" "$REPO/.venv"
echo "SolMate OS installiert ($SPEC)."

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
PMSET_ARGS="disablesleep 1 sleep 0 standby 0 hibernatemode 0 powernap 0 tcpkeepalive 1 womp 1 displaysleep 2"
# shellcheck disable=SC2086
sudo pmset -a $PMSET_ARGS             # zugeklappt, nach Zeit und im Tiefschlaf (Standby) nicht schlafen
sudo pmset -a lowpowermode 0 2>/dev/null || true
sudo pmset -a autorestart 1 2>/dev/null || true   # nach Stromausfall starten (nicht jedes Modell)

# Automatische Abmeldung bei Inaktivität aus: Sie beendet alles, was in der Benutzersitzung läuft
# (Home Assistant, Tailscale) – von außen wirkt der Mac dann wie ausgeschaltet. Die Bildschirmsperre bleibt.
sudo defaults write /Library/Preferences/.GlobalPreferences com.apple.autologout.AutoLogOutDelay -int 0 || true

# Wachhalte-Dienst: setzt die Schlaf-Einstellungen bei jedem Start neu (macOS-Updates setzen sie teils
# zurück) und hält das System mit caffeinate dauerhaft wach – auch ohne Anmeldung.
AWAKE_LABEL="$LABEL.awake"
AWAKE_PLIST="/Library/LaunchDaemons/$AWAKE_LABEL.plist"
TMP_AWAKE="$(mktemp)"
cat > "$TMP_AWAKE" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$AWAKE_LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/bin/sh</string><string>-c</string>
    <string>/usr/bin/pmset -a $PMSET_ARGS; exec /usr/bin/caffeinate -i -s -m</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
</dict>
</plist>
PL
plutil -lint "$TMP_AWAKE" >/dev/null
sudo launchctl bootout "system/$AWAKE_LABEL" 2>/dev/null || true
sleep 1
sudo cp "$TMP_AWAKE" "$AWAKE_PLIST"
rm -f "$TMP_AWAKE"
sudo chown root:wheel "$AWAKE_PLIST"
sudo chmod 644 "$AWAKE_PLIST"
sudo launchctl bootstrap system "$AWAKE_PLIST" 2>/dev/null || sudo launchctl kickstart -k "system/$AWAKE_LABEL" || true
echo "Wachhalte-Dienst aktiv (kein Ruhezustand, auch zugeklappt)."

# --- 5. Automatisches Update ---------------------------------------------------------------------
UPD_LABEL="$LABEL.update"
UPD_PLIST="/Library/LaunchDaemons/$UPD_LABEL.plist"
if git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1; then
  TMP_UPD="$(mktemp)"
  cat > "$TMP_UPD" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$UPD_LABEL</string>
  <key>UserName</key><string>$USER_NAME</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$REPO/tools/macos/update.sh</string></array>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>EnvironmentVariables</key><dict><key>HOME</key><string>$HOME</string></dict>
  <key>StartInterval</key><integer>600</integer>
  <key>StandardOutPath</key><string>/dev/null</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/solmate-os-update.log</string>
</dict>
</plist>
PL
  plutil -lint "$TMP_UPD" >/dev/null
  sudo launchctl bootout "system/$UPD_LABEL" 2>/dev/null || true
  sleep 1
  sudo cp "$TMP_UPD" "$UPD_PLIST"
  rm -f "$TMP_UPD"
  sudo chown root:wheel "$UPD_PLIST"
  sudo chmod 644 "$UPD_PLIST"
  sudo launchctl bootstrap system "$UPD_PLIST" 2>/dev/null || true
  echo "Automatisches Update aktiv (alle 10 min von GitHub, Branch main; Protokoll: ~/Library/Logs/solmate-os-update.log)."
else
  sudo launchctl bootout "system/$UPD_LABEL" 2>/dev/null || true
  sudo rm -f "$UPD_PLIST"
  echo "Hinweis: Kein Git-Ordner – automatisches Update ist aus (siehe README „Von unterwegs weiterbauen“)."
fi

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
echo "Update-Stand: ./tools/macos/update.sh --status"
echo "Entfernen:   ./tools/macos/install.sh --uninstall"
