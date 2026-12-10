# MDM/MPI per Bruno abfragen

Stand: 2026-12-03 · Regelversion `ch-golden-v5`

Der MPI ist der separate HAPI-Server `hapi-mpi`. Im LAB ist er direkt aus
dem LAN erreichbar (kein Auth — deshalb nur intern!); in der Zielumgebung
ausschliesslich aus dem Applikations-Netz.

## Bruno-Environment

```
vars {
  mpi: https://mpi.local.omnilink.ch/fhir
  mpi_direkt: http://10.20.30.212:8091/fhir
  middleware: http://10.20.30.212:8000
}
```

**Empfohlener Weg:** `https://mpi.local.omnilink.ch/fhir` (Caddy →
BridgeLink-Channel `FHIR-MPI Proxy`, Import-Datei
`bridgelink/FHIR-MPI Proxy.xml`). Der Proxy erlaubt nur GET sowie
`POST $mdm-match` — `PUT/PATCH/DELETE`, `$mdm-update-link`, `$mdm-clear`
und `POST Patient` antworten mit 405 + OperationOutcome; Entscheide
laufen über die Review-Seite. `mpi_direkt` (Port 8091) umgeht BridgeLink
und bleibt für Admin-Zwecke im LAB.

**Achtung Pipe-Zeichen:** In Query-Parametern (`identifier=sys|wert`,
`_tag=system|code`) muss das `|` über die BridgeLink-Proxys als `%7C`
encodiert werden (Bruno/Browser machen das bei Nutzung der
Query-Parameter-Felder automatisch; in handgeschriebenen URLs und curl
selbst encodieren). Direktzugriffe auf `mpi_direkt` tolerieren auch das
rohe `|`.

## 1) Alle bestätigten Links anzeigen

- Methode: GET
- URL: `{{mpi}}/$mdm-query-links?resourceType=Patient&_count=50`

Antwort ist `Parameters`; jeder `link`-Eintrag enthält
`goldenResourceId`, `sourceResourceId`, `matchResult`
(`MATCH`/`POSSIBLE_MATCH`/`NO_MATCH`) und `linkSource` (`AUTO`/`MANUAL`).
Auch für `Practitioner` und `Organization` möglich.

## 2) Offene POSSIBLE_MATCH (Klärungsfälle)

- Methode: GET
- URL: `{{mpi}}/$mdm-query-links?resourceType=Patient&matchResult=POSSIBLE_MATCH&_count=50`

Komfortabler mit Demografie beider Seiten liefert das die Middleware
(Keycloak-Bearer nötig, gleiche Clients wie EchoSOS):

- Methode: GET
- URL: `{{middleware}}/mdm/review/links?resourceType=Patient`
- Header: `Authorization: Bearer {{token}}`

## 3) Links eines bestimmten Patienten

- Quellen-Sicht: `{{mpi}}/$mdm-query-links?resourceType=Patient&resourceId=Patient/{id}`
- Golden-Sicht (alle Quellen eines Golden Records):
  `{{mpi}}/$mdm-query-links?resourceType=Patient&goldenResourceId=Patient/{id}`

Achtung: `{id}` ist eine **MPI-ID**, keine ID des klinischen Servers —
die Namensräume sind getrennt. Unbekannte IDs liefern 404.

## 4) Identität prüfen: $mdm-match

„Wen kennt der MPI zu diesen Angaben?"

- Methode: POST
- URL: `{{mpi}}/$mdm-match`
- Header: `Content-Type: application/fhir+json`
- Body:

```json
{
  "resourceType": "Parameters",
  "parameter": [
    {
      "name": "resource",
      "resource": {
        "resourceType": "Patient",
        "identifier": [
          { "system": "urn:oid:2.16.756.5.32", "value": "7560528012402" }
        ],
        "name": [{ "family": "Beispiel", "given": ["Hugo"] }],
        "birthDate": "1999-12-31"
      }
    },
    { "name": "resourceType", "valueString": "Patient" }
  ]
}
```

