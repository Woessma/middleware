# Deploy-Paket: OmniLink vDC (Infomaniak)

> **Nachträge zum Paketstand bei Linuxfabrik (beide Zips versandt am
> 2026-12-03):** Beim Aufsetzen der neuen Umgebung zusätzlich beachten —
> massgeblich ist immer der aktuelle Stand dieses Repos, nicht das Zip:
>
> 1. **MDM-Regeln `ch-golden-v5`** ([hapi-mpi/mdm-rules.json](hapi-mpi/mdm-rules.json)):
>    deterministische Identifier (AHV, Epic-CEID beide Sites, LUKS-ID,
>    VACD-EHR-ID) matchen nur noch mit Demografie-Bestätigung (Nachname +
>    Vorname ähnlich, Geburtsdatum exakt) automatisch; allein ergeben sie
>    `POSSIBLE_MATCH` zur Klärung. AHV ist kein `eidSystems`-Eintrag mehr
>    (HAPIs EID-Matching umgeht die matchResultMap). Das versandte
>    Ansible-Zip enthält noch v3 — **mdm-rules.json aus dem Repo nehmen**.
> 2. **BridgeLink `FHIR-MPI Proxy` Rev. 2**
>    ([../bridgelink/FHIR-MPI Proxy.xml](../bridgelink/FHIR-MPI%20Proxy.xml)):
>    Lese-/Match-Proxy auf den MPI (Port 9081, nur GET + `POST $mdm-match`,
>    sonst 405). Auf der Engine-VM importieren und Port 9081 freigeben —
>    war nicht Teil der versandten Pakete.
> 3. **Reverse-Proxy-Vhost für den MPI-Lesezugriff**
>    ([caddy/mpi.local.omnilink.ch.caddy](caddy/mpi.local.omnilink.ch.caddy)):
>    im LAB Caddy, in der Zielumgebung als Apache-httpd-Äquivalent
>    (`mpi.<umgebung>` → Engine-VM:9081). Der MPI selbst bleibt ohne
>    direkten Vhost (nur Applikations-Netz).
> 4. **Pipe-Encoding:** Query-Parameter mit `|` (z. B.
>    `identifier=sys|wert`, `_tag=system|code`) müssen über die
>    BridgeLink-Proxys als `%7C` encodiert werden.
> 5. **Grundsatz AHVN13 ohne Punkte:** Quellsysteme sollen die AHVN13
>    13-stellig ohne Trennzeichen liefern; die Middleware normalisiert
>    und validiert (EAN-13) zusätzlich selbst. Für die Server-VMs keine
>    Anpassung nötig, aber als Abnahmekriterium für Quellanbindungen
>    festhalten.
> 6. **JeMPI nicht mitnehmen:** Das alte JeMPI (im LAB 10.20.30.214, im
>    LAB-Proxy bereits durch den MPI ersetzt) wird in der Zielumgebung
>    nicht aufgebaut; Ausmusterung im LAB steht noch aus.
> 7. **Epic-Quelle per Backend-OAuth2:** Die Middleware holt Epic-Tokens
>    jetzt selbst (JWT-Client-Assertion RS256, `epic-key-1`). Neue
>    Env-Vars `EPIC_FHIR_CLIENT_ID`, optional `EPIC_FHIR_TOKEN_URL`;
>    zusätzlich zum öffentlichen auch den **privaten** Epic-Schlüssel
>    read-only mounten (`EPIC_PRIVATE_KEY_HOST_PATH` →
>    `/run/epic/epic-private.pem`, 0600). `EPIC_FHIR_TOKEN` bleibt als
>    statischer Override. War nicht Teil der versandten Pakete
>    (dort nur Signaturprüfung mit dem Public Key).
> 8. **CH-VACD-IG auch im klinischen HAPI:** Die Quadlet-Vorlage im Zip
>    installiert nur CH-Core 6.0.0 + CH-Term 3.3.0; für
>    `/fhir/vacd/convert` (Epic-Impfungen → CH-VACD, interne
>    `$validate`-Prüfung) braucht der klinische Server zusätzlich
>    `ch.fhir.ig.ch-vacd` 6.0.0 (STORE_AND_INSTALL) — im Repo-Stand von
>    [hapi-fhir/hapi-fhir.container](hapi-fhir/hapi-fhir.container)
>    bereits ergänzt.
> 9. **Keycloak-Redirect-URIs für die MDM-Seiten:** Im Client
>    `app-omnilink-cardtest` der Zielumgebung zusätzlich
>    `…/mdm-patient-search.html` und `…/mdm-review.html` als Valid
>    Redirect URIs eintragen (beide Seiten nutzen den PKCE-Login wie
>    test-client.html).
> 10. **BridgeLink-JVM-Truststore:** Die interne Root-CA (im LAB
>    `omnilink-caddy-root.crt`, bereits in den Container gemountet) muss
>    zusätzlich in die **Java-cacerts** importiert werden
>    (`keytool -importcert -alias omnilink-root -file <crt> -cacerts
>    -storepass changeit -noprompt`), sonst scheitern HTTPS-Destinationen
>    ohne SSL-Manager-Eintrag mit `PKIX path building failed` (so geschehen
>    bei `10 Epic JWKS` und der neuen GET-Destination). Achtung: Der Import
>    liegt im Container-Layer und geht bei einem Recreate verloren — in der
>    Zielumgebung per Image/Entrypoint verankern. Die Route
>    `echosos.notfall` umgeht TLS zusätzlich per Docker-internem
>    `baseUrl: http://python-middleware:8000`.
> 11. **API-Route-Dispatcher neu importieren und DEPLOYEN:** Der Channel
>    im Zip ist veraltet; massgeblich ist
>    [../bridgelink/api_route_dispatcher.xml](../bridgelink/api_route_dispatcher.xml)
>    (POST-only Notfall-Route `echosos.notfall.post`,
>    `binaryMimeTypes` inkl. `multipart/.*`, `requestContentType` aus
>    dem Request, Statusprüfung über `responseStatusCode`). Achtung,
>    teuer gelernt: **Import ≠ Deploy** — nach jedem Channel-Import in
>    der BridgeLink-Oberfläche explizit „Deploy" ausführen, sonst läuft
>    die alte Revision weiter (gilt auch nach Code-Template-Änderungen).
> 12. **Middleware-`.env`: `ECHOSOS_KEYCLOAK_ALLOWED_CLIENTS`** muss alle
>    Keycloak-Clients auflisten, die die EchoSOS-/Notfall-Endpunkte
>    aufrufen dürfen (im LAB `app-omnilink-cardtest,api-mwo01`; der
>    zweite ist der Bruno-/API-Client). Fehlt ein Client, antwortet die
>    Middleware mit 403 „Keycloak client not permitted for EchoSOS
>    access". Vorlage: [../.env.example](../.env.example).

