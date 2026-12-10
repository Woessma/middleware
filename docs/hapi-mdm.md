# HAPI FHIR: Master Data Management (MDM)

Stand: 2026-12-03 · Regelversion `ch-golden-v5`

## Aktueller Deploy-Status

### Föderiertes Lesen über den MPI 2026-12-03

Neu (`services/mdm_federation_service.py`): Die Suche klärt Identität
ausschliesslich über den MPI, klinische Daten kommen danach direkt aus
den registrierten Quellsystemen — Abfrageschlüssel sind die im MPI
gesammelten Business-Identifier, keine fremden Resource-IDs.

- `GET /mdm/patient/search?family=&given=&birthdate=&identifier=` —
  MPI-Match, gruppiert nach Golden Record, mit Übersicht, welche
  Quellen die Person kennen. Für brauchbare Treffer Vorname, Nachname
  und Geburtsdatum mitgeben (reine Nachname+Geburtsdatum-Kombination
  ist bewusst kein Match-Vektor).
- `GET /mdm/patient/{goldenId}/everything?sources=intern,vacd` —
  zieht die Daten je Quelle, taggt jede Ressource mit
  `meta.tag` (`…/mdm-source|<quelle>`) und aggregiert zu einem
  Searchset; Quellen sind partial-tolerant (Fehler einer Quelle bricht
  nichts ab). Beide Endpunkte Keycloak-geschützt (wie MDM-Review).
  Die Antwort kann `vaccineDisplayMappings` enthalten: je `entryIndex` im
  Bundle die vorhandenen `cvxCodes` und einen kuratierten `snomedCode` für
  die Anzeige. Eine Zuordnung erfolgt nur bei eindeutig gemappten CVX-Codes
  ohne bereits vorhandenes SNOMED-Coding. Die Bundle-Ressourcen selbst werden
  dadurch nicht verändert oder gespeichert.
  `allergyDisplayTranslations` enthält dieselben kuratierten Textzuordnungen
  wie die EchoSOS-Ansicht für bekannte Allergie- und Reaktionsbezeichnungen.

Die föderierte Patientensuche bietet für medizinische SNOMED- und LOINC-Bezeichnungen
Deutsch, Englisch, Französisch und Italienisch. Die Oberfläche fragt dafür
Codes über den konfigurierten Terminologieserver ab; Freitexte und nicht
verfügbare Übersetzungen bleiben unverändert; die Verfügbarkeit hängt vom
Terminologieserver und der Sprache ab. Messwerte und Einheiten werden nicht
übersetzt. Abgeleitete CVX-Zuordnungen werden als allgemeine Zuordnung
gekennzeichnet; Impfungen aus unterschiedlichen Quellen bleiben getrennt.
Bei Medikationen hat `medicationCodeableConcept.text` Vorrang vor einer
Codeübersetzung. Fehlt der Text, zeigt die Oberfläche die Codierung oder
die Medikamentenreferenz an.
Bekannte Allergie-Reaktionstexte werden wie in EchoSOS übersetzt;
andere Freitexte bleiben erhalten.
Das aggregierte FHIR-Bundle bleibt im Original, und der Sprachwechsel schreibt
keine Ressourcen.

Quellen-Registry: `intern` (FHIR_BASE, `$everything`), `vacd`
(`VACD_SEND_BASE_URL` bzw. `MDM_SOURCE_VACD_BASE`; der offene
`/api/fhir`-Alias kann für Patient nur die name-Suche, Kandidaten
werden deshalb über die **Identifier-Schnittmenge mit dem MPI-Pool
verifiziert**; Abruf von Immunization/AllergyIntolerance/Condition),
`epic` (aktiv: `EPIC_FHIR_BASE_URL` + Backend-OAuth2, siehe unten).

Die Suchübersicht beschriftet die Epic-Quelle mit `Epic_CEID`, wenn im
MPI-Ergebnis ein Epic-CEID-Identifier vorhanden ist. Dies zeigt einen
Identifier an und bestätigt weder eine aktuelle Identität im Quellsystem noch
die Verfügbarkeit klinischer Daten. Erst der anschliessende Abruf prüft Epic
und meldet dessen tatsächlichen Quellenstatus.

### Epic → CH-VACD → VACD-Server (Producer-Pfad) 2026-12-03

Neu `POST /fhir/vacd/send`: konvertiert wie `/fhir/vacd/convert`
(CVX→SNOMED, Composition-Synthese, interne Validierung) und versendet
über die bestehende `/cda/vacd/send`-Pipeline (Patient-Find-or-Create
am Ziel, Referenz-Rewriting, Dubletten-Abgleich, Import-Guard).
Anschliessend wird die vom Ziel vergebene Patient-ID als
`urn:che:epr:ch-vacd:ehr-id`-Identifier in den MPI zurückgeführt
(`feed_mdm_demographics`, best effort) — damit kennt die föderierte
Suche die VACD-Quelle auch für Patienten ohne klinischen Record.

Live-Rundreise mit Theodore Mychart: Epic → `/fhir/vacd/send` →
Demo-Server (Patient `057639ba-…`, 4 Impfungen inkl. Td/Influenza mit
Chargen); Re-Send idempotent (`no-new-immunizations`, 4 übersprungen);
föderierter Abruf liefert danach **vacd ok (5) + epic ok**, die
Impfungen erscheinen quellenübergreifend zusammengeführt.

Dubletten-Guard-Härtung dabei: Mitternacht-UTC-Zeitstempel ≡ reines
Datum (`_normalized_occurrence`); route/site vergleichen nur, wenn
beide Seiten Werte tragen (der openEHR-Zielserver verwirft sie beim
Landen); extension/note/performer/primarySource/reportOrigin ersetzt
der Zielserver komplett und sie bleiben aussen vor. Kernfelder
(Dosis, Status, Charge, Datum …) blocken weiterhin strikt.

### Epic Backend-OAuth2 (JWT-Client-Assertion) 2026-12-03

Die Middleware holt Epic-Access-Tokens jetzt selbst
(`services/epic_oauth_service.py`), analog zum Bruno-Preflight:
RS256-signierte Client-Assertion (iss = sub = Client-ID, aud =
Token-URL, jti = UUID, 5 min gültig, `kid: epic-key-1`) gegen
`…/oauth2/token`, Grant `client_credentials`. Token wird gecacht und
60 s vor Ablauf erneuert. Konfiguration: `EPIC_FHIR_CLIENT_ID`,
`EPIC_PRIVATE_KEY_PATH` (Compose mountet
`EPIC_PRIVATE_KEY_HOST_PATH` → `/run/epic/epic-private.pem`, 0600),
optional `EPIC_FHIR_TOKEN_URL` (Default fhir.epic.com) und
`EPIC_JWKS_KID`. Ein statisches `EPIC_FHIR_TOKEN` hat Vorrang.

Live verifiziert gegen die Epic-Sandbox: Token-Bezug und
Patient-Suche funktionieren. Epic kennt kein `Patient/$everything`
(404); die Quelle nutzt deshalb **`Patient/$summary`** (IPS-Dokument:
Patient, Allergien, Impfungen, Medikation inkl. Medication-Ressourcen,
Probleme, Composition) und ergänzt die registrierten Einzel-APIs, die
das IPS nicht abdeckt (Observation `category=laboratory`/
`vital-signs`/`social-history`, DiagnosticReport, DocumentReference,
Procedure, Goal, Device, MedicationStatement), dedupliziert per
Resource-ID.
End-to-End-Test mit Sandbox-Patient **Theodore Mychart**
(CEID `FHRLKWL8GC2VVFS`, System `….13.0.1.7.3.688884.100`,
Geburtsdatum 1948-07-07): Demografie per `feed_mdm_demographics` in
den MPI aufgenommen (Source 1225/Golden 1226; Blockliste filterte
MYCHARTLOGIN/WPRINTERNAL/PayerMemberId/FHIR-IDs). Die CEID des
CDA-Patienten (`LUTLF9V92B76VNP`) stammt von der Produktiv-Site
`.521` und existiert in der Sandbox erwartungsgemäss nicht.

**Nachtrag 2026-12-07 — CEID-Rotation:** Die Sandbox rotiert die
CEIDs periodisch; am 07.12. waren **alle** im MPI hinterlegten CEIDs
veraltet (z. B. Theodore `FHRLKWL8GC2VVFS` → `FHR4M4692FCQ3HQ`).
Stabil bleiben die EPI/MRN-Identifier (`…737384.0`, `…698084`,
`…737384.14`). Alle Epic-Quellrecords wurden auf die aktuellen CEIDs
gebracht und tragen zusätzlich die Epic-FHIR-ID
(`http://open.epic.com/FHIR/StructureDefinition/patient-fhir-id`) als
Direktschlüssel; `_find_source_patient` liest damit `Patient/{id}`
direkt und fällt sonst auf die EPI/MRN-Suche zurück.

Inzwischen sind **alle sieben Epic-Sandbox-Testpatienten** als
MPI-Identitäten gefüttert und föderiert abrufbar (Stand 03.12.,
Ressourcen nur aus Epic): Theodore Mychart (Golden 1226, 407),
Camila Lopez (1228, 434), Elijah Davis (1233, 67), Olivia Roberts
(1234, 27, inkl. 2 Devices), Warren McGinnis (1235, 157),
Desiree Powell (1236, 230), Linda Ross (1238, 35). Achtung bei den
FHIR-IDs der Sandbox: `I` vs. `l` sind leicht zu verwechseln (Linda
Ross: `eIXesllypH3M9tAA5WdJftQ3`); robuster ist die Suche über
External-ID/MRN. DocumentReference ist bei grossen Akten auf die
erste Seite (200) begrenzt.

Live verifiziert mit JOOS-ENGMAN (real in beiden Quellen): Suche fand
den Golden mit Quellenübersicht; der Abruf aggregierte **55 Ressourcen
intern + 4 aus VACD** (darunter 3 Impfungen, die intern nicht
existieren), jede mit Quell-Tag.

### Umlaut-Aliasse für das Namens-Matching 2026-12-03

Empirischer Befund: HAPI strippt Diakritika selbst (Révész ≈ Revesz,
Wöss ≈ Woss), kennt aber die **deutsche Umschrift nicht** — «Woess»
fand «Wöss» überhaupt nicht (scheitert bereits an der
Kandidatensuche, nicht erst am JARO_WINKLER-Score).

