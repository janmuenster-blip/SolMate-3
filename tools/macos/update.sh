#!/bin/bash
# Automatisches Update von SolMate OS mit Rücksprung bei Fehlern.
#
#   tools/macos/update.sh            neuen Stand von „main“ holen (läuft alle 10 min über launchd)
#   tools/macos/update.sh --status   zeigt Stand, letzten Lauf und gesperrte Versionen
#   tools/macos/update.sh --unblock  gesperrte Versionen wieder zulassen
#
# Ablauf bei einem neuen Stand auf GitHub (Branch main):
#  1. in einem eigenen Testordner installieren und alle Tests laufen lassen – laufender Dienst bleibt unberührt
#  2. erst wenn alles grün ist: übernehmen, installieren, Dienst neu starten
#  3. prüfen, ob die App antwortet und nicht abstürzt
#  4. sonst automatisch zurück auf den vorherigen Stand; die fehlerhafte Version wird gesperrt
# config.toml, Datenbank und Passwörter werden nie angefasst (stehen nicht im Git).
# Hat jemand im Ordner Dateien geändert (z. B. eine Claude-Code-Sitzung auf dem Mac), wird nicht aktualisiert.
set -uo pipefail

LABEL="de.solmate-os"
BRANCH="${SOLMATE_UPDATE_BRANCH:-main}"
CONF_DIR="$HOME/.config/solmate-os"
ENV_FILE="$CONF_DIR/env"
STATE_DIR="$CONF_DIR/update"
BLOCKED="$STATE_DIR/blocked"
LOG="$HOME/Library/Logs/solmate-os-update.log"
SERVICE_LOG="$HOME/Library/Logs/solmate-os.log"
SELF="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
REPO="${SOLMATE_REPO:-$(cd "$(dirname "$SELF")/../.." && pwd)}"
export PATH="/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin:$PATH"

mkdir -p "$STATE_DIR" "$(dirname "$LOG")"
touch "$BLOCKED"

# Das Skript kann sich beim Update selbst ändern: deshalb aus einer Kopie laufen.
if [ "${SOLMATE_UPDATE_COPY:-}" != "1" ]; then
  cp "$SELF" "$STATE_DIR/update-run.sh"
  SOLMATE_UPDATE_COPY=1 SOLMATE_REPO="$REPO" exec /bin/bash "$STATE_DIR/update-run.sh" "$@"
fi

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" | tee -a "$LOG"; }

# Passwörter/Einstellungen (u. a. SOLMATE_OS_PIN, SOLMATE_PIP_EXTRAS) wie der Dienst laden
if [ -f "$ENV_FILE" ]; then set -a; . "$ENV_FILE"; set +a; fi
EXTRAS="${SOLMATE_PIP_EXTRAS:-}"          # z. B. "ecovacs" oder "homekit,ecovacs"
SPEC="."; [ -n "$EXTRAS" ] && SPEC=".[$EXTRAS]"

cd "$REPO" || { log "Ordner $REPO fehlt"; exit 1; }

case "${1:-}" in
  --status)
    echo "Ordner:  $REPO"
    echo "Stand:   $(git log -1 --format='%h  %cd  %s' --date=format:'%d.%m. %H:%M' 2>/dev/null || echo 'kein Git')"
    echo "Branch:  $(git rev-parse --abbrev-ref HEAD 2>/dev/null)  (folgt origin/$BRANCH)"
    echo "Gesperrt (fehlgeschlagene Versionen): $(tr '\n' ' ' < "$BLOCKED")"
    echo "Letzte Einträge aus $LOG:"
    tail -n 8 "$LOG" 2>/dev/null
    exit 0 ;;
  --unblock)
    : > "$BLOCKED"; log "Sperrliste geleert"; exit 0 ;;
esac

# Nur ein Lauf gleichzeitig
LOCK="$STATE_DIR/lock"
if ! mkdir "$LOCK" 2>/dev/null; then
  # Sperre eines abgebrochenen Laufs (Prozess existiert nicht mehr) oder älter als 60 min: übernehmen
  OLD_PID="$(cat "$LOCK/pid" 2>/dev/null)"
  if { [ -n "$OLD_PID" ] && ! kill -0 "$OLD_PID" 2>/dev/null; } || [ -n "$(find "$LOCK" -maxdepth 0 -mmin +60 2>/dev/null)" ]; then
    rm -rf "$LOCK"; mkdir "$LOCK" || exit 0
  else
    exit 0
  fi
fi
echo $$ > "$LOCK/pid"
TESTDIR=""
cleanup() {
  [ -n "$TESTDIR" ] && git -C "$REPO" worktree remove --force "$TESTDIR" >/dev/null 2>&1
  [ -n "$TESTDIR" ] && rm -rf "$TESTDIR"
  rm -rf "$LOCK" 2>/dev/null
}
trap cleanup EXIT

if ! git rev-parse --git-dir >/dev/null 2>&1; then
  log "Kein Git-Ordner – einmal einrichten, siehe README „Von unterwegs weiterbauen“"; exit 1
fi
if ! git fetch --quiet origin "$BRANCH" 2>>"$LOG"; then
  log "GitHub nicht erreichbar – nächster Versuch später"; exit 0
