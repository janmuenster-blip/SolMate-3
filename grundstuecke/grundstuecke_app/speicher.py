"""Merkliste, kommunale Bauplätze und Bodenrichtwerte in einer lokalen SQLite-Datei."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path


class Speicher:
    def __init__(self, pfad: Path | str):
        if pfad != ":memory:":
            Path(pfad).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(pfad)
        self.db.execute("CREATE TABLE IF NOT EXISTS eintrag (id INTEGER PRIMARY KEY, art TEXT NOT NULL, "
                        "schluessel TEXT NOT NULL, daten TEXT NOT NULL, geaendert REAL NOT NULL, UNIQUE(art, schluessel))")
        self.db.commit()

    def alle(self, art: str) -> list[dict]:
        zeilen = self.db.execute("SELECT id, daten, geaendert FROM eintrag WHERE art=? ORDER BY geaendert DESC", (art,))
        return [{**json.loads(d), "id": i, "geaendert": g} for i, d, g in zeilen]

    def sichern(self, art: str, schluessel: str, daten: dict) -> int:
        self.db.execute("INSERT INTO eintrag (art, schluessel, daten, geaendert) VALUES (?,?,?,?) "
                        "ON CONFLICT(art, schluessel) DO UPDATE SET daten=excluded.daten, geaendert=excluded.geaendert",
                        (art, schluessel, json.dumps(daten, ensure_ascii=False), time.time()))
        self.db.commit()
        return self.db.execute("SELECT id FROM eintrag WHERE art=? AND schluessel=?", (art, schluessel)).fetchone()[0]

    def loeschen(self, art: str, id_: int) -> bool:
        n = self.db.execute("DELETE FROM eintrag WHERE art=? AND id=?", (art, id_)).rowcount
        self.db.commit()
        return n > 0
