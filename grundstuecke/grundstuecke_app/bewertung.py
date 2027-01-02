"""Bewertungsregeln: aus Kartenbefunden werden Noten von 0 (Ausschluss) bis 10 (unauffällig).

Grundsatz: Was nicht geprüft werden konnte, bekommt keine Note – nie stillschweigend „gut“.
"""

from __future__ import annotations

KRITERIEN = {
    # Schlüssel: (Name, Gewicht)
    "bebaubarkeit": ("Flächennutzungsplan / Baurecht", 20),
    "hochwasser": ("Überschwemmungskarte", 18),
    "laerm": ("Lärmkarte", 14),
    "preis": ("Preis zu Bodenrichtwert", 12),
    "altlasten": ("Altlastenkataster", 8),
    "baulasten": ("Baulastenverzeichnis", 8),
    "grundbuch": ("Grundbuch Abteilung II", 8),
    "strom": ("Stromleitungen", 6),
    "starkregen": ("Starkregengefahrenkarte", 6),
    "wind": ("Windenergie-Vorranggebiete", 5),
    "denkmal": ("Denkmalkarte", 4),
    "radon": ("Radonvorsorgekarte", 3),
}

# Allgemeinverfügung des Umweltministeriums BW, in Kraft seit 15.06.2021 (29 Gemeinden, Liste nach BfS)
RADON_GEMEINDEN = {
    8315014, 8315056, 8315130, 8315084, 8315102, 8336004, 8336010, 8336025, 8336106, 8336107, 8336079, 8336080,
    8336087, 8336089, 8336090, 8336094, 8336096, 8336103, 8317039, 8325036, 8325051, 8326055, 8337027, 8337045,
    8337049, 8337059, 8337090, 8337097, 8337108,
}

# Hier zählt eine Auskunft vom Amt mehr als die Karte; die übrigen Karten sind nicht überschreibbar.
ERFRAGBAR = {"bebaubarkeit", "starkregen", "altlasten", "baulasten", "grundbuch"}
MANUELL = {"gut": 10, "einschraenkung": 5, "kritisch": 0}


def note(punkte: float | None, text: str, *, quelle: str = "", grenze: float | None = None) -> dict:
    """`grenze` deckelt die Gesamtnote (K.-o.-Befund)."""
    return {"note": punkte, "text": text, "quelle": quelle, "grenze": grenze}


def hochwasser(hq10: bool, hq100: bool, extrem: bool, nur_rand: bool = False) -> dict:
    """`nur_rand`: HQ10/HQ100 berührt nur den Randstreifen, nicht den Kern des Flurstücks."""
    q = "LUBW Hochwassergefahrenkarte"
    if nur_rand and (hq10 or hq100):
        return note(4, f"Nur der Rand liegt im Überflutungsgebiet {'HQ10' if hq10 else 'HQ100'}. Dieser Teil ist nicht "
                       "bebaubar; Lage des Baufensters vorher mit der Gemeinde klären.", quelle=q, grenze=6)
    if hq10:
        return note(0, "Wird schon bei häufigem Hochwasser (HQ10) überflutet. Bauen ist hier in der Regel ausgeschlossen.",
                    quelle=q, grenze=2)
    if hq100:
        return note(1, "Liegt ganz oder teilweise im Überflutungsgebiet HQ100. Bauen ist dort grundsätzlich untersagt "
                       "und nur mit Ausnahme möglich; Elementarversicherung teuer.", quelle=q, grenze=3)
    if extrem:
        return note(5, "Nur bei Extremhochwasser betroffen. Bauen möglich, aber hochwasserangepasst planen und "
                       "Elementarversicherung vorher anfragen.", quelle=q)
    return note(10, "Keine Überflutungsfläche an Flüssen kartiert (HQ10, HQ100, Extrem).", quelle=q)