Vorlagen für den Neuaufbau gemäss
[Migrationsanleitung](../docs/migration-vdc-anleitung.md). Reihenfolge:
**erst VMs und Server, dann die Middleware.** Alle `CHANGE_ME`-Platzhalter
kommen aus dem Secrets-Management (Bitwarden); keine echten Werte in Git.

Zielplattform: Rocky Linux 10, Podman mit systemd (Quadlets unter
`/etc/containers/systemd/`, aktivieren mit `systemctl daemon-reload`
und `systemctl start <name>`).

## Reihenfolge

Ansible-Aufsetzanleitungen: [ansible-datenbanken.md](ansible-datenbanken.md)
(Daten-VM) und [ansible-fhir-server.md](ansible-fhir-server.md)
(FHIR-Server- und MPI-VM).

1. **Daten-VM** — [db/01_roles_databases.sql](db/01_roles_databases.sql):
   getrennte Rollen `fhir_clin`/`fhir_mpi` (kein Superuser) und die
   Datenbanken `omni_fhir`/`omni_mpi`. Backup beider DBs einrichten;
   `omni_mpi` enthält manuelle Review-Entscheide und ist nicht
   reproduzierbar.
2. **FHIR-Server-VM** — [hapi-fhir/](hapi-fhir/): `application.yaml` aus
   der Vorlage nach `/etc/omnilink/hapi-fhir/` (UID 65532, Modus 0600),
   Quadlet installieren, Start abwarten (IG-Installation dauert einige
   Minuten), dann zwingend
   [seed/seed-iso21090.sh](seed/seed-iso21090.sh) ausführen.
3. **MPI-VM** — [hapi-mpi/](hapi-mpi/): `application.yaml` und
   [mdm-rules.json](hapi-mpi/mdm-rules.json) (aktuelle Regelversion) nach
   `/etc/omnilink/hapi-mpi/`, Quadlet installieren. Firewall: nur aus dem
   Applikations-Netz erreichbar, kein Proxy-/Gateway-Routing.
4. **Integration-Engine-VM** — BridgeLink/OIE installieren und den
   Channel [../bridgelink/api_route_dispatcher.xml](../bridgelink/api_route_dispatcher.xml)
   (aktueller Repo-Stand, siehe Nachtrag 11) importieren **und
   deployen**; Destinations auf die Umgebungs-Hostnamen. Root-CA in die
   Java-cacerts importieren (Nachtrag 10).
5. **Middleware-VM** — [middleware/middleware.container](middleware/middleware.container):
   Image aus dem Repo bauen, `/etc/omnilink/middleware.env` aus
   [../.env.example](../.env.example), EPIC-Key ablegen, starten.

## Abnahme

Testkatalog in Abschnitt 8 der
[Migrationsanleitung](../docs/migration-vdc-anleitung.md); Smoke-Test der
Middleware: `GET /admin/api/overview` → alle Services online, `mdm_base`
zeigt auf die MPI-VM.

## Hinweise

- [caddy/mpi.local.omnilink.ch.caddy](caddy/mpi.local.omnilink.ch.caddy):
  Referenz-Vhost fuer den Proxy-Host inf01 (`mpi.local.omnilink.ch` →
  BridgeLink-MPI-Proxy `10.20.30.212:9081`); seit 2026-12-03 live und
  hier versioniert, damit ein Ansible-/Rebuild-Lauf auf inf01 die
  Einstellung nicht verliert.
- Die Quadlets sind Vorlagen für die Ansible-Rollen (LFOps); Zustand
  gehört in Ansible, nicht auf die VM.
- `hapi.fhir`-Umgebungsvariablen entsprechen 1:1 dem erprobten LAB-Stand
  (`/opt/docker/hapi-fhir`, `/opt/docker/hapi-mpi` bzw.
  `docker-compose.yml` im Repo-Root).
- Bekanntes Verhalten des klinischen Servers: ValueSet-Vorberechnung
  scheitert mit `HSEARCH800001` (Hibernate Search deaktiviert) — kein
  Blocker, siehe [docs/hapi-mdm.md](../docs/hapi-mdm.md).
