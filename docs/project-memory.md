# BridgeLink - Project Memory

Stand: 2026-12-09

## Verwendung

Dieses Dokument ist ein chronologisches Arbeitsprotokoll und keine
verbindliche Beschreibung des aktuellen Laufzeitstands. Für aktuelle
Architektur und Datenflüsse siehe [Architektur](architecture.md), für
API-Verträge [ENDPOINTS](ENDPOINTS.md) und für MDM-Verhalten
[HAPI MDM](hapi-mdm.md). Ältere Einträge nur heranziehen, wenn sie für die
konkrete Aufgabe relevant sind; Betriebsangaben vor einer Änderung anhand der
aktuellen Konfiguration oder Tests prüfen.

## 2026-12-09: MPI-Quellenlabel und mehrsprachiges POC-Logobject

- Die MPI-Suchergebnisanzeige unterscheidet einen im Datensatz vorhandenen
  Epic-CEID-Identifier (`Epic_CEID`) vom späteren Epic-Abrufstatus; das Label
  allein bestätigt keine klinische Datenverfügbarkeit.
- Die Inhaltsbreite der zwölf HTML-Seiten wurde auf maximal 1800 px erweitert;
  vorhandene mobile Breakpoints bleiben erhalten.
- Der POC lädt nach Patientenauswahl automatisch und zeigt während MPI- und
  Aktenabfrage einen unbestimmten Fortschritt mit verstrichener Zeit. Der
  Erzeugen-Button bleibt für EchoSOS-Link-/Dateieingaben erhalten.
- `POST /v1/echosos/notfall-logobject` nimmt `Accept-Language` entgegen
  (`de` Standard, `en`, `fr`, `it`); `?language=` bleibt aus
  Kompatibilitätsgründen und gewinnt vor dem Header, ein ungültiger Query-Wert
  ergibt HTTP 400, ein unbekannter Header fällt auf `de`. Dispatcher reicht
  Header und Query weiter (Route mit `forwardQuery`); Middleware neu gebaut,
  Dispatcher in BridgeLink neu importiert.
- Medizinische Bezeichnungen werden soweit verfügbar in Deutsch (Standard),
  Englisch, Französisch oder Italienisch über die Schweizer SNOMED-Edition
  aufgelöst; bekannte Allergie-Texte haben eine kleine Anzeigeliste, unbekannte
  Freitexte bleiben erhalten. Schema und FHIR-Codes bleiben unverändert.
- Middleware-Image neu gebaut und gestartet. Validierung: 77 EchoSOS-, 14 MDM-
  und 12 Terminologie-Python-Tests sowie vier JavaScript-Clienttests
  erfolgreich; MDM-Tests mit deaktivierter Epic-Konfiguration, Browserprüfung
  mit synthetischen Daten. Ein synthetischer SNOMED-Code wurde in allen vier
  Sprachen am konfigurierten Terminologieserver geprüft.

## 2026-12-07: Epic-CEID-Rotation entdeckt, FHIR-ID als Direktschlüssel, MPI-Datenabgleich

Ausgangspunkt: MPI-Suche fand Linda Ross (Golden 1238), aber die
Epic-Föderation meldete „nicht bekannt" — Verdacht „Epic-Token wird
nicht gelöst". Befund: **Token war in Ordnung**, die Sandbox fand
Linda nur nicht über die im MPI hinterlegte CEID.

1. **Root Cause — die Epic-Sandbox rotiert CEIDs** (`…688884.100`):
   Am 07.12. waren **alle** im MPI gespeicherten CEIDs veraltet
   (Theodore `FHRLKWL8GC2VVFS` → `FHR4M4692FCQ3HQ`, Camila
   `FHRCRG935DXX5JK` → `FHR435S1R6VZCWT`, …). Stabil sind die
   EPI/MRN-Systeme `…737384.0`, `…698084`, `…737384.14`.
2. **Fix 1 — Identifier-Fallback** (56e8827): `EPIC_FALLBACK_SYSTEMS`
   ergänzt die `query_systems` der Epic-Quelle; nach einem CEID-Miss
   probiert `_find_source_patient` die stabilen EPI/MRN-Identifier.
3. **Fix 2 — Epic-FHIR-ID als Direktschlüssel** (ed53da8): Epic
   liefert die eigene FHIR-ID als regulären Identifier
   (`http://open.epic.com/FHIR/StructureDefinition/patient-fhir-id`).
   Im MPI-Quellrecord hinterlegt nutzt `_find_source_patient` sie als
   `direct_id_system` für einen `Patient/{id}`-Read (1 Epic-Call statt
   bis zu 5 Suchen); bei 404 greift der Suchweg. 2 neue Unit-Tests.
4. **Datenabgleich aller 8 Epic-Quellrecords** (1225, 1227, 1229–1232,
   1237, 1239): CEIDs aktualisiert, FHIR-IDs nachgetragen (alle v2);
   Auflösung für alle verifiziert. `Patient/1223` (JOOS-ENGMAN) blieb
   unangetastet — dessen `.521`-CEID stammt aus der CDA-Welt.

Caveats:
- Die Blockliste von `feed_mdm_demographics` filtert FHIR-IDs beim
  Füttern aus Epic heraus — ein erneuter Demografie-Feed könnte die
  manuell nachgetragenen `patient-fhir-id`-Identifier wieder
  verlieren (dann greift der EPI/MRN-Fallback; ggf. Blockliste für
  `patient-fhir-id` öffnen).
- Bruno-Beispiele nicht mit CEIDs bauen (docs/mdm-bruno.md
  aktualisiert, Beispiel nutzt jetzt `…737384.0|E4007`).

Commits (origin + post synchron): 56e8827, ed53da8 (+ Doku).

## 2026-12-04: Notfall-Usecase föderiert, MPI-only-Suchen, POST-only-API über BridgeLink

### Ergebnis des Tages

Der EchoSOS-Notfall-Usecase läuft jetzt durchgängig nach dem Zielbild
„MPI klärt Identität, Quellsysteme liefern klinische Daten" und ist von
aussen per Bruno über `POST https://api.omnilink.ch/v1/echosos/notfall-logobject`
nutzbar — **eine Route, die Middleware erkennt die Eingabe am Body**
(analog CDA Raw/File). Alle fünf Eingabeformen live verifiziert:
JSON-Kriterien (`family/given/birthdate` → Theodore inkl.
Epic-Allergien), `identifier`/`identifierSystem+identifierValue`,
`sourceUrl`, EchoSOS-Link als `text/plain` sowie QR-PNG als
File/Binary **und** Multipart (122 ms warm).

1. **Föderierte Notfallakte:** `federated_external_resources`
   (mdm_federation_service) + `_extend_chart_with_federation` (main.py)
   hängen VACD-/Epic-Ressourcen an die interne Akte; Quellenstatus im
   Antwort-Header `X-MDM-Sources`.
2. **Alle Patientensuchen MPI-only:** POC-Suche und QR-Pfad laufen über
   `federated_patient_search` + `find_clinical_by_identity`; MPI-only-
   Identitäten (z. B. Epic-Patienten) über den `goldenId`-Pfad wählbar;
   Review-Flow (409) bei Mehrdeutigkeit, QR-only-Fallback ohne Treffer.
3. **EchoSOS-Schreibimport zurückgebaut:** `/echosos/import` und
   `/echosos/qr` antworten HTTP 410 mit OperationOutcome. Begründung:
   EchoSOS liefert keinen stabilen Identifier → kein deterministischer
   Upsert → Dubletten by design; widerspricht dem MPI-Konzept.
4. **GET-Variante wieder entfernt, bewusst POST-only** (Encoding-Fallen
   mit `source_url` in Query-Strings); Query-Parameter am POST werden
   ignoriert, leerer Body mit Query-Params liefert jetzt eine
   wegweisende 400-Meldung Richtung JSON-Body.

### Dispatcher-/Gateway-Fixes (teuer erarbeitet, siehe auch deploy/README Nachträge 10–12)

- **Import ≠ Deploy:** Nach Channel-Import lief die alte Revision
  weiter (502-Forensik über Dashboard und Derby-WAL) — immer explizit
  deployen.
- `connectorMap('responseStatusLine')` ist beim HTTP-Sender immer
  null → Statusprüfung auf `responseStatusCode` umgestellt (behebt
  auch 272 Altfehler bei `10 Epic JWKS`).
- **PKIX/SSLHandshake:** BridgeLink-JVM-cacerts kennen die
  omnilink-Root-CA nicht; keytool-Import lebt nur im Container-Layer
  (Recreate!). Interne Route umgeht TLS per
  `baseUrl: http://python-middleware:8000` (olRouteApply erweitert).
- **Multipart/Binär:** Listener-`binaryMimeTypes` um `multipart/.*`
  ergänzt, `requestContentType` war verwaist (Velocity-Literal im
  Header) und wird jetzt aus dem Request gesetzt. Mirth liefert binär
  erfasste Bodies als **zeilenumgebrochenes Base64** —
  `b64decode(validate=True)` braucht vorher einen Whitespace-Strip.
- Middleware-Toleranzkette in `extract_echosos_url`: Base64-Umschlag →
  Multipart-Part → ggf. nochmal Base64 → PKPass/Link/PIL-QR.
