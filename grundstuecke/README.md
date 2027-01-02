# Grundstücks-App für Baden-Württemberg

Unbebaute Flurstücke finden, mit den amtlichen Karten prüfen, auf einer Skala von 0 bis 10 bewerten und die Kosten
überschlagen. Eigenständig neben SolMate OS: eigene Python-Umgebung, eigener Port, eigene Daten.

## Einrichten (Mac)

```bash
./einrichten.command
```

Danach im Heimnetz unter `http://<Name-des-Mac>.local:8090` erreichbar, auch vom iPhone und iPad. Die App startet nach der
Anmeldung am Mac von selbst. Die Updates von SolMate OS bringen neuen Code mit, starten diese App aber nicht neu: nach
Änderungen hier `./einrichten.command` erneut ausführen.

Auf anderen Systemen: `pip install .` und `grundstuecke-app`. Nur auf diesem Rechner erreichbar: `--host 127.0.0.1`.
**Die App hat keine Anmeldung** und gehört deshalb nur ins Heimnetz, nicht ins Internet.

Die Merkliste liegt in `~/.local/share/grundstuecke-app/daten.sqlite`.

## Was woher kommt

| Prüfpunkt | Quelle | automatisch |
|---|---|---|
| Lärm | Umweltbundesamt Lärmkartierung inkl. Ballungsräume, Abstand zu Bahn und größeren Straßen (LGL ATKIS) | ja |
| Überschwemmung | LUBW Hochwassergefahrenkarten HQ10, HQ100, Extrem | ja |
| Flächennutzungsplan, Bebauungsplan | Geoportal Raumordnung BW (AROK), dazu Natur- und Landschaftsschutz (LUBW) | ja |
| Stromleitungen | LGL ATKIS, Freileitungen | ja |
| Windenergie | Regionalpläne (PlanAtlas BW), LUBW Windkraft-Bestand | ja |
| Radon | 29 Vorsorgegebiete laut Allgemeinverfügung 2021, fest hinterlegt | ja |
| Denkmal | Landesamt für Denkmalpflege: Bau- und Bodendenkmale, Gesamtanlagen | ja |
| Bodenrichtwert | BORIS-BW bzw. Portal der Stadt Stuttgart, kein offener Dienst gefunden: Wert von Hand eintragen | nein |
| Starkregen | kein landesweiter Dienst: nur Warnung bei Bach in der Nähe, sonst Auskunft eintragen | teilweise |
| Altlasten, Baulasten, Grundbuch Abt. II | Auskunft der Ämter eintragen | nein |

## Angebote finden

- **„Inserat finden“**: Fläche aus einem Inserat eingeben, die App zeigt alle Flurstücke dieser Größe im Ausschnitt (bis 80 km²),
  bebaut und unbebaut. So lässt sich oft klären, welches Grundstück gemeint ist, obwohl die Adresse fehlt.
- **„Auf Portalen nachsehen“** beim ausgewählten Grundstück: fertige Suchen für ImmoScout24, Immowelt/Immonet, Kleinanzeigen,
  ohne-makler.net, das Zwangsversteigerungsportal und eine Websuche mit Straßenname, jeweils für Grundstücke oder Häuser.

Die App liest die Portale nicht selbst aus, weil deren Nutzungsbedingungen das in der Regel verbieten. Ändert ein Portal seine
Adressen, sind sie in `grundstuecke_app/portale.py` anzupassen.

## Bewertung

Jeder Punkt bekommt 0 bis 10. Die Gesamtnote ist das gewichtete Mittel der **geprüften** Punkte; offene Punkte zählen nicht
mit und machen die Note vorläufig. Schwere Befunde deckeln die Gesamtnote, zum Beispiel HQ100 auf höchstens 3. Gewichte und
Schwellen stehen in `grundstuecke_app/bewertung.py`. Sie sind eigene Festlegungen, keine amtliche Norm.

Ab 7,5 „gut geeignet“, ab 5 „genauer prüfen“, darunter „kritisch“.

## Grenzen

- Baulücken sind unbebaute Flurstücke auf Wohnbau- oder Mischflächen (250–2.000 m², mindestens 11 m breit). Darunter sind
  auch Gärten, die zum Nachbarhaus gehören. Ob etwas verkauft wird, steht in keiner amtlichen Karte.
- Nicht jede Gemeinde hat alle Pläne im Geoportal. „Kein Bebauungsplan gefunden“ heißt nicht, dass es keinen gibt.
- Lärm ist außerhalb der Großstädte nur an stark befahrenen Strecken kartiert.
- Keine Rechtsauskunft und kein Wertgutachten.

## Entwicklung

```bash
pip install -e '.[dev]' && pytest
```

Die Tests laufen ohne Internet. Lizenzen der Daten: LGL, www.lgl-bw.de (dl-de/by-2-0); LUBW; Umweltbundesamt; Landesamt für Denkmalpflege BW; Geoportal Raumordnung BW;
© basemap.de / BKG; Adresssuche © OpenStreetMap-Mitwirkende.