Lösung (`name_matching_aliases` in `fhir_mdm_service.py`): Der
Demografie-Feed ergänzt im MPI zusätzliche HumanName-Einträge in
deutscher Umschrift (ä→ae, ö→oe, ü→ue, ß→ss; z. B. «Wöss, Jürg» →
zusätzlich «Woess, Juerg»), und die `$mdm-match`-Probe erweitert die
Namen identisch. Aliasse existieren **nur im MPI** — der klinische
Server bleibt unverändert. Live verifiziert: «Woess/Juerg»,
«Boeh/Oers» und die Originalschreibweisen treffen jetzt gleichwertig;
Akzentfälle (é/è/à) brauchten keine Aliasse.

### Demografie-Bestätigung für Identifier-Matches (ch-golden-v5) 2026-12-03

Festgelegt: Ein Patient-Identifier allein führt nicht mehr zum
Auto-MATCH — er braucht die Bestätigung durch **Nachname ähnlich +
Vorname ähnlich + Geburtsdatum exakt**. Gilt für alle deterministischen
Patient-Identifier (AHVN13, Epic-CEID beide Sites, LUKS-ID,
VACD-EHR-ID):

- Identifier **mit** Demografie-Bestätigung → `MATCH` (auto)
- Identifier **ohne** Bestätigung (fehlend oder widersprechend) →
  `POSSIBLE_MATCH` → Klärung über `/mdm-review.html`

**Wichtige Erkenntnis dabei:** Die Regeln führten die AHV bisher als
`eidSystems`-Enterprise-ID. HAPIs EID-Mechanismus matcht **absolut**
(Score 1.0, `certain`) und **umgeht die matchResultMap** — eine erste
Variante v4 (nur Map-Änderung) blieb deshalb wirkungslos. In v5 ist der
Patient-EID-Eintrag entfernt; GLN bleibt EID für
Practitioner/Organization (registerbasiert). Ohne Patient-EID trägt der
Golden Record keine Business-Identifier mehr und erscheint bei Matches
als `possible`-Beitreffer; `find_mdm_match` in der Middleware toleriert
possible-Treffer jetzt, sofern sie auf **denselben** Golden Record
auflösen wie die certain-Treffer (sonst weiterhin HTTP 409).

Live verifiziert: AHV+korrekte Demografie → `certain` und Import löst
auf den klinischen Patient auf; gleiche AHV mit anderem
Namen/Geburtsdatum → `POSSIBLE_MATCH` in der Review-Liste (kein
Falsch-Merge); CEID verhält sich identisch; identifier-only-Proben
liefern jetzt `possible` statt `certain`. MPI-Bestand per
Clear+Backfill unter v5 neu aufgebaut.

### Grundsatz AHVN13 ohne Punkte in allen Schreibpfaden 2026-12-03

Festgelegt: Die AHVN13 wird in allen Schreibpfaden **immer 13-stellig ohne
Punkte/Leerzeichen** geführt, damit klinischer Server und MPI dieselbe
Schreibweise tragen und die Identifier-Brücke nie am Format scheitert:

- CDA-Import: `parser/cda/patient_parser.py` normalisiert das Format beim
  Parsen (Identifier und `patient.ahvn13`).
- Alle FHIR-Bundle-Pfade (eMediplan, HL7v2, EchoSOS, `/fhir/stabilize`,
  `/fhir/convert`): `reconcile_mdm_resources` normalisiert die
  AHVN13-Identifier der Stammdaten-Ressourcen in-place
  (`normalize_ahvn13_format`/`normalize_resource_ahvn13`).
- Nur Schreibweise: Werte ohne AHVN13-Form bleiben unverändert; die
  Prüfziffern-Validierung (und das Verwerfen ungültiger Nummern) bleibt
  Sache des MPI-Feeds. Der Bestand im klinischen Server war bereits
  punktfrei; keine Datenmigration nötig.

### OpenEHR-VACD-Patienten und Regelversion ch-golden-v3 2026-12-03

Analog zur Epic-Festlegung wurde definiert, wie Patienten des
OpenEHR-VACD-Referenzservers (`vaccination-demo.raly.ch`) im MPI angelegt
werden:

- **AHVN13-Normalisierung mit Prüfziffern-Validierung** im Feed und in der
  `$mdm-match`-Probe: Das Punktformat (`756.1234.5678.97`) wird auf
  13 Ziffern normalisiert; formal oder prüfziffernmässig (EAN-13) ungültige
  Nummern werden mit Warnlog verworfen und treiben keine MATCH-Entscheide.
  Hintergrund: Die VACD-Demodaten enthalten zwei prüfziffernfalsche AHVs,
  eine davon von **zwei verschiedenen Personen geteilt** — ohne Validierung
  hätte der MPI Hugo Beispiel und Max Muster hart zusammengeführt.
- **Blockliste erweitert** um `urn:ietf:rfc:3986` (volatile
  Ressourcen-/Feed-UUIDs).
- **Regelversion `ch-golden-v3`:** `urn:che:epr:ch-vacd:ehr-id` (stabile
  Quell-ID des Impfdossier-Systems) ist deterministischer `MATCH`-Identifier.
- Die `$mdm-match`-Probe sendet generell nur noch das normalisierte,
  identitätsrelevante Identifier-Set.

Live verifiziert mit allen sechs Sandbox-Patienten: drei ungültige AHVs
verworfen; Hugo Beispiel und Max Muster erhielten **getrennte** Golden
Records; der EPR-Patient JOOS-ENGMAN (gültige AHV + Epic-CEID) wurde korrekt
mit dem bestehenden CDA-Patient am selben Golden Record verknüpft; Hugos
MPI-Record enthält nur die VACD-EHR-ID. Nach dem Test wurde der MPI-Bestand
per Clear und Backfill unter v3 neu aufgebaut.

### Epic-Sandbox-Patienten und Regelversion ch-golden-v2 2026-12-03

Für Patienten aus der EPIC-FHIR-Sandbox wurde festgelegt, wie sie im MPI
angelegt werden:

- **Identifier-Normalisierung im Demografie-Feed**
  (`mpi_identity_identifiers` in `fhir_mdm_service.py`): System/Wert werden
  getrimmt, (System, Wert)-Duplikate entfernt (z. B. Epic `INTERNAL` mit
  führenden Leerzeichen gegen `EXTERNAL`). Nicht in den MPI übertragen
  werden technische bzw. volatile Systeme (Epic FHIR-Resource-IDs DSTU2/STU3,
  `MYCHARTLOGIN`, `WPRINTERNAL` je Site-OID, `PayerMemberId`) sowie aus
  Datenminimierung die US-SSN (`urn:oid:2.16.840.1.113883.4.1`). Der
  konditionale Upsert-Schlüssel basiert auf dem normalisierten Set.
- **Regelversion `ch-golden-v2`:** Die Epic-CEID ist jetzt deterministischer
  `MATCH`-Identifier in zwei Site-Varianten —
  `urn:oid:1.2.840.114350.1.13.521.3.7.3.688884.100` (CDA-Quelle) und
  `urn:oid:1.2.840.114350.1.13.0.1.7.3.688884.100` (Sandbox). Versioniert
  unter `deploy/hapi-mpi/mdm-rules.json`, live eingespielt.
- Nach dem Regelwechsel wurde der MPI-Bestand neu aufgebaut
  (`$mdm-clear`, Löschung, Backfill aus dem klinischen Bestand); der
  CDA-Patient ist unter v2 erneut verknüpft (`MATCH`).

Live verifiziert mit dem Sandbox-Patient «Theodore Mychart» (12 Identifier):
Im MPI landeten genau CEID, EPIC-ID, EXTERNAL (getrimmt/dedupliziert) und
EPI-MRN; keine Extensions, keine Kontakt-/Kommunikationsdaten, keine SSN.
Eine CEID-only-Probe lieferte `$mdm-match` mit Grade `certain`; der
Re-Feed war idempotent (gleicher Source-Record).

### Erster CDA-Echtimport über die neue Architektur 2026-12-02

Der erste `POST /v1/cda/import` nach dem Neuaufbau scheiterte mit HTTP 422
(`SLICING_CANNOT_BE_EVALUATED`, fehlendes `iso21090-codedString`; kein
HAPI-Write). Nach dem Wiedereinspielen der Definition lief derselbe Import
erfolgreich über den deployten Dispatcher Revision 117: Patient mit AHV- und
EPIC-Identifier plus technischem CDA-Source-Identifier im klinischen Server;
der MPI wurde über den Demografie-Feed automatisch mit je einem Source- und
Golden-Record für Patient, Practitioner und Organization befüllt
(Patient-Link `MATCH`/`AUTO`). Der Re-Import desselben CDA war idempotent:
ausschliesslich `200 OK`-Updates, null exakte Dubletten über Observation,
Procedure, Condition, MedicationStatement und AllergyIntolerance; der MPI
blieb unverändert (konditionaler Upsert).

### Neuaufbau als Zweiserver-Architektur (MPI-Trennung) 2026-12-02

Das LAB wurde auf ausdrückliche Freigabe vollständig neu aufgebaut. MDM läuft
jetzt als separater MPI, getrennt vom internen klinischen FHIR-Server:

- **`hapi-mpi`** (Port 8091, DB `omni_mpi_lab`): Image `hapiproject/hapi:latest`,
  MDM aktiviert mit den unveränderten `ch-golden-v1`-Regeln für Patient,
  Practitioner und Organization. Keine Projektions-Extension, keine IGs.
  Konfiguration unter `/opt/docker/hapi-mpi/`.
- **`hapi-fhir`** (Port 8090, DB `omni_fhir_lab`): Image `hapiproject/hapi:latest`,
  **MDM deaktiviert**, CH Core `6.0.0` und CH Term `3.3.0` im Modus
  `STORE_AND_INSTALL`. Die bisherige Projektions-Extension ist nicht mehr
  deployt. Containername und Port bleiben unverändert, `FHIR_BASE` der
  Middleware funktioniert weiter.

Abgeräumt wurden der alte Container, das Volume `hapi_fhir_data` (neu leer
angelegt) und die Datenbank `omni_hapi_lab_7f013e430432` inklusive des
CDA-EPIC-Testimports vom 01.12.; Dumps existieren nicht mehr.

Smoke-Test MPI: Zwei Patients mit identischer AHVN13 erzeugten einen Golden
Record mit zwei `MATCH`/`AUTO`-Links; `$mdm-match` lieferte Score 1.0
(`certain`). Der klinische Server lehnt `$mdm-match` mit HTTP 400 ab und
erzeugte beim Patient-Write keinen Golden Record. Alle Testdaten wurden über
`$mdm-clear` und Delete entfernt; beide Server sind leer.

