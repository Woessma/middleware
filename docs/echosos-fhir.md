# EchoSOS zu FHIR

Stand: 2026-12-09

Siehe [HAPI FHIR: Master Data Management](./hapi-mdm.md) für Regeln,
Golden Records und das Verhalten bei Importkonflikten.

## POC-Notfall-Logobject (2026-11-19)

Der separate, schreibfreie POC besteht aus
`POST /echosos/poc-notfall-logobject` und
`GET /echosos-poc-notfall-test.html`. Die Testseite bietet zwei Eingabewege:

- FHIR-Patienten über `GET /echosos/poc-notfall-patients` suchen (Identifier
  oder Name/Geburtsdatum). Bestätigte `MATCH`-Quellen erscheinen in der
  Trefferliste nur einmal unter dem Golden Patient; unverknüpfte Treffer
  bleiben getrennt. Ein eindeutiger Treffer wird automatisch gewählt; bei
  mehreren Treffern entsteht das Logobject nach manueller Auswahl aus der
  gemeinsamen MDM-Akte.
- EchoSOS-Link, QR-Bild oder PKPass uebermitteln; der Endpoint dekodiert die
  EchoSOS-Daten und ergaenzt bei eindeutiger Patientenuebereinstimmung
  lesend aus derselben MDM-Akte. Bei mehrdeutiger Suche zeigt ein Dialog
  passende Golden Patients an. Die Auswahl erfordert eine unabhängige
  Identitätsprüfung und ist fünf Minuten gültig, einmalig und an Scan und
  Keycloak-Identität gebunden. Abbrechen lädt keine Akte. Ohne Treffer
  bleiben die EchoSOS-Daten unverändert.
- Nach der Patientenauswahl wird das POC-JSON automatisch geladen; der
  manuelle Erzeugen-Button bleibt nur für EchoSOS-Link-/Dateieingaben sichtbar.
  MPI- und Aktenabrufe zeigen im Antwortbereich einen laufenden Indikator mit
  verstrichener Zeit.

Der Endpoint prüft dieselbe Keycloak-Berechtigung wie die EchoSOS-Aktenansicht.
Das POC-JSON-Schema bleibt unverändert und enthält keine Impfungen.
Die Ausgabesprache medizinischer Bezeichnungen ist auf der Testseite und
über den Query-Parameter `language` (`de`, `en`, `fr`, `it`; Standard `de`)
wählbar. Bei Patientenauswahl lädt ein Sprachwechsel das POC-JSON erneut;
EchoSOS-Link-/Dateieingaben müssen erneut erzeugt werden. SNOMED-CT-
Bezeichnungen aus der FHIR-Akte und eindeutig codierte EchoSOS-Auswahlen
werden soweit verfügbar mit der Schweizer Edition in der gewählten Sprache
aufgelöst. Uncodierte Freitexte und nicht verfügbare Übersetzungen bleiben
unverändert; FHIR-Codings und das JSON-Schema bleiben unverändert. Bekannte
textuelle Allergiebezeichnungen wie „Iodine“ und „Hives“ werden zusätzlich
über eine kleine Anzeigeliste abgebildet; ungültige textuelle SNOMED-Codes
werden nicht an den Terminologieserver gesendet.

FHIR-Medikationen werden nur mit `MedicationStatement.status: active`
uebernommen. Beide Wege erzeugen POC-JSON und schreiben weder nach HAPI noch
ueber BridgeLink. Der fruehere klinische Import
`POST /echosos/import` ist seit 2026-12-04 zurueckgebaut (HTTP 410):
EchoSOS liefert keinen stabilen Identifier, ein Import in den klinischen
Server widerspricht dem MPI-Konzept.

Die Auswahl-, FHIR-Lese- und No-write-Regressionspruefungen bestanden; der
POC wurde separat in der Middleware ausgeliefert.

## Tagesstand 2026-10-29

Nach Umstellung auf den Vorschau-Link wurde vom Benutzer ein erfolgreicher
Bildimport mit anschliessender FHIR-Anzeige bestaetigt. Die Desktop-Aufteilung
betraegt ein Drittel Eingabe und zwei Drittel FHIR-Visualisierung; bis 860 Pixel
stehen die Bereiche untereinander.

Die Allergiezusammenfassung zeigt Reaktionen, Verifizierungsstatus, Typ und
Kategorien sowie vorhandene Reaktionsbeschreibung, Schweregrad, Beginn und
Expositionsweg. Fehlende Angaben sind als solche gekennzeichnet.