fi
OLD="$(git rev-parse HEAD)"
NEW="$(git rev-parse FETCH_HEAD)"
[ "$OLD" = "$NEW" ] && exit 0
if grep -qx "$NEW" "$BLOCKED"; then exit 0; fi
if ! git merge-base --is-ancestor "$OLD" "$NEW"; then
  log "origin/$BRANCH ist kein Nachfolger des laufenden Stands ($(git rev-parse --short "$OLD")) – kein automatisches Update"
  echo "$NEW" >> "$BLOCKED"; exit 0
fi
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  log "Im Ordner gibt es geänderte Dateien – Update übersprungen (erst committen oder verwerfen):"
  git status --short --untracked-files=no | head -10 >> "$LOG"
  exit 0
fi

SHORT="$(git rev-parse --short "$NEW")"
log "Neuer Stand $SHORT: $(git log -1 --format=%s "$NEW")"

# --- 1. Testen, ohne den laufenden Dienst zu berühren --------------------------------------------
PY="$REPO/.venv/bin/python"
[ -x "$PY" ] || { log ".venv fehlt – bitte tools/macos/install.sh ausführen"; exit 1; }
TESTDIR="$(mktemp -d "${TMPDIR:-/tmp}/solmate-update.XXXXXX")"
rmdir "$TESTDIR"
if ! git worktree add --quiet --detach "$TESTDIR" "$NEW" 2>>"$LOG"; then
  log "Testordner konnte nicht angelegt werden"; exit 1
fi
(
  cd "$TESTDIR" &&
  "$PY" -m venv .venv &&
  .venv/bin/pip install --quiet --upgrade pip &&
  .venv/bin/pip install --quiet ".[dev]" &&
  env -i HOME="$TESTDIR/home" PATH="$PATH" LANG="${LANG:-de_DE.UTF-8}" TMPDIR="${TMPDIR:-/tmp}" \
    .venv/bin/python -m pytest -q -p no:cacheprovider   # ohne Passwörter/Token aus der env-Datei
) > "$STATE_DIR/test-$SHORT.log" 2>&1
if [ $? -ne 0 ]; then
  log "❌ Tests für $SHORT fehlgeschlagen – nichts geändert, Version gesperrt. Details: $STATE_DIR/test-$SHORT.log"
  tail -n 15 "$STATE_DIR/test-$SHORT.log" >> "$LOG"
  echo "$NEW" >> "$BLOCKED"; exit 1
fi
log "Tests grün ($(tail -n 1 "$STATE_DIR/test-$SHORT.log"))"

# --- 2. Übernehmen und neu starten ---------------------------------------------------------------
PORT="$(sed -n 's/^port *= *\([0-9]*\).*/\1/p' config.toml 2>/dev/null | head -1)"; PORT="${PORT:-8080}"

service_pid() { pgrep -f "$REPO/.venv/bin/solmate-os -c" | head -1; }

restart() {
  # Der Dienst läuft unter launchd mit KeepAlive: beenden genügt, launchd startet ihn neu
  # (ThrottleInterval 30 s). So braucht das Update keine Administratorrechte.
  local pid; pid="$(service_pid)"
  [ -n "$pid" ] && kill "$pid"
  for _ in $(seq 1 20); do [ -z "$(service_pid)" ] || [ "$(service_pid)" != "$pid" ] && break; sleep 1; done
}

healthy() {
  # Gesund = Weboberfläche antwortet und derselbe Prozess läuft nach 45 s noch (kein Absturz-Kreislauf).
  local code pid1 pid2 hdr=()
  [ -n "${SOLMATE_OS_PIN:-}" ] && hdr=(-H "X-PIN: $SOLMATE_OS_PIN")
  for _ in $(seq 1 30); do
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 ${hdr[@]+"${hdr[@]}"} "http://127.0.0.1:$PORT/api/status")"
    [ "$code" = "200" ] || [ "$code" = "401" ] && break
    sleep 3
  done
  [ "$code" = "200" ] || [ "$code" = "401" ] || return 1
  pid1="$(service_pid)"; sleep "${SOLMATE_UPDATE_SETTLE_S:-45}"; pid2="$(service_pid)"
  [ -n "$pid1" ] && [ "$pid1" = "$pid2" ]
}

apply() {  # $1 = Commit
  git -c advice.detachedHead=false checkout --quiet "$BRANCH" 2>/dev/null || git checkout --quiet -B "$BRANCH"
  git reset --quiet --hard "$1" &&
  .venv/bin/pip install --quiet "$SPEC" >> "$LOG" 2>&1 &&
  { [ ! -f tools/macos/fix-libs.sh ] || bash tools/macos/fix-libs.sh "$REPO/.venv" >> "$LOG" 2>&1; }
}

if ! apply "$NEW"; then
  log "❌ Installation von $SHORT fehlgeschlagen – zurück auf $(git rev-parse --short "$OLD")"
  apply "$OLD"; restart; echo "$NEW" >> "$BLOCKED"; exit 1
fi
restart
if healthy; then
  log "✅ $SHORT läuft"
  exit 0
fi

log "❌ $SHORT startet nicht sauber – zurück auf $(git rev-parse --short "$OLD"). Letzte Zeilen des Dienst-Logs:"
tail -n 20 "$SERVICE_LOG" >> "$LOG" 2>/dev/null
echo "$NEW" >> "$BLOCKED"
apply "$OLD"
restart
if healthy; then log "↩️  wieder auf $(git rev-parse --short "$OLD"), läuft"; else log "⚠️  auch der alte Stand antwortet nicht – bitte $SERVICE_LOG ansehen"; fi
exit 1