def laerm(strasse_db: int | None, flug_db: int | None, bahn_db: int | None,
          bahn_m: float | None, strasse_m: float | None, strasse_art: str = "", rand_db: int | None = None) -> dict:
    """Pegel: Untergrenzen der 5-dB-Klassen (Lden) in der Grundstücksmitte, rand_db am lautesten Rand; Entfernungen in Metern, None = nicht im Umkreis."""
    noten, texte = [10.0], []
    for name, db in (("Straßenlärm", strasse_db), ("Fluglärm", flug_db), ("Schienenlärm", bahn_db)):
        if db is not None:
            noten.append(1 if db >= 70 else 3 if db >= 65 else 5 if db >= 60 else 7)
            texte.append(f"{name} ab {db} dB(A) in der Grundstücksmitte kartiert (24-Stunden-Mittel).")
    if rand_db is not None and (strasse_db is None or rand_db > strasse_db):
        noten.append(7)
        texte.append(f"Am Rand zur Straße ab {rand_db} dB(A).")
    if bahn_m is not None and bahn_m < 500:
        noten.append(3 if bahn_m < 75 else 5 if bahn_m < 200 else 7)
        texte.append(f"Bahnstrecke in {_meter(bahn_m)}.")
    if strasse_m is not None:
        autobahn = "autobahn" in strasse_art.lower()
        if autobahn and strasse_m < 800:
            noten.append(2 if strasse_m < 150 else 4 if strasse_m < 400 else 6)
            texte.append(f"Autobahn in {_meter(strasse_m)}.")
        elif strasse_m < 150:
            noten.append(5 if strasse_m < 30 else 7 if strasse_m < 80 else 8)
            texte.append(f"{strasse_art or 'Hauptstraße'} in {_meter(strasse_m)}.")
    if not texte:
        texte.append("Kein Lärm kartiert, keine Bahnstrecke und keine größere Straße in der Nähe.")
    texte.append("Kartiert sind nur stark befahrene Strecken – vor Ort zu verschiedenen Zeiten hinhören.")
    return note(min(noten), " ".join(texte), quelle="Umweltbundesamt Lärmkartierung, LGL ATKIS")


def strom(abstand: float | None) -> dict:
    q = "LGL ATKIS (Freileitungen)"
    if abstand is None:
        return note(10, "Keine Hochspannungs-Freileitung im Umkreis von 500 m.", quelle=q)
    if abstand < 1:
        return note(1, "Eine Freileitung führt über das Grundstück. Schutzstreifen schränkt die Bebauung ein.",
                    quelle=q, grenze=5)
    n = 2 if abstand < 50 else 4 if abstand < 100 else 7 if abstand < 200 else 9
    return note(n, f"Freileitung in {_meter(abstand)}. Kann hörbar sein und den Wiederverkauf beeinflussen.", quelle=q)


def wind(vorrang_m: float | None, anlage_m: float | None) -> dict:
    q = "Regionalpläne (PlanAtlas BW), LUBW Windkraft-Bestand"
    naechste = [x for x in (vorrang_m, anlage_m) if x is not None]
    if not naechste:
        return note(10, "Kein Vorranggebiet und keine Anlage im Umkreis von 3 km. Laufende Planentwürfe beim "
                        "Regionalverband erfragen.", quelle=q)
    d = min(naechste)
    teile = []
    if vorrang_m is not None:
        teile.append(f"Gebiet für Windkraft im Regionalplan in {_meter(vorrang_m)}.")
    if anlage_m is not None:
        teile.append(f"Windkraftanlage im Umkreis von {_meter(anlage_m)}.")
    return note(2 if d < 750 else 4 if d < 1000 else 7 if d < 2000 else 9, " ".join(teile), quelle=q)


def radon(gemeinde_id: int | None) -> dict:
    q = "Allgemeinverfügung Umweltministerium BW (2021)"
    if gemeinde_id is None:
        return note(None, "Gemeinde unbekannt.", quelle=q)
    if gemeinde_id in RADON_GEMEINDEN:
        return note(4, "Radonvorsorgegebiet: Beim Neubau gelten zusätzliche Schutzmaßnahmen gegen Radon aus dem Boden.",
                    quelle=q)
    return note(10, "Kein Radonvorsorgegebiet. Der übliche Feuchteschutz der Bodenplatte genügt in der Regel.", quelle=q)


def _fnp_art(name: str) -> str:
    n = name.lower()
    for wort, art in (("wohnbaufläche", "wohnen"), ("gemischte", "misch"), ("gewerbliche", "gewerbe"),
                      ("sonderbaufläche", "sonder")):
        if wort in n:
            return art
    return "andere"


