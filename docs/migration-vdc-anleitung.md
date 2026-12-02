# Migrationsanleitung: OmniLink LAB → Zielarchitektur vDC

Stand: 2026-12-02 · Grundlage: `omnilink-management-summary (3).pdf`
(Angebote LFQ-003551 bis LFQ-003558) sowie der LAB-Stand nach der
MPI-Trennung vom 02.12.2026.

## 1. Ziel und Ausgangslage

Das heutige LAB (ein Host, Docker Compose) wird in ein virtuelles
Datacenter (vDC) bei Infomaniak überführt: Rocky Linux 10 gehärtet,
Podman mit systemd, eine VM pro Aufgabe, Ansible aus LFOps mit Inventar
im GitLab der Post. Die Anwendungslogik (Channels, Middleware) bleibt
in der Verantwortung von Post Sanela.

Die Zweiserver-Architektur des LAB entspricht bereits dem Zielbild:

| LAB heute | Zielarchitektur (vDC) |
| --- | --- |
| Cloudflare → `api.omnilink.ch` | Firewall + eigener Reverse Proxy (Apache httpd), TLS endet in der Schweiz |
| BridgeLink-Container `:8443`, Channel Rev. 117 | Integration-Engine-VM (BridgeLink, Open Integration Engine prüfen) |
| `python-middleware :8000` | Middleware-VM (übernommen) |
| `hapi-fhir :8090`, DB `omni_fhir_lab` | FHIR-Server-VM (HAPI FHIR, übernommen) |
| `hapi-mpi :8091`, DB `omni_mpi_lab` | MPI-VM (Kandidat HAPI FHIR MDM, im LAB belegt; JeMPI-Ersatz) |
| PostgreSQL `postgres.local:5433` | Daten-VM (PostgreSQL) |
| Portainer, CloudBeaver | entfällt; Zugriff per VPN und SSH-Tunnel |

Diagramm: `docs/diagrams/mpi-zielarchitektur.svg`.

## 2. Voraussetzungen

1. vDC bei Infomaniak provisioniert; VMs gemäss Maschinenliste des
   Management Summary (Eingang, Applikation, Daten, Infrastruktur).
2. Ansible-Rollen aus LFOps, Inventar und Playbooks im GitLab der Post;
   kein manueller Zustand auf den VMs («eine defekte VM wird aus Ansible
   neu gebaut und aus dem Backup befüllt»).
3. DNS-Zonen und Zertifikate für die Umgebungs-Hostnamen (Gateway,
   Middleware, FHIR intern); Keycloak-Realm mit den benötigten Clients.
4. Site-to-Site-VPN für Kundensysteme (OpenVPN; IPsec nur wenn nötig).
5. Zugriff auf die Repos: Middleware (`middleware.git`), BridgeLink-
   Channel Rev. 117 (`bridgelink/api_route_dispatcher.xml`).
6. **Deploy-Paket im Repo:** `deploy/` enthält die validierten Vorlagen
   für alle folgenden Phasen (SQL, Podman-Quadlets, `mdm-rules.json`,
   Seed-Skript); Details in `deploy/README.md`.

## 3. Phase 1 — Datenbanken (Daten-VM)

1. PostgreSQL installieren (Ansible-Rolle), nur aus dem Applikations-
   Netz erreichbar.
2. Datenbanken und **getrennte Rollen ohne Superuser** anlegen
   (im LAB laufen beide DBs noch unter dem Superuser `fhir` —
   nicht übernehmen). Vorlage: `deploy/db/01_roles_databases.sql`
   (Rollen `fhir_clin`/`fhir_mpi`, DBs `omni_fhir`/`omni_mpi`,
   PUBLIC-CONNECT entzogen); Passwörter aus Bitwarden.
3. Backup einrichten: täglich, GPG-verschlüsselt auf Infomaniak Swiss
   Backup, 14 Tage, inklusive Dumps **beider** Datenbanken.
   **Wichtig:** `omni_mpi` ist backup-pflichtig — manuelle
   Review-Entscheide (`MATCH`/`MANUAL`) existieren nur dort und sind
   nicht aus dem klinischen Bestand reproduzierbar.

