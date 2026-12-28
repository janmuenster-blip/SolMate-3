# SolMate OS

Steuer- und Überwachungssoftware für den **EET SolMate 3** (Balkon-Solarspeicher) – mit Web-App fürs iPhone
und Anbindung an das **EcoFlow-STREAM-System** (Stream Ultra/Pro/AC, Smart Meter).

Sie läuft auf einem Rechner im Heimnetz (z. B. Raspberry Pi, NAS, PC) und spricht über die offizielle
WebSocket-API von EET mit dem Gerät – entweder über den EET-Server oder direkt im lokalen Netz.

> **Hinweis:** Das ist keine Firmware. Die Firmware im SolMate stammt von EET und wird weder ersetzt noch verändert.
> SolMate OS nutzt nur die Einstellungen, die EET über seine API freigibt (dieselben wie in der SolMate-App).
> Inoffizielles Projekt, nicht mit EET verbunden.

## Funktionen

- **Smart Home** (`/smarthome`): IKEA DIRIGERA, Aqara (Hub M3, Türschloss U200 Lite), Home Connect,
  Comelit-Gegensprechanlage, HomeKit, Sonos mit Spotify-Favoriten und Ecovacs – Lichter, Steckdosen, Schalter
  je Raum und gesamt, Szenen, Haustür mit Rückfrage – siehe [unten](#smart-home-smarthome)
- **Hausansicht fürs iPad** (`/haus`): Müllabfuhr, Ladestand aller Akkus, PowerStream-Erzeugung mit Prognose,
  EnBW-Stromtarif und Kosten auf einem Bildschirm – siehe [unten](#hausansicht-fürs-ipad)
- **Boost-Button „800 W · 20 min“** ganz oben in der App: ein Tipp, volle Leistung, mit Countdown und Stopp
- **Web-App fürs iPhone:** lässt sich auf den Home-Bildschirm legen, startet im Vollbild wie eine App, optional mit PIN
- **EcoFlow-Stream-Anbindung:** SolMate und Stream teilen sich den Hausverbrauch, ohne gegeneinander zu arbeiten

- **Live-Anzeige:** PV-Leistung, Einspeisung, Batterieladen/-entladen, Ladestand, Temperatur
- **Automatik mit Zeitplan:** Mindest- und Maximal-Einspeisung je Zeitfenster (auch über Mitternacht, nach Wochentagen)
- **Schutzfunktionen:** gesetzliche Einspeisegrenze (Standard 800 W) wird nie überschritten,
  Batteriereserve, Leistungsreduktion bei hoher Temperatur
- **Manuelle Übersteuerung** für eine festgelegte Dauer, danach übernimmt die Automatik wieder
- **Boost:** kurzzeitig feste Leistung einspeisen (z. B. für die Waschmaschine)
- **Datenaufzeichnung** in SQLite mit Verlaufsdiagramm und Energiebilanz (heute / 7 Tage)
- **Weboberfläche** fürs Handy und den PC, funktioniert ohne Internet; Hell- und Dunkelmodus
- **Simulator** zum Ausprobieren ohne Gerät
- **REST-API** für Hausautomation (Home Assistant, ioBroker, Node-RED …)

## Smart Home (`/smarthome`)

Die Seite `http://<ip>:8080/smarthome` – auf dem iPhone/iPad per „Zum Home-Bildschirm“ als eigene App „HOME“. Vier Bereiche mit Tab-Leiste unten, im Stil einer Home-Ansicht (Verlaufshintergrund, Glas-Kacheln, eingeschaltete
Geräte hell mit farbigem Symbol):

- **Zuhause:** Status oben (Klima, Licht, Sicherheit, Musik, laufende Hausgeräte), Schnellzugriff
  (alle Lichter aus/an, alle Steckdosen aus, Musik überall aus), Szenen, Favoriten, Haustür & Sicherheit, Musik,
  Haushalt und eine Energie-Kachel. Aus der HOME-Hausansicht führt „Geräte ›“ hierher.
- **Räume:** alle Geräte je Raum, Raum mit einem Tipp an/aus
- **Geräte:** nach Art (Lichter, Steckdosen, Schalter, Rollos, Schlösser, Türöffner, Lautsprecher, Hausgeräte,
  Saugroboter, Sensoren, Taster), jeweils „Alle an/aus“; darunter der Verbindungsstatus jeder Anbindung
- **Energie:** SolMate-Werte, Boost und Sprung zur HOME-Hausansicht, SolMate- und EcoFlow-Seite

**Bedienung:** Tippen schaltet Lichter, Steckdosen, Schalter und Musik. Langes Drücken (auf dem iPad auch „⋯“) öffnet
die Details: Helligkeit, Lichtfarbe, Rollo-Position, Lautstärke, Titel, Sonos-Favoriten und -Gruppen, Hausgeräte-Status
mit Restzeit, Saugroboter mit Raumauswahl, Schloss und Türöffner.

**Sicherheit:** Entriegeln und Türöffner fragen immer nach (mit `unlock_pin` bzw. der Web-PIN nach der PIN).
Gruppen und „Alle“-Schalter lassen Schlösser und Türen bewusst aus.

Gebaut für **iPhone** (Ränder, Dynamic Island, Tab-Leiste) und **iPad ab iPadOS 16.7** (mehrspaltig, hoch und quer);
es werden keine Funktionen ab Safari 17 verwendet. Ohne Geräte zeigt der Simulator ein **Demo-Zuhause**. Die Steckdosen der Hausansicht (`[[smarthome.shelly]]` mit
`switchable = true`, EcoFlow Smart Plugs) erscheinen automatisch mit (abschalten: `haus_plugs = false`).

### Anbindungen einrichten

Alles kommt in den Abschnitt `[smarthome]` der `config.toml` (Vorlage mit allen Abschnitten: `config.example.toml`). Danach mit
`solmate-os -c config.toml home-devices` prüfen, ob alles gefunden wird – dort stehen auch die Geräte-IDs für
Umbenennen, Räume, Favoriten und eigene Szenen.

| System | Weg | Einrichtung |
|---|---|---|
| **IKEA DIRIGERA** | lokal, offizielle Hub-Schnittstelle | `[smarthome.ikea] host = "<IP>"`, dann `ikea-pair` und die Aktionstaste am Hub drücken |
| **Aqara** (Hub M3 und alles daran) | Aqara-Cloud (Open API) | kostenloses Konto auf developer.aqara.com, Projekt anlegen, App-ID/Key-ID/App-Key eintragen, dann `aqara-login` (Code per E-Mail/SMS) |
| **Home Connect** | offizielle Cloud-API | Konto auf developer.home-connect.com, Anwendung mit „Device Flow“ registrieren, Client-ID/Secret eintragen, dann `homeconnect-login` |
| **Comelit** Gegensprechanlage | lokal, ICONA-Protokoll (Port 64100) | IP der Innenstation und Benutzer-Token eintragen, mit `comelit-doors` prüfen; Kamerabild: `pip install ".[camera]"` |
| **HomeKit**-Geräte | lokal (WLAN/LAN, Thread über Border-Router) | `pip install ".[homekit]"` (auf Intel-Macs vorher `xcode-select --install`), `homekit-discover`, dann `homekit-pair <ID> <Code> <Name>` |
| **Sonos** | lokal (UPnP) | `[smarthome.sonos]` – findet die Lautsprecher selbst (`sonos-discover`) |
| **Ecovacs** Deebot | Ecovacs-Cloud | `pip install ".[ecovacs]"` (Python 3.13), Konto der Ecovacs-App eintragen |

**Zigbee und Thread:** Zigbee-Geräte kommen über ihren Hub (DIRIGERA oder Aqara M3). Reine HomeKit-über-Thread-Geräte
steuert die HomeKit-Anbindung, sofern ein Thread-Border-Router im Haus ist (HomePod, Apple TV, Aqara M3).
**Reine Matter-Geräte werden noch nicht unterstützt.**

**HomeKit – wichtig:** Ein HomeKit-Gerät hat genau *eine* Steuerzentrale. Ist es schon in der Apple-Home-App, muss es
dort erst entfernt (oder zurückgesetzt) werden, bevor diese App es koppeln kann. Geräte, die über einen Hub kommen
(IKEA, Aqara), bitte über den Hub anbinden, nicht zusätzlich über HomeKit.

**Aqara-Türschloss U200 Lite:** Mit `aqara-resources <did>` die Ressourcen des Schlosses anzeigen, einmal
auf- und zuschließen und schauen, welcher Wert sich ändert – diese Ressource als `state_resource` eintragen.
Ver- und Entriegeln läuft über Aqara-Szenen (`lock_scene`/`unlock_scene`, in der Aqara-App angelegt) oder eine
schreibbare Ressource. **Ob Aqara das Entriegeln über die Cloud-Schnittstelle zulässt, ist modellabhängig und
ungeprüft;** Anzeige von Zustand und Akku klappt unabhängig davon.

**Comelit-Token:** Der Token stammt aus der Comelit-App bzw. der Konfiguration der Innenstation; die Anleitung im
Wiki von [comelit-client](https://github.com/madchicken/comelit-client) beschreibt, wie man ihn ausliest.
Klingel-Benachrichtigungen sind nicht enthalten.

**Comelit-Kamera:** Mit `pip install ".[camera]"` (PyAV) erscheint je Außenstation eine Kachel „Kamera …“. Ein Tipp
öffnet das Livebild im Vollbild (MJPEG, läuft auch in Safari 16) mit Knopf zum Türöffnen. Die Kamera wird – wie
„Kamera“ in der Comelit-App – nur eingeschaltet, solange jemand zuschaut, und spätestens nach knapp 3 Minuten neu
angerufen; ein Standbild gibt es unter `/api/smarthome/camera.jpg?id=comelit:camera-0`. Der Ablauf ist aus einem
Mitschnitt der Comelit-App nachgebaut (Comelit-Hub MSVF, Firmware 2.1.0) und nicht offiziell dokumentiert.
Abschalten: `camera = false` unter `[smarthome.comelit]`.

**Sonos & Spotify:** Playlists, Alben und Sender, die in der Sonos-App unter „Mein Sonos“ als Favoriten gespeichert
sind, erscheinen in der App und starten direkt. Eine freie Spotify-Suche ist nicht eingebaut.

**Home Connect:** Die API erlaubt 1000 Abrufe pro Tag; die App fragt deshalb selten komplett ab und bekommt
Änderungen live über den Ereignis-Strom. Programme *starten* geht aus Sicherheitsgründen nur, wenn am Gerät
„Fernstart“ aktiv ist – eingebaut sind Ein/Aus und „Programm stoppen“.

Eigene Szenen können auch den SolMate-**Boost** auslösen (z. B. „Waschtag“), siehe `config.example.toml`.

## Schnellstart

Voraussetzung: Python 3.11 oder neuer.

```bash
pip install .
cp config.example.toml config.toml
solmate-os -c config.toml run
```

Dann im Browser `http://<ip-des-rechners>:8080` öffnen. Ohne Anpassung läuft der **Simulator**.

### Mit dem echten SolMate

In `config.toml`:

```toml
[device]
mode = "cloud"        # oder "local" für direkten Zugriff im Heimnetz
serial = "ABC123..."  # Seriennummer des SolMate
```

Das Passwort ist dasselbe wie in der SolMate-App. Übergeben Sie es per Umgebungsvariable
(`SOLMATE_PASSWORD=... solmate-os -c config.toml run`) oder geben Sie es beim ersten Start ein.
Danach wird nur ein Anmelde-Token gespeichert (`~/.config/solmate-os/tokens.json`), nicht das Passwort.

**Lokaler Modus:** Standardadresse ist `ws://sun2plug.local:9124/`. Falls der Name im Netz nicht auflösbar ist,
die IP des SolMate unter `uri` eintragen.

## Auf dem iPhone nutzen

SolMate OS läuft auf einem Rechner, der dauerhaft an ist (z. B. Raspberry Pi, NAS, Mini-PC). Das iPhone öffnet nur die Oberfläche.

1. In `config.toml` unter `[web]` `host = "0.0.0.0"` setzen (Standard im Beispiel) und am besten eine `pin` vergeben.
2. Dienst starten, die IP-Adresse des Rechners herausfinden (z. B. `hostname -I`).
3. Auf dem iPhone in **Safari** `http://<ip>:8080` öffnen (iPhone muss im selben WLAN sein).
4. Teilen-Symbol → **„Zum Home-Bildschirm“** → Hinzufügen.

Das SolMate-Symbol startet jetzt im Vollbild wie eine normale App. Die PIN wird einmalig in der App eingegeben.

### Von unterwegs (empfohlen: Tailscale)

Den Port **nicht** einfach im Router freigeben. Sicher und kostenlos geht es mit [Tailscale](https://tailscale.com):

1. Tailscale auf dem Rechner (`curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up`) und auf dem iPhone (App Store) installieren, beide mit demselben Konto anmelden.
2. Auf dem Rechner: `sudo tailscale serve --bg 8080` – das liefert eine HTTPS-Adresse wie `https://raspberrypi.tailXXXX.ts.net`.
3. Diese Adresse in Safari öffnen und wie oben zum Home-Bildschirm hinzufügen. Das funktioniert zu Hause und unterwegs.

Über HTTPS hält die App zusätzlich ihre Oberfläche offline bereit (Service Worker).

## Whirlpool-Widget (Scriptable)

Eigenständiges iPhone-Widget für Whirlpools mit der App **ControlMySpa** (Balboa): Wassertemperatur ansehen, Ziel mit
**−/+** ändern, Licht und Düsen schalten – direkt im Widget, ohne dass eine App aufgeht. Dafür braucht es **iOS 17** und
**Scriptable 1.8** oder neuer; sonst öffnen die Tasten im mittleren Widget kurz Scriptable. Läuft ohne SolMate OS.

1. App **Scriptable** (kostenlos, App Store) installieren, mit **+** ein neues Skript anlegen, den Inhalt von
   `tools/ios/Whirlpool.js` einfügen und es „Whirlpool“ nennen.
2. Skript einmal mit ▶ starten und mit den Daten der ControlMySpa-App anmelden (bleiben im Schlüsselbund des iPhones).
3. Home-Bildschirm lange drücken → Widget hinzufügen → Scriptable, Größe **mittel** (alle Tasten) oder klein (−/+ und
   Licht). Dann das Widget lange drücken → „Widget bearbeiten“ → *Script*: Whirlpool, *When Interacting*: Run Script.
   Ein Tipp neben die Tasten öffnet die volle Bedienung (genaue Temperatur, Heizmodus, Bereich, Abmelden).

Das Widget zeigt auch, ob gerade **geheizt** wird, und färbt sich bei einer **Störung** rot (bei Meldungen ohne nähere
Angabe orange); neue Störungen kommen zusätzlich als Mitteilung, sobald das Widget sie beim Neuladen sieht. Stimmt die
Anzeige nicht: Menü → Weitere Einstellungen → „Diagnose kopieren“.

Die Schnittstelle ist inoffiziell und braucht Internet. iOS bestimmt, wann das Widget neu lädt (angefragt sind 5 Minuten, oft dauert es länger);
die Bedienung liest beim Öffnen immer frisch.

## Hausansicht fürs iPad

Unter `http://<ip>:8080/haus` gibt es eine Übersicht für ein fest aufgestelltes iPad (optimiert für das
iPad Pro 9,7" mit iPadOS 16, quer passt alles ohne Scrollen auf einen Bildschirm, hoch untereinander):

| Kachel | Inhalt | Quelle |
|---|---|---|
| **Müllabfuhr** | Nächster Termin für Gelben Sack, Papier, Restmüll; Banner „Heute Abend rausstellen“ am Vortag | iCal-Link/-Datei der Gemeinde oder feste Rhythmen |
| **Akkus** | Ladestand von SolMate 3, Stream und allen weiteren EcoFlow-Geräten, Laden/Entladen; Solar gesamt, Hausverbrauch, Netz | SolMate-API, EcoFlow-Developer-API, Smart Meter |
| **Solar · PowerStream** | Erzeugung jetzt (PV1/PV2), Abgabe ins Haus, Ertrag heute; Prognose heute/morgen als Kurve mit Ist-Werten; Wetter für 3 Tage | EcoFlow-API, [Open-Meteo](https://open-meteo.com) (kostenlos, ohne Schlüssel) |
| **Shelly** | Aktueller Hausverbrauch je Phase vom Shelly am Zählerkasten; einzelne Verbraucher (Steckdosen) mit Watt und kWh heute | Lokale Shelly-API (Gen1–Gen4) |
| **Strom & Kosten** | Tarif, Netzbezug und Kosten heute/Monat, Ersparnis durch Solarstrom, Hochrechnung Guthaben/Nachzahlung, Zählerstand eintragen, Button zur EnBW-App | `[home.tariff]` + Smart Meter + eingetragene Zählerstände |

**Einrichten** – alles im Abschnitt `[home]` der `config.toml` (Vorlage in `config.example.toml`):

1. **Müllabfuhr:** Auf der Website Ihres Abfallwirtschaftsbetriebs den Abfuhrkalender für Ihre Straße als
   iCal/ICS exportieren bzw. den Abo-Link kopieren und unter `[home.waste] ics_url` eintragen. Einträge werden über
   Stichwörter zugeordnet („gelb“, „wertstoff“ → Gelber Sack; „papier“ → Papier; „rest“ → Restmüll), anpassbar
   unter `[home.waste.types.*]`. Ohne Kalender gehen auch feste Rhythmen (`[[home.waste.rules]]`).
2. **EcoFlow-Geräte:** `solmate-os -c config.toml ecoflow-devices` zeigt alle Seriennummern. Weitere Stream-Einheiten und
   den PowerStream als `[[home.devices]]` eintragen. Prüfen: `solmate-os -c config.toml ecoflow-dump <SN>`.
3. **Shelly (optional):** Jeden Shelly unter `[[home.shelly]]` mit seiner IP eintragen – `role = "grid"` für den
   Zähler am Zählerkasten (Pro 3EM, 3EM, EM), `role = "load"` für einzelne Steckdosen/Verbraucher. Der Shelly muss im
   selben Netz wie der Rechner sein; am besten im Router eine feste IP vergeben. Ein Shelly am Zählerkasten liefert
   Netzbezug und Kosten auch ohne EcoFlow Smart Meter und hat Vorrang vor diesem.
4. **Prognose:** Unter `[home.forecast]` Breiten-/Längengrad und je Modulfläche kWp, Neigung und Ausrichtung eintragen.
5. **EnBW-Tarif:** EnBW bietet Privatkunden **keine offizielle Schnittstelle** an; ein automatischer Login in die EnBW-App
   wäre unzuverlässig und verstößt gegen die Nutzungsbedingungen. Deshalb einmalig aus der EnBW-App bzw. „Mein EnBW“
   übernehmen: Arbeitspreis, Grundpreis, Abschlag, Beginn des Abrechnungsjahres und Zählerstand zu diesem Datum.
   Zählerstände trägt man dann in der Hausansicht ein (gleich wie in der EnBW-App) – daraus entsteht die Hochrechnung.
   Der Button „EnBW-App öffnen“ führt zu „Mein EnBW“ (Ziel über `app_url` änderbar).
   **Zeitvariable Tarife** (z. B. günstig 0–6 und 10–16 Uhr) werden mit `[[home.tariff.prices]]` eingetragen: Kosten und
   Ersparnis werden dann mit dem Preis der jeweiligen Uhrzeit gerechnet, die Hausansicht zeigt den aktuellen Preis,
   wann er wechselt, und was jede Shelly-Steckdose heute gekostet hat. `billing = "monthly"` für Monatsabrechnung.

**Seiten:** `/haus` (HOME, Übersicht) · `/` (**SolMate**: SolMate 3, Günstig-Laden mit Schaltern, Details wie
Firmware/WLAN-Signal, Steuerung, Verlauf, Shelly-Steckdosen) · `/ecoflow` (**EcoFlow**: Stream, PowerStream mit
Prognose, EcoFlow-Tageswerte, Smart Plugs). Einstellungen des Günstig-Ladens aus der App werden dauerhaft gespeichert
und gelten vor der `config.toml`.

**Boost-Dauer:** Mit − und + neben dem Boost (HOME-Kachel „SolMate 3“ und SolMate-Seite) die Dauer in
5-Minuten-Schritten wählen (5–120 min, gemerkt pro Gerät); während eines Boosts verlängern bzw. verkürzen − und + ihn
um 5 Minuten. Lange Boosts sendet SolMate OS in 10-Minuten-Stücken und erneuert sie vor Ablauf.

**Verbrauch ausgleichen** (Schalter auf der SolMate-Seite, `[follow]`): Brauchen die Steckdosen mehr, als Stream und
PowerStream gerade abgeben, speist der SolMate die Differenz zusätzlich ein (bis `max_w`, 800 W) und wird alle paar
Sekunden nachgeführt. Boost und Günstig-Laden haben Vorrang. Den Stream kann die EcoFlow-API nicht auf eine Leistung
stellen – er bleibt in seinem Modus, ausgeglichen wird nur über den SolMate.

**Bedienen:** Ein Tipp auf eine Steckdosen-Kachel schaltet sie ein oder aus (nur mit `switchable = true` in der
Konfiguration – Kühlschränke bewusst nicht freigeben). Ein Tipp auf die Kachel **SolMate 3** startet bzw. beendet den
Boost (`[boost]`, z. B. 800 W für 10 min); während des Boosts leuchtet sie orange mit Countdown.

**Aufs iPad:** In Safari `http://<ip>:8080/haus` öffnen → Teilen → **„Zum Home-Bildschirm“**. Für den Dauerbetrieb unter
Einstellungen → Anzeige & Helligkeit → Automatische Sperre „Nie“ wählen und das iPad am Netzteil lassen
(ab iPadOS 16.4 hält die Seite den Bildschirm zusätzlich selbst wach). Die Seite aktualisiert sich alle 30 Sekunden.

Im Simulator (Standard) zeigt die Hausansicht Beispielgeräte und eine simulierte Prognose.

## EcoFlow STREAM einbinden

SolMate OS liest über die **offizielle EcoFlow-Developer-API** den Zustand des Stream-Systems und des
EcoFlow Smart Meter und stimmt den SolMate darauf ab.

**Einrichtung**

1. Auf [developer-eu.ecoflow.com](https://developer-eu.ecoflow.com) mit dem EcoFlow-App-Konto anmelden, Entwicklerzugang
   beantragen (die Freischaltung kann einige Tage dauern) und unter „Security“ **Access Key** und **Secret Key** erzeugen.
2. In `config.toml` unter `[ecoflow]` `mode = "cloud"` setzen, Schlüssel per Umgebungsvariable übergeben:
   `ECOFLOW_ACCESS_KEY=… ECOFLOW_SECRET_KEY=…`
3. Seriennummern ermitteln: `solmate-os -c config.toml ecoflow-devices` → `stream_sn` (Haupteinheit) und `meter_sn` eintragen.
4. Prüfen: `solmate-os -c config.toml ecoflow-dump` zeigt Rohdaten und die erkannten Werte. Wird Netzbezug als
   Einspeisung angezeigt, `grid_import_positive = false` setzen.
5. In der EcoFlow-App den Stream im Modus **„Eigenverbrauch“ (Self-powered)** betreiben.

**So arbeiten beide zusammen** (`strategy`)

| Strategie | Verhalten |
|---|---|
| `balance` (Standard) | Der Speicher mit dem volleren Akku führt und deckt den Hausverbrauch; der andere springt nur ein. Wechsel mit 5 % Hysterese. |
| `solmate_first` | SolMate deckt den Verbrauch, der Stream regelt über seinen Smart Meter den Rest. |
| `stream_first` | Stream deckt den Verbrauch, SolMate hilft nur, wenn trotzdem Strom aus dem Netz kommt. |
| `monitor` | Nur anzeigen; die gemeinsame Haushaltsgrenze wird trotzdem eingehalten. |

- **Gemeinsame 800-W-Grenze:** Der SolMate speist höchstens `household_limit_w` minus der aktuellen Stream-Abgabe ein.
- **Boost:** Liefert der Stream gerade Leistung, startet der Boost entsprechend niedriger und steigt auf 800 W,
  sobald der Stream zurückregelt (meist innerhalb von 1–2 Zyklen). Der Hinweis dazu erscheint unter dem Button.
- **Ausfallsicher:** Ist die EcoFlow-API nicht erreichbar, läuft der SolMate mit seinem Zeitplan weiter.
- Zeitpläne bleiben aktiv: ihr Maximum begrenzt den SolMate auch im Zusammenspiel.

## Kommandozeile

```bash
solmate-os -c config.toml status                       # aktuelle Werte als JSON
solmate-os -c config.toml set --min 100 --max 600 --reserve 20
solmate-os -c config.toml boost 30 600                 # 30 Minuten mit 600 W
solmate-os -c config.toml boost 0 0                    # Boost beenden
solmate-os -c config.toml ecoflow-devices              # EcoFlow-Geräte und Seriennummern
solmate-os -c config.toml ecoflow-dump                 # EcoFlow-Rohdaten zur Fehlersuche
solmate-os -c config.toml home-devices                 # alle Smart-Home-Geräte und Szenen mit IDs
solmate-os -c config.toml ikea-pair --host 192.168.1.20
solmate-os -c config.toml aqara-login
solmate-os -c config.toml aqara-resources <did>        # z. B. fürs Türschloss
solmate-os -c config.toml homeconnect-login
solmate-os -c config.toml homekit-discover
solmate-os -c config.toml homekit-pair <ID> 123-45-678 stehlampe
solmate-os -c config.toml comelit-doors
solmate-os -c config.toml sonos-discover
```

## REST-API

| Methode | Pfad | Zweck |
|---|---|---|
| GET | `/api/status` | Live-Werte, aktive Einstellungen, Automatik-Status, Zeitplan |
| GET | `/api/history?hours=24` | Messwerte-Verlauf (SolMate und Stream) |
| GET | `/api/energy` | Energiebilanz heute und 7 Tage |
| GET | `/api/events` | Ereignisprotokoll |
| GET | `/api/home` | Hausansicht: Müll, Akkus, Solar + Prognose, Tarif und Kosten |
| POST | `/api/home/meter` | Zählerstand `{"kwh": 14420.5, "day": "2026-11-22"}`; `{"day": …, "delete": true}` löscht |
| GET | `/api/smarthome` | Smart Home: Räume, Geräte, Szenen, Verbindungsstatus |
| POST | `/api/smarthome/device` | `{"id": "ikea:…", "on": true, "brightness": 60}`; auch `color_temp`, `position`, `volume`, `playing`, `locked` (+ `pin`) |
| POST | `/api/smarthome/favorites` | `{"ids": ["ikea:…", "haus:Kaffeemaschine"]}` – Favoriten in dieser Reihenfolge (die App setzt sie über „Bearbeiten“; gespeichert in `~/.config/solmate-os/smarthome-layout.json`) |
| POST | `/api/smarthome/action` | `{"id": "comelit:opendoor-0", "action": "open", "pin": "…"}`; auch `stop`, `next`, `favorite`, `clean`, `dock` … |
| POST | `/api/smarthome/group` | `{"target": "all_lights", "on": false}`; Ziele `all`, `all_plugs`, `room:Küche`, `room:Küche:light` … |
| GET | `/api/smarthome/camera.jpg?id=…` / `camera.mjpg?id=…` | Kamera: Standbild (JPEG) bzw. Livebild (MJPEG) |
| POST | `/api/smarthome/scene` | `{"id": "ikea:…"}` oder eigene Szene `{"id": "local:0"}` |
| POST | `/api/automatic` | `{"enabled": true}` |
| POST | `/api/settings` | `{"min_w": 100, "max_w": 600, "reserve_percent": 20, "minutes": 60}` |
| POST | `/api/boost` | `{}` = Voreinstellung (800 W, 20 min); `{"watts": 600, "minutes": 30}`; 0 Minuten = beenden |

Mit gesetzter `pin` brauchen API-Aufrufe das Sitzungs-Cookie aus `/login`. Ohne PIN nur im eigenen Heimnetz betreiben.

**Tipp – Kurzbefehl in der iPhone-App „Kurzbefehle“:** Aktion „Inhalte von URL abrufen“, URL `http://<ip>:8080/api/boost`,
Methode POST, Anfrage-Text JSON (leer), bei gesetzter PIN zusätzlich Header `X-PIN` mit der PIN.
Dann startet „Hey Siri, Boost“ die 800 W. Genauso geht z. B. „Alle Lichter aus“ mit `/api/smarthome/group`.

## Als Dienst starten (Linux / Raspberry Pi)

`/etc/systemd/system/solmate-os.service`:

```ini
[Unit]
Description=SolMate OS
After=network-online.target
Wants=network-online.target

[Service]
User=pi
WorkingDirectory=/home/pi/solmate-os
Environment=SOLMATE_PASSWORD=IhrPasswort
ExecStart=/home/pi/.local/bin/solmate-os -c config.toml run
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now solmate-os
```

## Als Dienst auf einem Mac (auch zugeklappt)

Ein altes MacBook eignet sich gut als Dauerrechner. Das Skript `tools/macos/install.sh` richtet alles ein:
Python-Umgebung, Hintergrunddienst (startet beim Hochfahren, auch ohne Anmeldung) und schaltet den Ruhezustand ab,
damit der Mac **zugeklappt** weiterläuft.

1. **Python 3.11+** von [python.org](https://www.python.org/downloads/macos/) installieren
   („macOS 64-bit universal2 installer“), falls `python3 --version` eine ältere Version zeigt.
2. Projekt auf den Mac holen (GitHub → „Code“ → „Download ZIP“, entpacken z. B. nach `~/solmate-os`)
   und die eigene `config.toml` in diesen Ordner legen.
3. Im Terminal:
   ```bash
   cd ~/solmate-os
   ./tools/macos/install.sh
   ```
   macOS fragt einmal nach dem Mac-Passwort. Am Ende steht die Adresse fürs iPad, z. B. `http://MacBook.local:8080/haus`.
4. Passwörter und Schlüssel (SolMate, EcoFlow, Shelly) in `~/.config/solmate-os/env` eintragen
   (die Datei ist nur für Sie lesbar), dann `sudo launchctl kickstart -k system/de.solmate-os`.
5. Mac zuklappen, am Netzteil lassen, fertig.

| Aufgabe | Befehl |
|---|---|
| Protokoll ansehen | `tail -f ~/Library/Logs/solmate-os.log` |
| Neu starten (z. B. nach Änderung der `config.toml`) | `sudo launchctl kickstart -k system/de.solmate-os` |
| Aktualisieren | neue Version entpacken, `./tools/macos/install.sh` erneut ausführen |
| Entfernen (Ruhezustand wieder normal) | `./tools/macos/install.sh --uninstall` |

Hinweise:
- Ist die macOS-Firewall an, gibt das Skript Python für eingehende Verbindungen frei (sonst erreichen iPad/iPhone
  den Mac nicht – die Rückfrage von macOS sieht bei zugeklapptem Mac niemand).
- **Von unterwegs:** [Tailscale](https://tailscale.com) auf Mac und iPhone/iPad installieren, mit demselben Konto
  anmelden, beim Mac in der Verwaltung „Disable key expiry“ wählen. Dann `http://<mac-name>:8080/haus` öffnen.
- Den Mac im WLAN lassen oder per Netzwerkkabel anschließen; im Router am besten eine feste IP vergeben.
- Zugeklappt auf eine harte, freie Fläche legen (nicht aufs Sofa), damit die Wärme abziehen kann.
- Alte Akkus können bei Dauerbetrieb am Netzteil anschwellen: Wölbt sich das Gehäuse oder schließt der Deckel nicht mehr
  bündig, den Mac nicht weiter verwenden. Tools wie „AlDente“ begrenzen die Ladung auf z. B. 80 %.
- Schläft der Mac zugeklappt trotzdem ein (einzelne Modelle/macOS-Versionen), alternativ einen externen Monitor
  anschließen oder ihn aufgeklappt mit dunklem Bildschirm betreiben.

## Von unterwegs weiterbauen

Der Mac im Heimnetz holt sich neue Versionen selbst – sicher, ohne dass etwas ausfällt:

- **`main` ist der Live-Stand.** Nur was dort liegt, läuft auf dem Mac. Neue Funktionen entstehen auf eigenen
  Branches (z. B. in einer Claude-Code-Sitzung am iPhone) und kommen erst nach `main`, wenn sie fertig sind.
- **Automatisches Update alle 10 Minuten** (`tools/macos/update.sh`, richtet `install.sh` ein):
  1. neuen Stand in einem eigenen Testordner installieren und alle Tests laufen lassen – der Dienst läuft weiter
  2. nur wenn alles grün ist: übernehmen und neu starten
  3. prüfen, ob die App antwortet und nicht abstürzt – sonst **automatisch zurück auf den alten Stand**;
     die fehlerhafte Version wird gesperrt und nicht noch einmal versucht
- `config.toml`, Datenbank und `~/.config/solmate-os/env` werden nie angefasst. Hat jemand im Ordner Dateien
  geändert (z. B. eine Claude-Code-Sitzung direkt auf dem Mac), wartet das Update, bis das erledigt ist.

```bash
./tools/macos/update.sh --status      # Stand, letzte Updates, gesperrte Versionen
./tools/macos/update.sh               # sofort nach Updates suchen
tail -f ~/Library/Logs/solmate-os-update.log
```

Zusatzpakete fürs Smart Home bei Installation und Update: in `~/.config/solmate-os/env` z. B.
`SOLMATE_PIP_EXTRAS=ecovacs` (HomeKit: `homekit,ecovacs`, braucht auf Intel-Macs `xcode-select --install`).

**Einmalig umstellen** (Ordner ohne Git, z. B. per ZIP/curl geladen) – `config.toml` und Daten bleiben:

```bash
xcode-select --install
```

```bash
cd ~/solmate-os && git init -q && git remote add origin https://github.com/janmuenster-blip/SolMate-3.git && git fetch origin main && git checkout -f -B main origin/main && ./tools/macos/install.sh
```

**Direkt am Mac arbeiten, gesteuert vom iPhone:** Claude Code auf dem Mac im Ordner starten
(`cd ~/solmate-os && claude remote-control`). Die Sitzung erscheint in der Claude-App am iPhone, läuft aber
auf dem Mac – sie kann mit den echten Geräten testen und den Dienst neu starten.

## Aufbau

| Datei | Inhalt |
|---|---|
| `solmate_os/client.py` | WebSocket-Client (Anmeldung, Token, Weiterleitung, automatischer Neuaufbau) |
| `solmate_os/simulator.py` | Simulierter SolMate mit PV-, Batterie- und Wechselrichtermodell |
| `solmate_os/ecoflow.py` | EcoFlow-API-Client (Signatur, Stream, Smart Meter) und Stream-Simulator |
| `solmate_os/controller.py` | Regelautomatik und Entscheidungslogik |
| `solmate_os/home.py` | Hausansicht: fasst alle Quellen zusammen, fragt weitere EcoFlow-Geräte ab |
| `solmate_os/waste.py` | Abfallkalender (ICS mit Wiederholungen, feste Rhythmen) |
| `solmate_os/forecast.py` | PV-Prognose über Open-Meteo |
| `solmate_os/shelly.py` | Shelly-Strommessung über die lokale API (Gen1–Gen4) |
| `solmate_os/tariff.py` | Stromkosten, Ersparnis, Jahreshochrechnung |
| `solmate_os/storage.py` | SQLite-Speicher, Verlauf, Energiebilanz |
| `solmate_os/web.py`, `static/` | REST-API, Web-App, Manifest, Service Worker, Icons |
| `solmate_os/smarthome/hub.py` | Smart Home: Geräte, Räume, Gruppen, Szenen, PIN-Schutz |
| `solmate_os/smarthome/dirigera.py`, `aqara.py`, `homeconnect.py`, `comelit.py`, `homekit.py`, `sonos.py`, `ecovacs.py` | die Anbindungen |
| `solmate_os/smarthome/comelit_video.py` | Kamerabild der Comelit-Außenstation (Anruf, RTP/H.264 → JPEG, MJPEG-Strom) |
| `solmate_os/smarthome/haus.py`, `demo.py` | Steckdosen der Hausansicht im Smart Home, Demo-Zuhause |
| `solmate_os/cli.py` | Kommandozeile |
| `tools/macos/install.sh`, `update.sh` | Dienst auf dem Mac, automatisches Update mit Rücksprung |

## Entwicklung

```bash
pip install -e '.[dev]'
pytest
```

Die Tests prüfen den Client gegen einen nachgebauten EET-Server (Anmeldung, Token, Weiterleitung, Verbindungsabbruch),
die EcoFlow-Signatur, das Zusammenspiel mit dem Stream (kein Netzbezug, 800-W-Grenze, Boost), die Zeitplan- und
Schutzlogik, PIN-Sperre und die REST-API. Fürs Smart Home gibt es nachgebaute Gegenstellen für DIRIGERA, Aqara,
Home Connect, die Comelit-Innenstation und Sonos sowie Tests für Gruppen, Szenen und die PIN beim Entriegeln.

Zum Ausprobieren ohne Geräte: in `config.toml` `[device] mode = "simulator"` und `[ecoflow] mode = "simulator"`.

## Grenzen

- Die Bedeutung einiger Messfelder (`battery_flow`, `battery_state`) ist aus dem offiziellen SDK und der
  Community abgeleitet; EET dokumentiert sie nicht vollständig. Unbekannte Felder werden unter `raw` mitgeliefert.
- Ob ein Wert übernommen wird, entscheidet am Ende die Firmware des SolMate (z. B. bei schwacher Batterie).
- Die EcoFlow-Feldnamen stammen aus der Community-Integration
  [ecoflow-public-api](https://github.com/htims1989/ecoflow-public-api) (Stream Ultra X). Bei anderen Stream-Modellen
  mit `ecoflow-dump` prüfen. Die REST-Abfrage liefert laut EcoFlow teils weniger Felder als MQTT.
- Beim Boost wird Strom, den das Haus gerade nicht braucht, ins Netz eingespeist.
- PowerStream-Werte: Feldnamen und Einheit (0,1 W) laut EcoFlow-Developer-Doku; bei Abweichungen `watts_scale`
  in `[[home.devices]]` setzen. Die Prognose ist eine Schätzung aus Wetterdaten, keine Garantie.
- Kosten ohne EcoFlow Smart Meter: dann wird nur die Ersparnis berechnet, nicht der Netzbezug.
- **Mindesteinspeisung höchstens 200 W:** Die SolMate-Firmware (1.2.x) lehnt höhere Mindestwerte ab. Nachts – wenn
  der SolMate nur über die Mindesteinspeisung zum Entladen gebracht werden kann – liefert er deshalb höchstens 200 W;
  den Rest deckt im Zusammenspiel der Stream. Höhere Werte gehen nur kurzzeitig über den Boost.
- **Lokale Schnittstelle (Firmware 1.2.6):** liefert `system_power` statt `inject_power` und kein `battery_flow`.
  Einspeisung = `system_power` (abgeglichen mit der SolMate-App), Akku = Solar − Einspeisung.
- Am echten SolMate 3 (Firmware 1.2.6, lokal per WLAN) geprüft: Live-Werte (abgeglichen mit der SolMate-App),
  Einstellungen lesen, **Boost-Einspeisung starten/beenden**. Noch ungetestet: Regelautomatik (Zeitplan, Zusammenspiel
  mit dem Stream) und Günstig-Laden im scharfen Modus – beim ersten Einsatz mit der SolMate-App vergleichen.
- Boost-Befehle: `set_boost_injection` und `set_boost_charging` erwarten `{"set_time": s, "wattage": W}`. Die
  Selbstbeschreibung des Geräts (`get_api_info`) nennt für den Einspeise-Boost fälschlich `set_wattage`.
- STREAM (EcoFlow-API): Einspeiseleistung lässt sich nicht vorgeben – nur Betriebsmodus (Eigenverbrauch/KI),
  Einspeisung an/aus und Reserve. Den „benutzerdefinierten Modus“ kann die API nicht wieder einschalten, deshalb
  verändert SolMate OS den Stream nicht.
- **Smart Home:** Die Anbindungen sind gegen nachgebaute Gegenstellen getestet, noch nicht an echten Geräten.
  Am unsichersten sind das Comelit-Protokoll (nachgebaut, nicht offiziell; bei Problemen `open_frame = "short"`),
  das Entriegeln des Aqara-Schlosses über die Cloud und die Ecovacs-Cloud (inoffiziell, kann sich ändern).
  Das Comelit-Kamerabild ist an einem echten Hub getestet (Livebild und Standbild), das Türöffnen aus dem Livebild noch nicht.
  Nicht enthalten: Matter-Geräte, Kamerabilder anderer Hersteller (z. B. Aqara G100 ohne RTSP), Ton der Gegensprechanlage,
  Klingel-Benachrichtigungen, Automationen nach Uhrzeit oder Sensor.

## Lizenz

MIT. Das Protokoll folgt dem offiziellen [solmate-sdk](https://github.com/eet-energy/solmate-sdk) von EET (MIT).
