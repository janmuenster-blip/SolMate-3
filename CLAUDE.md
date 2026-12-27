# Hinweise für Claude-Code-Sitzungen

- **Basis ist immer `main`.** Das ist der Stand, der auf dem Mac im Heimnetz läuft (SolMate, EcoFlow, Hausansicht
  `/haus`, Smart Home `/smarthome`). Neue Arbeit auf einem eigenen Branch, der von `main` abzweigt – nie von einem
  älteren Branch, sonst fehlen Funktionen wie Günstig-Laden, Müll, Tarif oder Shelly.
- Der Mac übernimmt `main` automatisch (`tools/macos/update.sh`): erst Tests, dann Neustart, bei Fehlern Rücksprung.
  Deshalb nur fertige, getestete Stände nach `main` – `pytest` muss grün sein.
- `config.toml` (lokal, nicht im Git) darf ohne Änderung weiterlaufen: neue Einstellungen immer mit Standardwerten,
  bestehende Abschnitte (`[home]`, `[smarthome]`, `[charging]` …) nicht umbenennen.
- Die Weboberfläche muss auf einem iPad mit iPadOS 16.7 (Safari 16) laufen: keine Funktionen ab Safari 17.
- Texte für die Nutzer auf Deutsch.