Bekanntes, unverändertes Verhalten: Die ValueSet-Vorberechnungsjobs scheitern
weiterhin mit `HSEARCH800001`, da Hibernate Search deaktiviert ist. Das
CH-Core-Patient-Profil ist installiert (70 StructureDefinitions); die
vollständige Prüfung der zehn CDA-EPIC-Profile steht aus.
`iso21090-codedString|5.3.0-ballot-tc1` wurde am 2026-12-02 nach dem ersten
CDA-Importversuch (HTTP 422, `SLICING_CANNOT_BE_EVALUATED`, kein HAPI-Write)
erneut per `PUT /fhir/StructureDefinition/iso21090-codedString` aus
`husky-validator/src/main/resources/definitions/iso21090-codedString.json`
eingespielt; eine synthetische Validierungsprobe mit
`contact.address.country`-Extension lief danach fehlerfrei. Achtung: Diese
Definition liegt nur in der Datenbank und muss nach jedem leeren Neuaufbau
des klinischen Servers erneut eingespielt werden.

**Offene Folgearbeiten:**

1. ~~Middleware auf den MPI umstellen~~ **Erledigt 2026-12-02:** `config.py`
   stellt `MDM_BASE` bereit (Fallback `FHIR_BASE`); `fhir_mdm_service.py` und
   der Golden-Patient-Read in `echosos_review_service.py` nutzen `MDM_BASE`.
   Compose setzt `MDM_BASE=http://hapi-mpi:8080/fhir`;
   `/admin/api/overview` prüft und zeigt `mdm`/`mdm_base`. Live verifiziert:
   `$mdm-match` aus der Middleware trifft den MPI und liefert ein leeres
   Ergebnis statt HTTP 400.
2. ~~Demografie-Feed~~ **Erledigt 2026-12-02:** `feed_mdm_demographics`
   schreibt bei jedem Import die demografische Teilmenge von Patient,
   Practitioner und Organization per Conditional Update in den MPI. Der
   Upsert-Schlüssel ist das vollständige Identifier-Set (UND-Verknüpfung):
   jede Quelle behält ihren eigenen MPI-Source-Record, nur der identische
   Re-Import aktualisiert ihn. Ressourcen ohne Identifier werden nicht in
   den MPI geschrieben.
3. ~~Golden-Rewriting~~ **Erledigt 2026-12-02:** Kein Golden-Rewriting mehr.
   `resolve_mdm_clinical_match` fragt den MPI (`$mdm-match`) und löst den
   Treffer über die vereinigten Business-Identifier von Golden Record und
   eingehender Ressource auf einen Datensatz des klinischen Servers auf.
   `reconcile_mdm_resources`, der CDA-Pfad (`_resolve_cda_import_entity`)
   und der EchoSOS-Import referenzieren ausschliesslich klinische IDs;
   POSSIBLE_MATCH und Mehrdeutigkeit blockieren weiterhin mit HTTP 409.
   Die EchoSOS-Leseendpunkte (POC-Suche, `$mdm-everything`) kommen ohne
   MPI-Indirektion aus, da der klinische Server genau einen Datensatz pro
   Person hält; der Review-Flow bietet nur noch klinische Patients als
   Kandidaten an. **Live-Durchstich bestanden:** Zwei Importe derselben
   Person aus zwei Quellen ergaben einen klinischen Patient mit beiden
   Observations sowie im MPI zwei Source-Records mit `MATCH`-Links auf
   einen Golden Record. **Vollständige Python-Testsuite: 450 Tests, nur die
   sechs bekannten umgebungsbedingten Fehler (clinical_note_builder,
   refdata) wie in der Baseline.**

**Verbleibende Punkte:**

1. ~~Review-Oberfläche~~ **Erledigt 2026-12-02:** `/mdm-review.html` listet die
   offenen `POSSIBLE_MATCH`-Links des MPI mit der Demografie beider Seiten
   und schreibt die fachliche Entscheidung über `$mdm-update-link` zurück
   (`MATCH` bestätigt, `NO_MATCH` trennt; nur der MPI wird verändert).
   Backend: `services/mdm_review_service.py` mit
   `GET/POST /mdm/review/links`. Zugriff erfordert ein Keycloak-Bearer-Token
   (`MDM_REVIEW_KEYCLOAK_*`-Variablen, Default wie EchoSOS/PMLC); jede
   Entscheidung wird mit Akteur protokolliert. Live verifiziert: ein
   provozierter `POSSIBLE_MATCH` wurde gelistet, bestätigt und stand danach
   als `MATCH`/`MANUAL` im MPI.
2. ~~Initialer Bestandsabgleich~~ **Erledigt 2026-12-02:**
   `POST /mdm/review/backfill` (auch als Button auf `/mdm-review.html`)
   blättert über alle Patient-/Practitioner-/Organization-Ressourcen des
   klinischen Servers und schreibt die Demografika über den konditionalen
   Upsert in den MPI; Ressourcen ohne Identifier werden gezählt und
   übersprungen. Der Abgleich ist wiederholbar (idempotent über das
   Identifier-Set). Live verifiziert mit einem direkt angelegten
   Altbestands-Patient.

Ein periodischer, automatischer Abgleich ist bewusst nicht eingerichtet;
der manuelle Backfill genügt im LAB.

### Bereinigung der lokalen Datenbank-Dumps 2026-12-01

Auf ausdrückliche Auswahl wurden die vier Dumps unter
`/var/backups/hapi-fhir/` gelöscht: vor V003, vor der Neuprojektion, vor dem
leeren Neuaufbau und vor der CH-Core-Installation. Dort verbleiben nur
Konfigurations- und Protokollsicherungen, kein Datenbank-Dump. Alle vier
Dumps entstanden vor dem späteren CDA-Import; eine Sicherung dieses
Importstands ist dort nicht vorhanden. Sicherungen an anderen Orten,
insbesondere auf dem PostgreSQL-Server, wurden nicht geprüft.

### CDA-Import und MDM-Prüfung 2026-12-01

Nach Wiederherstellung der ursprünglichen Middleware-Konfiguration wurde
CDA-EPIC über den Testclient importiert. Die Antwort war ein
`transaction-response` mit 56 Einträgen, alle Status 201. Im HAPI wurden
anschliessend zwei Patients und die importierten klinischen Ressourcen
festgestellt. Eine lesende MDM-Prüfung bestätigte einen Source Patient,
einen Golden Patient und genau einen `MATCH`-Link zwischen beiden. Alle drei
Identifier des Source Patient waren auch im Golden Patient vorhanden. Die
Patientensuche antwortete HTTP 200; Jobs, Receipts und Generation wurden
hierbei nicht unabhängig in der Datenbank geprüft.

Der Import verwendete nicht den zuvor getesteten isolierten LAB-Pfad:
Der konfigurierte Gateway zeigte auf `api.omnilink.ch`; CDA-Rohdaten und
Bearer-Token wurden über diesen externen Weg geleitet. Auch `tx.fhir.ch` war
als externer Terminologiedienst konfiguriert. Ob und welche CDA-bezogenen
Terminologie-Lookups tatsächlich übertragen wurden, ist nicht einzeln durch
Logs belegt. Der Vorfall erfordert eine datenschutzrechtliche Prüfung; keine
Tokenwerte oder Patientendaten sind hier dokumentiert. Ein weiterer Import
darf nicht ohne erneute Absicherung des gesamten Datenwegs erfolgen.

Die lokale Referenzkorrektur war beim Import nicht deployt; die nachfolgend
beschriebenen Validierungszahlen gelten für die separate lokale Vorbereitung,
nicht als Nachweis der Validierung des tatsächlich importierten Bundles.
V004 und der lokale Worker-Fix sind weiterhin nicht deployt.

### CH-Core-Profile im Test-HAPI 2026-12-01

Die Test-Compose-Konfiguration installiert CH Core `6.0.0` und CH Term
`3.3.0` beim HAPI-Start im Modus `STORE_AND_INSTALL`. Die frühere
FHIR-Server-Git-Konfiguration verwendete CH Term `3.4.0`; das Manifest von
CH Core `6.0.0` deklariert dagegen `3.3.x`. Weitere dort konfigurierte IGs
wurden für diesen CDA-Test nicht übernommen.

Vor der Umstellung wurde die laufende Datenbank root-geschützt gesichert und
isoliert wiederhergestellt. Auf der Wiederherstellung mit demselben HAPI-Image
und V003 bestanden die Paketinstallation, die Prüfung der zehn für CDA-EPIC
deklarierten CH-Core-Profile und eine synthetische `Bundle/$validate`-Probe.
Dabei wurden keine Patienten angelegt. Eine für CH Core zusätzlich benötigte,
bereits im Repository vorhandene Definition
`iso21090-codedString|5.3.0-ballot-tc1` wurde über die FHIR-API ergänzt.
Sie ist als FHIR-Ressource in der Datenbank persistent, wird aber durch die
Compose-Paketkonfiguration nicht automatisch in einer neuen leeren Datenbank
angelegt.

Nach dem Neustart waren die zehn Profile und die HL7-Definition im Live-HAPI
abrufbar; die synthetische Bundle-Prüfung lieferte zwei Warnungen, keine
Fehler. MDM meldete `READY`, Generation `0/0`, keine offenen Jobs oder
unaufgelösten Events; Patientenzahl `0`. Der tatsächliche CDA-Import und seine
vollständige Terminologiekonformität wurden damit noch nicht abgenommen.

Die spätere vollständige `/cda/prepare`-Probe mit CDA-EPIC im separaten
Middleware-Prozess erzeugte ein Transaction-Bundle mit 56 Einträgen.
`Bundle/$validate` antwortete HTTP 200 mit 182 Warnungen und 28 Informationen,
ohne Fehler. Alle 22 lokalen Terminologie-Lookups scheiterten mit HTTP 404
(neun SNOMED, 13 LOINC). 50 Warnungen betrafen nach automatischer
Stichwortklassifizierung Terminologie, 109 Referenzen und 23 andere Themen.
Dies ist keine bestätigte Terminologie- oder Referenzkonformität. Die
Middleware-Probe erlaubte nur lokale HAPI-Verbindungen und lesende bzw.
validierende Operationen; sie prüfte weder Keycloak-Authentifizierung noch
die Netzisolierung des HAPI-Prozesses. Es wurde nichts importiert.

