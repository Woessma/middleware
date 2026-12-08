# Backlog

Stand: 2026-12-08

## SwissHDS Terminology Provider als Remote-Terminology-Service evaluieren

Zentraler CH-Terminologieserver des BAG
(`https://swisshds.r.c.bag.admin.ch/terminology/fhir`, CH Term); die
Projectathon-2026-Testfälle ([Wiki Edition 2026](https://github.com/SwissHDS/swiss-hds-terminology-provider/wiki/Edition-2026))
decken genau unseren VACD-Pfad ab (`$expand`/`$validate-code` auf
`ch-vacd-vaccines-vs`, `$lookup` Swissmedic, `$translate` SM↔SCT).

- [ ] Zugang klären („Get Access" im Wiki; aus dem LAB aktuell 403 am
      Azure Application Gateway) — evtl. sind die SwissHDS-Lab-Credentials
      ([docs/swissHDS/](swissHDS/)) bereits gültig
- [ ] Bruno-Collection des Projectathons gegen den Server laufen lassen
      (Validate Setup + term001–term005)
- [ ] Klinischen HAPI per `hapi.fhir.remote_terminology_service` anbinden
      und prüfen, ob die ~40 beratenden ValueSet-Warnungen des
      VACD-`$validate` damit echt validiert werden
- [ ] `$translate` (ConceptMap `ch-vacd-vaccines-sm-sct-cm`) als Ersatz/
      Ergänzung der eigenen SM↔SCT-Mappings im Epic→VACD-Konvert bewerten
- [ ] NICHT: den [SwissHDS-HAPI-Fork](https://github.com/SwissHDS/hapi-fhir)
      selbst betreiben — öffentliche Entwicklung seit Okt 2026 eingestellt
      (README-Notice), Dienst konsumieren statt Fork pflegen

## MDM-Identifier-Übernahme

- [x] V001-Capture/Outbox, V002-Projektor, Worker und ausgewählte native
      Merge-/Unlink-/Rollback-Pfade isoliert implementieren und prüfen.
      Letzter vollständiger Harness: 72 Tests, keine Fehler oder Skips.
- [ ] Vollständige konsistente Leserfreigabe für HAPI-REST-/MDM und
      Middleware/BridgeLink umsetzen. Paging/Cache, Include/Revinclude,
      History, asynchrone Exporte und bestehende Binary-Downloads erhalten
      und absichern; Vorabchecks nicht mit positiver Veröffentlichung verwechseln.
- [ ] EPIC-Namensräume ausdrücklich konfigurieren und technische CDA-Quellen
      idempotent über eindeutige bestätigte Golden-Zuordnungen anbinden.
- [ ] Merge-Parallelität, Abbruch während Merge und History-Rewrite prüfen;
      bestehende Golden-Kennungen explizit klassifizieren und Operator-Recovery
      für erschöpfte/unaufgelöste Jobs bereitstellen.
- [ ] Bestandsabgleich, Lasttests, echte Restore-/Rollback-Probe und
      kontrolliertes Labor-Deployment vorbereiten.

Die Identifier-Übernahme ist noch nicht produktionsreif oder deployt.
Wiedereinstieg: [Tagesabschluss 2026-11-26](project-memory.md#tagesabschluss-2026-11-26-mdm-arbeitsstand-und-wiedereinstieg).

## Medikation und Validierung: aktueller Abschluss

- [x] Interner Husky-Dienst fuer CDA sowie separate PMLC-/VACD-Profilpruefung
- [x] PMLC-Vorschau aus aktiven HAPI-Statements mit lokaler Keycloak-Pruefung
- [x] Import- und EPR-Ausgabemapping getrennt korrigiert, Altbestand unveraendert
- [x] Verpflichtendes finales Medikations-Importgate in der Middleware deployt
- [x] Erfundene Swissmedic-Codes und pauschale COVID-Marken-/CVX-Zuordnung entfernt
- [x] Fehler-/Warnungsanzeige mit expliziter Profilangabe oder gekennzeichnetem Kontext
- [ ] CDA-BridgeLink-Route auf `/cda/prepare` aktivieren: Templates/Channel speichern,
      redeployen und Gate einschliesslich Fehlerfall Ende-zu-Ende pruefen
- [ ] Original-CDA nach Impfcodekorrektur erneut in der Werkbank pruefen
- [ ] PMLC-PDF/A und QR sowie fehlende medizinische Pflichtangaben ergaenzen,
      bevor eine profilkonforme EPR-Ausgabe freigegeben wird
- [ ] Passende CDA-Erweiterungsschemas/Schematrons fuer die untersuchten
      EPIC-/AT-Templateversionen installieren; Basis-XSD ist keine Profilfreigabe

## Aktueller Stand

Die Middleware deckt den produktiven CDA-zu-FHIR-Pfad, CH-VACD sowie eMediplan-
Import aus Text, PDF und Bild ab. GLN-Verordner werden als CH-Core-Practitioner
mit optionaler refdata.ch-Anreicherung abgebildet. Der Matrix-Bot importiert
eMediplan- und CDA-Dokumente nur nach erfolgreicher Absender-Patienten-Pruefung.
Der Backlog konzentriert sich auf offene Clinical-Note-Erweiterungen,
UMZH-Sendemodell, API-Struktur, Terminologiepflege und Testabdeckung.

## Reader und Refdata

- [x] Automatisierter Refdata-Partner-Refresh (2026-11-18): Middleware laedt das
      offizielle Partner-Zip via `POST /admin/api/refdata/refresh` von
      api.refdata.ch, validiert NAT/JUR und ersetzt die Dateien atomar im
      persistenten Volume (`REFDATA_DATA_DIR`); SQLite-GLN-Index wird beim
      naechsten Lookup neu aufgebaut. Taeglicher Trigger ueber den
      BridgeLink-Channel `Refdata_Partner_Refresh` (02:00 UTC), Snapshot unter
      `bridgelink/Refdata_Partner_Refresh.xml`. Die XML-Dateien sind nicht mehr
      im Image gebuendelt.

- [x] eRezept & eMediplan Reader mit lokalen PDF-/Bildvorschauen,
      getrennten QR-/Metadaten-Ergebnissen und Original-/FHIR-JSON-Download
- [x] Reader umbenannt; `/erezept-reader.html` und `/qr-reader.html` bleiben Aliase
- [ ] DB-Administrator stellt `omnilink_refdata` und getrennte Importer-/Leserrollen bereit;
      aktuelle CloudBeaver-FHIR-Rolle hat keine Datenbank-Erstellungsrechte
- [ ] Refdata-XML-Datenmodell und Streaming-Import mit GLN-Index, Datenstand,
      validierter atomarer Aktualisierung und Rueckfall auf vorherigen Bestand umsetzen
- [ ] Lokalen Refdata-Lookup in die Middleware integrieren; Registerstatus und
      Berechtigung nicht mit einer gueltigen GLN-Pruefziffer gleichsetzen
- [ ] Aktualisierung, kontrollierte externe Abfragen, Fehler-/Veraltungsregeln
      sowie Backup/Restore festlegen und testen
## CH VACD Immunization Administration

- [x] `/cda/vacd/convert` als `Bundle.type=document` umgesetzt
- [x] CH-VACD Bundle-, Composition- und Immunization-Profile gesetzt
- [x] Composition als erstes Bundle-Entry und UUID-Identifier umgesetzt
- [x] Bundle-Referenzen auf `fullUrl` normalisiert
- [x] generische, nicht referenzierte CDA-Ressourcen aus dem VACD-Pfad entfernt
- [x] Quell-Impf-Codings erhalten; keine kuenstlichen Swissmedic-Produktcodes erzeugen
- [x] VACD-Regressionstests für Profilierung, Filterung und Referenzauflösung ergänzt
- [x] CH-VACD 6.0.0 im internen HAPI vorhanden und im Husky-Dienst lokal gebuendelt
- [ ] zusätzliche Swissmedic-Produktmappings für FSME und weitere Impfstoffe fachlich verifizieren

Neu seit 2026-07-30:

- EPIC-CDA Medikation End-to-End stabilisiert (`cda/import` -> FHIR -> `fhir/medications/epic-cda/from-server?patient_id=<id>&count=100`).
- MedicationReference-Rewrite fuer eMediplan-Import bei Upsert-ID-Wechsel korrigiert.
- `recordTarget` im EPIC-CDA mit erweiterten Patientendaten ergänzt.
- EPIC-Medikations-Export wieder auf CDA-EPIC-kompatibles List-Layout zurueckgestellt (`title=EPIC Medication Export`, `section/title=Medications`, `moodCode=EVN`).
- CH-EMED-nahes Medication-Enrichment eingebaut (Profil-Meta + optionale Felder `form`, `ingredient`, `strength` aus Mapping).
- Clarification: Compendium-/Produktanreicherung liegt in `Medication`, nicht in `MedicationStatement`.
- eMediplan-QR aus PDF/Bild fuer Convert und Import umgesetzt.
- `PrscbBy` als gueltige GLN geprueft und mit OID `urn:oid:2.51.1.3` als CH-Core-Practitioner abgebildet; Freitext bleibt `informationSource.display`.
- refdata.ch Partner-API fuer optionale Name-/Adressanreicherung von GLN-Practitionern angebunden.
- Matrix-Bot fuer eMediplan und CDA mit blockierender Identitaetspruefung, privaten Zwei-Personen-Raeumen und Self-Service-Profilpflege umgesetzt.
- Beratende CH-EMED-Validierung `POST /emediplan/validate` (2026-11-06): transformiert eine Pruefkopie des konvertierten Bundles in die CH-EMED-Struktur (contained Medication, UUID-Identifier, PractitionerRole) und prueft sie intern mit HAPI gegen deklarierte Profile plus striktes `ch-emed-medicationstatement` 6.0.0; Convert-/Importwege und deren blockierende Pruefung bleiben auf der CH-Core-Struktur. Eingaben wie Convert inkl. PDF/Bild mit eMediplan-QR; eigene Werkbank-Use-Cases fuer Text und QR-Datei. Plan-Autoren-GLN (`Auth`) dient als informationSource-Fallback ohne `PrscbBy`.
- ch-pract-1-Befund aus realem Validierungslauf behoben (2026-11-06): refdata-angereicherte Practitioner erhalten strukturierte `family`/`given`-Namen statt nur `text`; ohne bekannten Nachnamen wird kein HumanName gesetzt, damit die blockierende Importpruefung nicht faelschlich abweist.
- Erkenntnisse auf alle Use Cases uebertragen (2026-11-06): CDA-Medikationsmapper codiert GTINs zusaetzlich mit `urn:oid:2.51.1.1` und loest eingehende OID-GTINs ueber das Terminologie-Mapping auf; Dublettenabgleich matcht auch OID-GTIN-Codings; refdata-Practitioner-Enrichment setzt keinen text-only-HumanName mehr (ch-pract-1); EchoSOS-Importbundles erhalten generierte Narrative (dom-6).

## UMZH Connect

- [x] `/cda/umzh/convert` mit Stages `initial|updated|completed`
- [x] `target=sandbox-placer` für sandbox-kompatible absolute Referenzen
- [x] `/cda/umzh/send` für Convert+Versand an externes FHIR-Ziel mit Versandreport
- [x] Unit-Tests für Convert-Stages und Send-Service
- [ ] Outbound-Authorization nicht nur als Query, sondern zusätzlich als Header-Eingang standardisieren
- [ ] Optionaler Batch-/Transaction-Versandmodus für Zielsysteme ergänzen, die kein einzelnes `PUT ResourceType/{id}` bevorzugen

## Clinical Notes

Status: In Umsetzung

- [x] Clinical Note Domain Model erstellt
- [x] Clinical-Note-Extraktion aus CDA-Sections umgesetzt
- [x] `DocumentReference`-Builder umgesetzt
- [x] `Binary`-Abbildung fuer Anhaenge umgesetzt
- [x] Narrative und Attachment-Tests fuer Clinical Notes erstellt
- [ ] DiagnosticReport als zusaetzliche oder alternative Abbildung fachlich festlegen
- [ ] DiagnosticReport-Mapping nur dort einfuehren, wo echte Befundlogik vorliegt

## Bundle und Import

- [x] Bundle-Dedupe fuer unterschiedliche `POST`-Eintraege korrigiert
- [x] Einzelressourcen vor dem Import automatisch als Transaction-Bundle verpackt
- [x] Dokumentbundles vor dem Import in Transaction-Bundles ueberfuehrt
- [x] Fehlende Transaction-Requests anhand von Ressourcentyp und ID ergaenzt
- [x] Referenzressourcen-Update per Lookup und `PUT ResourceType/{id}` umgesetzt
- [x] Deterministischer Upsert fuer Organization und Practitioner umgesetzt
- [x] Bestehende Test-Dubletten in HAPI gezielt bereinigt
- [x] MedicationReference-Rewrite bei geaenderter Medication-ID (Upsert) abgesichert
- [x] CH-Core-Practitioner aus gueltiger eMediplan-`PrscbBy`-GLN mit OID-System und refdata-Anreicherung abgesichert
- [ ] Importverhalten fuer weitere Ressourcentypen explizit testen
- [ ] Fehlerbilder aus HAPI-Antworten einheitlicher auf API-Fehler abbilden
- [x] EchoSOS-QR/PKPass-Auswahlen fuer Allergien samt Reaktionen und Vorgeschichte dekodieren und als `AllergyIntolerance`/`Condition` persistieren
- [x] EchoSOS-Blutgruppe als LOINC-Observation und bis zu drei Notfallkontakte in `Patient.contact` persistieren
- [x] Explizite EchoSOS-Organspende-Zustimmung/Ablehnung als `Consent` persistieren; fehlender Schweizer Registereintrag ist keine Ablehnung
- [ ] EchoSOS-Medikamentenauswahlen und Freitext in geeignete FHIR-Ressourcen ueberfuehren
- [x] Bestehende CareTeam-PCP-Teilnehmer bei CDA-Reimport erhalten
- [ ] TX-Validierung fuer Pharmacode-NamingSystem ueber eine passende Schweizer Terminologiequelle ergaenzen

## EPIC Medication Reconciliation

- [x] `effectiveDateTime` -> CDA `effectiveTime/low`
- [x] FHIR `doseAndRate.doseQuantity` -> CDA `doseQuantity`
- [x] Klinisch nutzbare Notizen als CDA `entryRelationship` Kommentar
- [x] CDA `translation`-Codes beim Import erhalten und im Export wiederverwenden
- [x] Verordner in der fachlichen Medikationszusammenfassung mit GLN-Status anzeigen
- [ ] Route/Frequency noch strukturierter exportieren, falls im FHIR-Bestand vorhanden
- [ ] Optionalen Fallback fuer `nullFlavor=UNK` + `originalText` im Export evaluieren

## API und Struktur

- [ ] `app/main.py` in Router und schlankere Service-Grenzen zerlegen
- [ ] Legacy-/Debug-Code in `main.py` reduzieren oder kapseln
- [ ] Endpunkt-Dokumentation fuer Dateiupload, `raw_xml` und Raw-Body vereinheitlichen

## Testabdeckung

- [x] Tests fuer Bundle-Dedupe vorhanden
- [x] Tests fuer Clinical Notes vorhanden
- [x] Tests fuer Referenzressourcen-Services vorhanden
- [x] Regressionstests fuer Patient- und Practitioner-Dedupe vorhanden
- [ ] End-to-End-Tests fuer `/cda/convert` und `/cda/import` mit realistischen CDA-Beispielen erweitern
- [x] Regressionstests fuer `/cda/vacd/convert` mit CH-VACD-Dokumentstruktur ergänzt
- [x] Regressionstest fuer CH-Core-Practitioner mit GLN-OID aus eMediplan ergaenzt
- [ ] Zusaetzliche Profilvarianten fuer Mappings absichern

## Spaeter

- [ ] Social-History-Mapper: `DUPLICATE OBSERVATION IDENTIFIER` beheben — das
      EPIC-CDA erzeugt drei Observations mit identischem Identifier-Hash
      (`cda-import-social-history`); vermutlich fehlt ein unterscheidendes
      Merkmal (Code/Zeilenindex) im Hash. Beobachtet am 2026-10-30 im Live-Log.
- [ ] CDA-Convert Option C: Conditional Update per Identifier im Bundle
      (`PUT Patient?identifier=...`) statt lokal vergebener UUIDs — eliminiert
      den Edge Case, dass mehrfaches Konvertieren eines neuen Patienten vor dem
      ersten Import unterschiedliche IDs erzeugt.
- [ ] BridgeLink Destination 99: Writer-Logging aufraeumen (loggt
      `responseStatusCode=null`, da es vor dem Response Transformer laeuft).
- [ ] US-Core-Ausrichtung priorisieren, sobald fachlich benoetigt
- [ ] HL7v2-Pfad produktiv vervollstaendigen oder klar abgrenzen
