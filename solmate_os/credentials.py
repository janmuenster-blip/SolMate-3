"""Zugangsdaten vom iPhone aus eintragen (Seite /zugang).

Die Werte landen in ``~/.config/solmate-os/env`` (nur für den Benutzer lesbar, Rechte 600) – dieselbe Datei,
die der Dienst beim Start liest. Angezeigt wird nie ein Wert, nur ob er gesetzt ist. Erlaubt sind nur die
Namen unten; die Seite funktioniert nur, wenn die App eine PIN hat (beim ersten Mal lässt sie sich dort festlegen).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from .config import ENV_FILE

# Name in der env-Datei → (Anzeige, geheim?)
FIELDS: dict[str, tuple[str, bool]] = {
    "ECOVACS_PASSWORD": ("Ecovacs – Passwort der Ecovacs-App", True),
    "HOMECONNECT_CLIENT_SECRET": ("Home Connect – Client Secret", True),
    "AQARA_APP_KEY": ("Aqara – App-Key (developer.aqara.com)", True),
    "COMELIT_TOKEN": ("Comelit – Token der Innenstation", True),
    "SHELLY_CLOUD_KEY": ("Shelly Cloud – Autorisierungs-Schlüssel", True),
    "SHELLY_CLOUD_SERVER": ("Shelly Cloud – Server (z. B. shelly-49-eu.shelly.cloud)", False),
    "ECOFLOW_ACCESS_KEY": ("EcoFlow – Access Key", True),
    "ECOFLOW_SECRET_KEY": ("EcoFlow – Secret Key", True),
    "SOLMATE_PASSWORD": ("SolMate – Passwort der SolMate-App", True),
}
PIN_NAME = "SOLMATE_OS_PIN"
_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


class CredentialError(ValueError):
    pass


def _lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []


def status(path: Path = ENV_FILE) -> dict[str, bool]:
    """Welche Felder gesetzt sind (nie die Werte selbst)."""
    present = set()
    for line in _lines(path):
        m = _LINE.match(line)
        if m and line.split("=", 1)[1].strip().strip("'\""):
            present.add(m.group(1))
    return {name: name in present for name in FIELDS}


def check_value(value: str) -> str:
    value = value.strip()
    if not value:
        raise CredentialError("Leerer Wert")
    if len(value) > 500:
        raise CredentialError("Wert zu lang")
    if any(ch in value for ch in "\n\r\0'"):
        raise CredentialError("Zeilenumbrüche und einfache Anführungszeichen (') sind nicht erlaubt")
    return value


def check_pin(pin: str) -> str:
    pin = pin.strip()
    if not re.fullmatch(r"\d{4,8}", pin):
        raise CredentialError("Die PIN muss aus 4 bis 8 Ziffern bestehen")
    return pin


def save(name: str, value: str, path: Path = ENV_FILE) -> None:
    """Setzt NAME='wert' in der env-Datei: vorhandene Zeile ersetzen, sonst anhängen. Rechte 600."""
    if name not in FIELDS and name != PIN_NAME:
        raise CredentialError(f"Unbekanntes Feld {name!r}")
    value = check_pin(value) if name == PIN_NAME else check_value(value)
    new = f"{name}='{value}'"
    lines, done = [], False
    for line in _lines(path):
        m = _LINE.match(line)
        if m and m.group(1) == name:
            if not done:
                lines.append(new)
                done = True
            continue  # weitere (alte) Zeilen mit demselben Namen entfernen
        lines.append(line)
    if not done:
        lines.append(new)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".neu")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