Neue Patientenangaben erhalten `verificationStatus: unconfirmed` und den
Patienten als `asserter`, auch bei „keine bekannten Allergien“. Vorhandene
Verifizierung und Quellenangaben werden beim Wiederimport erhalten, nicht
pauschal ueberschrieben. Diese Felder werden beim klinischen Altbestandsabgleich
nicht zur Unterscheidung ansonsten identischer EchoSOS-Allergien verwendet.

Alle vier aktiven EchoSOS-Allergieeintraege wurden auf Benutzerwunsch logisch
geloescht; null verbleibende Treffer und HTTP 410 wurden verifiziert.
Die Historie und andere Ressourcen blieben erhalten. Noch kein erneuter
Import nach dieser Loeschung; neue Eintraege sollen `unconfirmed` tragen.

Validierung: 14 Clienttests, 40 Python-Tests und Browserpruefung mit
synthetischen Daten erfolgreich. Stand deployt.

## Endpunkte und bestaetigter Status

Der externe BridgeLink-Aufruf ist:

```text
POST https://api.omnilink.ch/v1/echosos/resolve
```

Korrektur am 2026-10-21: Der in Bruno verwendete Pfad endet auf `/resolve`.
Der zuvor dokumentierte Pfad mit dem Suffix `RequestResponse` liefert
`Unknown endpoint` und darf nicht fuer den Import verwendet werden.

Dieser Aufruf wurde am 2026-10-21 erfolgreich getestet: HTTP `200 OK`,
`Content-Type: application/json;charset=utf-8`, Laufzeit ca. `2176 ms`.
Die Antwort ist ein FHIR-Bundle mit `resourceType: Bundle` und
`type: transaction-response`. Der beobachtete Patient-Eintrag enthaelt
`response.status: 200 OK`, eine Location im Format
`Patient/{id}/_history/{version}`, `etag`, `lastModified` und ein
`OperationOutcome` mit informativem Issue.

Davon zu unterscheiden ist die direkte Middleware-Route:

```text
POST https://middleware.local.omnilink.ch/echosos/qr
```

Sie liefert nur das FHIR-Bundle mit `type: transaction` zurueck und schreibt
nicht selbst nach HAPI. Der externe Pfad `/v1/echosos/resolve`
wird von BridgeLink bereitgestellt, nicht von FastAPI.
Die direkte Route gleicht den Patienteneintrag vorab mit HAPI MDM ab: Bei
einem sicheren Treffer entfaellt der Patienteneintrag und die klinischen
Referenzen zeigen auf die Golden Resource. Ein moeglicher Treffer wird mit
HTTP `409` zur manuellen Pruefung gestoppt; ohne Treffer bleibt der Patient
im Transaction-Bundle.

Der Browserclient `echosos-fhir-test.html` verwendet den Same-Origin-Proxy
`POST /echosos/import`, der den festen BridgeLink-Endpunkt aufruft. Er sendet
keinen zusaetzlichen FHIR-POST, prueft die Eintragsstatus und Fehler-Issues
der Transaction-Antwort und liest die Patient-ID aus `response.location`.
Patientensuche und Aktenansicht laufen ueber die Same-Origin-Middleware-Route
`/echosos/fhir/Patient/...`. Die Middleware leitet ausschliesslich
Patienten-Lesezugriffe an den konfigurierten FHIR-Server weiter. Für die
Aktenansicht fasst `GET /echosos/fhir/Patient/{id}/$mdm-everything` den Golden
Patient und die `$everything`-Ergebnisse seiner bestätigten `MATCH`-Quellen
zusammen. Mögliche Treffer werden nicht geladen. Dieselbe Ressourcen-ID wird
nur einmal angezeigt; vorhandene Referenzen und der Import bleiben unverändert.
Der Endpunkt prüft die EchoSOS-Keycloak-Berechtigung. Beide Proxy-Routen
uebertragen das Keycloak-Bearer-Token; damit
entfallen Browser-CORS-Abhaengigkeiten fuer Import und FHIR-Abfrage.

Der Import fordert ausdruecklich `Accept: application/json` an. Die Ansicht
erscheint erst nach dem anschliessenden `$everything`-Aufruf. Eine ungueltige
Importantwort startet keine Patientenabfrage und bestaetigt keinen
Speichererfolg. Die Fehlermeldung nennt nur das Antwortformat
(`resourceType`, `type`, Anzahl der Eintraege), nicht den Patienteninhalt.