Die 109 Referenzwarnungen wurden auf relative interne Referenzen zurückgeführt,
deren Ziel-Einträge abweichende UUID-`fullUrl`-Werte haben. Eine reine
In-Memory-Probe, die diese Referenzen auf die jeweiligen `fullUrl`-Werte
umschrieb, beseitigte alle 109 Warnungen bei erneuter FHIR-Validierung; es
blieben 73 Warnungen und 28 Informationen, ohne Fehler. Die Referenzkorrektur
wurde anschliessend im lokalen Arbeitsstand umgesetzt und mit demselben
Ergebnis erneut anhand von CDA-EPIC geprüft; sie ist noch nicht deployt. Eine
spätere Wiederholung lieferte einmal HTTP 422 wegen eines FHIR-Fehlers trotz
HTTP 200 von `Bundle/$validate`; der Fehler wurde nicht klassifiziert. Fünf
anschliessende unabhängige Vorbereitungen liefen mit je 73 Warnungen ohne
FHIR-Fehler durch. Sieben weitere lokale Vorbereitungen lieferten dasselbe
Ergebnis; die Ursache des einmaligen Fehlers bleibt offen. Eine
Transaktionsprüfung mit der Referenzkorrektur steht noch aus. Von den übrigen Warnungen betreffen
17 fehlende Observation-Performer, fünf fehlende Observation-Zeitangaben und
eine fehlende XHTML-Sprachangabe. SNOMED und LOINC wurden im lokalen
CodeSystem-Register nicht gefunden; synthetische Lookups lieferten ebenfalls
404. Im konfigurierten Modus `report` meldet die separate
Terminologieprüfung deshalb `issues`, blockiert den Import aber nicht; die
abschliessende FHIR-Medikationsvalidierung bleibt davon unabhängig
verpflichtend. Unter den 73 FHIR-Warnungen sind 43 Meldungen zu unbekannten
Werten bzw. Systemen, darunter 13 mit LOINC-Bezug. Die vollständige
Terminologieprüfung bleibt offen.

Das lokale Verzeichnis `app/terminology` enthält kleine Python-Mappings, aber
keine vollständigen SNOMED- oder LOINC-CodeSysteme für den HAPI-Validator.
Ein datensparsamer Vergleich der CDA-Quellcodierungen ergab 17 von 40
verschiedenen LOINC-Codes und zwei von 16 verschiedenen SNOMED-Codes in
diesen Mappings. Ein Treffer ist keine autoritative Codevalidierung; die
Quellzählung ist nicht identisch mit der Zahl der Bundle-Lookups.
Der konfigurierte Terminologiedienst `tx.fhir.ch` löst in diesem LAB auf eine
globale Adresse auf und ist daher kein lokal isolierter Dienst. Mit zwei
öffentlichen synthetischen Testcodes antworteten die LOINC- und
SNOMED-Lookups jeweils mit HTTP 200; es wurden keine CDA-Daten übertragen.
Ein direkter CDA-Aufruf würde jedoch dokumentbezogene Codes an diesen
externen Dienst senden und ist für den lokal abgesicherten Test nicht
freigegeben. Die öffentlich abgefragten CodeSystem-Ressourcen des Dienstes
für LOINC und SNOMED haben `content=not-present`; sie allein stellen somit
keine lokal importierbaren vollständigen Codebestände bereit.

Die lokal erreichbare BridgeLink-Route `/v1/cda/import` beantwortete einen
synthetischen CORS-Preflight mit 204, eine unbekannte Route mit 404 und einen
unauthentifizierten Import mit 401. Dies bestätigt die Route, aber nicht die
aktive Channel-Revision oder deren vollständige Fehlerbehandlung. Der
laufende Middleware-Import zeigt weiterhin auf das externe Gateway; für echte
Daten ist der lokale End-to-End-Weg noch nicht abgesichert.

Ein temporärer LAB-Weg mit intern isolierter Middleware, lokalem HAPI und
lokalem BridgeLink wurde mit einem angemeldeten Testclient geprüft. Eine
synthetische, fehlerhafte CDA-Anfrage lieferte HTTP 400 aus `/cda/prepare`;
die Patientenzahl blieb null. Die ursprüngliche Middleware-Konfiguration und
Netzanbindung wurden danach wiederhergestellt, der Test-Relay entfernt. Ein
gültiger Import und der HAPI-Schreibpfad wurden durch diese Probe nicht
geprüft; der spätere Import ist oben dokumentiert.

Bei der Paketinstallation scheiterten 46 HAPI-ValueSet-Vorberechnungsjobs,
davon 45 mit `HSEARCH800001` während der Initialisierung. Im HAPI-Status
stehen 90 Terminologieeinträge weiterhin auf `EXPANSION_IN_PROGRESS` und
einer auf `FAILED_TO_EXPAND`; dies ist unabhängig von der MDM-Queue. Die
Terminologie-Vorberechnung und eine sichere Wiederanlaufmöglichkeit sind noch
offen. Ein gezielter Versuch mit HAPIs `$invalidate-expansion` auf einer
isolierten Wiederherstellung erreichte innerhalb von drei Minuten keinen
abschliessenden Erfolgsstatus; er wurde nicht live wiederholt. Dort wurde
ausserdem eine Expansion wegen eines nicht vorhandenen SNOMED-CodeSystems
abgewiesen. Der erfolgreiche synthetische Bundle-Test ist kein Nachweis einer
vollständigen Terminologieverfügbarkeit.

Der frühere Datenbank-Dump vor CH Core wurde bei der oben dokumentierten
Bereinigung gelöscht; die zugehörige Compose-Sicherung liegt weiterhin im
geschützten Verzeichnis. Ein Rollback
der Compose-Konfiguration allein entfernt bereits installierte FHIR-Ressourcen
nicht. Vor dem späteren Husky-Neustart war der Host-Swap nahezu voll; die
Probe ist kein Lasttest.

### Leerer Test-HAPI-Neuaufbau 2026-12-01

Auf ausdrückliche Freigabe wurde der bestehende Test-HAPI-Endpunkt auf eine
neu angelegte, leere PostgreSQL-Datenbank umgestellt. Die vorherige Datenbank
enthielt 1.000 aktive FHIR-Ressourcen, darunter vier Patients; sie wurde nach
erfolgreicher Prüfung des Neuaufbaus entfernt. Andere Datenbanken auf demselben
Server blieben unverändert. Die früheren Inventar- und Generationszahlen in
diesem Dokument beschreiben den alten Datenbankstand.

Vor dem Wechsel wurde ein root-geschützter Custom-Format-Dump erstellt und in
einer separaten netzwerklosen PostgreSQL-Instanz erfolgreich wiederhergestellt.
Dieser Dump mit den früheren Testdaten wurde bei der oben dokumentierten
Bereinigung gelöscht. Die privaten Nachweise und die
vorherige Compose-/Datasource-Konfiguration liegen im selben geschützten
Backup-Verzeichnis. Die alte Datenbank ist gelöscht: Die alte Konfiguration
allein ist daher kein Rollback; ein anderer geeigneter Datenbank-Dump wurde
nicht nachgewiesen.

Der Neuaufbau erfolgte mit dem bisherigen HAPI-Image und V001–V003. Ein
isolierter Start aus einer leeren Datenbank bestand zuvor einen synthetischen
Patient-/Golden-Workflow mit quittierter Projektion. Live meldete V003
anschliessend `READY`, Generation `0/0`, ein Bootstrap-Job und ein Receipt,
keine offenen Jobs oder unaufgelösten Events und null Patients. Die drei
vorhandenen Subscriptions werden von HAPI beim Start angelegt. Der lokale
Worker-Fix und V004 sind nicht deployt; die offenen Recovery- und
Produktionsfreigabe-Gates bleiben bestehen.

Dies ist der Neuaufbau des bestehenden Docker-Testsystems, noch nicht die
Rocky-Linux-/Podman-/Ansible-Zielumgebung.

### Recovery-Proben 2026-12-01

Für erschöpfte Jobs liegt ein **noch nicht deployter Labor-Prototyp** in
V004 vor. Mindestens 60 Sekunden nach dem ersten Erkennen kann der Worker einen
erschöpften Job erneut einreihen; frühere Versuche, Fence und Fehlercode werden
in einem geschützten Audit festgehalten. Der Fence bleibt monoton, und bis
zur erfolgreichen vollständigen Projektion und Quittierung bleibt der Reader
blockiert. Die Option `omnilink.mdm.projection.lab-auto-retry.enabled` ist
standardmässig aus. Bei unaufgelösten Ereignissen erfolgt kein Retry.

Isolierte Tests mit synthetischen Daten bestätigten Cooldown, Audit,
Rollback, konkurrierende Wiederanläufe sowie den tatsächlichen Worker:
Ohne Option blieb der Job gesperrt, mit Option erreichte er nach erneuter
Projektion und Receipt wieder `READY`/`IDLE`. **16 gezielte Tests bestanden**;
der erweiterte vollständige Harness wurde noch nicht ausgeführt. V004 ist
nicht installiert und keine Produktionsfreigabe. Bei Installation durch eine
andere Rolle als den HAPI-Datenbankbenutzer müssen die erforderlichen
Funktions- und Tabellenrechte ausdrücklich geprüft werden.

Zwei zusätzliche PostgreSQL-Integrationstests mit V001–V003 und synthetischen
Daten bestätigen: Ein unaufgelöstes Capture bleibt auch nach Entfernen des
auslösenden synthetischen Zustands und neuer Verbindung blockiert. Ein
erschöpfter Job blockiert auch bei neuer ausstehender Arbeit und nach erneuter
Verbindung. Dazu bestanden neun Worker-Unit-Tests und der bestehende
Reader-Publikationstest: **12 Tests, 0 Fehler, 0 Skips**. Dies belegt die
Sperre, nicht deren sichere Aufhebung.

Dabei wurde ein separater Worker-Statusfehler reproduziert: Bei `READY`
meldete der Worker fälschlich `CLAIM_OUTCOME_UNKNOWN`. Die Korrektur im
Repository behandelt `READY` als leere, laufbereite Queue. Isoliert mit
synthetischem HAPI/PostgreSQL erreichte der Worker `READY`/`IDLE`, verarbeitete
danach neue Arbeit und kehrte zu `READY`/`IDLE` zurück. Die Korrektur ist
**noch nicht im Test-HAPI deployt**; der vollständige Harness wurde nach
dieser Änderung nicht erneut ausgeführt.

#### Vorgehen bei erschöpfter oder unaufgelöster Arbeit

1. Betroffene Patient-Lese- und Schreibprozesse anhalten und den Vorfall
   eskalieren. Ein Statusfehler oder eine fehlgeschlagene Statusabfrage gilt
   nicht als `READY`. Keine ungeprüften Wiederholungen bei unklarem Commit.