## 4. Phase 2 — FHIR-Server-VM und MPI-VM

Beide VMs betreiben HAPI FHIR als Podman-Container (systemd-Unit aus
Ansible). Fertige Quadlet-Vorlagen: `deploy/hapi-fhir/hapi-fhir.container`
und `deploy/hapi-mpi/hapi-mpi.container` (inklusive
`application.yaml.example` je Server); sie entsprechen 1:1 den erprobten
LAB-Konfigurationen.

**FHIR-Server-VM (klinisch):**

1. HAPI ohne MDM; `application.yaml` mit Datasource `omni_fhir`
   (Rolle `fhir_clin`), Hibernate Search deaktiviert wie im LAB.
2. Implementation Guides: CH Core 6.0.0 und CH Term 3.3.0 im Modus
   `STORE_AND_INSTALL`.
3. **Seeding (zwingend, Teil des Ansible-Playbooks):** Nach jedem
   leeren Aufbau `deploy/seed/seed-iso21090.sh <fhir-base-url>`
   ausführen (idempotent, mit Verifikation). Es spielt
   `iso21090-codedString|5.3.0-ballot-tc1` ein; ohne diese Definition
   scheitern CDA-Importe mit HTTP 422
   (`SLICING_CANNOT_BE_EVALUATED`).
4. Bekanntes Verhalten: ValueSet-Vorberechnungsjobs scheitern mit
   `HSEARCH800001` (Hibernate Search aus); kein Blocker.

**MPI-VM:**

1. HAPI mit `mdm_enabled: true` und den Regeln `ch-golden-v1`
   (versioniert unter `deploy/hapi-mpi/mdm-rules.json`); keine IGs,
   keine Projektions-Extension.
2. `application.yaml` mit Datasource `omni_mpi` (Rolle `fhir_mpi`).
3. **Netzwerk: Der MPI ist ausschliesslich aus dem Applikations-Netz
   erreichbar** (Middleware, Integration Engine). Kein Routing über
   Reverse Proxy oder Gateway.

## 5. Phase 3 — Middleware-VM

1. Repo klonen, Image bauen; Container-Definition als Podman-Quadlet
   aus der Vorlage `deploy/middleware/middleware.container`.
2. Konfiguration: `.env.example` nach `.env` kopieren und setzen —
   mindestens:
   - `FHIR_BASE` → interner Hostname des klinischen FHIR-Servers
   - `MDM_BASE` → interner Hostname der MPI-VM
   - `CORS_ALLOW_ORIGINS` → Umgebungs-URLs der Testseiten
   - Keycloak-Blöcke (`PMLC_`, `ECHOSOS_`, `MDM_REVIEW_`) → Realm der
     Umgebung; Redirect-URIs der Seiten (`/mdm-review.html`,
     Testclients) im Keycloak-Client nachziehen
   - `EPIC_PUBLIC_KEY_HOST_PATH`, `REFDATA_API_KEY`
3. Persistente Daten: Volumes für Refdata-Partner-Export,
   eMediplan-Mapping und VACD-Importstatus (`/var/lib/omnilink/...`);
   initial per `POST /admin/api/refdata/refresh` bzw. Mapping-Refresh
   befüllen.
4. Smoke-Test: `GET /admin/api/overview` → `fhir`, `mdm`,
   `terminology`, `vacd_send` online; `mdm_base` zeigt auf die MPI-VM.

## 6. Phase 4 — Integration-Engine-VM

1. BridgeLink (oder Open Integration Engine, gleiche Mirth-Basis)
   installieren.
2. Channel `api_route_dispatcher` **Revision 117** aus dem Repo
   importieren (enthält die strenge HAPI-Response-Validierung:
   2xx-Antworten werden Entry-weise geprüft, eingebettete Fehler
   führen zu 502 «Do not retry»).