def bebaubarkeit(fnp: str | None, bplan: dict | None, bebaut: bool, gewerbe_m: float | None,
                 schutzgebiet: str = "") -> dict:
    """fnp = Darstellung mit dem größten Flächenanteil, z. B. „Wohnbaufläche (W) Planung“."""
    q = "Geoportal Raumordnung BW (AROK)"
    if schutzgebiet:
        return note(1, f"Liegt im {schutzgebiet}. Bauen ist dort in der Regel nicht möglich.", quelle=q, grenze=3)
    zusatz = ""
    abzug = 0
    if gewerbe_m is not None and gewerbe_m < 200:
        zusatz = f" Gewerbefläche im Flächennutzungsplan in {_meter(gewerbe_m)}." if gewerbe_m >= 1 \
            else " Gewerbefläche grenzt direkt an."
        abzug = 2 if gewerbe_m < 50 else 1
    if bebaut:
        zusatz += " Auf dem Flurstück stehen bereits Gebäude."
        abzug += 1
    if bplan:
        art = bplan.get("nutzung") or ""
        name = f"Bebauungsplan „{bplan.get('bezeich') or 'ohne Namen'}“" + (f" ({art})" if art else "")
        if art.upper().startswith(("GE", "GI", "SO")):
            return note(2, f"{name}: keine normale Wohnbebauung.{zusatz}", quelle=q, grenze=3)
        if art or (fnp and _fnp_art(fnp) in ("wohnen", "misch")):
            return note(max(10 - abzug, 0), f"{name} gilt hier. Festsetzungen bei der Gemeinde einsehen.{zusatz}", quelle=q)
    if fnp is None:
        return note(None, "Für diese Stelle liefert der Dienst keinen Flächennutzungsplan. Bei der Gemeinde nachfragen."
                    + zusatz, quelle=q)
    art, planung = _fnp_art(fnp), "planung" in fnp.lower()
    if art in ("wohnen", "misch"):
        if planung:
            return note(max(5 - abzug, 0), f"{fnp}: als Bauland vorgesehen, ohne Bebauungsplan aber noch nicht bebaubar."
                        + zusatz, quelle=q)
        basis = 8 if art == "wohnen" else 7
        return note(max(basis - abzug, 0), f"{fnp}. Kein Bebauungsplan im Dienst gefunden; Baurecht über Bauvoranfrage "
                                           f"klären.{zusatz}", quelle=q)
    return note(1, f"{fnp}: Wohnbau ist hier nicht vorgesehen.{zusatz}", quelle=q, grenze=3)


def denkmal(bau: str | None, gesamtanlage: bool, archaeologie: bool, grabung: bool, nachbar_m: float | None) -> dict:
    """`bau` = Kurztext des Baudenkmals auf dem Flurstück (auch leer), None = keines."""
    q = "Landesamt für Denkmalpflege BW"
    noten, texte = [10], []
    if bau is not None:
        noten.append(2)
        texte.append("Baudenkmal auf dem Flurstück" + (f" ({bau})" if bau else "")
                     + ". Umbau und Abriss brauchen eine Genehmigung.")
    if grabung:
        noten.append(3)
        texte.append("Grabungsschutzgebiet: Erdarbeiten nur mit Genehmigung.")
    if archaeologie:
        noten.append(4)
        texte.append("Archäologisches Kulturdenkmal kartiert: Grabung vor dem Bau möglich, kostet Zeit und Geld.")
    if gesamtanlage:
        noten.append(5)
        texte.append("Geschützte Gesamtanlage: Auflagen für Fassade und Dach.")
    if bau is None and nachbar_m is not None:
        noten.append(8)
        texte.append(f"Baudenkmal in {_meter(nachbar_m)}, Rücksicht auf dessen Umgebung nötig.")
    return note(min(noten), " ".join(texte) or "Kein Denkmal und kein Grabungsschutzgebiet verzeichnet.", quelle=q)


def starkregen(gewaesser_m: float | None) -> dict:
    """Für BW gibt es keinen landesweiten Dienst: nur Warnhinweis, nie Entwarnung."""
    q = "LGL ATKIS (Gewässer); Karte bei der Gemeinde"
    if gewaesser_m is not None and gewaesser_m < 30:
        return note(4, f"Bach oder Graben in {_meter(gewaesser_m)}. Starkregenkarte der Gemeinde unbedingt ansehen.", quelle=q)
    return note(None, "Für Baden-Württemberg gibt es keinen abfragbaren Dienst. Starkregengefahrenkarte bei der "
                      "Gemeinde einsehen, auf Hang- und Muldenlage achten.", quelle=q)


def preis(kaufpreis: float | None, flaeche: float | None, richtwert: float | None) -> dict:
    q = "Eigene Eingabe"
    if not richtwert:
        return note(None, "Bodenrichtwert eintragen.", quelle=q)
    if not kaufpreis or not flaeche:
        return note(None, "Kein Angebotspreis eingetragen, daher nur Kostenschätzung nach Bodenrichtwert.", quelle=q)
    v = kaufpreis / flaeche / richtwert
    n = 10 if v <= 1 else 8 if v <= 1.15 else 6 if v <= 1.35 else 4 if v <= 1.6 else 2 if v <= 2 else 1
    prozent = round((v - 1) * 100)
    lage = "entspricht dem Bodenrichtwert" if prozent == 0 else \
        f"liegt {abs(prozent)} % {'über' if prozent > 0 else 'unter'} dem Bodenrichtwert"
    return note(n, f"{kaufpreis / flaeche:,.0f} €/m²".replace(",", ".") + f" {lage}.", quelle=q)


