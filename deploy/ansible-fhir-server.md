# Ansible-Aufsetzanleitung: FHIR-Server-VM und MPI-VM

Stand: 2026-12-03 · Phase 2 der
[Migrationsanleitung](../docs/migration-vdc-anleitung.md) ·
Vorlagen: [hapi-fhir/](hapi-fhir/), [hapi-mpi/](hapi-mpi/),
[seed/seed-iso21090.sh](seed/seed-iso21090.sh)

Ziel: Zwei getrennte VMs mit je einem HAPI-FHIR-Container als
Podman-Quadlet (systemd):

| | FHIR-Server-VM (klinisch) | MPI-VM |
| --- | --- | --- |
| Aufgabe | klinisches Repository, lokale Patient-IDs | Identität: Golden Records, Links, Demografie |
| MDM | **aus** | **an**, Regeln `ch-golden-v1` |
| IGs | CH Core 6.0.0, CH Term 3.3.0 | keine |
| Datenbank | `omni_fhir` (Rolle `fhir_clin`) | `omni_mpi` (Rolle `fhir_mpi`) |
| Erreichbarkeit | Applikations-Netz (+ Engine-Write) | **nur Applikations-Netz, nie Proxy/Gateway** |
| Seeding | `iso21090-codedString` **zwingend** | keines |

Voraussetzung: Daten-VM steht
([ansible-datenbanken.md](ansible-datenbanken.md)).

## Inventar-Variablen

```yaml
# group_vars/fhir_vms.yml
omnilink_hapi_image: docker.io/hapiproject/hapi:latest
omnilink_db_host: daten-vm.internal.example.ch
omnilink_db_port: 5432

# host_vars/fhir-server-vm.yml
omnilink_hapi_profile: clin          # waehlt Quadlet/Config-Vorlage
omnilink_db_name: omni_fhir
omnilink_db_user: fhir_clin
omnilink_db_password: "{{ vault_omnilink_db_clin_password }}"

# host_vars/mpi-vm.yml
omnilink_hapi_profile: mpi
omnilink_db_name: omni_mpi
omnilink_db_user: fhir_mpi
omnilink_db_password: "{{ vault_omnilink_db_mpi_password }}"
```

## Rollenstruktur

Die Dateien aus `deploy/` werden als Templates/Files der Rolle
`omnilink_hapi` übernommen:

```
roles/omnilink_hapi/
  templates/application.yaml.j2        # aus */application.yaml.example,
                                       # Datasource-Werte aus Variablen
  files/clin/hapi-fhir.container       # aus deploy/hapi-fhir/
  files/mpi/hapi-mpi.container         # aus deploy/hapi-mpi/
  files/mpi/mdm-rules.json             # aus deploy/hapi-mpi/ (ch-golden-v1)
  files/seed-iso21090.sh               # aus deploy/seed/
  files/iso21090-codedString.json      # aus husky-validator/src/main/
                                       #   resources/definitions/
```

`application.yaml.j2` (gemeinsam für beide Profile):

```yaml
spring:
  datasource:
    url: "jdbc:postgresql://{{ omnilink_db_host }}:{{ omnilink_db_port }}/{{ omnilink_db_name }}"
    username: "{{ omnilink_db_user }}"
    password: "{{ omnilink_db_password }}"
    driverClassName: org.postgresql.Driver
  jpa:
    properties:
      hibernate:
        dialect: ca.uhn.fhir.jpa.model.dialect.HapiFhirPostgresDialect
        search:
          enabled: false
```

## Tasks (Kern der Rolle)

