# Jobsuche Primarlehrperson – AG · SO · BS · BL

Sucht Primarlehrer-Stellen auf den offiziellen Stellenportalen der vier Kantone, liest jede
Detailseite, bestimmt Pensum, Start, Rolle, Fächer und Stufe und sortiert nach Luftlinien-Distanz
zu Basel.

## Starten (mit „Neu suchen“-Knopf)

Wähle eine der beiden Möglichkeiten:

- **Doppelklick / Startmenü:** Starte „Jobsuche Primarlehrer“ aus dem Anwendungsmenü. Alternativ kannst du `Jobsuche.desktop` doppelklicken.
- **Terminal:** `~/Stellensuche_Tool/start.sh`

Dabei startet ein kleiner Server, der nur auf deinem Rechner erreichbar ist (`http://127.0.0.1:8765`). Er öffnet die Oberfläche im Browser. Der Knopf **Neu suchen** fragt alle Portale frisch ab und dauert etwa 1–3 Minuten. Danach aktualisiert sich die Tabelle von selbst, ohne Neuladen. Neue Stellen sind grün mit „neu“ markiert. Jeder Lauf schreibt `ergebnisse.html`, `ergebnisse.csv` und `ergebnisse_alle.csv` neu.

Beenden: Schliesse das Terminalfenster oder drücke Strg+C. Startest du ohne Terminal, endet der Server beim Abmelden. Du kannst ihn auch mit `pkill -f Stellensuche_Tool/app.py` beenden.

`ergebnisse.html` lässt sich weiterhin direkt per Doppelklick öffnen. Dann zeigt sie den Stand der letzten Suche, aber der Knopf funktioniert dort nicht.

Die Filtereinstellungen merkt sich der Browser.

## Suche ohne Oberfläche

```bash
cd ~/Stellensuche_Tool
.venv/bin/python jobsuche.py
```

Optionen:

- `--quellen AG,BL`: nur bestimmte Kantone
- `--nocache`: Detailseiten neu laden. Die Stellenlisten werden immer frisch geholt, die Detailseiten bereits bekannter Inserate 12 h aus `.cache/`.

Einrichtung auf einem neuen Rechner: `start.sh` erstellt die venv automatisch.

## Ausgabe

| Datei | Inhalt |
|---|---|
| `ergebnisse.html` | Filterbare Oberfläche. Spaltenkopf anklicken = sortieren. Filter: Kanton, Rolle, Pensum-Bereich (Standard 30–50 %), max. Distanz, Stellvertretungen, SHP/DaZ/Sonderschule ausblenden, Freitext |
| `ergebnisse.csv` | Stellen im Band 30–50 % (Semikolon-getrennt, öffnet direkt in Excel) |
| `ergebnisse_alle.csv` | alle gefundenen Primar-Lehrstellen, jedes Pensum |
| `ergebnisse.json` | Rohdaten inkl. Quellenstatus |
| `app.py`, `start.sh`, `Jobsuche.desktop` | lokaler Server mit „Neu suchen“-Knopf |

## Quellen

| Kanton | Quelle | Methode |
|---|---|---|
| AG | kantonaargau-career.talent-soft.com | Liste mit Facette „Schultyp = Primarschule“ (+ „Diverse“, „stufenübergreifend“), alle Seiten. Die RSS-Feeds liefern nur 20 Einträge und werden deshalb nicht genutzt. |
| SO | ktso.prospective.ch → job.so.ch | Nur **kantonale** Stellen (HPSZ, Kantonsschulen). Gemeindeschulen in SO schreiben selbst aus, darum erscheinen hier nur wenige Treffer. |
| BS | stellenmarkt.bs.ch | Volksschulen Basel (Erziehungsdepartement). Riehen und Bettingen haben eigene Portale und fehlen. |
| BL | ohws.prospective.ch (Career Center 1571) → jobs.baselland.ch | Kantonales Portal inkl. der Primarstufen der Gemeinden |

Nicht genutzt:

- **jobs.ch / jobup.ch:** Die Nutzungsbedingungen (Ziff. 7) verbieten Scraper und Bots.
- **Job-Room:** robots.txt sperrt die Stellensuche.

Das Tool schickt höchstens 1 Anfrage pro Sekunde und Host, mit normalem Browser-User-Agent.

## Heuristiken (best effort)

- **Pensum:** Prozentangaben haben Vorrang. Lektionen/WL werden mit 28 WL = 100 % umgerechnet. Der Rohtext steht in der Spalte darunter. Der Filter überlappt den Bereich mit 2 %-Punkten Toleranz (8 Lektionen = 28.6 % zählt also).
- **Jobsharing möglich:** Wenn das Inserat Jobsharing, Stellenteilung, Teilpensum oder Tandem erwähnt, wird die Stelle auch bei grösserem Pensum gezeigt. Das lässt sich in der Oberfläche ausschalten.
- **Ausgeschlossen:** Kindergarten, Sek/Oberstufe/Bezirks-/Realschule, Logopädie/Sprachheil, Schulsozialarbeit, Assistenz, Schulleitung, Betreuung/Tagesstruktur, Praktika.
- **Markiert statt ausgeschlossen:** SHP, DaZ, Sonderschule/Kleinklasse.
- **Rolle:** Klassenlehrperson / Lehrperson / Fachlehrperson, dazu „Stellvertretung“, aus Titel und Text.
- **Distanz:** Ort bzw. PLZ über die geo.admin.ch-Suche (Cache in `.cache/geo.json`), Luftlinie zu Basel.

Unsichere Werte immer im Inserat prüfen (Link in der letzten Spalte).