3. Destination «01 Middleware» auf den Middleware-Hostnamen der
   Umgebung stellen, «02 HAPI Import» auf den klinischen FHIR-Server.
   Der MPI wird in der Engine **nicht** konfiguriert.
4. JWT-Auth: JWKS-URL der Umgebung eintragen.

## 7. Phase 5 — Datenübernahme

Variante A (empfohlen, LAB → erste Zielumgebung):

1. Klinische Daten: `pg_dump omni_fhir_lab` → Restore nach `omni_fhir`.
2. MPI: `pg_dump omni_mpi_lab` → Restore nach `omni_mpi`
   (erhält Golden Records, Links und manuelle Entscheide).
3. Seeding-Schritt (iso21090) trotzdem ausführen und verifizieren.

Variante B (leerer Start, z. B. neue Kundenumgebung):

1. Leere Datenbanken, Seeding ausführen.
2. Klinische Daten über die regulären Importpfade einspielen.
3. MPI über den **Bestandsabgleich** füllen:
   `POST /mdm/review/backfill` (oder Button auf `/mdm-review.html`).
   Ressourcen ohne Identifier werden übersprungen und gezählt.

## 8. Phase 6 — Abnahme (Testkatalog aus dem LAB)

| Test | Erwartung |
| --- | --- |
| `GET /admin/api/overview` | alle Services online, `mdm_base` = MPI |
| Zwei Importe derselben Person aus zwei Quellen | 1 klinischer Patient; MPI: 2 Sources + 1 Golden, `MATCH`/`AUTO` |
| CDA-Echtimport über Gateway | `transaction-response`, alle Entries 2xx |
| Gleicher CDA erneut | nur `200 OK`-Updates, 0 exakte Dubletten |
| Ähnlicher Patient ohne sicheren Identifier | `POSSIBLE_MATCH` auf `/mdm-review.html`, Entscheid wird `MATCH`/`MANUAL` |
| `$mdm-match` auf klinischem Server | HTTP 400 (MDM dort deaktiviert) |
| MPI von ausserhalb des Applikations-Netzes | nicht erreichbar |

Referenz: vollständige Python-Testsuite der Middleware (458 Tests;
sechs bekannte umgebungsbedingte Ausnahmen, siehe `docs/hapi-mdm.md`).

## 9. Betrieb nach der Migration

- **Backup:** beide DBs täglich; Restore-Probe nach Plan Linuxfabrik.
- **Monitoring:** Icinga-Checks auf `/fhir/metadata` beider HAPI,
  `GET /admin/api/overview`, Gateway-Endpunkte End-to-End.
- **Kein periodischer MPI-Abgleich:** bewusst; bei Bedarf manueller
  Backfill. POSSIBLE_MATCH-Klärung über `/mdm-review.html`
  (Keycloak-geschützt, jede Entscheidung wird mit Akteur protokolliert).
- **Rebuild-Fall:** VM aus Ansible neu bauen, DB aus Backup, danach
  zwingend Seeding-Verifikation (iso21090, mdm-rules, IG-Status).

## 10. Checkliste

- [ ] vDC, VMs, DNS, Zertifikate, VPN bereit
- [ ] PostgreSQL mit getrennten Rollen (kein Superuser), Backup inkl. `omni_mpi`
- [ ] Klinischer HAPI: CH Core/CH Term installiert, iso21090 geseedet
- [ ] MPI: ch-golden-v1 aktiv, nur intern erreichbar
- [ ] Middleware: `.env` vollständig, EPIC-Key, Volumes befüllt, Overview grün
- [ ] Engine: Channel Rev. 117 importiert, Ziele umgestellt, JWKS korrekt
- [ ] Datenübernahme nach Variante A oder B abgeschlossen
- [ ] Abnahme-Testkatalog (Abschnitt 8) vollständig bestanden
- [ ] Keycloak-Redirect-URIs für Review-/Testseiten nachgezogen
- [ ] Cloudflare-Abhängigkeiten entfernt, TLS am eigenen Proxy
