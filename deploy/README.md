# Deploy-Paket: OmniLink vDC (Infomaniak)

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
   [mdm-rules.json](hapi-mpi/mdm-rules.json) (`ch-golden-v1`) nach
   `/etc/omnilink/hapi-mpi/`, Quadlet installieren. Firewall: nur aus dem
   Applikations-Netz erreichbar, kein Proxy-/Gateway-Routing.
4. **Integration-Engine-VM** — BridgeLink/OIE installieren und den
   Channel [../bridgelink/api_route_dispatcher.xml](../bridgelink/api_route_dispatcher.xml)
   (Revision 117) importieren; Destinations auf die Umgebungs-Hostnamen.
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