Antwort: `Bundle` mit Kandidaten; `entry.search.score` und die
`match-grade`-Extension (`certain`/`probable`/`possible`). Seit v5 wird
ein Identifier (AHVN13, Epic-CEID, LUKS-ID, VACD-EHR-ID) nur zusammen
mit bestätigender Demografie (Nachname + Vorname ähnlich, Geburtsdatum
exakt) `certain`; **identifier-only-Proben liefern `possible`** — für
eine sichere Antwort also immer Name und Geburtsdatum mitgeben.

Hinweis AHVN13: direkt am MPI matcht nur das normalisierte 13-stellige
Format ohne Punkte (`7561234567897`). Die Middleware normalisiert bei
Feed und Match automatisch und verwirft prüfziffernfalsche Nummern.

## 5) Golden Records ansehen

- Einzeln: GET `{{mpi}}/Patient/{goldenId}`
- Alle Golden Records (Pipe als `%7C`):
  GET `{{mpi}}/Patient?_tag=http%3A%2F%2Fhapifhir.io%2Ffhir%2FNamingSystem%2Fmdm-record-status%7CGOLDEN_RECORD`

## 6) Entscheidung schreiben: $mdm-update-link

Fachlicher Entscheid zu einem POSSIBLE_MATCH (bevorzugt über die
Review-Seite `/mdm-review.html`, die protokolliert den Akteur). Am
BridgeLink-MPI-Proxy ist diese Operation gesperrt; direkt geht sie nur
über `{{mpi_direkt}}`:

- Methode: POST
- URL: `{{mpi_direkt}}/$mdm-update-link`
- Header: `Content-Type: application/fhir+json`
- Body:

```json
{
  "resourceType": "Parameters",
  "parameter": [
    { "name": "goldenResourceId", "valueString": "Patient/{goldenId}" },
    { "name": "resourceId", "valueString": "Patient/{sourceId}" },
    { "name": "matchResult", "valueString": "MATCH" }
  ]
}
```

`matchResult`: `MATCH` bestätigt, `NO_MATCH` trennt. Der Link wird zu
`linkSource: MANUAL`.

## 7) Föderiertes Lesen (Suche via MDM, Daten aus den Quellen)

Testseite dazu: `https://middleware.local.omnilink.ch/mdm-patient-search.html`
(Keycloak-Login, Suche, Quellenauswahl, aggregiertes Bundle).
Bei Medikamenten zeigt sie bevorzugt `medicationCodeableConcept.text`, damit
ein allgemeiner übersetzter Code den konkreten Produktnamen nicht ersetzt.
Ohne Text wird wie bisher die Codierung beziehungsweise Referenz angezeigt.
Die gespeicherten FHIR-Daten und Codierungen werden nicht verändert.

Beide Endpunkte laufen über die Middleware (Keycloak-Bearer wie oben):

- Suche: `GET {{middleware}}/mdm/patient/search?family=Muster&given=Max&birthdate=1980-01-01`
  → Treffer je Golden Record inkl. Liste der Quellen (`intern`, `vacd`,
  `epic`), die die Person kennen. Vorname + Nachname + Geburtsdatum
  mitgeben.
- Abruf: `GET {{middleware}}/mdm/patient/{goldenId}/everything?sources=intern,vacd`
  → aggregiertes Bundle; jede Ressource trägt
  `meta.tag` mit System `…/NamingSystem/mdm-source` und der Quelle.

Das Suchlabel `Epic_CEID` weist auf einen im MPI gefundenen Epic-CEID-
Identifier hin; es ist keine Prüfung der Datenverfügbarkeit in Epic. Der
Quellenstatus beim anschliessenden Abruf zeigt das tatsächliche Ergebnis.

## cURL-Alternative

```bash
curl "http://10.20.30.212:8091/fhir/\$mdm-query-links?resourceType=Patient&_count=50"

curl -X POST "http://10.20.30.212:8091/fhir/\$mdm-match" \
  -H "Content-Type: application/fhir+json" \
  -d '{"resourceType":"Parameters","parameter":[{"name":"resource","resource":{"resourceType":"Patient","identifier":[{"system":"urn:oid:2.16.756.5.32","value":"7560528012402"}]}},{"name":"resourceType","valueString":"Patient"}]}'
```