2. Status, Jobzustände und Eventklassifikation ausschliesslich lesend
   diagnostizieren; dafür die Abfragen in
   [README](../hapi-mdm-extension/README.md#automatic-laboratory-worker)
   verwenden. Diagnoseausgaben geschützt behandeln und keine FHIR-Payloads,
   Identifier oder Zugangsdaten in Tickets oder Logs übernehmen.
3. Ursache untersuchen und im isolierten System nachstellen. Weder Jobs
   manuell zurücksetzen oder quittieren noch Events/Receipts verändern oder
   löschen. Auch die direkte Claim-Funktion ist kein Recovery-Verfahren:
   Der Worker hält bei Erschöpfung an, die niedrige Claim-Funktion allein
   erzwingt diese globale Sperre nicht.
4. Für beide Zustände gibt es derzeit **kein abgenommenes Verfahren**, das
   die bestehende Queue sicher wieder freigibt. Der V004-Labor-Prototyp für
   erschöpfte Jobs ist nicht deployt; für unaufgelöste Ereignisse gibt es noch
   keinen automatischen Auflösungsmechanismus. Fehlerbehebung oder Neustart
   allein genügt nicht. Eine Wiederherstellung benötigt einen gesondert
   entwickelten und isoliert geprüften Plan, inklusive Datenstand,
   zwischenzeitlicher Writes und Auswirkungen auf Backups. Ein Restore in
   die laufende Datenbank erfordert separate Freigabe und Wartungsfenster.
5. Erst nach geprüfter Wiederherstellung Status `READY`, quittierte Jobs,
   Receipts, Generation und geschützte Lesewege erneut prüfen. Bis dahin
   keine Freigabe oder Umgehung der Lesesperre.

**Projektziel:** V003 kontrolliert in die HAPI-Testumgebung deployen und dort
die Leser-, Betriebs- und Rollback-Proben abschliessen. Das ist keine
Produktionsfreigabe.

V003 und die HTTP-Lesergrenze sind im isolierten HAPI-8.12-Harness geprüft;
der zuletzt vollständige Lauf bestand mit 80 Tests ohne Fehler oder Skips. Der
HTTP-Patient-Read hält den PostgreSQL-Shared-Lock bis zum Antwortende und
blockiert damit einen konkurrierenden Writer. Nach Veröffentlichung einer
neuen Projektion werden ein älterer Export-Poll, dessen Binary-URL und eine
alte Such-Folgeseite im Harness mit HTTP 410 abgewiesen. Zusätzlich wird ein
Export bei der Ressourceneinbeziehung pausiert, während ein synthetischer
Capture ausgelöst wird; nach dem Drain wird sein Poll mit HTTP 410 abgewiesen.
Das belegt noch nicht alle internen HAPI-Leser oder sämtliche Exportpfade.

**Aktueller Stand:** V003 ist am 2026-11-30 in die HAPI-Testumgebung
deployt. HAPI läuft mit dem gepinnten Extension-Image
`hapi-mdm-projection:test-cache-reuse-20261130`; Compose registriert die
Extension-Pakete und den Reader-Interceptor und aktiviert Projektion sowie
Worker explizit. Die Datenbank liegt extern auf PostgreSQL.

Die Cache-Probe zeigte die Ursache der fehlenden Wiederverwendung:
`PatientProjectionReadInterceptor.beforeCachedSearch` gab nach der
`READY`-Prüfung `false` zurück. HAPI 8.12 interpretiert das als Verbot, den
Cache überhaupt zu prüfen. Der Hook gibt jetzt nach erfolgreicher
`READY`-Prüfung `true` zurück; V003-Generationsinvalidierung und
Reader-/Writer-Locks bleiben erhalten. Der gezielte isolierte
`PatientProjectionReaderV003IT`-Cache-Test und die Liveprobe in der
Testumgebung bestanden: dieselbe synthetische Patientensuche lieferte dieselbe
Fortsetzungs-URL, die Folgeseite zunächst HTTP 200. Nach einem synthetischen
Patient-Update und dem Drain auf die neue Generation wurde dieselbe alte
Folgeseite mit HTTP 410 abgewiesen. Die synthetischen Testpatienten wurden
gelöscht und `READY` danach bestätigt.

Ein früherer Wiederholungslauf wurde unter Host-Speicherdruck mit Exit 137
während `PatientIdentifierProjectorIT` beendet. Ein späterer Gesamtlauf zeigte,
dass der Reader-Harness nach dem V003-HAPI-Start noch Projektionen drainieren
muss; der erste Versuch startete die Reader-Tests deshalb in
`BLOCKED_PROJECTION_PENDING`. Der Harness führt nun vor den Reader-Tests einen
expliziten Claim/Apply-Drain bis `READY` aus und bricht bei anderen
Blockiergründen sichtbar ab.

Der korrigierte vollständige Harness bestand am 2026-11-30 **80 Tests ohne
Fehler oder Skips**: 51 Migrations-, HAPI-, Policy-, Reconciler- und
Worker-Tests, 23 Projektor-/Merge-/Recovery-Tests, fünf V003-Reader-Tests und
ein automatisches Worker-Crash-Recovery-Szenario. Darin enthalten sind die
serverseitig synchronisierte Parallel-Merge-Probe, die History-Rewrite-Probe,
PostgreSQL-Neustart und der harte Abbruch/Wiederanlauf des automatischen
Workers. Danach wurde der Test-HAPI wieder gestartet; Metadaten und
Patient-Count antworteten auf Port 8090 mit HTTP 200.

Am 2026-11-30 wurde ein root-geschützter Custom-Format-Dump erstellt:
`/var/backups/hapi-fhir/fhir-before-v003-20261130.dump` (21,930,104 Bytes,
Modus `0600`, SHA-256
`30852dd07f2c198718dd3f40b3ef5355d09cd9f0e9aa705981c44a85562045b5`).
Der Dump wurde erfolgreich in einer isolierten, netzwerklosen PostgreSQL-
16.15-Instanz wiederhergestellt (60 öffentliche Tabellen, 78 MB). Dies
verifiziert Backup und Restore in eine separate Datenbank, nicht das
Zurückspielen über die aktuelle Testdatenbank. Der Dump wurde später bei der
oben dokumentierten Bereinigung gelöscht.

Die ursprünglichen Runtime-Dateien sind root-geschützt unter
`/var/backups/hapi-fhir/compose-before-mdm-20261130.yml` und
`/var/backups/hapi-fhir/application-before-mdm-20261130.yaml` gesichert.
Vor dem Cache-Fix-Imagewechsel wurde die aktuelle Compose-Datei zusätzlich
root-geschützt unter
`/var/backups/hapi-fhir/compose-before-cache-reuse-20261130.yml` gesichert.

V001, V002 und V003 wurden im Schema `public` transaktional installiert.
Beim initialen Deploy quittierte der Worker 13 Events mit 13 Receipts;
V003 meldete `READY`, Generation `0/0`. Nach der Cache-Liveprobe wurden die
synthetischen Schreib-/Löschereignisse ebenfalls drainiert. Metadaten und eine
durch den Reader-Interceptor geschützte leere Patient-Suche lieferten nach
dem neuen Image HTTP 200. Ein Restore in die laufende Testdatenbank wurde
nicht ausgeführt.

### Read-only Inventar 2026-11-30

Eine read-only SQL-Transaktion gegen die Testdatenbank meldete um 11:40 UTC
`READY`, Generation `34/34`, 177 Patient-Events und 177 quittierte Jobs;
unaufgelöste Events sowie offene oder erschöpfte Jobs gab es nicht. Gezählt
wurden 24 aktive Patient-Ressourcen, 12 aktive Golden-Patienten mit bestätigtem
Link, 14 bestätigte `mpi_link`-Zeilen und keine Legacy-Exportjobs. Die
Datenbankgrösse betrug 92,650,519 Bytes; `hfj_res_ver` 44,417,024 Bytes,
`hfj_resource` 811,008 Bytes, `mpi_link` 122,880 Bytes,
`omni_projection_event` 114,688 Bytes und `omni_projection_job` 98,304 Bytes.
Eine ergänzende Tokenindex-Aggregation fand 24 Identifier-Zeilen bei 15 von
24 aktiven Patients: 4 Zeilen passten zur AHVN13-Matchregel; die EPIC- und
LUKS-MDM-Matchregeln hatten je 0 Treffer. Von den übrigen 20 Zeilen wurden
2 dem EPIC-CDA-Quellsystem (auch für den `LUKS_TEST`-Technikmarker verwendet)
und 2 dem lokalen VACD-Zielkennungssystem zugeordnet. Die übrigen 16 Zeilen
verteilen sich auf 4 in lokalen Regeln, Code oder Fixtures nicht gefundene
Systeme (10 Zeilen in einem System, je 2 in drei weiteren); fehlende Systeme
und Werte: 0. Es wurden keine FHIR-Ressourceninhalte, Identifierwerte oder
System-URIs ausgegeben. Für die vier unbekannten Systeme fehlt weiterhin die
Quellsystem-Zuordnung. Die read-only Aufnahmen selbst veränderten die
Datenbank nicht.

Für die manuelle Klassifikation steht `/oid-assignment.html` bereit. Die Seite
verwendet denselben Keycloak-PKCE-Login wie der EchoSOS-Testclient. Die neue
Redirect-URI `https://middleware.local.omnilink.ch/oid-assignment.html` muss
im Keycloak-Client `app-omnilink-cardtest` freigeschaltet sein. Nach dem Login
verarbeitet die Seite ein lokal ausgewähltes Aggregat-JSON ausschliesslich im
Browser. Ein `name`-Feld im Inventar ist optional und wird als Bezeichnung
vorausgefüllt; leere Namen können in der Seite manuell ergänzt werden. Einträge
können dort erstellt, eingeordnet, korrigiert und als JSON oder Python-Snippet für
`IDENTIFIER_SYSTEM_TO_NAME` in `app/terminology/oid.py` exportiert werden.
Es gibt keine zentrale Schreib-API; weder Serverdateien noch Python-Dateien
werden zur Laufzeit geändert.
Am 2026-11-30 wurde das Middleware-Image für die Zuordnungsseite und später
erneut für den eMediplan-CDA-Teststand gebaut; der Container wurde jeweils
gezielt ohne Abhängigkeiten neu erstellt. Das vorherige Image des letzten
Wechsels ist lokal unter `python-middleware-middleware:pre-epic-cda-20261130`
als Rollback-Ziel gesichert. Smoke-Tests der `/oid-assignment.html`- und
`/keycloak-auth.js`-Routen lieferten nach dem ersten Wechsel HTTP 200.
Die Freischaltung der Redirect-URI und ein vollständiger Keycloak-Login sind
noch nicht bestätigt.

### Identifier-Neuprojektion im Test-HAPI 2026-12-01

Vor dem Eingriff wurde eine root-geschützte Datenbanksicherung erstellt und in
einem netzwerklosen PostgreSQL-Container wiederhergestellt: 69 Tabellen,
`READY`, keine offenen Jobs oder unaufgelösten Events. Backup und privater
Nachweis liegen unter `/var/backups/hapi-fhir/`; die laufende Datenbank wurde
nicht aus dem Backup wiederhergestellt.

Im bestätigten Writer-Wartungsfenster löste eine einzelne transaktional
abgesicherte No-op-Änderung an aktiven Patient-Metadaten Event 289 aus. Der
Worker prüfte den vollständigen unterstützten Patient- und MATCH-Link-Bestand
und quittierte das Event: zwei Golden Patients, null Golden-Updates. Danach
meldete V003 `READY`, Generation `52/52`, 289 quittierte Jobs und 289 Receipts,
keine offenen Jobs und keine unaufgelösten Events. Ein separater read-only
Abgleich über bestätigte aktive Links und FHIR-Reads bestätigte die
Identifier-Projektion für zwei Golden Patients und zwei Quellen, darunter drei
verwaltete Identifier; die Generation blieb währenddessen unverändert.

Dies betrifft nur die Patient-Identifier-Projektion, nicht sämtliche
klinischen FHIR-Ressourcen. Der Lauf löst keine bereits unaufgelösten Events
auf; deren sichere automatische Recovery und die Abnahme des lokalen V004-
Prototyps bleiben offen. Es ist keine Produktionsfreigabe.

### Speichergrenze im Test-HAPI 2026-12-01

Eine isolierte Kopie der geprüften Sicherung bestand mit `-Xmx768m` und einem
Containerlimit von 1.280 MiB einen Patient-Read, einen synthetischen
Patient-Write und die anschliessende MDM-Projektion bis `READY`. Wegen knappen
Hostspeichers wurde das laufende HAPI während der erfolgreichen Probe im
vereinbarten Wartungsfenster angehalten.

Im laufenden Test-HAPI ist der Java-Heap nun auf 768 MiB und der Container
auf 1.536 MiB begrenzt; das Container-Swaplimit entspricht dem Speicherlimit.
Die zusätzliche Reserve gegenüber der Probe wurde gewählt, weil HAPI nach dem
Start bereits rund 1.193 MiB benötigte. Bei der damaligen Prüfung vor dem
Datenbank-Neuaufbau lieferten Metadata und geschützte Patient-Suche HTTP 200;
MDM meldete `READY` und Generation `52/52`, ohne offene Jobs. Dies ist ein
gezielter Funktionstest, kein Lasttest; Container-OOM und
Speicherauslastung müssen weiter beobachtet werden. Die frühere Compose-Datei
ist root-geschützt unter `/var/backups/hapi-fhir/compose-before-memory-20261201.yml`
gesichert; ein Rollback erfordert ihre Wiederherstellung und eine erneute
Rekreation des HAPI-Containers.

Der Host-Swap blieb nahezu voll. Da ein vollständiges Auslagern zurück in den
RAM die verfügbare Reserve stark reduzieren würde, wurde kein `swapoff`
durchgeführt. Es wurden keine anderen Dienste angehalten.

### Operator-Recovery-Drill 2026-11-30

Für den kontrollierten Test wurde der Worker per temporärer Compose-
Überschreibung deaktiviert und HAPI neu gestartet. Eine getestete No-op-
Änderung (`res_ver=res_ver`) an einer bestehenden aktiven Patient-Metadatenzeile
erzeugte ein einzelnes pending Outbox-Event; der Status wurde
`BLOCKED_PROJECTION_PENDING` und ein Patient-Read antwortete mit HTTP 503.
Danach wurde die unveränderte Compose-Konfiguration mit aktiviertem Worker
wiederhergestellt. Der Job wurde quittiert, V003 meldete `READY` bei Generation
`35/35`, alle `178/178` Events/Jobs waren quittiert, die Anzahl aktiver
Patient-Ressourcen blieb bei 24 und der Patient-Read antwortete wieder mit
HTTP 200. Es wurden keine FHIR-Ressourcen angelegt oder gelöscht und kein
FHIR-Payload geändert: Das Receipt meldete 0 Golden-Updates bei 12 geprüften
Goldens. Das unveränderliche Event/Receipt bleibt erwartungsgemäss im Journal.
Die temporäre Compose-Überschreibung wurde entfernt.

Der Drill belegt die Wiederaufnahme einer pending Queue nach einem
Worker-Stopp, nicht die manuelle Behandlung von erschöpften/unaufgelösten
Jobs oder einen Datenbank-Crash-/Restore. Der harte Worker-Abbruch und
PostgreSQL-Neustart wurden separat im isolierten synthetischen Harness geprüft.

Der Testdeploy ist keine Produktionsfreigabe. Weitere HAPI-Leser-/Writer-
Rennen, breitere Merge-Topologien und History-Rewrite-Fälle, Identifier-
Inventar, Behandlung erschöpfter/unaufgelöster Jobs sowie ein Rollback-Restore
in die laufende Testdatenbank bleiben als Testumgebungs-Abnahme offen. Bis zu
deren Abschluss keine Produktionsfreigabe oder Produktionsübernahme.

EchoSOS-Suchantworten und `$everything`-Bundles weisen jetzt eingebettete
`OperationOutcome`s, ungültige Such-Bundles und unvollständige Suchseiten
zurück. BridgeLink prüft HAPIs `transaction-response`/`batch-response` auch
bei HTTP 2xx auf fehlgeschlagene Einträge und liefert bei unbekanntem
Commit-Status HTTP 502 mit ausdrücklichem Hinweis, nicht automatisch zu
wiederholen. PMLC und `fhir_mdm_service` wurden auf ihre vorhandene
Fail-closed-Validierung je Antwort geprüft. Ein gemeinsamer
Generationsbezug über mehrere HTTP-Aufrufe ist damit nicht bewiesen.

Nächster Block: weitere HAPI-Leser-/Writer-Rennen,
Generationenkonsistenz, Merge-/Abbruch-/History-Proben sowie
Quellsystem-Zuordnung der vier unbekannten Identifier-Systeme und
erschöpfte/unaufgelöste Job-Recovery in der Testumgebung abnehmen. Der
pending-Queue-Recovery-Drill ist erledigt; ein Rollback-Restore in die laufende
Datenbank wurde nicht ausgeführt.

### Wiedereinstiegsplan nach Tagesabschluss 2026-11-30

1. **Zustand erneut read-only prüfen:** HAPI-Erreichbarkeit, Projektionsstatus
   und Generation, offene/erschöpfte Jobs und unaufgelöste Events. Die Zahlen
   der Inventur und des Recovery-Drills sind Zeitaufnahmen, keine laufende
   Zustandsüberwachung.
2. **Identifier klassifizieren:** Redirect-URI und Keycloak-Login prüfen,
   privates Inventar in der Seite bearbeiten und die vier Quellsysteme
   fachlich bestätigen lassen. Erst bestätigte Zuordnungen in
   `IDENTIFIER_SYSTEM_TO_NAME` übernehmen und testen; keine Patientendaten,
   Identifierwerte oder das private Inventar ins Repository aufnehmen.
3. **Betriebsfälle abnehmen:** Behandlung erschöpfter Jobs und unaufgelöster
   Events zuerst isoliert mit synthetischen Daten üben und ein eindeutiges
   Operator-Verfahren dokumentieren. Keine Sperren durch Löschen, Überschreiben
   oder unbegründetes Quittieren umgehen.
4. **Konsistenz erweitern:** weitere HAPI-Leser-/Writer- und Export-Rennen
   sowie zusammengesetzte Middleware-Abfragen auf Generationskonsistenz
   prüfen; zusätzliche Merge-Topologien, Abbruch während Merge und History-
   Rewrite-Fälle abnehmen.
5. **Rollback und Freigabe:** aktuellen Backup-/Restore-Nachweis und
   Rollback-Schritte vor einer weiteren Änderung erneut prüfen. Ein Restore
   über die laufende Testdatenbank braucht eine separate ausdrückliche
   Freigabe, ein Wartungsfenster und Writer-Stopp. Ergebnisse und verbleibende
   Risiken dokumentieren; Produktionsfreigabe bleibt eine eigene Entscheidung.

### Fortschritt 2026-11-30: HTTP-200-Teilantworten

- EchoSOS lehnt HTTP-200-`OperationOutcome`s, Outcome-Einträge,
  ungültige Such-Bundles und Suchseiten mit nicht geladener Folgeseite ab.
  Beim `$everything`-Chart werden Outcome-Einträge und unvollständige
  Seiten nicht als vollständige Patientendaten ausgeliefert.
- BridgeLink validiert erfolgreiche HAPI-Transaktions-/Batch-Antworten
  einschliesslich Status und Outcomes je Eintrag. Fehlerhafte oder nicht
  eindeutig bestätigte Antworten ergeben HTTP 502; die Antwort behauptet
  keinen sicheren Rollback und rät von automatischem Retry ab.
- Regressionstestlauf: **89 Python-Tests** für EchoSOS, PMLC und
  `fhir_mdm_service` sowie **26 BridgeLink-Tests** bestanden. Ein
  requestübergreifender Generations-Snapshot bleibt offen. Kein Deploy oder
  Laborzugriff.

## Betrieb

HAPI verwaltet Golden Records für `Patient`, `Practitioner` und
`Organization`. Der HAPI-Compose-Dienst setzt `hapi.fhir.mdm_enabled=true`
und lädt `file:/app/config/mdm-rules.json` aus der schreibgeschützt
eingebundenen Datei `/opt/docker/hapi-fhir/mdm-rules.json`. Diese
Laufzeitkonfiguration liegt ausserhalb des Middleware-Repositories.

- Patient: Ein passender AHVN13-, EPIC- oder LUKS-Identifier kann einen
  `MATCH` ergeben. Ähnliche Namen plus Geburtsdatum allein ergeben nur
  `POSSIBLE_MATCH`. Vor Produktiveinsatz die konfigurierten
  EPIC-/LUKS-Identifier-Systeme gegen die echten Quellsysteme prüfen.
- Practitioner und Organization: GLN kann einen `MATCH` ergeben; Namen
  allein liefern höchstens `POSSIBLE_MATCH`. Die Kandidatensuche filtert
  bei diesen Typen auf `active=true`, bei `Patient` nicht.
- Beim Ändern der Regeln in HAPI 8.12 `candidateSearchParams[].searchParams`
  als Array angeben. Die Versionskennung muss in die bestehende
  Datenbankspalte `mpi_link.version` (`VARCHAR(16)`) passen.
- `$mdm-submit` verarbeitet Bestand asynchron und kann Golden Records
  erzeugen. Das ist kein Lesezugriff: Nur nach Freigabe ausführen und
  anschliessend die erzeugten Links kontrollieren. Im initialen Lauf
  entstanden zwölf separate Golden Records für zwölf Quellpatienten;
  es wurden keine unterschiedlichen Patienten zusammengeführt.

## Importentscheidung

Die Middleware fragt die serverweite Operation `POST /$mdm-match` mit
`resource` und `resourceType` ab. `GET /$mdm-query-links` löst bestätigte
Quell-IDs (`resourceId`) auf und listet Quellen eines Golden Record
(`goldenResourceId`). Beide Abfragen ändern keine MDM-Links.
Linkantworten mit doppelten Links oder Pflichtfeldern, ungültigen Referenzen
oder einer weiteren Ergebnisseite werden abgelehnt. Die Quellenliste wird
zusätzlich über die jeweilige eindeutige Rückverknüpfung geprüft.
Die zusätzliche Ablehnung unvollständiger oder fehlerhaft paginierter
`$mdm-match`-Antworten ist im Repository implementiert, aber noch nicht deployt.

| Ergebnis | Verhalten |
|---|---|
| Sicher, genau eine Golden ID | Golden Record referenzieren; eingehende Stammdaten nicht erneut ins Schreibbundle aufnehmen. Bestätigte Quellen derselben Golden ID zählen als ein Treffer. |
| Möglich, mehrere Golden IDs oder keine eindeutige Golden-Zuordnung | HTTP `409`. Keine willkürliche Auswahl und kein Schreibbundle aus diesem Konflikt. |
| Kein Treffer | Neuanlage im normalen Importpfad. Beim CDA-Pfad gelten zuvor die expliziten EPIC-Fallbacks für Practitioner und Organization. |
| MDM-Abfrage fehlgeschlagen oder Antwort ungültig | Importvorbereitung bricht ab; ein Ausfall wird nicht als «kein Treffer» behandelt. |

### CDA

BridgeLink ruft für `POST /v1/cda/import` die Middleware-Vorbereitung
`/cda/prepare` auf und schreibt erst das erfolgreiche Transaction-Bundle.
`/cda/convert` bleibt eine Konvertierung ohne Write. Die drei
Stammdatenidentitäten werden vor dem klinischen Mapping geklärt. Ohne
MDM-Treffer sind als exakter `System|Wert`-Fallback nur zugelassen:

- Practitioner: `urn:oid:1.2.840.114350.1.13.521.3.7.2.836982`
- Organization: `urn:oid:1.2.840.114350.1.13.521.3.7.2.688879`

Dieselbe CDA-Datei behält stabile klinische Import-Identifier, auch wenn
sich die referenzierte Patienten-ID durch MDM ändert. Eine bestehende
Procedure mit Referenz auf eine bestätigte Quelle kann als Gegenstück zur
Golden-Referenz erkannt werden und umgekehrt. Ist der Treffer nicht eindeutig, bleibt
es bei `409`. Der geprüfte Wiederholungsimport lieferte 53 Updates
(`200`), keine Neuanlagen (`201`) und keine Stammdaten-Schreibvorgänge.
Derselbe MDM-bewusste Procedure-Abgleich gilt auch für die Konvertierung
im externen VACD-Versand (`/cda/vacd/send`); Konflikte antworten dort
ebenfalls mit `409` statt `500`.

`/cda/prepare` ergänzt den Patient-Eintrag eines neuen Importbundles um einen
stabilen technischen Marker, abgeleitet aus genau einem freigegebenen
EPIC-System/Wert-Paar. Für `LUKS_TEST` ist dies
`urn:oid:1.2.840.114350.1.13.521.3.7.3.688884.100`. Fehlende oder mehrdeutige
Kennungen erfordern Prüfung; ein Konflikt wird als `409` gemeldet. Der Marker
ist pseudonym, nicht anonym. `/cda/convert` bleibt unverändert, und bei einem
bereits gematchten Patienten wird keine Stammdatenressource ergänzt oder
geschrieben. `/cda/prepare` schreibt weiterhin nicht nach HAPI; BridgeLink
führt den anschliessenden Bundle-Write aus. Eine Projektion dieses Markers
oder anderer Source-Identifier auf den Golden Patient ist im separaten
HAPI-Erweiterungsmodul implementiert und isoliert geprüft, aber noch nicht
deployt oder zum Lesen freigegeben.

### Identifier-Übernahme in Vorbereitung

HAPI übernimmt zusätzliche Source-Identifier derzeit nicht automatisch auf
den Golden Patient. Die geplante Synchronisierung soll nur bestätigte Quellen
einbeziehen und Herkunft sowie Änderungen, Unlink, Merge und Löschung
berücksichtigen. Auch bestehende Patienten sollen einbezogen werden. Convert
und Prepare bleiben schreibfrei; die technische CDA-Quelle gehört in einen
späteren Schreibpfad.

Das separate Modul `hapi-mdm-extension/` enthält eine transaktionale
PostgreSQL-Outbox, Wiederanlauf, eine gezielte Patient-/MDM-Sperrstrategie
und den versionierten V003-Leser-/Generationenvertrag. Der isolierte Harness
prüft ausgewählte direkte HAPI-REST-/MDM-Zugriffe; Middleware-/BridgeLink-
Mehrfachabfragen und weitere Rennen bleiben offen. Die Tests sind keine
Produktionsfreigabe. Das Modul enthält ausserdem einen fail-closed Guard für
Patient-Reads und die MDM-Controller-Leseoperationen. In einem isolierten
HAPI-8.12-Container mit synthetischer PostgreSQL-Datenbank wurde geprüft:
Patient-POST bleibt bei
`BLOCKED_TEST` erfolgreich (`201`), Patient-GET und -Suche sowie die echte
`$mdm-query-links`-Route antworten mit `503`. Der Controller-Proxy umgeht
interne Aufrufe des globalen `IMdmLinkQuerySvc`. Zwei synthetische Patienten
mit derselben Testkennung erhielten bei `BLOCKED_TEST` jeweils `201`; die
asynchrone HAPI-Verarbeitung erzeugte zwei `mpi_link`-Zeilen. Das bestätigt
nur diesen einfachen Schreibpfad, nicht Wiederanlauf oder alle MDM-Jobs.
MDM-Duplikat- und MDM-Link-Verlaufsrouten wurden nicht als HTTP-Endpunkte
geprüft. Die beiden HAPI-MDM-Bulk-Export-Expander prüfen vor `expandGroup` und
`expandPatient` ebenfalls den Status. Die REST-Einstiege fuer System-/Patient-/
Group-Exporte und deren Statusabfrage sind inzwischen bei gesperrtem Status
geprueft; das ist keine Freigabe der asynchronen Pipeline oder alter Downloads.
Im Erweiterungsmodul liegt nun eine versionierte PostgreSQL-V001-Migration:
Sie erfasst Patient-/History-/Tag-/Provenance- und MDM-Link-Änderungen
transaktional, reiht einen vollständigen Bestandsabgleich als Bootstrap-Job
ein und bietet persistente Claims mit Lease, Fence und begrenzten Retries.
Sie schreibt keine FHIR-Payloads und besitzt absichtlich weder erfolgreiche
Job-Bestätigung noch `READY`-Freigabe. Die Migration wird nicht automatisch
beim HAPI-Start ausgeführt; sie benötigt ein Wartungsfenster ohne Schreiber.
Die reproduzierbare isolierte Prüfung steht in
[hapi-mdm-extension/README.md](../hapi-mdm-extension/README.md).
Der vollständige Testlauf bestand mit 17 Integrationstests ohne Skips.
Er prüfte auch den Erhalt eines Jobs samt Lease bei geordnetem
PostgreSQL-Neustart. Mit der echten V001-Funktion und dem aktuellen Guard
blieben Patient-POST (`201`), -PUT (`200`) und asynchrone MDM-Link-Erzeugung
möglich; Patient-GET, -Suche, -History und `$mdm-query-links` lieferten bei
`BLOCKED_CAPTURE_ONLY` jeweils `503`. Dies ist keine Crash-/Restore-Abnahme
und allein kein Nachweis einer fertigen Golden-Projektion.

V002 ergänzt jetzt einen standardmässig deaktivierten Golden-Identifier-
Projektor: vollständiger Source-/MATCH-Abgleich unter begrenzten Sperren über
den sieben Inputtabellen, versionsqualifizierte HAPI-DAO-Updates und atomare
Bestätigung des einzelnen Outbox-Jobs mit unveränderlichem Receipt.
Die Projektion ist auf 1000 Patient-Zeilen und eine vollständige MATCH-Seite
mit höchstens 1000 Links begrenzt. Ein separat aktivierbarer automatischer
Worker ist implementiert; einen produktiven Steuerendpunkt gibt es nicht.
Auch nach vollständigem Drain
bleibt die Lesesicht mit `BLOCKED_READER_NOT_PUBLISHED` gesperrt.

Die echten HAPI-Prüfungen zeigen Identifier-Ergänzung/-Änderung, NO_MATCH,
Löschung, No-op-Konvergenz, Receipt-Replay nach verlorener Antwort und
gemeinsamen Rollback von Golden-Update und Ack bei Abschluss-/Commitfehlern.
Zum damaligen V002-Stand bestand der vollständige Lauf mit 72 Tests ohne
Fehler oder Skips:
27 V001-Integrationstests, 23 Reconciler-/Manual-Policy-/Worker-Unit-Tests,
21 V002-Projektor-/Recovery-/Merge-Prüfungen und ein automatisches Worker-Szenario.
Konkurrierende Source-/Link-Schreiber warten auf den Snapshot. Ein wartender
HAPI-Link-Schreiber kann danach einen Versionskonflikt erhalten und benötigt
einen frischen Versuch. Die grobe Tabellensperre ist keine Verfügbarkeits- oder
Performancefreigabe.

Der Worker bleibt standardmässig aus. Zusätzlich zum Projektor benötigt er
`omnilink.mdm.projection.worker.enabled=true`; die laufende Laborkonfiguration
wurde nicht geändert. Er verarbeitet seriell höchstens einen Job pro Tick
(eine Sekunde Pause), nutzt eine 30-Sekunden-Lease und plant bestätigte
Fehlversuche mit fünf Sekunden Abstand erneut ein. Nach fünf Claims oder bei
unaufgelöstem Capture bleibt die Verarbeitung zur Prüfung gesperrt.

Bei unklarem Apply-Ausgang sperrt eine separate Recovery-Transaktion den Job
und prüft anschliessend das Receipt mit einem frischen SQL-Snapshot. Ein
bereits bestätigter Commit wird nicht als Fehler zurückgeschrieben. Nur eine
weiterhin eigene, lebende Lease ohne Bestätigung darf in den Retry-Zustand
wechseln. Unklare Claim-/Recovery-Antworten werden nicht blind wiederholt.
Im isolierten Harness wurde der automatische HAPI-Worker während des
Abschlusses hart beendet: Lease und fehlendes Ack blieben nachweisbar;
nach Neustart wurde der Job mit neuem Fence abgeschlossen. Ein erzwungener
Dauerfehler führte zum begrenzten Retry-Ausschöpfen ohne falschen Golden-Write
oder Leserfreigabe. Das ist keine Datenbank-Crash-/Restore-Abnahme.

Gemäss der gewählten Policy werden explizit manuell gepflegte Golden-Kennungen
gezielt geschützt; Quellkennungen bleiben quellengebunden. Ein separater
global registrierter Schreibinterceptor erhält bereits als manuell markierte
Identifier samt Metadaten auch beim nativen HAPI-NO_MATCH-Neuaufbau. Der
Read-Guard wird dafür nicht globalisiert. Manuelle Kennungen können über einen
kontrollierten internen Java-Schreibkontext markiert, geändert und entfernt
werden. Ein produktiver Editor/Steuerendpunkt wurde nicht ergänzt; öffentliche
Golden-PUTs bleiben durch HAPI mit `403` gesperrt.

Normale Golden-Merges und Merges mit manuell vorgegebenem Ziel-Payload sind
jetzt mit der echten HAPI-Implementierung geprüft. Ein auf den synchronen
Merge begrenzter interner Kontext überträgt ausschliesslich bereits
klassifizierte manuelle Kennungen auf den verbleibenden Golden. Er prüft
gespeicherte IDs/Versionen, erlaubt den nativen Zwischenschritt der reinen
Golden-Tag-Entfernung und wird auch bei Fehlern aufgeräumt. Konflikte zwischen
manueller Ownership, nativen Kennungen oder Metadaten werden vor den
delegierten Merge-Schreibvorgängen abgewiesen, nicht automatisch aufgelöst.

Die MATCH-Quellen werden dem Ziel-Golden zugeordnet; gemeinsame projizierte
Kennungen erhalten zusammengeführte Quellprovenienz. Ein anschliessendes
echtes NO_MATCH entfernt nur den gelösten Quellbeitrag; die verbleibende
Quelle und beide manuellen Golden-Kennungen bleiben erhalten. Wenn HAPI beim
Neuaufbau die Extensions eines weiterhin vorhandenen, zuvor verwalteten
Schlüssels verliert, bleibt dessen bekannte Ownership erhalten. Der nächste
Projektionslauf setzt die Provenienz auf die aktuell bestätigten Quellen.
Unklassifizierte Altkennungen werden dadurch nicht übernommen.

Bestehende unklassifizierte Kennungen werden nicht pauschal als manuell
übernommen und benötigen vor dem Rollout eine explizite Zuordnung. HAPI kann
solche unklassifizierten Werte beim Neuaufbau weiterhin entfernen. Beim Löschen
der letzten Quelle kann der verwaiste Golden entfallen; gelöschte Ressourcen
werden nicht wiederhergestellt. HAPIs Merge-Metadatenpfad kann separate
Transaktionen enthalten: Konkret war die native Duplikat-Link-Löschung mit
`REQUIRES_NEW` ein nachgewiesener Teil-Commit bei späterem Merge-Fehler.
Ein gezielter Adapter führt diese Löschung ausschliesslich innerhalb des
geschützten Patient-Merge-Kontexts in der bestehenden Transaktion aus.
Ausserhalb dieses Kontexts bleibt der native Transaktionspfad unverändert.

Fehler nach dem nativen Merge und beim verzögerten Commit rollen nun beide
Golden-Snapshots samt Tags, sämtliche Links und Capture-Ereignisse gemeinsam
zurück, auch bei vorhandenen Duplikat-Links. Ein frischer Versuch gelingt.
Bei absichtlich verlorener Antwort nach erfolgreichem Commit bleibt der
Redirect bestehen; eine blinde Wiederholung wird ohne weitere Datenänderung
abgewiesen. Eine serverseitig synchronisierte Probe zweier gleichzeitiger
Merges in dasselbe Golden bestand; bei einem atomar fehlgeschlagenen Request
gelang der Retry nach Abschluss der Konkurrenz. Eine Änderung an einer
historischen Patient-Version wurde ebenfalls als Metadaten-Event erfasst und
ohne Payload-Erfassung auf den aktuellen Golden-Zustand angewendet. Weitere
Merge-Topologien, History-Rewrite-Pfade, Abbruch während eines Merges und
echte Datenbank-/Restore-Fehler benötigen weiterhin eigene Abnahmen.

Der REST-Leseschutz prüft bekannte Patient-Leseoperationen zusätzlich vor
der Handler-Ausführung. Damit liefern auch leere Suchen und reine Zählabfragen
(`_summary=count`, `_count=0`) bei gesperrtem Projektionsstatus `503`.
Auch die systemweite History wird vorab geprueft. Die echten System-/Patient-/
Group-`$export`-Einstiege sowie GET-/POST-`$export-poll-status` liefern bei
gesperrtem Status `503`, ohne einen Exportjob einzureihen. DELETE zur
Export-Stornierung bleibt beim nativen Handler; geprueft ist dessen
`404` fuer eine nicht vorhandene Test-Job-ID, nicht eine echte Stornierung.

Reine Source-Schreib-Bundles funktionieren wieder: Native Schreib-Unteraufrufe
erben zwar BATCH/TRANSACTION, werden aber anhand ihres nativen Unteraufruftyps
und HTTP-Schreibverbs erkannt. Das gibt nachfolgende GETs nicht frei.
In gemischten Bundles liefert HAPI die gesperrte Zaehlabfrage als einzelnen
`503`-OperationOutcome ohne Ressource/Count innerhalb einer HTTP-`200`-Antwort;
vorherige Schreibvorgaenge koennen dabei nativ bereits committen. Der aeussere
HTTP-Status allein belegt deshalb keinen erfolgreichen eingebetteten Read.
Bedingte Creates duerfen vorhandene Sources weiterhin zurueckgeben, jedoch
keine vorhandenen Goldens oder Golden-Redirects am Guard vorbeischleusen.
Nachgelagerte native Antwort-Callbacks erhalten ebenfalls eine transaktionale
Statuspruefung statt eines Fehlers wegen fehlender Transaktion.

Die Vorabchecks und V003-Proben belegen noch keine vollständige konsistente
Leserfreigabe über alle Such-, Cache-, Paging- und asynchronen Exportpfade.
V003 prüft ausgewählte HAPI-HTTP-Leser, Exportgenerationen und alte
Export-/Binary-URLs im isolierten Harness; Generationwechsel während eines
laufenden Exports, weitere interne HAPI-Leser und zusammengesetzte
Middleware-Abfragen bleiben offen. Im Labor gibt es weiterhin kein `READY`.

Insbesondere sind ausstehende oder fehlgeschlagene Projektionen nicht als
aktuell auszugeben. V003 ist inzwischen ausschliesslich in der HAPI-
Testumgebung deployt und `READY`; das ist keine Produktionsfreigabe.
Operative Freigabe und Behandlung erschöpfter/unaufgelöster Jobs, tatsächlich
ausgeführter Labor-Bestandsabgleich, vollständige Leserabdeckung samt
Veröffentlichungsgrenze, weitere Merge- und History-Rewrite-Pfade sowie
Restore-/Deployment-Rollback fehlen weiterhin. **Die Identifier-Übernahme
ist nicht für produktives Lesen freigegeben.**

Arbeitsstand und nächste Schritte für den 2026-11-27:
[Tagesabschluss und Wiedereinstieg](project-memory.md#tagesabschluss-2026-11-27-v003-leserprotokoll).

### EchoSOS: Import und schreibfreie Notfallansicht

- **Import:** `POST /v1/echosos/resolve` bzw. der Browserpfad über
  `/echosos/import` bietet bei prüfbaren möglichen Treffern einen
  Bestätigungsdialog. Erst nach unabhängiger Identitätsprüfung und
  Bestätigung wird das Importbundle für den gewählten Golden Patient
  erstellt. BridgeLink bleibt der Schreibpfad.
- **Lesesicht:** `GET /echosos/fhir/Patient/{id}/$mdm-everything` liefert
  die Akte des Golden Patient plus seiner bestätigten Quellen. Dedupliziert
  wird nach Ressourcentyp und ID. Die gespeicherten FHIR-Referenzen bleiben
  unverändert. Unvollständige Abfragen ergeben keine Teilakte.
- **Notfall-POC:** Die Suche zeigt pro bestätigter Golden ID einen Treffer.
  Bei einem mehrdeutigen QR-Treffer erscheint derselbe Bestätigungsdialog.
  Die Bestätigung erzeugt nur das Notfall-JSON, keinen Import und keinen
  MDM-Link. Das Notfall-JSON enthält keine Impfungen.

Die Review-ID ist einmalig, fünf Minuten gültig und an Scan,
Keycloak-Identität und Verwendungszweck (Import oder Notfall) gebunden.
Abbrechen sendet keine Bestätigung. Siehe [EchoSOS zu FHIR](./echosos-fhir.md)
für die Browser- und API-Abläufe.

## Prüfung und Fehleranalyse

- `409` bei möglichen Treffern: Kandidaten und bestätigte Quell-/Golden-Links
  prüfen. Übereinstimmende Demografie allein ist keine bestätigte Identität.
- `409` bei CDA-Identifiern: Prüfen, ob ein einziger inhaltsgleicher Treffer
  existiert. Vorhandene Dubletten werden durch einen Reimport nicht bereinigt.
- Für einen Wiederholungsimport in Testumgebung die Eintragsstatus und
  Ziel-IDs beider Antworten vergleichen. Für die EchoSOS-Lesesicht Quelle
  und Golden ID getrennt abfragen: Erwartet werden dieselbe Golden ID und
  dieselben klinischen Ressourcen ohne Umschreiben gespeicherter Referenzen.
- Keine Patienten-Payloads, QR-Dateien, Tokens oder realen Identifikatoren
  in Tickets, Logs oder Git aufnehmen.
