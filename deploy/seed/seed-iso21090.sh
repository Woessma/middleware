#!/usr/bin/env bash
# Seeding des klinischen FHIR-Servers nach jedem leeren Aufbau.
# Spielt iso21090-codedString|5.3.0-ballot-tc1 ein; ohne diese Definition
# scheitern CDA-Importe mit HTTP 422 (SLICING_CANNOT_BE_EVALUATED).
# Idempotent: PUT auf feste Ressourcen-ID, anschliessende Verifikation.
#
# Verwendung: seed-iso21090.sh <fhir-base-url>
# Beispiel:   seed-iso21090.sh http://localhost:8080/fhir

set -euo pipefail

FHIR_BASE="${1:?Verwendung: seed-iso21090.sh <fhir-base-url>}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFINITION="${SCRIPT_DIR}/../../husky-validator/src/main/resources/definitions/iso21090-codedString.json"

if [[ ! -f "${DEFINITION}" ]]; then
    echo "FEHLER: Definition nicht gefunden: ${DEFINITION}" >&2
    exit 1
fi

echo "Spiele iso21090-codedString nach ${FHIR_BASE} ein ..."
status=$(curl -sS -o /tmp/seed-iso21090-response.json -w "%{http_code}" \
    -X PUT "${FHIR_BASE%/}/StructureDefinition/iso21090-codedString" \
    -H "Content-Type: application/fhir+json" \
    --data-binary @"${DEFINITION}")

if [[ "${status}" != "200" && "${status}" != "201" ]]; then
    echo "FEHLER: PUT lieferte HTTP ${status}" >&2
    cat /tmp/seed-iso21090-response.json >&2
    exit 1
fi
echo "PUT ok (HTTP ${status})."

echo "Verifiziere ..."
total=$(curl -sS "${FHIR_BASE%/}/StructureDefinition?url=http://hl7.org/fhir/StructureDefinition/iso21090-codedString&_summary=count" \
    | python3 -c "import sys,json; print(json.load(sys.stdin).get('total', 0))")

if [[ "${total}" -lt 1 ]]; then
    echo "FEHLER: Definition nach dem Einspielen nicht auffindbar." >&2
    exit 1
fi
echo "OK: iso21090-codedString ist vorhanden (total=${total})."