```yaml
- name: Podman installieren
  ansible.builtin.dnf:
    name: podman
    state: present

- name: Konfigurationsverzeichnis
  ansible.builtin.file:
    path: "/etc/omnilink/hapi-{{ omnilink_hapi_profile }}"
    state: directory
    mode: "0750"

- name: application.yaml ausrollen (Container-User 65532, kein Secret-Leak)
  ansible.builtin.template:
    src: application.yaml.j2
    dest: "/etc/omnilink/hapi-{{ omnilink_hapi_profile }}/application.yaml"
    owner: "65532"
    group: "65532"
    mode: "0600"
  notify: restart hapi

- name: MDM-Regeln ausrollen (nur MPI)
  ansible.builtin.copy:
    src: mpi/mdm-rules.json
    dest: /etc/omnilink/hapi-mpi/mdm-rules.json
    mode: "0644"
  when: omnilink_hapi_profile == "mpi"
  notify: restart hapi

- name: Quadlet installieren
  ansible.builtin.copy:
    src: "{{ omnilink_hapi_profile }}/hapi-{{ omnilink_hapi_profile }}.container"
    dest: "/etc/containers/systemd/hapi-{{ omnilink_hapi_profile }}.container"
    mode: "0644"
  notify: restart hapi

- name: systemd neu einlesen und Dienst starten
  ansible.builtin.systemd:
    daemon_reload: true
    name: "hapi-{{ omnilink_hapi_profile }}"
    state: started
    enabled: true

- name: Auf FHIR-Metadata warten (IG-Installation dauert einige Minuten)
  ansible.builtin.uri:
    url: "http://localhost:8080/fhir/metadata"
    status_code: 200
  register: metadata
  retries: 60
  delay: 15
  until: metadata.status == 200
```

Handler `restart hapi`: `systemd: name=hapi-{{ profile }} state=restarted
daemon_reload=true`.

## Seeding (nur klinischer Server, zwingend)

Nach jedem leeren Aufbau — als Task, nicht als Handbuchschritt:

```yaml
- name: iso21090-codedString einspielen (idempotent)
  ansible.builtin.uri:
    url: "http://localhost:8080/fhir/StructureDefinition/iso21090-codedString"
    method: PUT
    src: iso21090-codedString.json
    headers:
      Content-Type: application/fhir+json
    status_code: [200, 201]
  when: omnilink_hapi_profile == "clin"

- name: Seeding verifizieren
  ansible.builtin.uri:
    url: "http://localhost:8080/fhir/StructureDefinition?url=http://hl7.org/fhir/StructureDefinition/iso21090-codedString&_summary=count"
    return_content: true
  register: seedcheck
  failed_when: (seedcheck.json.total | default(0)) < 1
  when: omnilink_hapi_profile == "clin"
```

Ohne diese Definition scheitern CDA-Importe mit HTTP 422
(`SLICING_CANNOT_BE_EVALUATED`). Alternativ steht
[seed/seed-iso21090.sh](seed/seed-iso21090.sh) als Shell-Variante
bereit (im LAB validiert).

## Firewall (Rolle FirewallFabrik / firewalld)

- FHIR-Server-VM: 8080 nur aus dem Applikations-Netz (Middleware,
  Integration Engine).
- **MPI-VM: 8080 ausschliesslich für Middleware-VM (und ggf. Engine);
  kein Routing über Reverse Proxy oder Gateway.** Das ist die
  wichtigste Netzregel der Architektur.

## Verifikation (Abnahme je VM)

| Prüfung | FHIR-Server-VM | MPI-VM |
| --- | --- | --- |
| `GET /fhir/metadata` | 200 | 200 |
| `StructureDefinition?url=...iso21090...` | `total >= 1` | — |
| CH-Core-Patient-Profil vorhanden | `total = 1` | — |
| `POST /fhir/$mdm-match` (synthetischer Patient) | **HTTP 400** (MDM aus) | Bundle, ggf. leer |
| MDM-Subscriptions im Log (`mdm-Patient/-Practitioner/-Organization aktiv`) | — | vorhanden |
| Zugriff von ausserhalb App-Netz | verweigert | verweigert |

Bekanntes Verhalten (kein Blocker): Auf dem klinischen Server scheitern
ValueSet-Vorberechnungsjobs mit `HSEARCH800001`, weil Hibernate Search
deaktiviert ist — siehe [docs/hapi-mdm.md](../docs/hapi-mdm.md).

## Rebuild-Fall

VM aus Ansible neu bauen, Datenbank aus dem Backup zurückspielen,
Playbook erneut ausführen. Danach zwingend verifizieren: Seeding
(iso21090), IG-Status, MDM-Regeln aktiv. Erst dann die Middleware
wieder zuschalten.