- `.env`: `ECHOSOS_KEYCLOAK_ALLOWED_CLIENTS=app-omnilink-cardtest,api-mwo01`
  (sonst 403 „client not permitted"; Bruno-Client `api-mwo01`).

### Offene Punkte

- Epic-Latenz ~15–18 s bei grossen Akten (optionaler `sources`-Filter
  angedacht); DocumentReference-Seite weiterhin bei 200 gekappt.
- Keycloak-Redirect-URI für `mdm-review.html` fehlt noch.
- Aufräumkandidat: toter Code `_patient_search` in echosos_service
  samt Unit-Tests; BridgeLink-Route auf `/echosos/qr` (antwortet 410).
- cacerts-Import im BridgeLink-Image/Entrypoint verankern
  (deploy/README Nachtrag 10).

Commits (origin + post synchron): 52f080c, 5474b35, 2978a39, 453f1d1,
92f86ca, 1d181a5, 5351d18, b37b8ce, 85bb09c, a4b9b4f, 72fd851, 7d604c4,
60e75ed, 1353af5, 0aad502, 0b01b4d, 1896cf4.

## 2026-12-03 (Nachmittag): Epic-Live-Anbindung, Föderations-UI und VACD-Producer-Pfad

### Wiedereinstieg nach Tagesabschluss

1. **Keycloak-Redirect-URI für die Review-Seite nachtragen:**
   `https://middleware.local.omnilink.ch/mdm-review.html` fehlt noch
   im Client `app-omnilink-cardtest` (die Suchseite ist eingetragen
   und funktioniert; Login-Maske erscheint korrekt).
2. **Move-Nachträge (Zips bei Linuxfabrik) sind auf 9 angewachsen** —
   siehe `deploy/README.md`: neu Epic-Backend-OAuth2 (Client-ID +
   privater Schlüssel), ch-vacd-6.0.0-IG im klinischen HAPI und die
   Keycloak-Redirect-URIs der beiden MDM-Seiten. Massgeblich bleibt
   der Repo-Stand, nicht der Zip-Inhalt.
3. **DocumentReference-Paginierung** (Epic kappt bei 200/Seite,
   Camila/Theodore betroffen) und die **40 beratenden
   Validierungs-Warnungen** des VACD-Konverts (ValueSet-Hinweise) bei
   Gelegenheit durchgehen.
4. **POC-Konsumweg:** Für das Zurücklesen sieht der SwissHDS-POC ein
   Vaccination **Record** Document über BFF vor (anderes Profil als
   unser Administration-Dokument); unser föderierter Reader nutzt
   aktuell den offenen Searchset-Alias — bei Bedarf zweiten Pfad
   vorsehen.
5. Weiterhin offen: JeMPI-Ausmusterung, Caddyfile-Ansible-Frage,
   10-CDA-EPIC-Profile-Prüfung (siehe Vormittags-Abschnitt).

### Tagesprotokoll

- **Keycloak-UI vereinheitlicht:** Beide MDM-Seiten nutzen das
  kompakte test-client-Muster (versteckte Client-ID, ein Button
  „Mit Keycloak anmelden"); Redirect-URI der Suchseite im Client
  eingetragen und Login-Flow bis zur Maske verifiziert.
- **Föderations-Testseite ausgebaut** (`mdm-patient-search.html`):
  fachliche Ansicht wie auf der Duplikat-Seite (Übersichts-Kacheln,
  Tabellen je Kategorie mit Quelle-Spalte), EchoSOS-Suchmuster
  (Suchkriterium-Dropdown, Identifier-System-Auswahl, EPR-SPID
  entfernt), inhaltsgleiche Zeilen über Quellen zusammengeführt
  (Quelle „A + B", Mitternacht-UTC ≡ Datum), Fortschrittsbalken mit
  echten Prozenten (Abruf je Quelle, Teilfehler degradieren zum
  Fehler-Chip), Identifier-Spalte der Patient-Tabelle entfernt.
- **Epic Backend-OAuth2 live:** `epic_oauth_service` erzeugt die
  RS256-Client-Assertion (analog Bruno-Preflight, `epic-key-1`),
  tauscht sie gegen gecachte Access-Tokens (60-s-Puffer); privater
  Schlüssel wird read-only gemountet. Live gegen fhir.epic.com
  verifiziert.
- **Epic-Quelle liest `$summary` + registrierte Einzel-APIs**
  (`$everything` existiert bei Epic nicht): IPS-Dokument plus
  Labs/Vitals/Social-History, DiagnosticReport, DocumentReference,
  Procedure, Goal, Device, MedicationStatement — dedupliziert per
  Resource-ID. **Alle sieben Sandbox-Testpatienten** sind als
  MPI-Identitäten gefüttert (27–434 Ressourcen je Patient; Lindas
  FHIR-ID hat ein I/l-Verwechslungsrisiko — über External-ID suchen).
- **intern-Quelle rät nicht mehr:** `_sources_for` prüft per
  `find_clinical_by_identity`, ob wirklich ein klinischer Record
  existiert; MPI-only-Identitäten (Epic-Patienten) zeigen kein
  falsches intern-Häkchen mehr.
- **CVX→CH-VACD-Usecase reaktiviert:** Dem neu aufgebauten klinischen
  HAPI fehlte die ch-vacd-6.0.0-IG (gleiche Kategorie wie der
  iso21090-Nachtrag) → live + Deploy-Quadlet ergänzt; Konvertierung
  von Theodores Epic-Impfungen (CVX 09/141 → SNOMED 871826000/
  346524008) validiert mit 0 Fehlern.
- **Neuer Producer-Pfad `POST /fhir/vacd/send`:** Konvertieren wie
  `/fhir/vacd/convert`, Versand über die bewährte CDA-Send-Pipeline,
  anschliessend Ziel-Patient-ID als `urn:che:epr:ch-vacd:ehr-id` in
  den MPI (Epic-Patienten haben keinen klinischen Record).
  Dubletten-Guard gehärtet für openEHR-Ziele: Mitternacht-UTC ≡
  Datum, route/site nur bei beidseitigen Werten, servergenerierte
  Felder (extension/note/performer/primarySource) ausgenommen —
  Kernfelder (Dosis, Status, Charge, Datum) blocken strikt.
  Live-Rundreise Theodore: Epic → Demo-Server (4 Impfungen),
  Re-Send idempotent, föderierter Abruf zeigt danach VACD + Epic
  zusammengeführt.

## 2026-12-03: Sandbox-Anbindungen, MPI-Zugriffsweg und Ansible-Unterlagen

### Wiedereinstieg nach Tagesabschluss

1. **JeMPI ausmustern** (LAB-VM 10.20.30.214): Web-UI läuft noch auf
   Port 3000, Backend/Gateway antworten 503; der Vhost
   `mpi.local.omnilink.ch` zeigt seit heute auf unseren MPI-Proxy.
   SSH-Zugang ist ungeklärt (`ansibleadmin` per Key abgelehnt, sowohl
   von inf01 als auch vom LAB-Host); Zugangsweg/Benutzer über das
   WSL-Ansible-Inventar klären. Vor dem Abschalten prüfen, ob in JeMPI
   noch dokumentationswürdige manuelle Verknüpfungen liegen.
2. **Caddyfile-Verwaltung klären:** In der persönlichen WSL
   (`~/homelab/ansible`) prüfen, ob das Caddyfile auf inf01
   Ansible-Template ist (`grep -ri 'caddy' ~/homelab/ansible -l`);
   falls ja, den neuen `mpi.local`-Vhost ins Template übernehmen,
   sonst rollt der nächste Lauf ihn zurück. Referenz-Snippet liegt
   versioniert unter `deploy/caddy/`.
3. **Anpassungsliste für die neue Umgebung** steht in
   `deploy/README.md` (Nachträge zum Paketstand bei Linuxfabrik):
   ch-golden-v3, FHIR-MPI-Proxy-Channel, MPI-Vhost, Pipe-Encoding,
   AHV-Grundsatz, kein JeMPI.
4. Die vollständige Prüfung der zehn CDA-EPIC-Profile im klinischen
   Server steht weiterhin aus.

### Tagesprotokoll

- **Epic-Sandbox-Patienten im MDM (`ch-golden-v2`):**
  Identifier-Normalisierung im Demografie-Feed (Trim, Dedupe,
  Blockliste für FHIR-Resource-IDs, MYCHARTLOGIN, WPRINTERNAL,
  PayerMemberId; US-SSN aus Datenminimierung); Epic-CEID in beiden
  Site-Varianten als deterministischer MATCH. Live mit «Theodore
  Mychart» (12 Identifier) verifiziert: 4 identitätsrelevante im MPI,
  CEID-Probe `certain`, Re-Feed idempotent.
- **OpenEHR-VACD-Patienten (`ch-golden-v3`):** AHVN13-Normalisierung
  mit EAN-13-Prüfziffern-Validierung in Feed und Match-Probe
  (prüfziffernfalsche Demodaten-AHVs — eine davon von zwei Personen
  geteilt — werden verworfen statt falsch zusammenzuführen);
  `urn:ietf:rfc:3986`-UUIDs geblockt; VACD-EHR-ID als MATCH-Regel.
  Live mit allen sechs Sandbox-Patienten verifiziert: getrennte
  Goldens für Hugo/Max, JOOS-ENGMAN automatisch am Golden des
  CDA-Patienten. MPI-Bestand je Regelwechsel per Clear+Backfill neu
  aufgebaut.
- **Grundsatz AHVN13 ohne Punkte in allen Schreibpfaden:** CDA-Parser
  normalisiert beim Parsen; `reconcile_mdm_resources` normalisiert
  FHIR-Bundles in-place. Format in der Middleware, Validität im
  MPI-Feed. Begründungs-Mail an den VACD-Betreiber (Roeland) entworfen.
- **Ansible-Aufsetzanleitungen** für Daten-VM und FHIR-/MPI-VM als
  MD+PDF erstellt (`deploy/ansible-*.md/.pdf`) und als fokussiertes
  Zip (`omnilink-ansible-fhir-db-20261203.zip`, Regelstand v3) an
  Linuxfabrik übergeben; zuvor bereits das Gesamtpaket.
- **MDM-Abfrageweg für Bruno:** Doku `docs/mdm-bruno.md`; neuer
  BridgeLink-Channel `FHIR-MPI Proxy` Rev. 2 (Port 9081, nur GET +
  `POST $mdm-match`, sonst 405 mit OperationOutcome — Schutz-Gate
  vollständig verifiziert inkl. Create/Update/Clear); Caddy-Vhost
  `mpi.local.omnilink.ch` auf den Proxy umgestellt (ersetzt JeMPI),
  End-to-End über Bruno bestätigt. Pipe `|` in Querys muss über die
  Proxys als `%7C` encodiert werden.
- **Gateway-Vorfall:** Nach BridgeLink-Neustart (Portfreigabe 9081)
  konnte `api_route_dispatcher` Port 8081 nicht binden — zwei
  Alt-Channels (`API_to_FHIR_MW_CDA_Convert`,
  `Test API_Bruno_to_FHIR_Contabo`) waren auf 8081 konfiguriert und
  gewannen das Deploy-Rennen. Alt-Channels gelöscht, Dispatcher läuft;
  extern verifiziert. `bridgelink/aktuell/` wieder deckungsgleich mit
  Live (Dispatcher Rev. 117, MPI-Proxy Rev. 2, HAPI-Proxy Rev. 34).
- **Tests: 463** (neu: Feed-Normalisierung, AHV-Format, Match-Probe,
  Parser); unverändert nur die sechs bekannten umgebungsbedingten
  Ausnahmen.

## 2026-12-02: MPI-Trennung, Review-UI und erster Produktivdurchlauf

### Wiedereinstieg nach Tagesabschluss

1. Die vollständige Prüfung der zehn CDA-EPIC-CH-Core-Profile im neuen
   klinischen Server steht aus; bisher wurde nur das Patient-Profil und der
   erfolgreiche Echtimport geprüft.
2. `iso21090-codedString|5.3.0-ballot-tc1` liegt nur in der Datenbank und
   muss nach jedem leeren Neuaufbau des klinischen Servers erneut per
   `PUT /fhir/StructureDefinition/iso21090-codedString` aus
   `husky-validator/src/main/resources/definitions/` eingespielt werden.
3. Nach dem BridgeLink-Import von Revision 117 den frischen Export wieder
   nach `bridgelink/aktuell/` legen, damit Repo und Live deckungsgleich
   bleiben.
4. Ein periodischer MPI-Bestandsabgleich ist bewusst nicht eingerichtet;
   bei Bedarf den manuellen Backfill über `/mdm-review.html` nutzen.

### Tagesprotokoll

- **LAB-Neuaufbau als Zweiserver-Architektur** auf ausdrückliche Freigabe:
  `hapi-mpi` (Port 8091, DB `omni_mpi_lab`, MDM `ch-golden-v1`) und
  `hapi-fhir` (Port 8090, DB `omni_fhir_lab`, MDM aus, CH Core 6.0.0/CH Term
  3.3.0), beide `hapiproject/hapi:latest` ohne Projektions-Extension. Alte
  DB `omni_hapi_lab_7f013e430432`, Volume und Container entfernt. MPI-Smoke
  (AHV-MATCH, Golden, `$mdm-match` certain) bestanden.
- **Middleware auf `MDM_BASE` umgestellt** (`http://hapi-mpi:8080/fhir`,
  Fallback `FHIR_BASE`); `/admin/api/overview` prüft jetzt auch `mdm`.
- **Demografie-Feed und Ende des Golden-Rewritings:**
  `feed_mdm_demographics` (konditionaler Upsert über das gesamte
  Identifier-Set) und `resolve_mdm_clinical_match` (MPI-Identität →
  klinischer Datensatz über vereinigte Business-Identifier). Importpfade,
  CDA-Entity-Auflösung und EchoSOS referenzieren nur noch klinische IDs;
  EchoSOS-Lesepfade und Review-Kandidaten ohne MPI-Indirektion. Live-
  Durchstich: zwei Quellen -> ein klinischer Patient, zwei MPI-Sources mit
  `MATCH`-Links.
- **Review-UI und Bestandsabgleich:** `/mdm-review.html` mit
  `GET/POST /mdm/review/links` (POSSIBLE_MATCH listen, per
  `$mdm-update-link` entscheiden) und `POST /mdm/review/backfill`;
  Keycloak-Bearer-Pflicht (`MDM_REVIEW_KEYCLOAK_*`). Live verifiziert:
  provozierter POSSIBLE_MATCH gelistet, bestätigt, danach `MATCH`/`MANUAL`.
- **BridgeLink-Dispatcher:** Import-Datei Revision 117 erstellt
  (Live-Stand 116 plus wiederhergestellte strenge HAPI-Response-Validierung
  `markHapiEmbeddedFailure`) und im Live-System deployt.
- **Erster CDA-EPIC-Echtimport über die neue Architektur:** Erst HTTP 422
  (fehlendes `iso21090-codedString` nach leerem Neuaufbau, kein HAPI-Write),
  nach Wiedereinspielen der Definition erfolgreich: Patient mit AHV- und
  EPIC-Identifier im klinischen Server, MPI automatisch mit Source+Golden
  je Patient/Practitioner/Organization befüllt. **Re-Import idempotent:**
  nur `200 OK`-Updates, null exakte Dubletten über alle Ressourcentypen,
  MPI unverändert.
- **Testsuite: 458 Python-Tests**, ausschliesslich die sechs bekannten
  umgebungsbedingten Fehler (clinical_note_builder, refdata) wie in der
  Baseline. Acht neue Tests für Review/Backfill.
- CloudBeaver: Leserechte für `cb_ict` auf beiden neuen DBs; Verbindung
  muss auf `omni_fhir_lab`/`omni_mpi_lab` zeigen (alte DB `fhir` existiert
  nicht mehr).
- Aufräumen: leere Docker-Mountpoint-Artefakte in `app/` entfernt,
  versehentlich leer committete `app/keycloak-auth.js` aus dem Repo
  entfernt (die ausgelieferte Datei liegt im Repo-Root).

## 2026-12-01: MDM-Recovery und Worker-Status

### Wiedereinstieg nach Tagesabschluss

1. Vor weiteren schreibenden Tests den Sicherungsbestand einschliesslich des
   PostgreSQL-Servers klären und bei Bedarf ein aktuelles, geprüftes Backup
   erstellen. Die vier lokalen Datenbank-Dumps wurden gelöscht.
2. Den externen CDA-Datenweg und die mögliche Terminologieübertragung
   datenschutzrechtlich prüfen; keinen erneuten Import ohne abgesicherten
   und freigegebenen Datenweg ausführen.
3. MDM-Jobs, Receipts und Reader-Generation nach dem CDA-Import lesend prüfen.
   Die bestätigte Source-/Golden-Verknüpfung allein ist keine vollständige
   Recovery- oder Produktionsabnahme.
4. Die lokale CDA-Referenzkorrektur, V004 und den Worker-Fix vor einem
   Deployment gesondert testen und freigeben. Automatische Recovery für
   unaufgelöste Events bleibt offen; der vollständige erweiterte Harness
   wurde noch nicht ausgeführt.

### Tagesprotokoll

- Auf Nutzerfreigabe wurden die ungenutzten MDM-Images
  `test-preflight-20261130`, `0.1.0-snapshot`, `0.1.1-snapshot` und
  `0.1.2-snapshot` sowie das ungenutzte Maven-Testcache-Volume
  `omni-hapi-mdm-test-m2` entfernt. Der Harness erstellt den Cache beim nächsten
  Lauf neu und muss Abhängigkeiten erneut laden. Das laufende HAPI-Image
  `test-cache-reuse-20261130` und das Volume `hapi_fhir_data` blieben
  erhalten; HAPI-Metadaten HTTP 200.
- Auf ausdrückliche Auswahl wurden die vier Datenbank-Dumps im Verzeichnis
  `/var/backups/hapi-fhir/` gelöscht (vor V003, vor Neuprojektion, vor leerem
  Neuaufbau und vor CH Core). Konfigurations- und Protokollsicherungen blieben
  erhalten. Dort gibt es keinen Datenbank-Dump des aktuellen CDA-Importstands;
  Sicherungen an anderen Orten wurden nicht geprüft. HAPI-Metadaten HTTP 200.
- Nach Wiederherstellung der ursprünglichen Middleware-Konfiguration wurde
  CDA-EPIC über den Testclient importiert: `transaction-response` mit 56
  Einträgen, alle Status 201. Die lesende Prüfung ergab einen Source und einen
  Golden Patient mit genau einem bestätigten `MATCH`-Link; alle drei
  Source-Identifier waren im Golden Patient vorhanden. Patientensuche HTTP
  200; Queue, Receipts und Generation wurden nicht unabhängig geprüft.
  Der Import erfolgte über das extern konfigurierte Gateway
  `api.omnilink.ch`, über das CDA-Rohdaten und Bearer-Token geleitet wurden.
  `tx.fhir.ch` war ebenfalls extern konfiguriert; tatsächliche CDA-bezogene
  Lookups sind nicht einzeln nachgewiesen. Datenschutzrechtliche Prüfung ist
  erforderlich. Kein weiterer Import ohne Absicherung des gesamten Wegs.
  Die lokale Referenzkorrektur war nicht deployt, ebenso wenig V004 und der
  Worker-Fix; die lokalen Validierungsergebnisse belegen nicht die konkrete
  Importvalidierung.
- Nach Installation der Profile bestand die vollständige CDA-EPIC-Vorbereitung
  in einem netzwerkbeschränkten separaten Middleware-Prozess: 56 Bundle-Einträge,
  FHIR-Validierung HTTP 200 ohne Fehler, aber 182 Warnungen und 28 Informationen.
  Alle 22 lokalen Terminologie-Lookups lieferten 404 (neun SNOMED, 13 LOINC);
  beide CodeSysteme fehlen in der lokalen Registersuche. Die 109 Warnungen
  wegen nicht passender Bundle-Referenzen entfielen nach einer ausschliesslich
  temporären In-Memory-Umschreibung auf die `fullUrl`-Werte: erneute
  Validierung HTTP 200 mit 73 Warnungen und 28 Informationen. Die
  Referenzkorrektur wurde danach lokal implementiert und mit demselben
  Ergebnis erneut geprüft, aber noch nicht deployt oder als Transaktion
  getestet. Eine weitere Probe wurde wegen eines nicht klassifizierten
  FHIR-Validierungsfehlers mit 422 blockiert; zwölf spätere unabhängige Proben
  bestanden wieder. Die Ursache ist offen. Die separate Terminologieprüfung
  meldete reproduzierbar `issues`: 13 LOINC- und neun SNOMED-Lookups waren
  nicht verfügbar. Im bestehenden Modus `report` ist dies keine Importsperre;
  die abschliessende FHIR-Medikationsvalidierung bleibt verpflichtend.
  Das lokale `app/terminology` enthält nur kleine Mappings: Beim Vergleich
  der CDA-Quellcodierungen waren 17 von 40 LOINC- und zwei von 16
  SNOMED-Codes enthalten. Das ersetzt keine CodeSysteme oder Validierung.
  `tx.fhir.ch` ist extern; zwei öffentliche synthetische LOINC-/SNOMED-Lookups
  funktionierten, ohne CDA-Daten zu übertragen. CDA-bezogene Anfragen an den
  externen Dienst waren für den isolierten Test nicht freigegeben.
  Die Terminologie ist weiterhin nicht vollständig geprüft. Die aktive lokale
  BridgeLink-Import-Route beantwortete einen synthetischen Preflight mit 204,
  eine unbekannte Route mit 404 und einen unauthentifizierten Import mit 401.
  Channel-Revision und Fehlerverhalten sind dadurch nicht vollständig
  verifiziert. Middleware-Konfiguration und -Netzwerke blieben unverändert,
  der externe Gateway war für reale Daten nicht freigegeben und bis zu diesem
  Zeitpunkt erfolgte kein Import; HAPI meldete weiterhin null Patienten.
- Ein temporär isolierter LAB-Pfad wurde danach mit dem angemeldeten
  Testclient erprobt: ungültiges synthetisches CDA wurde mit HTTP 400
  abgewiesen, Patientenzahl blieb null. Die ursprüngliche Konfiguration wurde
  wiederhergestellt und der Relay entfernt. Diese Probe enthielt keinen
  gültigen Import; der spätere Import ist oben dokumentiert.
- Auf Nutzerfreigabe wurde nur der Husky-Validator neu gestartet, um seinen
  zuvor mit rund 1,57 GiB belegten Swap freizugeben. Danach waren rund 429 MiB
  von 2 GiB Swap belegt; Husky-Health, eine synthetische CDA-Quellprüfung und
  die erwartete Ablehnung eines synthetischen VACD-Dokuments funktionierten.
  HAPI-Patientenleseantwort HTTP 200, weiterhin null Patients. `swapoff`
  und Datenlöschungen wurden nicht durchgeführt. Dies löst nicht die offenen
  HAPI-ValueSet-Vorberechnungen.
- CH Core `6.0.0` und CH Term `3.3.0` sind im leeren Test-HAPI über Compose
  installiert. CH Core verlangt laut Paketmanifest CH Term `3.3.x`; die frühere
  Git-Konfiguration verwendete `3.4.0`. Die zuvor fehlende Definition
  `iso21090-codedString|5.3.0-ballot-tc1` wurde zusätzlich als FHIR-Ressource
  installiert. Sie muss bei einem erneuten leeren Neuaufbau separat
  bereitgestellt werden. Vorherige Datenbank und Compose-Konfiguration waren
  root-geschützt gesichert; der Datenbank-Dump wurde später wie oben
  dokumentiert gelöscht. Ein isolierter Restore mit V003 bestand die
  Paketinstallation und synthetische FHIR-Validierung. Live: zehn benötigte
  CDA-Profile vorhanden, `READY`, Generation `0/0`, keine offenen Jobs oder
  unaufgelösten Events, null Patienten. Der CDA-Import war zu diesem Zeitpunkt
  noch offen.
  Bei der Paketinstallation scheiterten 46 ValueSet-Vorberechnungsjobs; 90
  Terminologieeinträge melden `EXPANSION_IN_PROGRESS`, einer
  `FAILED_TO_EXPAND`. Dies ist keine MDM-Queue-Störung; die Terminologie-
  Wiederherstellung ist noch offen. Ein isolierter `$invalidate-expansion`-
  Versuch erreichte keinen abschliessenden Erfolgsstatus; live wurde er nicht
  wiederholt. Im Test war zudem ein SNOMED-CodeSystem nicht vorhanden.
- Vor dem später oben dokumentierten Import wurde CDA-EPIC nach dem leeren
  Neuaufbau zunächst nicht importiert. Die
  lokale Vorbereitung erzeugte 56 Transaktionseinträge und zehn deklarierte
  CH-Core-Profile. Der vollständige `/cda/prepare`-Code wurde in einem separaten
  Middleware-Prozess mit ausschliesslich lokalem HAPI-Netzwerkzugriff und
  lokalem statt externem Terminologieziel vor der Profilinstallation geprüft:
  HTTP 422 wegen eines fehlenden Profils; `Bundle/$validate` wurde deshalb
  nicht erreicht. Diese Offline-Konfiguration ist keine vollständige Prüfung
  des regulären externen Terminologiepfads.
- Alle zehn Profile sind im gesicherten CH-Core-Paket 6.0.0 und als aktive
  Definitionen im isoliert wiederhergestellten Backup vorhanden. Das Paket
  enthält auch Beispiel-Patients und weitere Instanzen; ein pauschaler Import
  könnte dem leeren Neuaufbau widersprechen. Stattdessen wurden die
  oben genannten technischen Pakete selektiv installiert.
- Die lokale CDA-Basis-XSD meldete fünf Strukturfehler an SDTC-Erweiterungen;
  dies belegt für sich keinen Verstoss gegen C-CDA. Die Vollprüfung meldet
  ausserdem fehlende passende Schematron-Regeln. Die Quellvalidierung ist
  im bestehenden CDA-Importweg beratend und keine automatische Importsperre.
  CDA-Profilkonformität und der MDM-End-to-End-Import waren zu diesem
  Zeitpunkt nicht nachgewiesen.
- Der Test-HAPI wurde mit dem bisherigen Image und V001–V003 auf einer neuen
  leeren Datenbank neu aufgebaut. Der leere Bootstrap und ein synthetischer
  MDM-Workflow bestanden isoliert; live `READY`, Generation `0/0`, ein
  quittierter Bootstrap-Job, null Patients und drei HAPI-Subscriptions. Die
  bisherige Datenbank mit 1.000 aktiven FHIR-Ressourcen wurde nach Freigabe
  und Prüfung entfernt; andere Datenbanken blieben erhalten.
- Vor dem Wechsel wurde ein root-geschützter Datenbank-Dump isoliert
  wiederhergestellt und geprüft. Der Dump mit den alten Testdaten wurde später
  wie oben dokumentiert gelöscht; die alte Konfiguration allein reicht für
  ein Rollback nicht. Der neue Testdeploy
  enthält weder den lokalen Worker-Fix noch V004 und ist keine Produktions-
  oder Rocky-/Podman-/Ansible-Abnahme.
- Für den knappen LAB-Speicher wurde HAPI auf 768 MiB Java-Heap und
  1.536 MiB Container-RAM ohne zusätzlichen Container-Swap begrenzt. Eine
  isolierte Probe mit einer wiederhergestellten Testdatenbank und dem engeren
  1.280-MiB-Limit bestand Patient-Read/-Write und MDM-Projektion. Danach
  meldete das laufende HAPI `READY` bei `52/52`; die ehemalige Compose-Datei
  bleibt root-geschützt gesichert. Dies ist kein Lasttest. Host-Swap wurde
  wegen begrenzter RAM-Reserve nicht deaktiviert.
- Nach root-geschütztem Backup und isolierter Restore-Prüfung wurde die
  Patient-Identifier-Projektion im Test-HAPI einmalig angestossen. Event 289
  wurde mit zwei geprüften Goldens und null Updates quittiert; ein separater
  Abgleich der beiden aktiven Golden-/Quellpaare bestätigte die Identifier.
  Abschliessend `READY`, Generation `52/52`, 289 Jobs/Receipts, keine offenen
  Jobs oder unaufgelösten Events. Dies ist weder eine Neuprojektion aller
  klinischen Ressourcen noch eine Recovery für unaufgelöste Events.
- Der freigegebene ungenutzte Docker-Build-Cache wurde bereinigt (903,6 MB
  laut Docker); Images, Volumes und Datenbankhistorien blieben erhalten.
  Wegen nahezu vollem Swap wurde keine riskante Swap-Deaktivierung durchgeführt.
- Für erschöpfte Jobs wurde ein standardmässig deaktivierter Labor-Prototyp
  V004 erstellt: automatische erneute Einreihung nach Cooldown mit geschütztem
  Retry-Audit, ohne Reader-Freigabe vor Projektion und Receipt. 16 gezielte
  Tests sowie ein isolierter HAPI-Worker-Test bestanden. V004 und die Option
  sind nicht deployt; der erweiterte Gesamtharness bleibt ausstehend.
  Unaufgelöste Ereignisse bleiben gesperrt und benötigen eine eigene sichere
  automatische Auflösung.
- Drei Testpatientenpaare und 76 zugeordnete Ressourcen wurden samt
  FHIR-Historien gezielt entfernt. Drei verbliebene, eindeutig zugeordnete
  MDM-Audit-Zeilen wurden nach separater Freigabe und isolierter Probe
  transaktional entfernt; andere MDM-Links blieben ausserhalb des Eingriffs.
  Abschliessend waren die 82 Ressourcen und Historien nicht mehr abrufbar,
  die betreffenden Links/Audit-Zeilen fehlten und MDM meldete `READY`.
  Backups und technische Projektionsjournale wurden nicht bereinigt.
- Zwei neue synthetische V003-Tests bestätigten, dass unaufgelöste Events und
  erschöpfte Jobs auch nach Ursachenentfernung bzw. erneuter Verbindung
  blockiert bleiben. Mit Reader-Publikations- und Worker-Unit-Tests bestanden
  12 gezielte Tests. Ein sicheres Verfahren zur Freigabe der bestehenden Queue
  fehlt weiterhin; die Diagnose und Eskalation stehen in
  [HAPI MDM](hapi-mdm.md#vorgehen-bei-erschöpfter-oder-unaufgelöster-arbeit).
- Ein `READY`-Worker meldete isoliert fälschlich `CLAIM_OUTCOME_UNKNOWN`.
  Die lokale Korrektur erreichte im isolierten HAPI-Test `IDLE`, verarbeitete
  neue Arbeit und kehrte zu `READY`/`IDLE` zurück. Sie ist nicht deployt; der
  vollständige Harness wurde seitdem nicht erneut ausgeführt.

## Tagesabschluss 2026-11-30: MDM und eMediplan-CDA

- MDM V003 ist in der HAPI-Testumgebung deployt; der isolierte vollständige
  Harness bestand mit 80/80 Tests. Der Live-Recovery-Drill bestätigte den
  Fail-closed-Read bei pending Arbeit und die anschliessende Wiederaufnahme
  durch den Worker. Das ist keine Produktionsfreigabe.
- Vier Identifier-Systemgruppen bleiben fachlich zuzuordnen. Die
  Zuordnungsseite ist browserlokal; ein erfolgreicher Keycloak-Login und die
  Redirect-Freischaltung sind noch nicht bestätigt. Das private Inventar bleibt
  ausserhalb des Repositories.
- Der priorisierte Wiedereinstieg mit read-only Statusprüfung,
  Identifier-Zuordnung, Recovery, Konsistenztests und Rollback-Gate steht in
  [HAPI MDM](hapi-mdm.md#wiedereinstiegsplan-nach-tagesabschluss-2026-11-30).
  Ein Restore über die laufende Testdatenbank ist nicht durchgeführt und
  erfordert eine separate Freigabe.
- Die Werkbank sendet eMediplan-QR/PDF direkt an `/emediplan/epic-cda`;
  die CDA ist die Antwort, kein EPIC-Upload. Referenzen auf Bundle-`fullUrl`
  werden aufgelöst; Messwerte und Risikoangaben erscheinen narrativ. Bekannte
  Medikamenten- und Einnahmeweg-Code-Systeme werden als OID ausgegeben,
  unbekannte Quellcodes bleiben im Text.
- Der isolierte PDF-Endpoint-Test lieferte sechs Medikamente, zwei Messwerte
  und zwei Risikoangaben ohne „Unknown medication“; vier Medikamente hatten
  einen strukturierten Produktcode. 31 Servicetests bestanden. Der getestete
  Middleware-Teststand wurde neu gestartet und der Live-Endpunkt mit
  synthetischen Daten geprüft. Das vorherige Image bleibt lokal unter
  `python-middleware-middleware:pre-epic-cda-20261130` erhalten.
- Offen für eMediplan-CDA: QR-Felder, die bereits im FHIR-Aufbau fehlen
  (unter anderem Planbemerkung, Sprache, Einnahmeweg und Einheit), fachlich
  abgleichen und ergänzen; Ausgabe und strukturierte Weiterverarbeitung gegen
  das gewünschte Zielprofil prüfen. Eine vollständige Übernahme oder
  EPIC-/C-CDA-Profilkonformität ist nicht nachgewiesen.

## Tagesabschluss 2026-11-27: V003-Leserprotokoll

- V003 ergänzt PostgreSQL-Reader-/Writer-Advisory-Locks, eine publizierte
  Generation, HAPI-Suchinvalidierung und eine Legacy-Sperrliste für alte
  Batch2-Exportjobs und Binaries. `READY` wird erst nach vollständigem Drain
  und passender Generation veröffentlicht.
- Der erste Lauf gegen echtes HAPI 8.12 zeigte den tatsächlichen Batch2-Vertrag:
  `bt2_job_instance.id`, `report_vc` (Text) und `report` (PostgreSQL-OID).
  V003 und die Tests lesen beide Report-Speicherformen; Tabellenform und
  Migration wurden an HAPI angepasst.
- Java-Hooks in
  [PatientProjectionReadInterceptor](../hapi-mdm-extension/src/main/java/ch/omnilink/fhir/mdm/extension/PatientProjectionReadInterceptor.java)
  und
  [ProjectionReadinessGate](../hapi-mdm-extension/src/main/java/ch/omnilink/fhir/mdm/extension/ProjectionReadinessGate.java)
  binden HAPI-Leser, Folgepages, Exportgenerationen und Binary-Zugriffe an
  diesen Status. Die Spring-Konfiguration injiziert den HAPI-Jobkoordinator.
  Bedingt vorhandene Conditional-Creates bleiben für Source-Schreibvorgänge
  möglich.
- [ProjectionReadLockFilter](../hapi-mdm-extension/src/main/java/ch/omnilink/fhir/mdm/extension/ProjectionReadLockFilter.java)
  hält für ausgewählte FHIR-HTTP-Leser einen eigenen PostgreSQL-Transaction-
  Advisory-Shared-Lock vom Request-Eingang bis nach der Antwort. Ein echter
  HAPI-Test pausiert einen Patient-Read nach dem Storage-Zugriff, sieht den
  Lock weiter in `pg_locks` und weist nach, dass ein konkurrierender Writer
  warten muss. Der Test belegt den HTTP-Patientpfad, nicht sämtliche internen
  HAPI-Leser oder asynchronen Exportworker.
- [OutboxMigrationIT](../hapi-mdm-extension/src/test/java/ch/omnilink/fhir/mdm/extension/OutboxMigrationIT.java)
  prüft V003-Generation, Lock-Warteverhalten, Suchinvalidierung,
  Legacy-Exportzuordnung aus Text- und OID-Reports sowie Veröffentlichung.
  [PatientProjectionReaderV003IT](../hapi-mdm-extension/src/test/java/ch/omnilink/fhir/mdm/extension/PatientProjectionReaderV003IT.java)
  führt echte HAPI-HTTP-Leseproben mit V003 und `READY` aus. Der Harness wurde
  auf einen `mvn clean`-Paketbau umgestellt, damit keine kopierten `target/`-
  Klassen veraltete Änderungen verdecken.
- Vollständiger Lauf von
  `bash hapi-mdm-extension/src/test/run-outbox-integration.sh`: **77 Tests,
  0 Fehler, 0 Skips**. Darin enthalten sind 17 Migrationstests, 11 HAPI-HTTP-
  Tests, 11 Identifier-Policy-, 3 Reconciler- und 9 Worker-Unit-Tests,
  21 Projektor-/Recovery-/Merge-Integrationstests, vier V003-`READY`-HTTP-Tests
  und ein automatisches Worker-Crash-Recovery-Szenario. Nur synthetische Daten,
  privates Docker-Netz, keine Hostports; Container, Netzwerk und Buildvolumes
  wurden bereinigt.
- Ein erster vollständiger Wiederholungslauf hatte einen intermittierenden
  Merge-Testfehler (erwartet zwei bestätigte Quelllinks, beobachtet wurde
  einer); danach scheiterte auch der abschliessende Drain. Ein zweiter
  vollständiger Lauf bestand mit 77/77. Das ist kein verlässlich behobener
  Merge-Race-Nachweis; die Merge-Parallelitätsprobe bleibt ein offener Gate.
- Die V003-HTTP-Tests decken Patient-Read, Count/Empty Search, History,
  Folgepages, Ablehnung alter Export-/Binary-URLs und einen erfolgreichen
  Bulk-Export mit Polling und Binary-Inhaltsdownload ab; HAPIs echtes
  Bulk-Export-Reportformat wurde dabei bestätigt. Der zusätzliche Lock-Test
  zeigt, dass der HTTP-Patient-Read einen konkurrierenden Writer bis zum
  Requestende blockiert. Offen bleiben Generationwechsel während eines
  asynchronen Exports und weitere interne HAPI-Leser-/Writer-Rennen.
- **Kein V003 wurde auf dem Labor installiert.** Kein Labor-Backup,
  Compose-Umbau oder Deployment wurde ausgeführt; keine Leserfreigabe.
  Deployment bleibt gesperrt, bis die genannten Akzeptanztests sowie
  Backup-/Restore-/Rollback- und Betriebsproben abgeschlossen sind.

### Montag, 2026-11-30: Restplan und Zeitschätzung

Ziel ist der kontrollierte Deploy in die HAPI-Testumgebung mit anschliessender
Abnahme, nicht eine Produktionsfreigabe. Realistische Grobschätzung ab Montag:
**3–5 fokussierte Arbeitstage** bis zu diesem Deploy, sofern die offenen
Proben keine neuen Fehler aufdecken. Ein passendes Wartungs-/Restore-Fenster
kann die Kalenderzeit verlängern; dies ist keine feste Zusage.

1. **Vor dem Testdeploy:** ein aktuelles Datenbank-Backup samt erfolgreichem
   Restore-Weg und Rollback durch Backup-Restore nachweisen; Ziel,
   Wartungsfenster, Migrations-/Queue-Status und Writer-Stopp bestätigen.
2. Danach V003 kontrolliert auf der HAPI-Testumgebung deployen.
3. **Erledigt für EchoSOS und BridgeLink:** eingebettete
   `OperationOutcome`s und unvollständige Suchantworten fail-closed behandeln;
   BridgeLink meldet unklare Commit-Antworten als HTTP 502 ohne Retry-Zusage.
   PMLC und `fhir_mdm_service` wurden auf bestehende Einzelantwort-/
   Pagination-Validierung geprüft.
4. **Erledigt:** positive Suchcache-Wiederverwendung und Invalidierung alter
   Folgeseiten nach Generationswechsel im Test-HAPI geprüft. Weitere HAPI-
   Leser-/Writer-Rennen und Generationenkonsistenz zusammengesetzter
   Middleware-Abfragen abnehmen.
5. Merge-Parallelität, harten Abbruch und History-Rewrite testen; Alt-
   Identifier inventarisieren/klassifizieren und Operator-Recovery festlegen.
6. Ergebnisse dokumentieren und erst danach über jede weitergehende
   Freigabe entscheiden. Testdeploy ist keine Produktionsfreigabe.

### Fortschritt 2026-11-30: Veraltete Leser nach Generationwechsel

- Die echte HAPI-8.12-Probe erstellt einen Bulk-Export, pollt bis zum Erfolg
  und lädt dessen Binary herunter. Danach simuliert sie einen transaktionalen
  Patient-Capture ohne Änderung des FHIR-Payloads, leert die Projektion bis
  `READY` mit neuer Generation und
  prüft, dass der alte Export-Poll, die alte Binary-URL und eine zuvor
  ausgestellte Such-Folgeseite jeweils HTTP 410 liefern.
- Der vollständige Lauf von
  `bash hapi-mdm-extension/src/test/run-outbox-integration.sh` bestand erneut
  mit **78 Tests, 0 Fehlern, 0 Skips**. Verwendet wurden nur synthetische Daten
  in isoliertem PostgreSQL/HAPI; die Testcontainer und -netze wurden entfernt.
- Eine zusätzliche Probe pausiert einen laufenden Export an der
  Ressourceneinbeziehung und löst parallel einen synthetischen Capture aus.
  Der Writer wartet auf die Lesergrenze oder der Capture wird während der
  Pause sichtbar; nach dem Drain wird der alte Export-Poll mit HTTP 410
  abgewiesen.
- Das deckt einen kontrollierten Exportpfad ab. Positive
  Suchcache-Wiederverwendung, weitere interne HAPI-Leser und
  Leser-/Writer-Rennen bleiben offen; kein Labor-Deploy oder `READY` dort.

### Fortschritt 2026-11-30: EchoSOS- und BridgeLink-Antwortgrenze

- EchoSOS-Suchantworten werden als vollständige `searchset`-Bundles validiert.
  Eingebettete `OperationOutcome`s, fehlerhafte Entries und nicht geladene
  Folgeseiten führen zum Abbruch statt zu einer Teilantwort oder
  Schreibvorbereitung. Dasselbe gilt für `$everything`-Charts.
- BridgeLink prüft HAPI-`transaction-response` und `batch-response` bei
  äußerem HTTP 2xx. Fehlgeschlagene Status oder OperationOutcomes einzelner
  Einträge werden als HTTP 502 mit unbekanntem Commit-Status gemeldet; kein
  automatischer Retry wird suggeriert.
- PMLC validiert Such-Bundles, Outcome-Einträge und Pagination bereits
  fail-closed. `fhir_mdm_service` validiert MDM-`Bundle`-/`Parameters`-
  Antworten, Einträge und unvollständige Linkseiten.
- Regressionstestlauf: 89 Python-Tests (EchoSOS, PMLC,
  `fhir_mdm_service`) und 26 BridgeLink-Tests bestanden.
  Ein gemeinsamer Snapshot-/Generationsbezug über mehrere Middleware-
  HTTP-Aufrufe ist weiterhin nicht belegt.

### Testdeploy-Vorprüfung 2026-11-30

- HAPI auf `001-l-hlt01` antwortet auf Metadaten mit HTTP 200; der laufende
  Container verwendet weiterhin das Standard-HAPI-Image. Das Extension-Image
  mit gepinnter HAPI-Basis wurde separat gebaut und noch nicht gestartet.
- HAPI verwendet eine externe PostgreSQL-Datenbank. Auf dem HAPI-Host wurde
  kein Datenbank-Backup oder Restore-Nachweis gefunden; der Stand auf dem
  Datenbankserver ist nicht verifiziert. Keine Migration und kein
  Container-Austausch ausgeführt.
- Vor dem Testdeploy Backup/Restore, Backup-Rollback, Queue-/Migrationsstatus
  und Wartungsfenster bestätigen. Danach ist die Testumgebung das Ziel für
  die offenen Engineering-Abnahmeproben.

### Backup- und Migrationsgate 2026-11-30

- HAPI wurde im bestätigten Wartungsfenster gestoppt. Danach meldete die
  externe PostgreSQL-Datenbank keine weiteren Clients. Vor der Aktivierung
  waren Compose und Laufzeitkonfiguration unverändert.
- Geschützter Dump:
  `/var/backups/hapi-fhir/fhir-before-v003-20261130.dump` (21,930,104 Bytes,
  Modus `0600`, SHA-256
  `30852dd07f2c198718dd3f40b3ef5355d09cd9f0e9aa705981c44a85562045b5`).
  Der Dump wurde in einer isolierten, netzwerklosen PostgreSQL-16.15-Instanz
  erfolgreich wiederhergestellt: 60 öffentliche Tabellen, 78 MB. Kein
  Restore über die aktuelle Testdatenbank ausgeführt. Der Dump wurde später
  bei der oben dokumentierten Bereinigung gelöscht.
- V001 und V002 wurden im Schema `public` jeweils transaktional installiert.
  V001 erzeugte einen pending Bootstrap-Job; es gibt keine unresolved Events
  oder Receipts. V002 meldet `BLOCKED_PROJECTION_PENDING`. Der Worker ist
  zu diesem Zwischenstand noch nicht gestartet; V003 ist nicht installiert.
- Vor V003 sind gemäss
  [Extension-Betriebshinweisen](../hapi-mdm-extension/README.md#reader-publication-v003-test-deployment-only)
  weiterhin offene Cache-/Leser-/Writer-, Merge-, Inventar-, Recovery- und
  Rollback-Proben zu erledigen. Die danach getroffene Test-only-Entscheidung
  und Anwendung von V003 ist im folgenden Abschnitt dokumentiert.

### Testdeploy und Smoke-Abnahme 2026-11-30

- Nach der Test-only-Entscheidung wurden im Compose zusätzlich die
  Extension-Bean-Pakete und der Reader-Interceptor registriert; Projektion und
  Worker sind explizit aktiviert. Ein erster Start ohne diese HAPI-
  Registrierungen wurde korrigiert, bevor V003 angewendet wurde.
- Originale Runtime-Dateien liegen root-geschützt unter
  `/var/backups/hapi-fhir/compose-before-mdm-20261130.yml` und
  `/var/backups/hapi-fhir/application-before-mdm-20261130.yaml`.
- Worker-Drain: 13 Events, 13 Receipts, keine unresolved oder
  unacknowledged Jobs. HAPI wurde für V003 gestoppt; bei null weiteren
  DB-Clients wurde V003 transaktional angewendet.
- Danach meldete die Datenbank `READY`, Generation `0/0`. HAPI läuft mit
  `hapi-mdm-projection:test-preflight-20261130`; Metadata und leere
  Patient-Suche mit `_summary=count&_count=0` antworteten mit HTTP 200.
  Das ist ein Smoke-Test, keine vollständige Leser-/Merge-/Recovery- oder
  Rollback-Abnahme.
- Die offene Cache-/Leser-/Writer-, Merge-, Inventar-, Recovery- und
  Rollback-Abnahme wird ausschliesslich in der HAPI-Testumgebung fortgesetzt.
  Das ist keine Produktionsfreigabe. Ein Restore über die aktuelle
  Testdatenbank wurde nicht ausgeführt.

### Cache-Reuse-Abnahme und Testimage 2026-11-30

- HAPI 8.12 dokumentiert für `STORAGE_PRECHECK_FOR_CACHED_SEARCH`
  ausdrücklich: `false` verhindert jeden Cache-Check. Der Patient-Hook gab
  nach `requireReady()` fälschlich `false` zurück. Er gibt jetzt `true`
  zurück; die READY-Prüfung, V003-Generationsinvalidierung und
  Reader-/Writer-Locks bleiben unverändert.
- Der gezielte isolierte Test
  `PatientProjectionReaderV003IT#readyPatientReadsCountHistoryAndFollowupPagesRemainAvailable`
  bestand; die Projektionseinrichtung mit
  `PatientIdentifierProjectorIT#realProjectionHasTheSameTransactionAsAckAndReplaysWithoutWriting`
  bestand ebenfalls. Ein Wiederholungslauf des vollständigen Harness wurde
  unter Host-Speicherdruck mit Exit 137 während `PatientIdentifierProjectorIT`
  beendet, bevor die Reader-Suite begann. Danach bestand
  `PatientIdentifierProjectorIT` isoliert mit begrenztem Speicher: 23 Tests,
  null Fehler, null Skips, darunter Merge-Rollback-, Commit-/Response-Verlust-
  und Recovery-Fälle sowie eine History-Rewrite-Probe. Der erste konsolidierte
  Versuch startete die Reader-Suite nach dem V003-HAPI-Start mit
  `BLOCKED_PROJECTION_PENDING`; der Harness drainierte diese Startup-Arbeit
  noch nicht.
- Eine serverseitige Barriere synchronisiert zwei gleichzeitige Merge-Requests
  auf dasselbe Golden. Die isolierte Probe bestand erneut (1/1); beide
  Quell-Redirects, MATCH-Links und projizierten Kennungen wurden bestätigt.
  Zusätzlich erfasste eine isolierte Probe die SQL-Änderung einer historischen
  Patient-Version als Metadaten-Event und projizierte den unveränderten
  aktuellen Zustand ohne Payload. Weitere Merge-/History-Rewrite-Topologien
  und Abbruch während eines Merges bleiben offen.
- Der Harness drainiert nach dem V003-HAPI-Start nun explizit per Claim/Apply
  bis `READY` und bricht bei anderen Blockiergründen ab. Der anschliessende
  vollständige Lauf bestand **80 Tests, null Fehler, null Skips** (51 Basis-,
  23 Projektor-, fünf Reader- und ein automatischer Worker-Test). PostgreSQL-
  Neustart und harter Worker-Abbruch mit anschliessender Recovery waren darin
  ebenfalls erfolgreich. Der Test-HAPI wurde wieder gestartet; Metadata und
  Patient-Count antworteten mit HTTP 200.
- Die Testumgebung läuft nun mit
  `hapi-mdm-projection:test-cache-reuse-20261130`. Vor dem Compose-Wechsel
  wurde `/var/backups/hapi-fhir/compose-before-cache-reuse-20261130.yml`
  root-geschützt gesichert; das vorherige Image-Tag wurde später bei der oben
  dokumentierten Bereinigung entfernt und ist lokal kein Rollback-Ziel mehr.
- Liveprobe mit zwei synthetischen Patient-Ressourcen: identische Suche
  lieferte dieselbe Fortsetzungs-URL; die Folgeseite antwortete zunächst
  HTTP 200. Nach synthetischem Update und Generationswechsel wurde die alte
  Fortsetzungsseite mit HTTP 410 abgewiesen. Beide synthetischen Ressourcen
  wurden gelöscht und der geschützte Patient-Count bestätigte danach wieder
  `READY`. Keine FHIR-Inhalte wurden ausgegeben.
- Cache-Wiederverwendung ist damit für diesen HAPI-8.12-Pfad abgenommen.
  Weitere HAPI-Leser-/Writer-Rennen, breitere Merge-/History-Rewrite-Topologien,
  Identifier-Inventar, Operator-Recovery und Rollback-Restore in die laufende
  Testdatenbank bleiben offen; keine Produktionsfreigabe.

### Read-only Inventar der Testdatenbank 2026-11-30

- Um 11:40 UTC bestätigte eine read-only SQL-Transaktion `READY`, Generation
  `34/34`, 177 Patient-Events und 177 quittierte Jobs. Es gab keine
  unaufgelösten Events, offenen/erschöpften Jobs oder Legacy-Exportjobs.
- Aggregiert gezählt: 24 aktive Patienten, 12 aktive Golden-Patienten mit
  bestätigtem Link und 14 bestätigte `mpi_link`-Zeilen. Die Datenbank war
  92,650,519 Bytes gross; `hfj_res_ver` 44,417,024 Bytes,
  `hfj_resource` 811,008 Bytes, `mpi_link` 122,880 Bytes,
  `omni_projection_event` 114,688 Bytes und `omni_projection_job`
  98,304 Bytes.
- Eine ergänzende Tokenindex-Aggregation ergab 24 Identifier-Zeilen bei 15
  von 24 aktiven Patienten: vier passen zur AHVN13-Matchregel; EPIC- und
  LUKS-MDM-Matchregeln hatten je null Treffer. Von den übrigen 20 Zeilen
  wurden zwei dem EPIC-CDA-Quellsystem (auch für den `LUKS_TEST`-Technikmarker
  verwendet) und zwei dem lokalen VACD-Zielkennungssystem zugeordnet. Die
  übrigen 16 Zeilen verteilen sich auf vier in Regeln, Code oder Fixtures
  nicht gefundene Systeme (zehn Zeilen in einem System, je zwei in drei
  weiteren); fehlende Systeme/Werte: null. Keine FHIR-Ressourceninhalte,
  Identifierwerte oder System-URIs wurden ausgegeben. Die Zuordnung der vier
  Systeme bleibt offen. Beide Aufnahmen waren read-only und veränderten die
  Datenbank nicht.
- Identifier-System-/Alt-Identifier-Klassifikation und Anzahl
  unklassifizierter Identifier bleiben offen. Worker-Crash-Recovery wurde im
  isolierten synthetischen Harness geprüft. Zum Zeitpunkt dieser Aufnahme war
  der Live-Operator-Recovery-Drill noch offen. Es bleibt bei Test-only; kein
  Restore in die laufende Datenbank und keine Produktionsfreigabe.

### Kontrollierter Operator-Recovery-Drill 2026-11-30

- Der Worker wurde über eine temporäre Compose-Überschreibung deaktiviert;
  HAPI wurde neu gestartet. Eine getestete No-op-Änderung (`res_ver=res_ver`)
  an einer bestehenden aktiven Patient-Metadatenzeile erzeugte ein pending
  Outbox-Event. V003 meldete `BLOCKED_PROJECTION_PENDING`; der Patient-Read
  antwortete fail-closed mit HTTP 503.
- Danach wurde die unveränderte Compose-Konfiguration mit aktiviertem Worker
  wiederhergestellt. Der Job wurde quittiert; V003 meldete `READY`, Generation
  `35/35`, mit `178/178` quittierten Events/Jobs. Die aktive Patient-Anzahl
  blieb bei 24 und der Patient-Read lieferte HTTP 200. Keine FHIR-Ressource
  wurde angelegt/gelöscht; das Receipt meldete 0 Golden-Updates bei 12
  geprüften Goldens. Damit wurde kein FHIR-Payload geändert. Das
  unveränderliche Event/Receipt bleibt im Journal. Die temporäre
  Compose-Überschreibung wurde entfernt.
- Geprüft ist nur die Wiederaufnahme pending Arbeit nach Worker-Stopp. Die
  manuelle Behandlung erschöpfter/unaufgelöster Jobs und der
  Datenbank-Crash-/Restore bleiben offen; letzterer wurde separat im
  synthetischen Harness, nicht live, geprüft. Kein Restore in die laufende
  Testdatenbank und keine Produktionsfreigabe.

### Manuelle Identifier-Zuordnung 2026-11-30

- Eine aktuelle read-only Aggregation bestätigte erneut vier nicht
  zugeordnete Systemgruppen mit insgesamt 16 Identifier-Zeilen. Das
  vollständige Inventar liegt ausserhalb des Repositories; ein einzelnes
  System wurde später vom Nutzer in der Unterhaltung genannt.
- `/oid-assignment.html` stellt die browserlokale Zuordnung bereit und nutzt
  denselben Keycloak-PKCE-Login wie der EchoSOS-Testclient. Die neue Redirect-
  URI `https://middleware.local.omnilink.ch/oid-assignment.html` muss im
  Keycloak-Client `app-omnilink-cardtest` freigeschaltet sein.
  Nach dem Login kann das Aggregat-JSON lokal geladen sowie Zuordnungen
  erstellt/korrigiert und als JSON oder als Python-Snippet für
  `IDENTIFIER_SYSTEM_TO_NAME` in `app/terminology/oid.py` exportiert werden.
  Ein optionales `name`-Feld im Inventar wird als Bezeichnung vorausgefüllt;
  leer gelassene Namen können manuell ergänzt werden.
  Es gibt keine zentrale Schreib-API und keinen Laufzeit-Schreibzugriff auf
  Python-Dateien; fachliche Klassifikation und Übernahme stehen noch aus.
  Am 2026-11-30 wurde das Middleware-Image neu gebaut und der Container ohne
  Abhängigkeiten neu erstellt. Image-Digest:
  `sha256:1d61548349a3e81b5078bb1423026160aad027bc5952c85a958c2f8760f70db8`;
  das vorherige Image bleibt unter
  `python-middleware-middleware:pre-oid-assignment-20261130` als Rollback-Ziel
  erhalten. `/oid-assignment.html` und `/keycloak-auth.js` antworten mit HTTP
  200. Der Keycloak-Login benötigt weiterhin die Freischaltung der Redirect-
  URI im Client `app-omnilink-cardtest`.

## Tagesabschluss 2026-11-26: MDM-Arbeitsstand und Wiedereinstieg

### Gesicherter Entwicklungsstand

- Separates Modul [hapi-mdm-extension](../hapi-mdm-extension/README.md):
  HAPI 8.12.0, Java 17, gepinntes Docker-Testimage und PostgreSQL 16.
  Es wird nicht automatisch mit dem Python-Middleware-Image deployt.
- V001 erfasst Patient-/History-/Tag-/Provenance-/MDM-Link-Änderungen
  transaktional und stellt Bootstrap, persistente Jobs, Lease und Fence bereit.
  V002 koppelt versionierte Golden-Updates, immutable Receipt und exaktes Ack.
  Beide Migrationen unverändert erhalten; keine davon meldet `READY`.
- Separat aktivierbarer Worker mit begrenzten Retries und Receipt-Recovery;
  standardmässig aus. Harter Worker-Abbruch und Wiederanlauf geprüft.
- Policy `protect-manual`: explizit manuelle Golden-Kennungen erhalten,
  Quellkennungen bleiben quellengebunden. Native Merges vereinigen die
  Provenienz gemeinsamer Kennungen; NO_MATCH entfernt nur den gelösten Beitrag.
- Native Duplikat-Link-Löschung mit `REQUIRES_NEW` verursachte einen
  nachgewiesenen Teil-Commit bei Merge-Fehlern. Ein enger Adapter hält diese
  Löschung nur innerhalb des geschützten Patient-Merges in dessen Transaktion.
  Execution-/Commit-Rollback, frischer Retry und verlorene Merge-Antwort geprüft.
- REST-Vorabchecks für Patient-Leser, System-History und Exportstart/-status.
  Source-Schreib-Bundles und bestehende Source-Conditional-Creates funktionieren;
  eingebettete Reads und Conditional-Creates mit vorhandenen Goldens bleiben
  geschützt. Deferred Antwort-Callbacks prüfen den Status in einer Transaktion.
- CDA-Marker nur für neue Source-Patienten aus der freigegebenen LUKS_TEST-
  Kennungsdomäne bei `/cda/prepare`; `/cda/convert`, fremde Quellen und bereits
  zugeordnete Patienten unverändert. Mehrdeutigkeit bleibt HTTP 409.

### Letzte Verifikation am 2026-11-26

- Vollständiger isolierter Harness: **72 Tests, keine Fehler, keine Skips**:
  27 V001-/HTTP-Integration, 23 Unit, 21 Projektor-/Recovery-/Merge-Integration
  und ein automatisches Worker-Szenario.
- Reproduzierbar mit
  `sudo -A bash hapi-mdm-extension/src/test/run-outbox-integration.sh`.
  Ohne Codeänderung muss dieser bereits erfolgreiche Lauf nicht wiederholt
  werden. Der frühere gezielte Python-Lauf bestand mit 35 Tests; er wurde
  beim heutigen Tagesabschluss nicht erneut ausgeführt.
- Nur synthetische Daten, private Docker-Netze und keine Test-Hostports.
  Testcontainer/-netze/-Buildvolumes und temporäre Sourcearchive aufgeräumt;
  lediglich der Maven-Cache `omni-hapi-mdm-test-m2` blieb zunächst bestehen;
  er wurde später wie oben dokumentiert entfernt.
- Laufender Labor-HAPI und dessen Datenbank/Compose blieben unverändert;
  letzter Readiness-Check der Labor-Metadaten lieferte HTTP 200.
  **Kein Deployment, kein Bestandsabgleich im Labor, keine Leserfreigabe.**

### Wiedereinstieg am 2026-11-27

1. Zuerst [HAPI MDM](hapi-mdm.md) und die
   [Modul-Dokumentation](../hapi-mdm-extension/README.md) lesen;
   danach Git-Status und tatsächliche Laufzeitkonfiguration prüfen.
2. Nächster Entwicklungsblock ist die **vollständige konsistente Lesergrenze**.
   Nutzerentscheidung: Paging, Cache, History und Exporte erhalten, keine
   vorübergehende Abschaltung dieser Funktionen. Die vorhandenen Vorabchecks
   beweisen nur fail-closed Verhalten bei gesperrtem Status, keine konsistente
   positive Veröffentlichung. Nicht einfach `READY` einschalten.
3. Echte Paging-/Cache-/Include-/Revinclude-Pfade und historische Versionen
   prüfen; asynchrone Exportgenerierung, vorhandene Exportdateien und direkte
   Binary-Downloads an einen konsistenten Veröffentlichungsstand binden.
   Exportstart/-Polling allein schützen alte Download-URLs nicht.
4. Mehrere Middleware-/BridgeLink-Abfragen müssen ebenfalls eine konsistente
   Sicht behalten. Einstiegspunkte: `fhir_mdm_service.py`, `echosos_service.py`
   und `pmlc_service.py`. Native Batch-/Transaction-Antworten können HTTP 200
   mit einzelnen `503`-OperationOutcomes enthalten; vorherige Writes können
   dabei bereits committen. Nicht nur den äusseren HTTP-Status auswerten.
5. Danach noch Merge-Parallelität, harter Abbruch während eines Merges,
   History-Rewrite, explizite Klassifikation vorhandener Golden-Kennungen,
   Operator-Recovery sowie Last-/Inventarprüfung und echte Restore-/Rollback-
   Probe abschliessen. Erst anschliessend das Labor-Deployment vorbereiten.

Technische Leitplanken: interne MDM-Schreibvorbereitungen nicht durch einen
globalisierten Read-Guard blockieren; Event-IDs sind keine Commit-Reihenfolge
und kein Ack-Wasserstand. Eine einzelne HTTP-weite JPA-Transaktion ist wegen
asynchroner Suchaufgaben kein bereits bewiesener Snapshot-Ansatz. V003 und
ausgewählte HAPI-Leser-/Generationsprüfungen sind im isolierten Harness
implementiert, aber weder als vollständiges Leserprotokoll abgenommen noch im
Labor deployt.

### Ergaenzende HAPI-8.12-Leserpfadbefunde

- `STORAGE_PRECHECK_FOR_CACHED_SEARCH` laeuft vor der Cache-Kandidatenauswahl
  und liefert nur ein globales Boolean, nicht die UUID des Kandidaten.
  `ISearchCacheSvc.findCandidatesForReuse()` liefert danach einen konkreten
`Search`; `STORAGE_PRESEARCH_REGISTERED` sieht die UUID einer neuen Suche.
Der Interceptor umgeht Patient-Cache-Wiederverwendung und die V003-Trigger
invalidieren gespeicherte HAPI-Suchen bei neuen Projektionsevents. Ein
isolierter SQL-Test bestaetigt die Invalidierung und die Generation-/Lock-
Koordination; ein erfolgreicher HAPI-Lauf mit V003, Folgepages und einem
tatsaechlich wiederverwendeten Cache ist noch offen.
- `BulkExportJobParameters` erbt `BaseBatchJobParameters.userData`, womit ein
nicht vom Client vorgegebenes Generationstag serialisierbar ist. Der
Interceptor bindet dort die Reader-Generation; `false` wird nicht als
Abbruchsignal verwendet, sondern ein veralteter Export wirft einen Fehler.
Polling prueft Job-ID und Generation. Diese Hooks kompilieren, aber ein
erfolgreicher HAPI-Export mit Polling, Abbruch und Generationwechsel ist
noch nicht isoliert verifiziert.
- Der Batch-Export setzt vor dem Speichern der Binary-Ressource optional
  `Binary.securityContext.identifier` aus den Exportparametern. Dagegen traegt
  `BulkExportBinaryFileId` selbst nur Binary-ID und Ressourcentyp; die
Basisklasse fuegt keine Job-ID hinzu. V003 archiviert deshalb beim Upgrade
vorhandene Export-Job-IDs und Binary-IDs aus `bt2_job_instance.report`;
ein SQL-Test bestaetigt die Extraktion aus einem synthetischen Report. Das
reale HAPI-8.12-Reportformat sowie Binary-Metadaten-, Inhaltsdownload- und
alte Direkt-URL-Pfade muessen noch mit echten isolierten HAPI-Exporten
bestaetigt werden.
- V003 implementiert advisory Reader-/Writer-Locks, eine Generation,
Suchinvalidierung und `READY` erst nach vollstaendigem Drain. Der isolierte
Migrationstest deckt die SQL-Sperre, Invalidierung, Legacy-Zuordnung und
Veroeffentlichung ab; ein HAPI-HTTP-Lauf mit V003 fehlt weiterhin. Deshalb
weiterhin kein Deployment, keine Produktionsfreigabe und keine
Leserfreigabe am Labor.

Git-Synchronisation erfolgt über `main` zu **origin und post**, ohne Force-Push.
Lokale Backups, nicht freigegebene Bild-/PDF-Dateien und der separate Entwurf
unter `bridgelink/aktuell/` gehören nicht zu diesem MDM-Sicherungsstand.

## Tagesabschluss 2026-11-25: MDM-Identifier-Übernahme in Untersuchung

- Der MDM-bewusste CDA-/VACD-Procedure-Abgleich wurde korrigiert und deployt;
  ein Wiederholungsversand lieferte HTTP 200.
- Eine zusätzliche fail-closed Prüfung der `$mdm-match`-Pagination und ein
  pseudonymer EPIC-Marker für eine spätere technische CDA-Quelle liegen im
  Repository vor, sind aber noch nicht deployt. Der Marker ist nicht an den
  Import oder HAPI angeschlossen.
- Synthetische HAPI-/PostgreSQL-Prototypen untersuchen Outbox, atomaren
  Golden-Update/Ack und gezieltere Capture-/Sperrpfade. Der letzte Ansatz
  wurde unterbrochen; sein vollständiger Testumfang und Leseschutz sind offen.
- Die Identifier-Synchronisierung ist nicht produktionsreif oder deployt.
  Entscheidungen und offene Aufgaben stehen in [HAPI MDM](hapi-mdm.md),
  [Backlog](backlog.md) und [Roadmap](roadmap.md).

## Tagesabschluss 2026-11-25: Mapping-Excels entfernt, VACD-Send MDM-Fix

- Die beiden Mapping-Workbooks wurden aus `app/terminology/data/` (und damit
  aus dem Docker-Image) entfernt. Der Startbestand liegt verifiziert als
  `archive/bundled/` (inkl. Manifest, SHA-256 geprueft) im persistenten
  Volume `emediplan-mapping-data` (`/var/lib/omnilink/emediplan`).
- Laufzeit-Lookups lesen ausschliesslich aus dem persistenten Archiv; bei
  frischen Deployments fuellt der monatliche Refresh das Archiv, Seed-Dateien
  sind optional (`EMEDIPLAN_PHARMACODE_XLSX`/`EMEDIPLAN_PRODUCTNUMBER_XLSX`).
- Der Refresh-Test erzeugt die Seed-Workbooks jetzt selbst, statt die
  Repo-Dateien vorauszusetzen.
- VACD-Send MDM-Fix: `vaccination-demo`-Versand scheiterte mit HTTP 500
  "Ambiguous Procedure import identifier", weil dieselbe Impf-Procedure
  unter Source- (Patient/2104) und Golden-Record (Patient/2610) existierte
  und der Konvertierungspfad von `/cda/vacd/send` den MDM-Abgleich nicht
  nutzte. Neuer wiederverwendbarer Matcher
  `make_mdm_same_patient_matcher()` (fhir_mdm_service) wird jetzt auch in
  `cda_to_fhir_bundle` fuer Section-Ressourcen durchgereicht; `/cda/vacd/send`
  antwortet bei Duplikat-/MDM-Konflikten mit 409 und bei Lookup-Ausfaellen
  mit 502 statt 500.
- Die vom VACD-Ziel vergebene Patient-ID wird nach Find-or-Create best
  effort als `identifier`
  (`https://fhir.omnilink.ch/fhir/NamingSystem/vacd-destination-patient-id`,
  `assigner.display=<ziel>`) am lokalen HAPI-Source-Patienten hinterlegt
  (`_persist_destination_patient_id`); HAPI-MDM selbst verlinkt nur lokale
  Ressourcen und ist fuer externe Ziel-IDs ungeeignet. Bewusst nicht unter
  `urn:che:epr:ch-vacd:ehr-id`: Der raly.ch-Referenzserver verwaltet dieses
  System selbst und speichert dort seine openEHR-EHR-ID (urn:uuid), nicht
  die FHIR-Patient-ID.

## Tagesabschluss 2026-11-19: EchoSOS-POC und CDA-AT-Importkorrekturen

- Separate `/echosos/poc-notfall-logobject`-Testseite mit zwei
  schreibfreien Modi: lokale FHIR-Patientensuche plus `$everything` oder
  EchoSOS-Link/QR/PKPass mit optionaler lesender FHIR-Anreicherung.
  MedicationStatements werden nur bei `status: active` uebernommen; der
  klinische EchoSOS-Import bleibt unveraendert. Testseite deployt;
  EchoSOS-Auswahl-, FHIR-Lese- und No-write-Regressionspruefungen bestanden.

- CDA-Observations mit Zahlenwert, aber ohne CDA-Einheit geben keine
  `null`-Felder fuer Quantity `unit`/`system`/`code` mehr aus. Dieselbe
  Guard-Logik gilt fuer Fallback-, Labor- und Vitalzeichenmapper.
- CH-Core-Patient begrenzt `Patient.contact` auf einen Eintrag und laesst
  dort `telecom` weg; die vollstaendigen Kontakte bleiben als RelatedPerson
  erhalten. Text-only-Geburtsorte werden als `city` statt `Address.text`
  ausgegeben.
- Middleware-Image neu gebaut und gestartet. Health und lokale
  `/cda/convert`-Antwort geprueft: keine null-Quantity-Felder, ein
  `Patient.contact`, Geburtsort nur mit `city`.
- Read-only `/cda/validate`: HTTP 200, null Error/Fatal, 196 Warnungen und
  18 Informationen. 28 CDA-/Mapper-Unittests im Container bestanden.
- Die vom Nutzer bereitgestellte Live-Antwort auf `/v1/cda/import` war ein
  `transaction-response` mit 46 erfolgreichen Eintraegen (45x HTTP 200,
  1x HTTP 201 fuer `PractitionerRole`), ohne Error/Fatal-Issues. Keine
  unabhaengige Folgeabfrage der gespeicherten Ressourcen.
- Ein vorheriger Regex-Timeout auf dem gueltigen
  `ch-core-practitionerrole`-Canonical trat in der erfolgreichen
  Transaktionsantwort nicht mehr auf; Profilangabe blieb erhalten.

## Tagesabschluss 2026-11-18: Automatisierter Refdata-Partner-Refresh

- Neuer Endpunkt `POST /admin/api/refdata/refresh`: laedt das offizielle
  Partner-Zip (`https://api.refdata.ch/partners/1.0/Refdata.Partners.zip`,
  `X-API-Key` aus `REFDATA_API_KEY`), validiert beide XML-Dateien
  (Wohlgeformtheit, ITEM-Anzahl, PTYPE) vor dem Austausch und ersetzt sie
  atomar in `REFDATA_DATA_DIR` (`/var/lib/omnilink/refdata`, neues
  persistentes Volume `refdata-data`). Unveraenderte Exporte werden per
  Groessen-/SHA256-Vergleich erkannt (`updated:false`); Lock gegen
  parallele Refreshes; 503 ohne Key, 502 bei Download-Fehler.
- Heruntergeladene Dateien haben Vorrang vor gebuendelten; der
  SQLite-GLN-Index wird dank mtime-Fingerprint beim naechsten Lookup
  automatisch neu aufgebaut, veraltete Indizes werden entfernt.
- Die Refdata-XMLs (166 MB) wurden aus `app/terminology/data/` und damit
  aus dem Docker-Image entfernt; Produktivdaten kommen seitdem aus dem
  Volume (erster Live-Refresh: 513'581 NAT- und 41'278 JUR-Eintraege in
  ~11 s). API-Key-Subscription "Refdata Public Files" im Developer-Portal,
  Key nur in der nicht versionierten `.env`.
- BridgeLink-Channel `Refdata_Partner_Refresh` angelegt und deployt:
  JavaScript Reader mit Quartz-Cron `0 0 2 ? * *` (Container laeuft auf
  UTC, also 03:00 CET), HTTP Sender auf die Middleware, Response-
  Transformer wirft bei non-200 (alertbarer Message-Error). End-to-end
  verifiziert; Snapshot unter `bridgelink/Refdata_Partner_Refresh.xml`.
- Eigenheit dieser BridgeLink-Version: manuelle REST-Injektionen benoetigen
  `?destinationMetaDataId=1`, sonst bleibt das destinationSet leer; der
  Cron-Betrieb ist nicht betroffen.
- Vier neue Unit-Tests fuer den Refresh (Download/Replace, Unchanged,
  fehlende Zip-Member, falscher PTYPE); Checklisten und Doku aktualisiert.

## Tagesabschluss 2026-11-06: Beratende CH-EMED-Validierung und Mappingfixes

- Neuer advisory Endpunkt `POST /emediplan/validate` (Text/JSON/CHMED16A und
  QR aus PDF/Bild) mit zwei Werkbank-Use-Cases. Die Pruefkopie des
  konvertierten Bundles wird in die CH-EMED-Struktur transformiert
  (contained Medication mit `#`-Referenzen, deterministische
  `urn:uuid`-Identifier, Verschreiber als PractitionerRole) und intern mit
  HAPI gegen deklarierte Profile plus striktes
  `ch-emed-medicationstatement` 6.0.0 geprueft. Realer 6-Medikamente-Plan:
  von 37 auf 0 Fehler. Kein Import, keine Speicherung, keine Blockade.
- Convert-, Prepare- und Importwege liefern bewusst weiterhin die
  CH-Core-Struktur mit eigenstaendigen Medications und
  eMediplan-Identifiern (Basis fuer Upsert/Dedup); die blockierende
  HAPI-Importpruefung bleibt unveraendert scharf und wurde ohne Write
  end-to-end nachgewiesen.
- Echte Mappingfixes aus den Validierungslaeufen: refdata-Practitioner
  erhalten strukturierte `family`/`given`-Namen (ch-pract-1 haette sonst
  Importe blockiert); `dateAsserted` aus Plan-`Dt` mit
  FHIR-dateTime-Guard; `Auth`-GLN als informationSource-Fallback ohne
  `PrscbBy` (gilt auch fuer Convert/Import); GTINs zusaetzlich mit
  CH-EMED-System `urn:oid:2.51.1.1`; generierte Narrative auch im
  Convert-Collection-Bundle.
- Erkenntnisse auf alle Use Cases uebertragen: CDA-Medikationsmapper loest
  eingehende OID-GTINs ueber das Terminologie-Mapping auf und ergaenzt
  GTIN-Zwillingscodings; Dublettenabgleich matcht auch OID-GTIN-Codings;
  refdata-Enrichment setzt keinen text-only-HumanName mehr; EchoSOS-
  Importbundles erhalten Narrative. CDA/VACD/eTOC/UMZH, HL7v2 und PMLC
  waren bereits konform.
- Validierung: 343 Python- und 24 Werkbanktests gruen; mehrfache
  E2E-Pruefungen gegen den internen HAPI (advisory 0 Fehler,
  Importvorbereitung bestanden, dom-6/Slice-Befunde verifiziert beseitigt).
  Bestandsdaten in HAPI werden nicht migriert; Verbesserungen greifen bei
  neuen Importen bzw. Re-Imports per Upsert.
- Middleware mehrfach neu gebaut und deployt, Health jeweils geprueft.
  `main` auf beide Remotes (origin, post) gepusht. Fuer CH-EMED-EPR-konforme
  Ausgaben bleibt der PMLC-Pfad zustaendig.

Details: [ENDPOINTS](ENDPOINTS.md), [Backlog](backlog.md),
[Roadmap](roadmap.md).

## Tagesabschluss 2026-11-05: Husky, Medikation und Importpruefung

- Interner Husky-3.5.0-Dienst fuer CDA-XSD/Schematron sowie gemeinsame
  Offline-PMLC-/VACD-Profilpruefung deployt. CH-VACD/CH Core 6.0.0,
  keine automatische Uebernahme der Husky-Ballotdefaults.
- PMLC-Vorschau liest nur aktive MedicationStatements, speichert nicht und
  prueft den signierten Werkbank-Client vor dem ersten Patientendatenabruf.
  PDF/A, QR und klinische Reconciliation bleiben offen.
- Import- und Ausgabemapping getrennt: Import behaelt Dupletten-Identifier
  und vorhandene Autoren-/Zeitangaben; EPR-Ausgabe normalisiert enthaltene
  Medication, UUID-Identifier, Provenance und PractitionerRole nur in Kopien.
  Replay des gelieferten Quellbestands: 29 Fehler / 9 Warnungen statt 52 / 10;
  fehlende medizinische Pflichtangaben und PDF/A bleiben echte Fehler.
- Verpflichtende Medikationspruefung am finalen Transaction-Bundle deployt:
  CH-Core-/deklarierte Profile, 422 bei error/fatal, 502 bei Pruefausfall.
  Keine automatische Aenderung bestehender HAPI-Daten.
- **Offen: CDA-Gateway-Redeploy.** Lokale OL_ROUTING-/Channel-Dateien
  verwenden `/cda/prepare` und 180 Sekunden Sender-Timeout. Erst
  Import/Save/Redeploy aktiviert diesen Gateweg im laufenden BridgeLink.
  Die lokal bearbeitete Kopie unter `bridgelink/aktuell/` ist kein
  unveraenderter Liveexport und wird nicht zusaetzlich versioniert.
- Impfstoffmapper erzeugt keine kuenstlichen Swissmedic-Codes und leitet
  aus COVID-Markennamen keine konkrete CVX-Formulierung mehr ab.
  Originalcodes bleiben erhalten. Eindeutige Produktzuordnungen bleiben
  fachlich zu belegen; Warnungen werden nicht pauschal unterdrueckt.
- Werkbank unterscheidet explizite Profilangaben, Ressourcenprofil-Kontext
  und angeforderten Prueflauf, ohne kausale Einzelprofilzuordnung zu erfinden.
  Browserdarstellung mit synthetischer Antwort geprueft.
- Validierung: Import-/Ausgabestand mit 109 Python-, 20 Java- und 54 Node-
  Tests geprueft; anschliessende Impfcode-/Profilkontextkorrektur mit
  36 Python-, 21 Java- und 28 Node-Tests. Synthetischer Live-VACD-Test
  0 Fehler / 6 Warnungen; erfundener Code wird weiterhin mit 422 blockiert.
  Die zuletzt geteilte Original-CDA ist damit nicht erneut abgenommen.
- Middleware und Husky neu gebaut, Health erfolgreich. Beim frueheren
  gleichzeitigen Java-Build/Validatorbetrieb trat Host-OOM mit einem
  HAPI-Neustart auf; HAPI danach gesund, keine weiteren Neustarts.
  Husky vor weiteren Java-Builds stoppen; Maven-Heap auf 256 MiB begrenzt.
- Keine klinischen Writes oder externen VACD-Sends fuer diese Tests.
  Backups, persoenliche Testdateien, Refdata-ZIP, lokale PDF-Deliverables
  und unabhaengige Mapping-Excel-Aenderungen bleiben ausserhalb dieses Commits.

Details: [PMLC](ch-emed-epr-pmlc.md),
[VACD](ch-vacd-immunization-administration.md),
[Husky](../husky-validator/README.md),
[Gateway-Redeploy](../bridgelink/BridgeLink.md).

## Tagesabschluss 2026-11-02: Reader und Refdata

- Reader: `erezept-emediplan-reader.html` ist der kanonische Pfad mit Titel
  "eRezept & eMediplan Reader". `/erezept-reader.html` und `/qr-reader.html`
  bleiben Aliase. PDF-/Bildvorschauen, lokale CHMED16A1-Dekodierung und
  Original-JSON-Download bleiben erhalten; FHIR-Konvertierung erfolgt nur
  auf ausdruecklichen Klick ueber `/emediplan/convert`, ohne Import.
- Sichtbarer QR und unsichtbarer `xmp:signedChmed`-Metadaten-Link werden
  getrennt und farblich beschriftet. Beim untersuchten PDF waren die Links
  unterschiedlich; keiner wird dadurch als gueltig bestaetigt.
  Keine eingebettete externe Rezeptseite und kein automatischer Linkaufruf.
- Offizielles Refdata-Partner-ZIP heruntergeladen und Integritaet geprueft;
  NAT/JUR-XML noch nicht importiert. Keine Personendaten oder Downloadkeys
  in die Dokumentation/Git uebernehmen. Offengelegte Keys rotieren.
- Geplant: separate `omnilink_refdata`-Datenbank mit GLN-Index und
  Importer-/Leserrollen auf `postgres.local.omnilink.ch:5433`.
  HAPI-Datenbank `fhir` bleibt unveraendert.
- Benutzer zeigte CloudBeaver unter `https://db-admin.local.omnilink.ch/`
  und eine erfolgreiche rein lesende Rechteabfrage auf `fhir`:
  `rolcreatedb=false`, `rolsuper=false`. Bereitstellung durch einen
  DB-Administrator erforderlich, keine Rechteausweitung der HAPI-Verbindung.
- Nicht umgesetzt: Datenbank-/Rollenerstellung, Refdata-Importer, lokaler
  Lookup oder Ansible-Tasks. Naechster Schritt ist die administrative
  Bereitstellung und danach Datenmodell, Import und Middleware-Anbindung.
- Validierung zum Tagesabschluss: 38 Reader-/EchoSOS-JavaScript-Tests
  erfolgreich, Python-Syntax von `app/main.py` und `git diff --check`
  ohne Fehler.

## Tagesabschluss 2026-10-29: EchoSOS-Import und Darstellung

- Dateieingaben gehen nur noch zur lokalen `/echosos/preview`-Route.
  Anschliessend importiert der Browser den geprueften `source_url`-Link als
  `text/plain; charset=utf-8` ueber BridgeLink, nicht erneut das Bild/PKPass.
  Fehlende oder ungueltige Vorschau-Links verhindern den Import.
- Der Benutzer hat nach der Umstellung einen erfolgreichen Bildimport mit
  anschliessender FHIR-Anzeige gezeigt. Die lokale Vorschau allein ist
  weiterhin keine Speicherbestaetigung.
- Desktop-Layout: Eingabe ein Drittel, FHIR-Visualisierung zwei Drittel.
  Bis 860 Pixel untereinander; fuenf Bildschirmbreiten ohne Seitenueberlauf
  geprueft. Allergietabelle um Reaktionen, Verifizierung, Typ und Kategorien
  erweitert; fehlende Angaben explizit, technische Rohfelder weiterhin sichtbar.
- Neue EchoSOS-Allergien einschliesslich negativer Allergieangaben erhalten
  `unconfirmed` und den Patienten als `asserter`. Bestehende Verifizierung,
  `asserter` und `recorder` bleiben beim Wiederimport erhalten. Der
  EchoSOS-Altbestandsabgleich ignoriert diese Bewertungs-/Quellenfelder,
  damit die Umstellung keine zusaetzlichen Dubletten erzeugt.
- Auf ausdruecklichen Wunsch alle vier aktiven EchoSOS-Allergieeintraege
  anhand ihres Identifier-Systems logisch geloescht. Danach null Treffer und
  HTTP 410 fuer alle vier Ressourcen verifiziert. FHIR-Historie, Patienten
  und andere Ressourcen blieben erhalten. Ein erneuter Import nach dieser
  Loeschung wurde nicht durchgefuehrt.
- Validierung: 14 JavaScript-Clienttests und 40 Python-EchoSOS-Tests erfolgreich.
  Darstellung zusaetzlich im Browser mit synthetischen Daten geprueft.
  Middleware neu gebaut und deployt, Health und ausgelieferten Client geprueft.
- BridgeLink: Authentifizierungsfehler durch nicht definiertes
  `omnilinkJwtAuthenticate()` diagnostiziert; kein Channel-Export im Repository.
  Filter fuer D1/D2 (POST) und JWKS (exakter GET) sowie Destination-99-Antworten
  im Dialog besprochen, aber deren abschliessender Live-Stand ist hier nicht
  versioniert. Fehlerantworten aus D1 duerfen nicht als FHIR-Bundle an D2 gehen;
  Original-HTTP-Fehlerstatus nicht pauschal durch 200 ersetzen.
- Epic-FHIR-GET meldete `insufficient_scope`; unabhaengig vom JWKS-Endpunkt.
  Epic-App-/Scope-Freigaben und separater GET-Workflow bleiben offen.
- Persoenliches Testbild und vorhandene Backup-Datei nicht versionieren.

## Tagesabschluss 2026-10-21: CDA und EchoSOS

- CDA-Zeichencodierung: Originaldatei und direkte HTTP-Konvertierung durch
  `/cda/convert` liefern korrektes UTF-8. Der Importweg mit Bruno lieferte
  zuvor beschaedigte Umlaute. Nach explizitem
  `Content-Type: application/xml; charset=UTF-8` wurde der erneut importierte
  Patient mit korrektem Namen verifiziert. Der genaue interne
  BridgeLink-Decodierungsschritt wurde nicht durch einen Live-Channel-Export
  nachgewiesen; HAPI nicht als Fehlerursache ausgeben. Multipart-Boundaries
  beim Dateiversand beibehalten, nicht durch einen Raw-XML-Header ersetzen.
- Die zwei alten Testpatienten samt 33 zugehoerigen Ressourcen wurden auf
  ausdruecklichen Wunsch logisch geloescht (35 Ressourcen insgesamt).
  Arzt und Organisation sowie FHIR-Historie blieben erhalten.
  Keine Patientennamen, Geburtsdaten oder Original-CDA-Payloads in Git ablegen.
- EchoSOS: feste BridgeLink-Route `/v1/echosos/resolve`, rohe Kamera-/Dateibodies,
  strikte Transaction-Response-Pruefung vor separatem `$everything`.
  Stabile Identifier und klinischer Altbestandsabgleich fuer Blutgruppe,
  Allergien, Probleme und Organspende; Patientenkontakte sind idempotent.
  Bereits vorhandene Dubletten wurden nur nach Freigabe bereinigt.
- Patientenansicht: alle Ressourcentypen und Felder sichtbar, keine
  Encounter-/Beobachtungs-Ausblendungen. Sichere serverseitige Pagination,
  sieben Impfungen im CDA-Nachimport verifiziert. Patient-ID und Impfanzahl
  bleiben sichtbar; keine automatische Zusammenfuehrung von Patienten.
- QR-Vorschau: `/echosos/preview` dekodiert ohne BridgeLink-/FHIR-Zugriff mit
  demselben Parser wie der Import. Alle erkannten Felder und originalen
  Parameter sichtbar, auch Medikamente und Freitext. Diese beiden Inhalte
  werden noch nicht als eigenstaendige FHIR-Ressourcen gespeichert.
- Stand deployt und auf `main` gepusht; letzter Funktionscommit `1ba65d4`.
  41 gezielte Python-Tests erfolgreich; Browserpruefungen fuer vollstaendige
  Vorschau und Kamera-/Dateiablauf mit simuliertem Import erfolgreich.
- Offen: Live-Keycloak-Redirect-Konfiguration weiter nicht unabhaengig
  verifiziert; frueherer `redirect_uri`-Fehler bleibt historischer Befund.
  Einen weiteren EchoSOS-Import gegen den korrigierten CDA-Patienten und
  Wiederholungsimport erst beim naechsten bewussten Benutzertest pruefen.
  Keine weiteren Patientenschreibzugriffe fuer den Tagesabschluss.

Details: [EchoSOS](echosos-fhir.md),
[BridgeLink/CDA](bridgelink-cda-usecases.md).

## Projektname

BridgeLink

## Vision

BridgeLink ist eine Healthcare-Integrationsplattform fuer die Transformation, Validierung, Orchestrierung und Speicherung klinischer Daten.

BridgeLink verbindet:

- KIS
- Praxissysteme
- Labor-Systeme
- FHIR-Plattformen

ueber standardisierte Schnittstellen.

---

## Zielarchitektur

Quellsystem
→ BridgeLink
→ Python Middleware
→ HAPI FHIR Lookup und Persistenz

---

## Komponenten

### BridgeLink

Verantwortlich fuer:

- Workflow-Orchestrierung
- Routing
- Monitoring
- Auftragssteuerung

### Python Middleware

Verantwortlich fuer:

- CDA-Parsing
- Domain-Transformation
- FHIR-Mapping
- FHIR-Bundle-Erzeugung
- HAPI-Lookup und Referenzaufloesung
- direkte Importvorbereitung fuer BridgeLink und HAPI FHIR
- Bundle-Dedupe

### HAPI FHIR

Verantwortlich fuer:

- FHIR-Repository
- Source of Truth
- Ressourcenverwaltung

---

## Aktuelle Technologie

### Backend

- Python 3.12
- FastAPI

### Infrastruktur

- Docker
- Docker Compose

### Standards

- FHIR

---

## Betriebsnotiz: Middleware, HAPI und PostgreSQL

Stand: 2026-09-24

### Datenfluss

```text
Python Middleware (001-l-hlt01 / 10.20.30.212)
  -> http://hapi-fhir:8080/fhir
HAPI FHIR (001-l-hlt01)
  -> PostgreSQL auf 001-l-dat01 / 10.20.30.213:5433
postgres-fhir
```

Middleware und HAPI teilen das externe Docker-Netzwerk `proxy`. Der PostgreSQL-Container laeuft jedoch auf einer anderen Docker-VM. Deshalb ist `postgres-fhir:5432` von HAPI aus nicht verwendbar.

### Relevante Ports

| Dienst | Host | Port |
|---|---|---|
| Middleware | 001-l-hlt01 | 8000, 8082 |
| HAPI FHIR | 001-l-hlt01 | 8090 -> 8080 |
| PostgreSQL | 001-l-dat01 | 5433 -> 5432 |
| BridgeLink | 001-l-hlt01 | siehe interne Portangaben in `docs/architecture.md` |

### Konfiguration

In `/opt/python-middleware/docker-compose.yml`:

```yaml
FHIR_BASE=${FHIR_BASE:-http://hapi-fhir:8080/fhir}
```

In `/opt/docker/hapi-fhir/application.yaml` muss die Datenbankverbindung auf die Datenbank-VM zeigen:

```yaml
spring:
  datasource:
    url: "jdbc:postgresql://10.20.30.213:5433/fhir"
```

Benutzername und Passwort muessen mit der PostgreSQL-Konfiguration uebereinstimmen. Die Datenbank muss `fhir` heissen und Verbindungen von `10.20.30.212` erlauben.

### Aktueller Betriebsstand

HAPI laeuft stabil auf `001-l-hlt01`; `http://127.0.0.1:8090/fhir/metadata`
liefert HTTP 200. Die Datenbank liegt weiterhin auf `001-l-dat01`.

Nach Neustarts pruefen:

```bash
docker restart hapi-fhir
docker logs -f hapi-fhir
curl http://127.0.0.1:8090/fhir/metadata
```

Die direkte Middleware-Domain `https://middleware.local.omnilink.ch` liefert
Dashboard, Testclients und Middleware-Endpunkte. Terminologie und der VACD-
Referenzserver liefern HTTP 200 über ihre jeweiligen `/metadata`-Pfade.

Seit 2026-10-30 sind Convert und Import extern getrennt: Der externe Aufruf
`https://api.omnilink.ch/v1/cda/convert` konvertiert nur noch und liefert das
Transaction-Bundle zurueck (kein HAPI-Write); `https://api.omnilink.ch/v1/cda/import`
konvertiert und schreibt via BridgeLink nach HAPI. Der interne `POST /cda/import`
an die Middleware ist ein Proxy auf die externe Import-Route; `POST /cda/convert`
arbeitet vollstaendig read-only gegenueber HAPI.

Optional kann spaeter ein interner DNS-A-Record gesetzt werden:

```text
postgres.int.omnilink.ch. A 10.20.30.213
```
- CH Core
- CDA

HL7v2-Strukturen sind im Repository angelegt, der aktive API-Pfad ist derzeit jedoch CDA-zentriert.

---

## Software-Architektur

Parser
→ Converter und Domain Layer
→ Mapper und Builder
→ FHIR Bundle und HAPI Integration

---

## Parser

### CDA

- Patient Parser
- Practitioner Parser
- Organization Parser
- Encounter Parser
- Section Parser

### HL7v2

- Verzeichnisstruktur vorhanden, aktuell nicht ueber die FastAPI-Endpunkte exponiert

---

## Domain Layer

Aktuelle Domaenenmodelle:

- Patient
- Practitioner
- Organization
- Encounter
- Clinical Note

---

## Builder

- CH Core Patient
- CH Core Practitioner
- CH Core PractitionerRole
- CH Core Organization
- CH Core Encounter
- DocumentReference
- Binary
- Observation

---

## Mapper

- Allergy
- CareTeam
- Condition
- Consent
- Goal
- Immunization
- Laboratory
- Medication
- Organization
- Procedure
- Vital Signs

Clinical Notes werden nicht ueber einen klassischen Mapper, sondern ueber die Clinical-Note-Extraktion und DocumentReference/Binary-Builder umgesetzt.

---

## Services

- CDA Bundle Service
- Patient Service
- Practitioner Service
- Organization Service
- UMZH Convert Service
- UMZH Send Service

## Middleware-Implementierung

- Python-FastAPI-Anwendung aus `app/main.py`
- CDA-Parsing ueber `app/parser/cda/*.py`
- Clinical-Note-Extraktion ueber `app/converter/clinical_note_extractor.py`
- CH-Core- und DocumentReference-Builder in `app/builders/*.py`
- FHIR-Bundle-Assembly mit `build_bundle_entry()` und `cda_to_fhir_bundle()`
- HAPI-FHIR-Integration ueber HTTP-Requests zum FHIR-Server
- Bundle-Dedupe fuer `POST` anhand Identifiern oder Payload-Hash
- Import-Stabilisierung fuer Einzelressourcen und Dokumentbundles

## Deployment und Infrastruktur

- Docker-Compose-Service `middleware` in `docker-compose.yml`
- verwendet das externe Netzwerk `proxy`
- bindet an internen Port `8000`
- Containername: `python-middleware`
- Lokaler HTML-Testserver: `http://localhost:8082`
- HTML-Login: Keycloak Realm `omnilink`, Authorization Code + PKCE `S256`, ohne Client Secret
- FHIR-Backend: `http://hapi-fhir:8080/fhir`
- Standard-Importpfade liefern Transaction-Bundles an BridgeLink zur Weiterleitung an HAPI FHIR
- Anforderungen in `requirements.txt`:
  - fastapi
  - uvicorn
  - requests
  - python-multipart

---

## Duplicate-Check-Strategie

Vor Import nach HAPI FHIR:

- Patient-Matching anhand Identifier
- Practitioner-Matching anhand Identifier
- Organization-Matching anhand Identifier
- fuer Practitioner und Organization erfolgt Create inzwischen deterministisch per stabilem `PUT ResourceType/{uuid5}` statt per offenem `POST`
- bei Mehrfachtreffern auf bestehende Practitioner oder Organizations wird ein kanonischer Datensatz deterministisch bevorzugt
- Observation- und Procedure-Dedupe auf Bundle- oder Mapper-Ebene
- fuer `POST` wird nicht mehr nur nach `(method, url)` dedupliziert, sondern nach fachlicher Identitaet oder Payload-Hash
- einzelne FHIR-Ressourcen werden vor dem Import automatisch als Transaction-Bundle verpackt
- Dokumentbundles (`Bundle.type=document`) werden vor dem Import als Transaction-Bundle vorbereitet
- fehlende `entry.request`-Angaben werden aus Ressourcentyp und ID als `PUT` oder `POST` abgeleitet
- fuer `PUT` bleibt Dedupe anhand `(method, url)` aktiv
- bei vorhandenem Identifier erfolgt Aktualisierung per `PUT ResourceType/{id}` nach Server-Lookup statt Query-Conditional-URL
- Procedure-Mapping nutzt gemeinsamen Kontext pro Importlauf, um echte In-Run-Doppler frueh zu verwerfen

Ziel:

Vermeidung doppelter Ressourcen und idempotente FHIR-Imports.

---

## API-Endpunkte

### CDA

- `POST /cda/debug` — detaillierte CDA-Analyse im Debug-Modus
- Intern: `POST /cda/convert` — konvertiert CDA zu einem FHIR-Transaction-Bundle (read-only, kein HAPI-Write)
- Intern: `POST /cda/import` — Proxy auf BridgeLink; BridgeLink schreibt nach HAPI
- Extern ueber BridgeLink: `POST https://api.omnilink.ch/v1/cda/convert` (nur Konvertierung, seit 2026-10-30)
- Extern ueber BridgeLink: `POST https://api.omnilink.ch/v1/cda/import` (CDA-Import nach HAPI, seit 2026-10-30)
- `POST /emediplan/import-bundle` — stabilisiert und validiert ein FHIR-Resource-Objekt oder Bundle fuer BridgeLink
- `POST /cda/umzh/convert` — konvertiert CDA in UMZH-Workflow-Bundle mit Stages `initial|updated|completed`
- `POST /cda/umzh/send` — kombiniert UMZH-Convert mit Versand an ein Ziel-FHIR-System und liefert einen Versandreport
- `POST /cda/etoc/convert` — erzeugt einen CH-eTOC-orientierten `Bundle.type=document`-Pfad (Composition zuerst, inkl. Order-Referral/Purpose-Sections)
- `POST /cda/vacd/convert` — erzeugt ein CH-VACD Immunization Administration Document (`Bundle.type=document`, Composition zuerst)

### eMediplan

- `POST /emediplan/convert` und `POST /emediplan/import` akzeptieren CHMED16A-Text sowie PDF/Bild mit QR-Code.
- `POST /emediplan/qr/convert` und `POST /emediplan/qr/import` sind die expliziten QR-Dateipfade.
- `Medicaments[].PrscbBy` enthaelt laut CHMED16A entweder GLN oder Bezeichnung des Verordners.
- Gueltige GLNs werden per GS1 Modulo 10 geprueft und als CH-Core-Practitioner mit `identifier.system=urn:oid:2.51.1.3` erzeugt.
- `app/services/refdata_service.py` fragt die refdata.ch Partner SOAP API best-effort ab und ergaenzt Name und Adresse; fehlende Konfiguration, Fehler oder nicht gefundene GLNs blockieren den Import nicht.
- Nicht als GLN erkennbare `PrscbBy`-Werte bleiben als `MedicationStatement.informationSource.display` erhalten.
- Das separate Top-Level-Feld `Auth` ist der Dokumentautor und wird nicht als Verordner-GLN interpretiert.

### Metadata

- `GET /metadata` — nur im Debug-Modus verfuegbar

### CH VACD Convert

Der CH-VACD-Pfad erzeugt ein Dokument nach CH VACD 1.0.0. Für den openEHR-basierten Versand wird die offizielle Definition https://fhir.ch/ig/ch-vacd/1.0.0/immunization-administration-document.html verwendet. Das Bundle trägt das offizielle CH-VACD-Dokumentprofil; die erste Ressource ist eine Composition mit dem CH-VACD-Composition-Profil. Immunizations tragen das CH-VACD-Immunization-Profil.

Der Pfad bereinigt generische CDA-Inhalte und behält nur Ressourcen, die für das Immunization-Administration-Dokument benötigt werden. Die Patient- und Impfungsreferenzen werden auf die jeweiligen Bundle-`fullUrl`s aufgelöst. Bekannte Impfprodukte werden in `vaccineCode.coding` mit CVX, SNOMED CT und Swissmedic abgebildet.

### Test-Endpunkte

- `GET /test/patient` — testet Patient-Import und Lookup
- `GET /test/organization` — testet Organization-Import und Lookup

---

## Aktueller Ausbaustand

Vorhanden:

- CDA-Parsing
- HL7v2-Grundstruktur im Repository
- CH-Core-Builder
- Clinical-Note-Extraktion
- DocumentReference- und Binary-Erzeugung
- FHIR-Bundle-Erstellung
- HAPI-Lookup sowie Create- und Update-Integration fuer Referenzressourcen
- Patient-, Practitioner- und Organization-Service-Implementierung
- Fehlerbehandlung bei XML-Parsing und FHIR-Server-Antworten

---

## Aktuelle Roadmap

### Phase 1

- CDA → FHIR
- Referenzressourcen-Lookup und idempotenter Import

### Phase 2

- Clinical Notes
- DocumentReference
- Binary
- DiagnosticReport

Clinical Notes, DocumentReference, Binary und ein erstes UMZH-orientiertes DiagnosticReport-Mapping sind umgesetzt.

## Letzte Arbeiten

- UMZH-Workflow erweitert: `workflow_stage=initial|updated|completed` (inkl. Questionnaire und QuestionnaireResponse in spaeteren Stages)
- UMZH-Targeting erweitert: `target=sandbox-placer` erzeugt sandbox-kompatible absolute Referenzen
- Neuer Endpoint `POST /cda/umzh/send` implementiert (Convert + Versand per `PUT ResourceType/{id}` mit Ergebnis je Ressource)
- Tests erweitert: Convert-Stages, Sandbox-Target und Send-Service sind automatisiert abgesichert
- UMZH-Workflow erweitert: DiagnosticReport wird jetzt als Teil des Referral-Bundles erzeugt (`basedOn` -> ServiceRequest, `result` -> Observation, optional `presentedForm` aus DocumentReference)
- Domain/Builder-Layer erweitert: `ServiceRequest`, `Task` und `DiagnosticReport` sind als dedizierte Domain- und Builder-Bausteine implementiert und im UMZH-Convert-Service verdrahtet
- CH eTOC v3.0.1 im Blick: ServiceRequest wird mit zusaetzlichem CH-eTOC-Profil (`http://fhir.ch/ig/ch-etoc/StructureDefinition/ch-etoc-servicerequest`) markiert
- Zweiter Konvertierungspfad umgesetzt: `cda_to_etoc_document_bundle()` plus Endpoint `POST /cda/etoc/convert` fuer CH-eTOC-Dokument-Bundles (`type=document`, Composition-first, CH-eTOC-Profile auf Bundle/Composition)
- CH-eTOC Observation-Profilierung im Dokumentpfad umgesetzt: vorhandene diagnostische Observations werden heuristisch auf CH-eTOC-Profile gemappt (Lab/Pathology/Radiology/Cardiology), initial abgesichert fuer Lab-Observation
- Server-basierter Abnahme-Check ergaenzt: `app/scripts/etoc_acceptance_check.py` prueft CapabilityStatement, `/cda/etoc/convert`, Bundle-Shape, `$validate` und optional Persistenz gegen den Ziel-FHIR-Server
- CI erweitert (Mono-Repo): separater Workflow fuer `fhir-middleware` (Python-Tests) und separater Workflow fuer `fhir-server` (docker-compose + Nginx-Konfigurationschecks + Pflicht-IG-Keys)
- Isolierter Matrix-Stack im Repo angelegt: `fhir-server/matrix` mit eigenem Compose, `.env.example`, Nginx-vHost-Beispiel und Betriebs-README (keine Kollision mit FHIR-Ports)
- Produktives Edge-Routing: Matrix-Endpunkte (`/_matrix`, `/_synapse/client`, `/.well-known/matrix/*`) bleiben ein separater Pfad und werden nicht ueber die FHIR-Middleware geroutet
- Stabilisierung: Matrix-Proxy in Nginx auf `127.0.0.1:8008` umgestellt, damit Nginx auch dann startet, wenn `matrix-synapse` (Docker-DNS) noch nicht verfuegbar ist
- Matrix-Inbetriebnahme bleibt vom FHIR- und HTML-Lab getrennt; Matrix ist kein Middleware-Use-Case
- Nginx-Matrix-Upstream gehaertet: Docker-DNS mit `resolver 127.0.0.11` und variablem Upstream `matrix-synapse:8008` zur Laufzeitaufloesung
- TLS fuer Matrix aktiviert: Let's-Encrypt-Zertifikat fuer `matrix.woess.ch` via HTTP-01 Webroot ausgestellt; dedizierter Nginx-vHost (`matrix.woess.ch` auf 80/443) live aktiviert und erfolgreich validiert
- Matrix-Testseite bereitgestellt: statische HTML-Smoketest-Seite unter `/matrix-test/` mit Browser-Checks fuer `/_matrix/client/versions`, `/.well-known/matrix/*` und Federation-Key-Endpunkt
- Matrix-Testseite erweitert: Login-Testformular fuer `m.login.password` auf `/_matrix/client/v3/login` inkl. HTTP-Status und JSON-Response-Anzeige
- Matrix Import Bot umgesetzt: verarbeitet eMediplan-PDF/Bild und CDA-XML und antwortet im Raum mit Importstatus.
- Bot-Identitaetsgate gehaertet: unbekannte Absender und Abweichungen bei Patientenname oder Geburtsdatum werden vor dem Import blockiert.
- Bot-Testoberflaeche auf private Zwei-Personen-Raeume begrenzt; bestehende Raeume mit weiteren Mitgliedern werden nicht angeboten.
- Self-Service-Identitaetsverwaltung umgesetzt: authentifizierte `GET/PUT /matrix-bot-api/identity`-Aufrufe duerfen nur das Profil des per Matrix-Token verifizierten Benutzers lesen oder schreiben.

- eMediplan-Import stabilisiert: interner MedicationReference-Rewrite auf `fullUrl` korrigiert, wenn Upsert-Lookups Resource-IDs aendern
- eMediplan-QR/PDF-Import umgesetzt: PDF-Seiten werden gerendert, QR-Codes aus PDF/PNG/JPEG gelesen und in CHMED16A-Payloads ueberfuehrt.
- eMediplan-`PrscbBy`-Mapping umgesetzt: gueltige GLN erzeugt deterministischen CH-Core-Practitioner mit OID-System `urn:oid:2.51.1.3`; Freitext bleibt als `informationSource.display` erhalten.
- refdata.ch Partner-API angebunden: SOAP-Operation `Download`, Authentifizierung per `subscription-key`, client-seitige GLN-Filterung fuer die Stage-Umgebung und fail-safe Name-/Adressanreicherung.
- FHIR Query Client erweitert: fachliche Medikationszusammenfassung und Detailansicht zeigen den Verordner mit GLN beziehungsweise `GLN: nicht vorhanden`.
- EPIC-CDA Patient-Export erweitert: `recordTarget/patientRole` mit Identifier, Adresse, Telecom sowie erweiterten demografischen Feldern aus FHIR Patient
- EPIC-Medikations-Export erweitert: `effectiveTime/low`, `doseQuantity` und klinische Kommentar-Notizen aus FHIR MedicationStatement
- CDA-Import fuer Medikation erweitert: `originalText` und `translation` aus CDA-Code werden erhalten und in FHIR `medicationCodeableConcept.coding` uebernommen
- End-to-End validiert: `CDA-EPIC.xml` kann reimportiert werden und liefert im Export wieder strukturiertes Medication-Coding
- EPIC-Medikationslayout finalisiert: Export wieder im CDA-EPIC-List-Stil (`title=EPIC Medication Export`, `section/title=Medications`, `moodCode=EVN`)
- CH-EMED-nahe Produktanreicherung in eMediplan-Flow aktiv: optionale `Medication.form`, `Medication.ingredient`, `Medication.strength` aus Mapping
- API-Check clarified: Produktanreicherung sichtbar ueber Medication-Include (`_include=MedicationStatement:medication`), nicht direkt auf MedicationStatement

- Parser-Update fuer CDA-Immunization: Extraktion von `hl7:lotNumberText` und `manufacturerOrganization/hl7:name` aus `substanceAdministration`-Eintraegen
- CH-VACD-Dokumentpfad umgesetzt: `/cda/vacd/convert` erzeugt CH-VACD Immunization Administration Documents mit Bundle-/Composition-/Immunization-Profilen, UUID-Identifier, Composition-first und aufgelösten Referenzen
- CH-VACD-Filter umgesetzt: generische Abschnitte und unreferenzierte Ressourcen werden aus dem VACD-Dokument entfernt
- CH-VACD-Terminologie erweitert: bekannte Impfprodukte werden als CVX/SNOMED-CT/Swissmedic-Coding-Kette ausgegeben
- CH-VACD-Validierung abgesichert: vier fokussierte Regressionstests für Bundle-Struktur, Referenzen, Filterung und Metadaten
- Fehler behoben: `text_node` ist jetzt korrekt im Immunization-Parser definiert, sodass Dosage-Text und freier Text wieder zuverlaessig erfasst werden
- FHIR-Bundle-Import: bestehende Ressourcen werden nicht mehr nur mit `ifNoneExist` erstellt, sondern bei vorhandenem Identifier nach Lookup per `PUT ResourceType/{id}` aktualisiert
- Bundle-Dedupe korrigiert: mehrere gueltige `POST` auf denselben Ressourcentyp bleiben erhalten
- Procedure-Dedupe ergaenzt: Duplikate werden bereits im Mapper erkannt und nicht erst im finalen Bundle verworfen
- Encounter-Doppelpfad entfernt: Section-Code `46240-8` mappt nicht mehr auf den Encounter-Mapper
- Clinical Notes werden aus narrativen CDA-Sections extrahiert und als `DocumentReference` mit referenzierten `Binary`-Ressourcen in das Bundle aufgenommen
- Patient-Import erweitert: `maritalStatus`, `deceasedBoolean`, `communication`, `contact`, `patient-birthPlace`, `patient-religion` und Contact-Identifier aus CDA werden in CH-Core-Patient uebernommen
- `participant/associatedEntity` aus CDA-MWO wird als `Patient.contact` mit CH-Core-`contactData` plus fachlicher Beziehung (`SPS`) abgebildet
- EchoSOS-QR/PKPass-Import: Patientensuche nach Vorname, Nachname und Geburtsdatum; Middleware liefert ein Transaction-Bundle an BridgeLink, das den HAPI-Write ausführt; `$everything` erfolgt separat nach erfolgreichem Write
- EchoSOS-Kontaktmodell erweitert: `Patient.contact` und `RelatedPerson` werden gemeinsam angezeigt; `ECON` kennzeichnet Notfallkontakte, PCP wird ueber `CareTeam.participant` und `Practitioner` referenziert
- CareTeam-Reimport abgesichert: Vorhandene PCP-Teilnehmer bleiben bei CDA-Updates erhalten, wenn der neue CDA-Abschnitt keinen PCP liefert
- EchoSOS-Observations klassifiziert: Labor mit `laboratory`, Vitalzeichen mit `vital-signs`, Sozialanamnese mit `social-history`; unklassifizierte Observations und Encounter werden nur in der Notfallansicht ausgeblendet
- EchoSOS-Blutgruppe standardisiert: LOINC `882-1` fuer kombinierte ABO/Rh-Werte; ABO `883-9` und Rh `10331-7` werden in der Anzeige kombiniert
- EchoSOS-QR-Auswahlen dekodiert: Allergien mit positionsbezogenen Reaktionen, medizinische Vorgeschichte sowie bis zu drei Notfallkontakte werden aus dem kompakten QR gelesen
- EchoSOS-FHIR-Persistenz erweitert: SNOMED-`AllergyIntolerance` und SNOMED-`Condition`; Patient als Recorder/Asserter und als Performer der Blutgruppen-Observation
- Explizite EchoSOS-Organspende-Angabe als `Consent` mit Scope `adr` und LOINC `42348-3`; nur Zustimmung/Ablehnung erzeugen Consent, Schweizer „kein Registereintrag“ und „keine Angabe“ nicht
- EchoSOS-Medikamentenauswahlen und Freitext werden dekodiert, sind aber noch nicht als eigene FHIR-Ressourcen persistiert; explizite Organspendeangaben erzeugen Consent wie oben beschrieben
- EchoSOS-Namensräume auf `https://fhir.omnilink.ch/fhir/NamingSystem/...` migriert; identifier-basierte Reimports bleiben beim Systemwechsel idempotent
- Stand 2026-10-21: EchoSOS-HTML nutzt den Same-Origin-Proxy `/echosos/import` zum in Bruno bestaetigten `POST https://api.omnilink.ch/v1/echosos/resolve` ohne zusaetzlichen FHIR-POST; Patient-ID aus `transaction-response`, danach lesender `$everything`-Aufruf ueber `/echosos/fhir/Patient/{id}/$everything`.
- EchoSOS-HTML: kompakter Bereich „Input auswählen“, Keycloak-Anmeldung mit verborgen vorbelegter Client-ID `app-omnilink-cardtest`; Basic Auth und lokale Passwortspeicherung entfernt
- Offen: Live-EchoSOS-Login meldet `Invalid parameter: redirect_uri`; gespeicherte Keycloak-Freigabe fuer `https://middleware.local.omnilink.ch/echosos-fhir-test.html` noch nicht verifiziert. Browserablauf nur mit synthetischem Token und simulierten Antworten getestet; Details in [TEST-CLIENT.md](TEST-CLIENT.md#offener-keycloak-login-stand-2026-10-21)
- Schwangerschaftsstatus als Observation mit LOINC `82810-3` und SNOMED CT `77386006` abgebildet
- CDA-Autoren dokumentbezogen aufgeloest: ID-only-Authoren werden, wenn im selben CDA benannt, auf den vorhandenen Namen zurueckgefuehrt
- HAPI-Testbestand gezielt bereinigt: doppelte Patient-, Practitioner-, PractitionerRole-, Organization-, Observation- und CareTeam-Datensaetze entfernt
- Builder-Dedupe erweitert: redundante `name`, `telecom` und `address` werden fuer Patient und Practitioner vor dem Persistieren reduziert
- Infrastruktur stabilisiert: `hapi-fhir`, `bridgelink` und `fhir-middleware` verwenden das gemeinsame Docker-Netzwerk `proxy`
- verifiziert: Re-Imports bleiben fuer Referenzressourcen und deduplizierte Bundle-Eintraege idempotent

### Phase 3

- US Core Unterstützung

### Phase 4

- FHIR → CDA
- FHIR → HL7v2

### Phase 5

- Kafka Integration
- RabbitMQ Integration
- Microservice Aufteilung

---

## Entscheidungen

### ADR-001

BridgeLink orchestriert.
Middleware transformiert.

Status: Accepted

### ADR-002

HAPI FHIR ist Source of Truth.

Status: Accepted

### ADR-003

Parser, Domain, Mapper und Builder bleiben getrennte Schichten.

Status: Accepted

### ADR-004

FHIR Bundles werden an BridgeLink zurückgegeben.

Status: Accepted

### ADR-005

Clinical Notes werden über DocumentReference und DiagnosticReport umgesetzt.

Status: Proposed

---

## Aktueller Fokus

Status: Active Development

Aktuelles Epic:
US Core Clinical Notes

Aktuelle Aufgabe:
Analyse und Implementierung von:

- DocumentReference
- Binary
- DiagnosticReport

Nächstes Ziel:
Clinical Notes aus CDA Sections extrahieren und als FHIR-Ressourcen bereitstellen.

---

## Technical Debt

### Offen

- HL7v2 Parsing bisher nur Patient
- Keine Kafka Integration
- Keine RabbitMQ Integration
- Keine Provenance Ressourcen
- Keine Composition Ressourcen
- Keine Subscription Unterstützung

### Zu prüfen

- Vollständige US Core Kompatibilität
- Bulk Import Strategie
- Performance bei großen CDA Dokumenten
- CH eTOC Document-Konformitaet: fuer ein echtes CH-eTOC-Dokument ist ein `Bundle.type=document` mit `Composition` als erstem Entry erforderlich; aktueller UMZH-Pfad liefert bewusst ein Workflow-`Bundle.type=collection`
- CH eTOC Observation-Profile fuer diagnostische Ergebnisse (Lab/Pathology/Radiology/Cardiology) gezielt auf bestehende Observation-Mappings abbilden
- CH eTOC Observation-Profile fuer diagnostische Ergebnisse (Lab/Pathology/Radiology/Cardiology): initiale Heuristik aktiv; Feintuning gegen reale CDA-Stichproben und IG-Beispiele offen

---

## Letzte Session

Datum: 2026-07-23

Erarbeitet:

- Projekt-Memory erstellt
- Zielarchitektur dokumentiert
- HAPI PostgreSQL geprüft
- hfj_resource Tabelle festgestellt: 0 Ressourcen
- Vorbereitung US Core Clinical Notes

Nächster Schritt:

- Analyse bestehender CDA Sections
- Implementiertes Clinical Note Domain Model
- Implementierung DocumentReference Builder

---

## Dokument

Version: 1.1
Letzte Aktualisierung: 2026-07-28
Verantwortlich: Markus Wöss

## Laufzeitumgebung

### Docker Container

- fhir-middleware
- fhir-server (HAPI FHIR)
- fhir-postgres (PostgreSQL 16)
- fhir-adminer
- fhir-nginx

### Aktuelle Erkenntnisse

- HAPI FHIR nutzt PostgreSQL
- Tabelle hfj_resource wurde geprüft
- Aktueller Bestand: 0 Ressourcen

## Backlog - Nächste Schritte

### Clinical Notes

Status: In Planung

Tasks:

- [x] Clinical Note Domain Model erstellen
- [x] DocumentReference Builder erstellen
- [x] Binary Strategie definieren
- [x] CDA Narrative Mapping definieren
- [x] DiagnosticReport Mapping definieren (UMZH Referral Bundle, initiale Version)
- [ ] US Core Clinical Notes Tests erstellen

---

## BridgeLink - Analyse CH UMZH Connect IG

Stand: 2026-07-28

### Ziel

Bewertung der bestehenden BridgeLink-Architektur gegenueber dem HL7 Switzerland Implementation Guide CH UMZH Connect (R4) und Identifikation der notwendigen Erweiterungen fuer die Unterstuetzung von Referral- und Clinical-Order-Workflows.

### Ueberblick CH UMZH Connect

Das CH UMZH Connect IG definiert einen standardisierten FHIR-basierten Austauschprozess fuer:

- Ueberweisungen (Referrals)
- Externe Leistungsauftraege
- Verlegungen
- Interinstitutionelle klinische Kommunikation

Der Schwerpunkt liegt auf einem API-basierten Clinical-Order-Workflow zwischen einem Auftraggeber (Placer) und einem Auftragsempfaenger (Fulfiller).

### Zentrales Workflow-Modell

Das IG basiert auf dem HL7 Clinical Order Workflow (COW).

Grundprinzip:

```text
Placer
  |
  | erstellt ServiceRequest
  | erstellt Task
  v
Fulfiller

Task.basedOn -> ServiceRequest
```

Der Fulfiller uebernimmt die Verwaltung des Task-Lifecycles und informiert den Placer ueber Statusaenderungen und Ergebnisse.

Typische Task-Status:

```text
requested
accepted
in-progress
completed
cancelled
```

### Erwartete FHIR-Ressourcen

Workflow:

- ServiceRequest
- Task

Administrative Daten:

- Patient
- Practitioner
- PractitionerRole
- Organization
- Coverage

Klinische Daten:

- Condition
- MedicationStatement
- AllergyIntolerance
- Observation
- Procedure

Dokumente:

- DocumentReference
- Binary

Weitere Ressourcen:

- ImagingStudy
- Appointment
- DiagnosticReport

### BridgeLink Ist-Zustand

Bereits vorhanden

Administrative Ressourcen:

- Patient
- Practitioner
- PractitionerRole
- Organization
- Encounter

Klinische Ressourcen:

- Condition
- Observation
- Medication
- Allergy
- Procedure
- CareTeam
- Goal
- Immunization
- Consent

Dokumentenmodell:

- Clinical Note Domain Model
- DocumentReference Builder
- Binary Builder

Infrastruktur:

- CDA Parsing
- FHIR Bundle Builder
- HAPI FHIR Integration
- Idempotenter Import
- Referenzaufloesung

### Mapping BridgeLink -> UMZH Connect

Vollstaendig oder weitgehend abgedeckt

Patient

BridgeLink:

```text
Patient Domain
CH Core Patient Builder
```

Status: Vorhanden

Practitioner

BridgeLink:

```text
Practitioner Domain
CH Core Practitioner Builder
PractitionerRole Builder
```

Status: Vorhanden

Organization

BridgeLink:

```text
Organization Domain
CH Core Organization Builder
```

Status: Vorhanden

Condition

BridgeLink:

```text
Condition Mapper
```

Status: Vorhanden

Medication

BridgeLink:

```text
Medication Mapper
```

Status: Vorhanden

AllergyIntolerance

BridgeLink:

```text
Allergy Mapper
```

Status: Vorhanden

Observation

BridgeLink:

```text
Observation Builder
```

Status: Vorhanden

DocumentReference

BridgeLink:

```text
Clinical Note Extraction
DocumentReference Builder
```

Status: Vorhanden

Binary

BridgeLink:

```text
Binary Builder
```

Status: Vorhanden

### Identifizierte Luecken

1. ServiceRequest

Groesste fachliche Luecke.

Im UMZH-Modell repraesentiert der ServiceRequest:

- Ueberweisung
- Auftrag
- Klinische Fragestellung
- Gewuenschte Leistung

BridgeLink besitzt derzeit kein eigenes ServiceRequest-Domainmodell.

Empfehlung: Neues Domain Model

```python
class ServiceRequestDomain:
  identifier: str
  status: str
  intent: str

  patient_id: str

  requester: str
  recipient: str

  category: list[str]

  code: str

  reason_codes: list[str]
  supporting_info: list[str]
```

Status: Fehlt

2. Task

Im UMZH-Workflow steuert der Task den gesamten Prozess.

Aufbau:

```text
Task
 └── basedOn -> ServiceRequest
```

BridgeLink besitzt bereits Workflow-Stages:

```text
initial
updated
completed
```

Diese lassen sich direkt auf Task-Status abbilden.

Mapping-Vorschlag:

```text
initial
  -> requested

updated
  -> in-progress

completed
  -> completed
```

Status: Fehlt

3. DiagnosticReport

DiagnosticReport befindet sich bereits auf der Project Roadmap.

Besonders relevant fuer:

- Laborberichte
- Radiologie
- Tumorboard
- Pathologie

Empfohlene Struktur:

```text
DiagnosticReport
 ├─ code
 ├─ conclusion
 ├─ result
 └─ presentedForm
```

Status: Offen

### Empfohlene Erweiterung der Domain-Architektur

Aktuell:

```text
Patient
Practitioner
Organization
Encounter
ClinicalNote
```

Ziel:

```text
Patient
Practitioner
Organization
Encounter
ClinicalNote

ServiceRequest
Task
```

### Empfohlene neue Builder

ServiceRequest Builder

Datei:

```text
app/builders/servicerequest_builder.py
```

Verantwortlich fuer:

- Referral-Auftraege
- Clinical Questions
- Service Orders

Task Builder

Datei:

```text
app/builders/task_builder.py
```

Verantwortlich fuer:

- Workflow-Lifecycle
- Statusverwaltung
- Referenzierung des ServiceRequest

### Zielbild UMZH Referral Bundle

Heute:

```text
Patient
Practitioner
Organization

Condition
Observation

DocumentReference
Binary
```

Ziel:

```text
Patient
Practitioner
Organization

ServiceRequest
Task

Condition
MedicationStatement
AllergyIntolerance

Observation
Procedure

DocumentReference
Binary

DiagnosticReport
```

Dieses Bundle entspricht weitgehend dem fachlichen Kernmodell des CH UMZH Connect IG.

### Empfohlene Roadmap-Erweiterung

Clinical Notes Epic abschliessen

Offene Arbeit:

```text
DiagnosticReport Mapping
```

Neues Epic: UMZH Referral Workflow

Umfang:

- ServiceRequest Domain Model
- ServiceRequest Builder
- Task Builder
- Referral Bundle Assembler
- CH UMZH Connect Profilunterstuetzung
- Fulfiller/Placer Workflow-Unterstuetzung
- End-to-End Tests

### Strategische Bewertung

BridgeLink ist bereits deutlich mehr als ein einfacher CDA-Konverter.

Der aktuelle Funktionsumfang deckt bereits den groessten Teil der klinischen Inhalte des CH UMZH Connect IG ab.

Die wesentlichen fehlenden Bausteine sind:

1. ServiceRequest
2. Task
3. DiagnosticReport

Nach Umsetzung dieser Komponenten kann BridgeLink als vollstaendige Referral- und Clinical-Order-Workflow-Plattform auf Basis des CH UMZH Connect Standards positioniert werden.

Dadurch entwickelt sich BridgeLink von:

```text
CDA -> FHIR Converter
```

zu:

```text
FHIR Clinical Order and Referral Integration Platform
```

fuer Placer- und Fulfiller-Szenarien innerhalb des UMZH-Connect-Oekosystems.

## Epic FHIR Sandbox: Backend-OAuth mit Bruno (Stand 2026-11-09)

- Token-Endpunkt: `POST https://fhir.epic.com/interconnect-fhir-oauth/oauth2/token` mit `grant_type=client_credentials` und `client_assertion` (RS256-JWT, `kid=epic-key-1`).
- Client-Assertion: Pre-Request-Script erzeugt sie pro Request neu (`jti` = neue UUID, `exp` = jetzt + 300 s). Der Private Key liegt nur als Secret `PEM` im Bruno-Environment `omnilink`, nie im Repo. Auf dem Server liegt nur der Public Key fuer das JWKS (`/.well-known/jwks.json`).
- Post-Response-Script speichert `accessToken` und `tokenExpiresAt` (ISO, UTC, 60 s Puffer) als Runtime-Variablen und loggt Scopes sowie Erneuerungszeit.
- FHIR-Requests: Auth-Typ Bearer Token mit `{{accessToken}}` (Inherit vom Ordner). Der Token-Request selbst steht auf No Auth.
- Scopes bestimmt Epic ueber die App-Registrierung auf fhir.epic.com, der `scope`-Parameter im Request wird ignoriert (Trenner waere ohnehin Leerzeichen).
- Ergebnis: `GET Patient/{id}` liefert 200 nach Freigabe von Patient.Read. `Immunization?patient=` und `Observation?patient=&category=vital-signs` liefern 403 `insufficient_scope`; vermutet wird, dass die Search-APIs an der App fehlen (nicht verifiziert).
- Offen: Search-APIs (Immunization, Observation, Patient, List) in der Epic-App ergaenzen, neuen Token holen, erneut testen. `Patient?identifier=FHIR|<id>` lieferte 404 (Code 59008, ungueltige FHIR-ID); Request-Pfad noch zu pruefen.
- Fehlerbehebung 2026-11-09: Epic meldete `invalid_client`, und die Non-Production JWK Set URL konnte nicht validiert werden. Der externe JWKS-GET lieferte HTTP `401`, weil im HTTP Listener die oeffentliche JWKS-Ausnahme fehlte.
- Der Nutzer hat die Ausnahme fuer `GET /v1/.well-known/jwks.json` vor der JWT-Pruefung eingespielt und den Channel redeployt. Danach wurde der JWKS-Abruf ohne Authorization erfolgreich geprueft (`kid=epic-key-1`, `kty=RSA`, `alg=RS256`, `use=sig`); der Nutzer bestaetigte den erfolgreichen Epic-Tokenabruf.
- Die Ausnahme betrifft nur den oeffentlichen Schluesselabruf. Die bestehende OPTIONS-Behandlung bleibt erhalten; andere OmniLink-API-Aufrufe benoetigen weiterhin ein Keycloak-Bearer-Token. Zusaetzliche Annahme von Epic-Access-Tokens ist nicht implementiert.
- Versionierter Channel-Export und Deployhinweise: [BridgeLink](../bridgelink/BridgeLink.md#public-epic-jwks-authentication). Die JWKS-, CORS-, Core- und Routing-Pruefungen bestanden mit 29 Tests.