Vor jedem Import sendet der Browser den Kamera-Link oder die Bild-/PKPass-Datei
an `POST /echosos/preview`. Dateien werden dabei als binaerer Body mit ihrem
Content-Type uebertragen, nicht als Multipart-Upload. Die Middleware dekodiert
den QR-Inhalt ohne FHIR-Schreibzugriff und liefert ihn als `source_url` zurueck.
Nach erfolgreicher Vorschau sendet der Browser den Link mit der JSON-Aktion
`review` an `POST /echosos/import`. BridgeLink erhaelt somit auch bei Dateieingaben keine
Bild- oder PKPass-Bytes. Bei fehlgeschlagener Vorschau oder ungueltigem Link
wird kein Import gestartet; die Middleware validiert den Link erneut.
BridgeLink ruft `/echosos/qr` zur MDM-Vorpruefung auf. Ein `409` mit
`code: patient_review_required` öffnet den Dialog. Quell- und Golden-Treffer
mit bestätigtem MDM-Link werden als ein Vorschlag angezeigt. Nach unabhängiger
Identitätsprüfung sendet **Zuordnung bestätigen** die JSON-Aktion `confirm`
mit `reviewId`, `patientId`, `sourceUrl` und `identityVerified: true` an denselben
Importpfad. **Abbrechen** sendet keinen Schreibauftrag.

Die `reviewId` gilt fünf Minuten, ist an Nutzer, Client und Scan gebunden
und kann einmal verwendet werden. Die Vorschläge werden vor dem Import erneut
geprüft. Ein Neustart verwirft offene Zuordnungen; der Browser muss dann neu
scannen. Die Prüfung ist für die einzelne Middleware-Instanz ausgelegt.
Die `ECHOSOS_KEYCLOAK_*`-Einstellungen müssen der bestehenden
BridgeLink-Importberechtigung entsprechen; es gibt keine neue Rolle.
Ein `OperationOutcome` wird auch bei HTTP 200 als nicht bestaetigter Import
behandelt; die Issue-Details werden angezeigt und `$everything` nicht gestartet.

### Wiederholte Allergie-/Problemlisten-Imports und Autorenanzeige

Allergie-Identifier basieren auf Patientenname, Geburtsdatum, Allergen und
Reaktion, nicht auf dem gesamten QR-Link oder der Auswahlposition. Ein
wiederholter Import aktualisiert die vorhandene Ressource. Fuer alte
URL-basierte Identifier werden ausschliesslich klinisch identische,
EchoSOS-markierte Allergien desselben Patienten abgeglichen; bestehende
Identifier bleiben erhalten. Bereits gespeicherte Dubletten werden nicht
automatisch geloescht oder in der Anzeige verborgen. Unterschiedliche
Reaktionen und andere Datenquellen werden nicht zusammengefuehrt.

Dasselbe Verfahren gilt fuer die Problemliste (`Condition`): Identifier
basieren auf Patientenname, Geburtsdatum und Problem, nicht auf dem QR-Link
oder der Auswahlposition. Klinisch identische alte EchoSOS-Probleme werden
aktualisiert, ihre bisherigen Identifier bleiben erhalten. Abweichende
Patienten, klinische Angaben und andere Quellen werden nicht zusammengefuehrt.
Auch vorhandene Problem-Dubletten werden nur nach ausdruecklicher Freigabe
bereinigt, nicht automatisch entfernt oder in der Anzeige verborgen.

Die Autorenanzeige loest Referenzen aus dem geladenen Bundle zum Namen auf
(einschliesslich Patient, Practitioner und Organization). Nur wenn weder
Anzeigename noch passende Ressource vorhanden ist, bleibt die Referenz sichtbar.

Auch Blutgruppen-Observations und Organspende-Consents verwenden stabile
patienten- und inhaltsbasierte Identifier. Der klinische Altbestandsabgleich
beruecksichtigt ausschliesslich die jeweilige EchoSOS-Quelle und denselben
Patienten. Bei EchoSOS-Blutgruppen (LOINC 882-1) sind die automatisch erzeugten
Importzeitpunkte kein Unterscheidungsmerkmal; beim Wiederimport bleiben
urspruengliches Datum und Identifier erhalten. Unterschiedliche Blutgruppen
und Einwilligungsentscheidungen werden nicht zusammengefuehrt.
Patientenkontakte werden im bestehenden Patienteneintrag abgeglichen, nicht
als neue Ressourcen pro Import angelegt. Medikamente und Freitext werden
derzeit nicht als eigenstaendige klinische Ressourcen aus EchoSOS erzeugt.

