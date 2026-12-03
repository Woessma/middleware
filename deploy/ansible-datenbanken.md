# Ansible-Aufsetzanleitung: Daten-VM (PostgreSQL für FHIR und MPI)

Stand: 2026-12-03 · Phase 1 der
[Migrationsanleitung](../docs/migration-vdc-anleitung.md) ·
Vorlage: [db/01_roles_databases.sql](db/01_roles_databases.sql)

Ziel: Eine gehärtete PostgreSQL-Instanz auf der Daten-VM mit zwei
getrennten Datenbanken und Rollen **ohne Superuser** — `omni_fhir`
(klinischer FHIR-Server) und `omni_mpi` (MPI). Alles idempotent aus
Ansible; kein manueller Zustand auf der VM.

## Voraussetzungen

- Rocky Linux 10, gehärtet (LFOps-Basisrollen durchgelaufen).
- PostgreSQL-Rolle aus LFOps (`lfops.postgresql_server` oder
  äquivalent) im Rollenpfad.
- Collection `community.postgresql` auf dem Control Node.
- Secrets (DB-Passwörter) in Bitwarden; Zugriff im Playbook über
  Ansible-Vault oder Bitwarden-Lookup — **nie im Klartext im Inventar**.

## Inventar-Variablen

```yaml
# group_vars/daten_vm.yml
omnilink_db_port: 5432
omnilink_db_clin_name: omni_fhir
omnilink_db_clin_user: fhir_clin
omnilink_db_mpi_name: omni_mpi
omnilink_db_mpi_user: fhir_mpi
# Passwoerter aus Vault/Bitwarden:
omnilink_db_clin_password: "{{ vault_omnilink_db_clin_password }}"
omnilink_db_mpi_password: "{{ vault_omnilink_db_mpi_password }}"
# Applikations-Netz (FHIR-Server-VM, MPI-VM):
omnilink_app_subnet: "10.x.y.0/24"
```

## Playbook

```yaml
- name: OmniLink Daten-VM
  hosts: daten_vm
  become: true

  roles:
    # PostgreSQL-Installation, Haertung, systemd — aus LFOps
    - role: lfops.postgresql_server

  tasks:
    - name: Anwendungsrollen anlegen (kein Superuser)
      community.postgresql.postgresql_user:
        name: "{{ item.user }}"
        password: "{{ item.password }}"
        role_attr_flags: LOGIN,NOSUPERUSER,NOCREATEDB,NOCREATEROLE
      loop:
        - { user: "{{ omnilink_db_clin_user }}", password: "{{ omnilink_db_clin_password }}" }
        - { user: "{{ omnilink_db_mpi_user }}",  password: "{{ omnilink_db_mpi_password }}" }
      loop_control:
        label: "{{ item.user }}"
      become_user: postgres

    - name: Datenbanken anlegen
      community.postgresql.postgresql_db:
        name: "{{ item.db }}"
        owner: "{{ item.user }}"
        encoding: UTF-8
      loop:
        - { db: "{{ omnilink_db_clin_name }}", user: "{{ omnilink_db_clin_user }}" }
        - { db: "{{ omnilink_db_mpi_name }}",  user: "{{ omnilink_db_mpi_user }}" }
      loop_control:
        label: "{{ item.db }}"
      become_user: postgres

    - name: PUBLIC-CONNECT entziehen, nur Eigentuemer darf verbinden
      community.postgresql.postgresql_privs:
        database: "{{ item.db }}"
        type: database
        roles: PUBLIC
        privs: CONNECT
        state: absent
      loop:
        - { db: "{{ omnilink_db_clin_name }}" }
        - { db: "{{ omnilink_db_mpi_name }}" }
      loop_control:
        label: "{{ item.db }}"
      become_user: postgres

    - name: pg_hba — nur Applikations-Netz, scram-sha-256
      community.postgresql.postgresql_pg_hba:
        dest: /var/lib/pgsql/data/pg_hba.conf
        contype: host
        databases: "{{ item.db }}"
        users: "{{ item.user }}"
        source: "{{ omnilink_app_subnet }}"
        method: scram-sha-256
      loop:
        - { db: "{{ omnilink_db_clin_name }}", user: "{{ omnilink_db_clin_user }}" }
        - { db: "{{ omnilink_db_mpi_name }}",  user: "{{ omnilink_db_mpi_user }}" }
      loop_control:
        label: "{{ item.db }}"
      notify: reload postgresql
```

## Backup (zwingend, beide Datenbanken)

Täglicher `pg_dump` **beider** DBs in das GPG-verschlüsselte
Swiss-Backup-Set (LFOps-Backup-Rolle), Aufbewahrung 14 Tage.

> **Wichtig:** `omni_mpi` ist nicht aus dem klinischen Bestand
> reproduzierbar — manuelle Review-Entscheide (`MATCH`/`MANUAL`)
> existieren nur dort. Die MPI-DB gehört deshalb zwingend ins Backup,
> inklusive regelmässiger Restore-Probe.

## Verifikation (Teil des Playbooks oder Abnahme)

```yaml
    - name: Verbindung je Anwendungsrolle pruefen
      community.postgresql.postgresql_ping:
        login_host: "{{ inventory_hostname }}"
        login_user: "{{ item.user }}"
        login_password: "{{ item.password }}"
        login_db: "{{ item.db }}"
        port: "{{ omnilink_db_port }}"
      loop:
        - { db: "{{ omnilink_db_clin_name }}", user: "{{ omnilink_db_clin_user }}", password: "{{ omnilink_db_clin_password }}" }
        - { db: "{{ omnilink_db_mpi_name }}",  user: "{{ omnilink_db_mpi_user }}",  password: "{{ omnilink_db_mpi_password }}" }
      loop_control:
        label: "{{ item.db }}"
      delegate_to: localhost
      become: false
```

Manuelle Gegenprobe:

- `psql`-Login mit `fhir_clin` auf `omni_mpi` → **muss scheitern**
  (kein CONNECT).
- Login von ausserhalb des Applikations-Netzes → **muss scheitern**
  (pg_hba).
- `SELECT rolsuper FROM pg_roles WHERE rolname LIKE 'fhir_%';` →
  überall `f`.

## Abgrenzung zum LAB

Im LAB laufen beide Datenbanken unter dem Superuser `fhir` auf
`postgres.local:5433` — das ist **nicht** zu übernehmen. Die Trennung
der Rollen ist Härtungsvorgabe der Zielarchitektur.