## Hinweise

- Der MPI hält nur Demografie, Identifier und Links — klinische Daten
  liegen ausschliesslich auf dem klinischen Server
  (`https://fhir.local.omnilink.ch/fhir` via BridgeLink bzw. `:8090`
  direkt).
- Die BridgeLink-Proxys laufen im LAB ohne Authentisierung — nur im
  LAN/VPN verwenden; in der Zielumgebung sind sie nicht öffentlich.
- Unter `mpi.local.omnilink.ch` lief bis 2026-12-03 das alte JeMPI;
  der Vhost zeigt jetzt auf den MPI-Proxy. Die JeMPI-Ausmusterung auf
  inf01 ist noch offen.
- Schreibende Tests bitte nur mit synthetischen Patienten; danach
  aufräumen (`$mdm-clear` wirkt global — nicht auf dem gefüllten MPI
  verwenden, stattdessen Review-Entscheid oder gezieltes DELETE).
- `$mdm-match` auf dem klinischen Server antwortet absichtlich mit
  HTTP 400 (MDM dort deaktiviert).

## 8) Notfall-Logobject per API (Bruno via api.omnilink.ch)

`POST https://api.omnilink.ch/v1/echosos/notfall-logobject`
(Keycloak-Bearer; Client muss in `ECHOSOS_KEYCLOAK_ALLOWED_CLIENTS`
stehen, im LAB `app-omnilink-cardtest,api-mwo01`). **Eine Route, die
Middleware erkennt die Eingabe am Body** (analog CDA Raw/File) —
Identität läuft über den MPI, die Akte wird föderiert aggregiert
(Quellen im Antwort-Header `X-MDM-Sources`).

JSON-Body (`Content-Type: application/json`), genau **eine** Form:

```json
{"family": "Mychart", "given": "Theodore", "birthdate": "1948-07-07"}
{"identifierSystem": "urn:oid:1.2.840.114350.1.13.0.1.7.5.737384.0",
 "identifierValue": "E4007"}
{"identifier": "urn:oid:2.16.756.5.32|7560528012402"}
{"sourceUrl": "https://eid.echosos.com/#a=BHKL&b=1&..."}
{"patientId": "<klinische FHIR-ID>"}
{"goldenId": "<MPI-Golden-ID>"}
```

> **Achtung CEID-Rotation:** Die Epic-Sandbox rotiert die CEIDs
> (`…688884.100`) periodisch — für Identifier-Beispiele die stabilen
> EPI/MRN-Systeme (`…737384.0`, `…698084`, `…737384.14`) verwenden.
> Die Föderation selbst ist seit 2026-12-07 unempfindlich: im MPI
> hinterlegte Epic-FHIR-IDs (`patient-fhir-id`) dienen als
> Direktschlüssel, sonst greift der EPI/MRN-Fallback.

Datei-Varianten (QR-Bild/PKPass): Body-Typ **File/Binary** oder
**Multipart Form** (Feld `file`) — beides funktioniert; der Dispatcher
liest Binärdaten und Multipart als Base64 ein, die Middleware
dekodiert und entpackt transparent. Der EchoSOS-Link geht alternativ
als `text/plain`-Raw-Body.

Antworten: `200` Logobject (+`X-MDM-Sources`), `404` kein MPI-Treffer
(`sourceUrl`/QR fällt stattdessen aufs reine QR-JSON zurück), `409`
mehrdeutig (bei QR/sourceUrl mit Review-Payload), `400`
Kriterienfehler. Alternativ direkt an die Middleware:
`POST https://middleware.local.omnilink.ch/echosos/poc-notfall-logobject`.
Direkt an der Middleware kann `language` die Ausgabesprache medizinischer
Bezeichnungen wählen: `de` (Standard), `en`, `fr` oder `it`, z. B.
`?language=fr`. Freitexte und nicht verfügbare Übersetzungen bleiben erhalten.