def manuell_offen(schluessel: str) -> dict:
    return note(None, {
        "altlasten": "Formlose Auskunft beim Landratsamt (Bodenschutz- und Altlastenkataster) anfordern.",
        "baulasten": "Steht nicht im Grundbuch. Baulastenverzeichnis bei der Gemeinde einsehen.",
        "grundbuch": "Aktuellen Grundbuchauszug vom Verkäufer verlangen: Wegerechte, Leitungsrechte, Nutzungsrechte.",
    }.get(schluessel, "Noch nicht geprüft."))


def gesamt(kriterien: dict[str, dict]) -> dict:
    """Gewichtetes Mittel der geprüften Kriterien, gedeckelt durch K.-o.-Befunde."""
    summe = gewicht = 0.0
    grenze, grund = 10.0, ""
    for key, (name, g) in KRITERIEN.items():
        k = kriterien.get(key)
        if not k or k["note"] is None:
            continue
        summe += k["note"] * g
        gewicht += g
        if k.get("grenze") is not None and k["grenze"] < grenze:
            grenze, grund = k["grenze"], name
    geprueft = sum(1 for k in KRITERIEN if kriterien.get(k, {}).get("note") is not None)
    if not gewicht:
        return {"note": None, "stufe": "offen", "geprueft": 0, "von": len(KRITERIEN), "vorlaeufig": True, "grund": ""}
    wert = summe / gewicht
    gedeckelt = wert > grenze
    wert = round(min(wert, grenze), 1)
    stufe = "gut" if wert >= 7.5 else "pruefen" if wert >= 5 else "kritisch"
    return {"note": wert, "stufe": stufe, "geprueft": geprueft, "von": len(KRITERIEN),
            "vorlaeufig": geprueft < len(KRITERIEN), "grund": grund if gedeckelt else ""}


def mit_angaben(karten: dict[str, dict], angaben: dict) -> dict[str, dict]:
    """Kartenbefunde mit eigenen Eingaben (Preis, Auskünfte der Ämter) zusammenführen."""
    out = {k: dict(karten[k]) if k in karten else manuell_offen(k) for k in KRITERIEN if k != "preis"}
    out["preis"] = preis(angaben.get("kaufpreis"), angaben.get("flaeche"), angaben.get("richtwert"))
    for key, wert in (angaben.get("auskunft") or {}).items():
        if key in ERFRAGBAR and wert in MANUELL:
            text = {"gut": "Auskunft eingeholt: unauffällig.", "einschraenkung": "Auskunft eingeholt: mit Einschränkungen.",
                    "kritisch": "Auskunft eingeholt: kritisch."}[wert]
            out[key] = note(MANUELL[wert], text, quelle="Eigene Auskunft", grenze=4 if wert == "kritisch" else None)
    return {k: {**out[k], "name": KRITERIEN[k][0], "gewicht": KRITERIEN[k][1]} for k in KRITERIEN}


STANDARD_KOSTEN = {"grunderwerbsteuer": 5.0, "notar": 2.0, "makler": 0.0, "erschliessung": 0.0, "sonstiges": 5000.0}


def kosten(angaben: dict) -> dict | None:
    """Kosten ohne Hausbau. Basis: Angebotspreis, sonst Bodenrichtwert × Fläche."""
    flaeche, rw, kp = angaben.get("flaeche"), angaben.get("richtwert"), angaben.get("kaufpreis")
    nach_rw = flaeche * rw if flaeche and rw else None
    basis = kp or nach_rw
    if not basis:
        return None
    s = {k: v if (v := angaben.get(k)) is not None else std for k, std in STANDARD_KOSTEN.items()}
    posten = [
        {"name": "Kaufpreis laut Angebot" if kp else "Grundstück nach Bodenrichtwert", "betrag": basis},
        {"name": f"Grunderwerbsteuer ({s['grunderwerbsteuer']:g} %)", "betrag": basis * s["grunderwerbsteuer"] / 100},
        {"name": f"Notar und Grundbuch (ca. {s['notar']:g} %)", "betrag": basis * s["notar"] / 100},
        {"name": f"Makler ({s['makler']:g} %)", "betrag": basis * s["makler"] / 100},
        {"name": f"Erschließung ({s['erschliessung']:g} €/m²)", "betrag": (flaeche or 0) * s["erschliessung"]},
        {"name": "Vermessung, Bodengutachten, Sonstiges", "betrag": s["sonstiges"]},
    ]
    posten = [{**p, "betrag": round(p["betrag"])} for p in posten if p["betrag"]]
    return {"posten": posten, "summe": sum(p["betrag"] for p in posten), "nach_richtwert": nach_rw and round(nach_rw),
            "basis": "angebot" if kp else "richtwert"}


def _meter(m: float) -> str:
    if m < 1:
        return "unmittelbarer Nähe"
    if m >= 1000:
        return f"{m / 1000:.1f} km".replace(".", ",")
    return f"{round(m / 10) * 10 if m >= 20 else round(m)} m"
