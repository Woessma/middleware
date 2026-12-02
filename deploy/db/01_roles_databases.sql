-- OmniLink vDC: Datenbanken und Rollen fuer FHIR-Server und MPI
-- Ausfuehren als PostgreSQL-Superuser auf der Daten-VM.
-- Platzhalter CHANGE_ME durch Werte aus dem Secrets-Management ersetzen
-- (Bitwarden); keine Superuser-Rollen fuer die Anwendungen.

CREATE ROLE fhir_clin LOGIN PASSWORD 'CHANGE_ME_CLIN';
CREATE ROLE fhir_mpi  LOGIN PASSWORD 'CHANGE_ME_MPI';

CREATE DATABASE omni_fhir OWNER fhir_clin;
CREATE DATABASE omni_mpi  OWNER fhir_mpi;

-- Haertung: kein oeffentliches CONNECT, jede Anwendung nur auf ihre DB.
REVOKE CONNECT ON DATABASE omni_fhir FROM PUBLIC;
REVOKE CONNECT ON DATABASE omni_mpi  FROM PUBLIC;
GRANT  CONNECT ON DATABASE omni_fhir TO fhir_clin;
GRANT  CONNECT ON DATABASE omni_mpi  TO fhir_mpi;