## Browser-Anmeldung: noch offen

Der Client ist deployt und verwendet Keycloak Authorization Code mit PKCE
`S256`, Client-ID `app-omnilink-cardtest`. Der kompakte Bereich
„Input auswählen“ zeigt die Anmeldeschaltflaeche und den tatsaechlichen
Tokenstatus.

Am 2026-10-21 scheitert der Live-Login noch mit
`Invalid parameter: redirect_uri`. Die EchoSOS-Ruecksprungadresse muss im
Realm `omnilink` fuer diesen Client als **Valid redirect URI** freigegeben
sein; die gespeicherte Konfiguration wurde nicht verifiziert. Der erfolgreiche
API-Aufruf oben ist getrennt davon zu betrachten. Browserpruefungen mit
simulierten Antworten bestaetigen den Clientablauf, nicht den Live-Login.
Konfigurationsschritte und genaue URI:
[TEST-CLIENT.md](TEST-CLIENT.md#offener-keycloak-login-stand-2026-10-21).

## Ablauf

1. Der Client ruft `POST /echosos/import` auf. Die Middleware leitet den
  authentifizierten Request an den externen BridgeLink-Endpunkt weiter;
  BridgeLink sendet EchoSOS-QR, Bild oder PKPass an die interne Route
  `POST /echosos/qr`.
2. Die Middleware dekodiert die QR-Daten und sucht den Patienten in HAPI anhand
  von Vorname, Nachname und Geburtsdatum. Mehrere Treffer werden abgewiesen.
3. Die Middleware erstellt ein FHIR-Transaction-Bundle mit Patient, Kontakten,
  Blutgruppe, Allergien, Vorgeschichte und gegebenenfalls Consent.
4. Die Middleware gibt das Bundle an BridgeLink zurück; sie schreibt die
  Ressourcen nicht selbst nach HAPI.
5. BridgeLink sendet das Bundle an HAPI und gibt dessen Transaction-Antwort
  (`type: transaction-response`) an den Client zurueck. Die einzelnen
  `entry[].response.status` und gegebenenfalls `OperationOutcome`-Issues
  muessen zusaetzlich zum HTTP-Status geprueft werden.
6. Der Browser ruft `$everything` nach erfolgreichem Write ueber den
  Same-Origin-Proxy `/echosos/fhir/Patient/{id}/$everything` ab. Die Middleware
  leitet den authentifizierten Lesezugriff an `FHIR_BASE` weiter.

Der QR-Import und die manuelle Patientensuche verwenden damit denselben
FHIR-Gesamtdatenbestand.

### Vollstaendige Patientenansicht

Vor dem Import zeigt „QR-Code erkannt“ alle vom gemeinsamen EchoSOS-Decoder
ausgelesenen Angaben: Name, Geburtsdatum, Blutgruppe, bis zu drei Kontakte,
Allergien mit Reaktionen, Medikamente, Vorgeschichte, Organspendeangaben und
Sonstiges. Fehlende Angaben werden als solche bezeichnet. Alle originalen
QR-Fragmentparameter sind zusaetzlich aufklappbar, auch unbekannte Codes.
Kamera-URLs und Bild-/PKPass-Dateien verwenden dafuer
`POST /echosos/preview` mit Bearer-Header und rohem Body. Dieser Endpunkt
dekodiert ausschliesslich lokal; er schreibt nichts und ruft weder BridgeLink
noch FHIR auf. Die Vorschau bestaetigt keinen Speichererfolg.

`Patient/{id}/$everything?_count=500` liest alle vom FHIR-Server gelieferten
Ressourcen, unabhaengig von EchoSOS oder einer anderen Datenquelle.
`_count=500` ist die Seitengroesse, kein Gesamtlimit. Die Middleware folgt
`next`-Links ausschliesslich auf dem konfigurierten FHIR-Server und fasst die
Seiten zusammen. Ungueltige, zyklische oder fehlgeschlagene Folgeseiten
werden als Fehler angezeigt, nicht als vollstaendige Abfrage ausgegeben.

Die fachliche Zusammenfassung zeigt auch weitere Beobachtungen und
Begegnungen. Zusaetzliche Ressourcentypen wie Composition, CareTeam,
RelatedPerson, Practitioner, Organization oder Consent erhalten eigene
Tabellen. Unter „Alle Ressourcen und Felder“ sind alle gelieferten Felder
strukturiert aufklappbar und zusaetzlich als FHIR-JSON einsehbar. Inhalte
werden als Text dargestellt, nicht als ungeprueftes FHIR-Narrative-HTML
ausgefuehrt. Die Ressourcenanzahl bleibt neben der klinischen Uebersicht
sichtbar.

Die geladene Patient-ID bleibt ausdruecklich sichtbar. Impfungen stehen am
Anfang der fachlichen Zusammenfassung mit Anzahl, Datum, Impfstoff, Charge,
Durchfuehrenden und Status. Liefert `$everything` keine Immunization, nennt
die Ansicht dies explizit mit der Patient-ID. Daten eines anderen Patienten
werden weder hinzugeladen noch automatisch zusammengefuehrt.

## Deployment und Routenpruefung

Der aktuelle interne Middleware-Endpoint ist `POST /echosos/qr`, nicht
`/echosos/qr/import`. Extern gilt der oben dokumentierte BridgeLink-Endpunkt.
Das Docker-Image enthaelt eine Kopie des Quellcodes; Aenderungen werden nicht
automatisch in einen laufenden Container uebernommen. Nach einer Aktualisierung
im Projektverzeichnis neu bauen und den Dienst neu erstellen:

```bash
docker compose up -d --build middleware
```

Ein POST ohne Nutzdaten prueft die Route, ohne Patientendaten zu verarbeiten:

```bash
curl -i -X POST https://middleware.local.omnilink.ch/echosos/qr
```

Erwartet wird HTTP `400` mit
`{"detail":"No file provided (PKPass, PDF or QR code image)"}`.
HTTP `404` mit `{"detail":"Not Found"}` bedeutet dagegen, dass die erreichte
Instanz die Route nicht kennt. In diesem Fall auch direkt gegen
`http://127.0.0.1:8000/echosos/qr` pruefen, um Deployment und Proxy-Routing
zu unterscheiden.

## QR-Daten

Die Fragmentparameter des QR enthalten unter anderem:

- `n1`/`p1` bis `n3`/`p3`: bis zu drei Notfallkontakte
- `b`: Index der Blutgruppe, einschliesslich `Unbekannt`
- `a` und `r`: Allergie- und Reaktionsindizes; Reaktionen werden positionsweise
  den ausgewählten Allergien zugeordnet
- `d`: Indizes der medizinischen Vorgeschichte
- `m`: Medikamentenauswahlen
- `o` und `s`: Organspendeangaben ausserhalb bzw. im Schweizer Register
- `i`: sonstiger Freitext

Die Auswahlindizes werden entsprechend der öffentlich ausgelieferten
EchoSOS-Auswahllisten interpretiert. Der QR wird lokal dekodiert; für die
Auswahlwerte ist kein Abruf der persönlichen QR-URL erforderlich. Für
Patienten- und Identifier-Abgleiche führt die Middleware lesende Suchen in HAPI
aus; alle Writes erfolgen durch BridgeLink.

## Persistierte FHIR-Ressourcen

- `Patient`: Name, Geburtsdatum und bis zu drei Kontakte mit Beziehung `ECON`
- `Observation`: Blutgruppe mit LOINC `882-1`; der Patient ist Performer
- `AllergyIntolerance`: pro Allergie ein Eintrag, SNOMED-Codierung und optionale
  Reaktionsmanifestation; der Patient ist Recorder
- `Condition`: pro Vorgeschichtsauswahl ein Eintrag; der Patient ist Asserter
- `Consent`: bei expliziter Organspende-Zustimmung oder -Ablehnung; der Patient
  ist Patient und Performer

„Keine bekannten Allergien“ wird als SNOMED-CT `716186003` codiert. Die
Sammelauswahlen „Nierenversagen/Dialyse“ und
„Herzschrittmacher/Defibrillator“ werden ohne eindeutige Unterauswahl als
Quelltext gespeichert, damit keine der möglichen Diagnosen unbegründet
behauptet wird. Für nicht eindeutig spezifizierte Allergieauswahlen bleibt der
Originalbegriff erhalten.

Eine explizite Organspende-Zustimmung wird als `Consent.provision.type = permit`,
eine explizite Ablehnung als `deny` gespeichert. Verwendet werden Scope `adr`
und LOINC `42348-3` (`Advance directives`). Ein Schweizer Registereintrag
(`s=0`) gilt als Zustimmung. Ein fehlender Eintrag (`s=1`) ist keine Ablehnung;
„Keine Angabe“ und fehlende Werte erzeugen keinen Consent. Der QR enthält kein
Erklärungsdatum, daher wird keines ergänzt.

Medikamentenauswahlen und „Sonstiges“ werden derzeit zwar aus dem QR dekodiert,
aber noch nicht als eigene FHIR-Ressourcen persistiert.

## Kontaktmodell

Persönliche Kontakte werden doppelt nutzbar modelliert:

- `Patient.contact` ermöglicht die direkte Darstellung am Patienten.
- `RelatedPerson` ist die referenzierbare FHIR-Ressource der Kontaktperson.
- `Patient.contact.relationship` enthält fachliche Beziehungen.
- `ECON` kennzeichnet den Notfallkontakt.
- `HUSB` kennzeichnet den Ehemann.
- Sonstige Kontakte können mit einer passenden Beziehung wie `SPS` und der
  Kategorie `other` gespeichert werden.

Der Hausarzt wird nicht als persönlicher Kontakt gespeichert. Er wird als
`CareTeam.participant` mit Rolle `PCP` und einer Referenz auf `Practitioner`
modelliert. Bei CDA-Reimports bleiben vorhandene PCP-Teilnehmer erhalten,
wenn der neue CDA-Abschnitt keinen PCP enthält.

## Klinische Darstellung

Die fachliche Zusammenfassung zeigt:

- Vitalzeichen aus `Observation.category = vital-signs`
- Labor aus `Observation.category = laboratory`
- Sozialanamnese aus `Observation.category = social-history`
- Medikationen mit Dosierung, Autor, Status und Code
- Probleme, Allergien und Immunisierungen

Unklassifizierte Beobachtungen und `Encounter`-Ressourcen werden im
Notfallüberblick ausgeblendet. Technische Ressourcendetails werden nicht
angezeigt. Patient und fachliche Zusammenfassung sind standardmässig geöffnet.

## Blutgruppe

EchoSOS speichert die kombinierte Blutgruppe mit:

- LOINC `882-1`, `ABO and Rh group [Type] in Blood`
- `valueCodeableConcept`, zum Beispiel `A+` oder `0+`
- Kategorie `laboratory`

Wenn nur Einzelwerte vorhanden sind, werden ABO mit LOINC `883-9` und Rh mit
LOINC `10331-7` in der Anzeige kombiniert.

## Schwangerschaft

Der aktuelle Schwangerschaftsstatus wird als Observation gespeichert:

- LOINC `82810-3`, `Pregnancy status`
- SNOMED CT `77386006`, `Pregnant`
- Kategorie `social-history`

Eine aktive SNOMED-Condition `127364007` (`Primigravida`) kann zusätzlich in
der Problemliste geführt werden.

## Terminologie

LOINC- und SNOMED-Codings werden, soweit vom TX-Dienst unterstützt, gegen
`https://tx.fhir.ch/r4` geprüft. Schweizer Pharmacodes werden mit dem
NamingSystem `https://emediplan.ch/fhir/NamingSystem/pharmacode` gespeichert.
Sie bleiben zusätzlich als Medikamententext erhalten, werden aber nicht als
LOINC- oder SNOMED-Codes gegen TX validiert.

## Beispielabfrage

```bash
curl -H "Accept: application/fhir+json" \
  "https://fhir.local.omnilink.ch/fhir/Patient/{id}/%24everything?_count=500"
```

Die Antwort enthält Patient, `RelatedPerson`, `CareTeam`, `Practitioner`,
`Observation`, `Condition`, `MedicationStatement` und weitere verknüpfte
Ressourcen, sofern sie für den Patienten gespeichert sind.

Die lokalen EchoSOS-Identifier verwenden
`https://fhir.omnilink.ch/fhir/NamingSystem/...`. Bedingte Upserts suchen
zusätzlich anhand des Identifier-Werts, damit bereits gespeicherte Ressourcen
mit dem früheren Identifier-System beim Reimport wiedergefunden werden.
