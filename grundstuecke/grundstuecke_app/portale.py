"""Fertig ausgefüllte Suchen auf Immobilienportalen.

Die App ruft die Portale bewusst nicht selbst ab: Automatisches Auslesen untersagen sie in der Regel. Sie baut nur die
Adressen; geöffnet werden sie per Antippen im Browser.
"""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import quote

PORTALE = ("immoscout", "immowelt", "kleinanzeigen", "ohnemakler", "zvg", "web")
STAND = ("nichts", "gefunden")


def _slug(text: str, *, umlaute: bool) -> str:
    """umlaute=True: ö → oe (Immowelt), sonst ö → o (ohne-makler.net)."""
    t = text.lower().replace("ß", "ss")
    if umlaute:
        t = t.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")


def suchen(lon: float, lat: float, adresse: dict, flaeche: float | None, *, haus: bool) -> list[dict]:
    ort, teil, strasse = adresse["ort"], adresse["ortsteil"], adresse["strasse"]
    was = "Haus" if haus else "Grundstück"
    lage = f"{ort}-{teil}" if teil else ort
    if ort == "Stuttgart":                      # l9280 = Stuttgart
        klein = f"stuttgart/{quote(_wort(teil or was))}/k0c{208 if haus else 207}l9280"
    else:
        klein = f"{quote(_wort(ort))}/k0c{208 if haus else 207}"
    m2 = f" {flaeche:.0f} m²" if flaeche else ""
    websuche = " ".join(x for x in (f'"{strasse}"' if strasse else "", teil, ort, was, "kaufen") if x) + m2
    return [
        {"key": "immoscout", "name": "ImmoScout24", "hinweis": "Umkreis 1 km um das Flurstück",
         "url": f"https://www.immobilienscout24.de/Suche/radius/{'haus' if haus else 'grundstueck'}-kaufen"
                f"?geocoordinates={lat:.5f};{lon:.5f};1.0"},
        {"key": "immowelt", "name": "Immowelt und Immonet", "hinweis": teil or ort,
         "url": f"https://www.immowelt.de/suche/{_slug(lage, umlaute=True)}/{'haeuser' if haus else 'grundstuecke'}/kaufen"},
        {"key": "kleinanzeigen", "name": "Kleinanzeigen", "hinweis": teil or ort,
         "url": f"https://www.kleinanzeigen.de/s-{'haus-kaufen' if haus else 'grundstuecke-garten'}/{klein}"},
        {"key": "ohnemakler", "name": "ohne-makler.net", "hinweis": "Angebote von privat",
         "url": f"https://www.ohne-makler.net/immobilien/{'haus' if haus else 'grundstueck'}-kaufen/baden-wurttemberg/"
                f"{_slug(lage, umlaute=False)}/"},
        {"key": "zvg", "name": "Zwangsversteigerungen", "hinweis": "Amtliches Portal, dort Baden-Württemberg wählen",
         "url": "https://www.zvg-portal.de/"},
        {"key": "web", "name": "Websuche mit Straße", "hinweis": "Findet auch Makler, Sparkassen und Volksbanken",
         "url": "https://duckduckgo.com/?q=" + quote(websuche)},
    ]


def _wort(text: str) -> str:
    return re.sub(r"[\s/]+", "-", text.strip().lower())
