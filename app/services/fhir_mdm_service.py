import copy
import logging
import re

import requests

from config import MDM_BASE
from fhir.bundle import rewrite_bundle_references
from services.fhir_duplicate_service import (
    _escape_search_token,
    find_existing_resource_by_identifier,
)


MATCH_GRADE_URL = "http://hl7.org/fhir/StructureDefinition/match-grade"
MDM_RESOURCE_TYPES = {"Patient", "Practitioner", "Organization"}
MATCH_GRADES = {"certain", "probable", "possible"}
MDM_RECORD_STATUS_SYSTEM = "http://hapifhir.io/fhir/NamingSystem/mdm-record-status"

logger = logging.getLogger(__name__)

MDM_DEMOGRAPHIC_FIELDS = {
    "Patient": ("identifier", "active", "name", "telecom", "gender", "birthDate", "address"),
    "Practitioner": ("identifier", "active", "name", "telecom", "gender", "address"),
    "Organization": ("identifier", "active", "name", "alias", "telecom", "address"),
}

# Identifier-Systeme, die nicht in den MPI uebertragen werden: technische
# bzw. volatile Kennungen (FHIR-Server-IDs, Portal-Logins, Abrechnung) und
# besonders schuetzenswerte Merkmale (US-SSN, Datenminimierung).
MPI_IDENTIFIER_SYSTEM_BLOCKLIST = {
    "http://open.epic.com/FHIR/StructureDefinition/patient-dstu2-fhir-id",
    "http://open.epic.com/FHIR/StructureDefinition/patient-fhir-id",
    "https://open.epic.com/FHIR/StructureDefinition/PayerMemberId",
    "urn:oid:2.16.840.1.113883.4.1",
    # Volatile Ressourcen-/Feed-UUIDs (z. B. OpenEHR-VACD-Referenzserver).
    "urn:ietf:rfc:3986",
}
# Epic-Site-abhaengige OIDs: MYCHARTLOGIN (….878082.110) und
# WPRINTERNAL (…. 878082) je Site-Praefix.
_MPI_IDENTIFIER_BLOCKPATTERN = re.compile(
    r"^urn:oid:1\.2\.840\.114350\.1\.13\.[0-9.]+\.878082(\.\d+)?$"
)

AHVN13_SYSTEM = "urn:oid:2.16.756.5.32"


def normalize_ahvn13_format(value: str) -> str:
    """Grundsatz: AHVN13 immer ohne Punkte/Leerzeichen (13 Ziffern).

    Reine Schreibweisen-Normalisierung für alle Schreibpfade. Werte, die
    auch bereinigt keine AHVN13-Form haben, bleiben unverändert; die
    Prüfziffern-Validierung bleibt Sache des MPI-Feeds.
    """
    if not isinstance(value, str):
        return value
    digits = re.sub(r"[.\s]", "", value)
    return digits if re.fullmatch(r"756\d{10}", digits) else value


def normalize_resource_ahvn13(resource: dict) -> None:
    """Normalisiert AHVN13-Identifier einer Ressource in-place."""
    identifiers = resource.get("identifier")
    if isinstance(identifiers, dict):
        identifiers = [identifiers]
    for item in identifiers or []:
        if isinstance(item, dict) and item.get("system") == AHVN13_SYSTEM:
            item["value"] = normalize_ahvn13_format(item.get("value"))


# Deutsche Transliteration fuer Matching-Aliasse: HAPI strippt Diakritika
# selbst (Wöss ~ Woss, Révész ~ Revesz), kennt aber die deutsche
# Schreibvariante nicht (Wöss vs. Woess trifft weder Kandidatensuche noch
# Matcher). Aliasse existieren nur im MPI, nie im klinischen Server.
_GERMAN_TRANSLITERATION = str.maketrans(
    {"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"}
)


def _transliterated(value):
    return value.translate(_GERMAN_TRANSLITERATION) if isinstance(value, str) else value


def name_matching_aliases(names) -> list[dict]:
    """Zusätzliche HumanName-Einträge in deutscher Umschrift (ö→oe usw.)."""
    if isinstance(names, dict):
        names = [names]
    aliases = []
    for name in names or []:
        if not isinstance(name, dict):
            continue
        family = _transliterated(name.get("family"))
        given = [_transliterated(g) for g in name.get("given") or []]
        if family == name.get("family") and given == (name.get("given") or []):
            continue
        alias = {}
        if family:
            alias["family"] = family
        if given:
            alias["given"] = given
        if alias:
            aliases.append(alias)
    return aliases


def _normalized_ahvn13(value: str) -> str | None:
    """AHVN13 auf 13 Ziffern normalisieren und EAN-13-Prüfziffer validieren.

    Akzeptiert auch das Punktformat (756.1234.5678.97). Liefert None für
    formal oder prüfziffernmässig ungültige Werte — solche Nummern sind
    nicht identitätsfähig und dürfen keine MATCH-Entscheide treiben.
    """
    digits = re.sub(r"[.\s]", "", value)
    if not re.fullmatch(r"756\d{10}", digits):
        return None
    checksum = (10 - sum(
        int(digit) * (1 if index % 2 == 0 else 3)
        for index, digit in enumerate(digits[:12])
    ) % 10) % 10
    return digits if checksum == int(digits[12]) else None


def mpi_identity_identifiers(resource: dict) -> list[dict]:
    """Identitaetsrelevante Identifier fuer den MPI-Feed.

    Trimmt System und Wert, verwirft leere sowie blockierte Systeme und
    entfernt (System, Wert)-Duplikate unter Beibehaltung der Reihenfolge.
    """
    identifiers = resource.get("identifier") or []
    if isinstance(identifiers, dict):
        identifiers = [identifiers]
    cleaned, seen = [], set()
    for item in identifiers:
        if not isinstance(item, dict):
            continue
        system = (item.get("system") or "").strip()
        value = (item.get("value") or "").strip() if isinstance(item.get("value"), str) else item.get("value")
        if not system or not value or not isinstance(value, str):
            continue
        if system in MPI_IDENTIFIER_SYSTEM_BLOCKLIST or _MPI_IDENTIFIER_BLOCKPATTERN.fullmatch(system):
            continue
        if system == AHVN13_SYSTEM:
            normalized = _normalized_ahvn13(value)
            if normalized is None:
                logger.warning(
                    "AHVN13 mit ungueltiger Pruefziffer verworfen (nicht identitaetsfaehig)"
                )
                continue
            value = normalized
        key = (system, value)
        if key in seen:
            continue
        seen.add(key)
        cleaned.append({"system": system, "value": value})
    return cleaned


class FhirMdmLookupError(RuntimeError):
    pass


class FhirMdmMatchConflictError(ValueError):
    pass


def _confirmed_link_fields(parameter: dict, resource_type: str) -> tuple[str, str]:
    parts = parameter.get("part")
    if not isinstance(parts, list) or not all(isinstance(part, dict) for part in parts):
        raise FhirMdmLookupError("FHIR MDM link query returned invalid link parts")
    fields = {}
    for name in ("sourceResourceId", "goldenResourceId", "matchResult"):
        values = [part.get("valueString") for part in parts if part.get("name") == name]
        if len(values) != 1 or not isinstance(values[0], str):
            raise FhirMdmLookupError("FHIR MDM link query returned invalid link fields")
        fields[name] = values[0]
    reference_pattern = rf"{re.escape(resource_type)}/[A-Za-z0-9.-]{{1,64}}"
    if (
        fields["matchResult"] != "MATCH"
        or not re.fullmatch(reference_pattern, fields["sourceResourceId"])
        or not re.fullmatch(reference_pattern, fields["goldenResourceId"])
        or fields["sourceResourceId"] == fields["goldenResourceId"]
    ):
        raise FhirMdmLookupError("FHIR MDM link query returned an invalid MATCH link")
    return fields["sourceResourceId"], fields["goldenResourceId"]


def _link_parameters(response) -> list[dict]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise FhirMdmLookupError("FHIR MDM link query returned invalid JSON") from exc
    if not isinstance(payload, dict) or payload.get("resourceType") != "Parameters":
        raise FhirMdmLookupError("FHIR MDM link query did not return Parameters")
    parameters = payload.get("parameter", [])
    if not isinstance(parameters, list) or not all(
        isinstance(p, dict) and isinstance(p.get("name"), str) and p["name"]
        for p in parameters
    ):
        raise FhirMdmLookupError("FHIR MDM link query returned invalid parameters")
    return parameters


def find_mdm_matches(resource: dict, fhir_base: str | None = None):
    fhir_base = fhir_base or MDM_BASE
    resource_type = resource.get("resourceType")
    if resource_type not in MDM_RESOURCE_TYPES:
        raise ValueError("Unsupported MDM resourceType")

    # Probe mit normalisierten, identitaetsrelevanten Identifiern — der MPI
    # haelt nur solche; technische/ungueltige wuerden nie matchen. Namen
    # erhalten zusaetzlich die deutschen Umschrift-Aliasse.
    probe = resource
    if resource.get("identifier") or resource.get("name"):
        probe = {**resource}
        if resource.get("identifier"):
            probe["identifier"] = mpi_identity_identifiers(resource)
        aliases = name_matching_aliases(resource.get("name"))
        if aliases:
            names = resource.get("name")
            probe["name"] = ([names] if isinstance(names, dict) else list(names)) + aliases

    url = f"{fhir_base.rstrip('/')}/$mdm-match"
    parameters = [
        {"name": "resource", "resource": probe},
        {"name": "resourceType", "valueString": resource_type},
    ]

    response = requests.post(
        url,
        json={"resourceType": "Parameters", "parameter": parameters},
        headers={
            "Content-Type": "application/fhir+json",
            "Accept": "application/fhir+json",
        },
        timeout=60,
    )
    response.raise_for_status()
    try:
        bundle = response.json()
    except ValueError as exc:
        raise FhirMdmLookupError("FHIR MDM match returned invalid JSON") from exc

    if not isinstance(bundle, dict) or bundle.get("resourceType") != "Bundle":
        raise FhirMdmLookupError("FHIR MDM match did not return a Bundle")

    links = bundle.get("link", [])
    if not isinstance(links, list) or not all(
        isinstance(link, dict) and isinstance(link.get("relation"), str) and link["relation"]
        for link in links
    ):
        raise FhirMdmLookupError("FHIR MDM match returned invalid pagination")
    if any(link["relation"] == "next" for link in links):
        raise FhirMdmLookupError("FHIR MDM match results are incomplete")

    entries = bundle.get("entry", [])
    if not isinstance(entries, list):
        raise FhirMdmLookupError("FHIR MDM match returned invalid entries")

    matches = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise FhirMdmLookupError("FHIR MDM match returned an invalid entry")
        candidate = entry.get("resource")
        if (
            not isinstance(candidate, dict)
            or candidate.get("resourceType") != resource_type
            or not isinstance(candidate.get("id"), str)
            or not candidate["id"]
        ):
            raise FhirMdmLookupError("FHIR MDM match returned an invalid resource")

        search = entry.get("search") or {}
        if not isinstance(search, dict):
            raise FhirMdmLookupError("FHIR MDM match returned invalid match metadata")
        extensions = search.get("extension") or []
        if not isinstance(extensions, list):
            raise FhirMdmLookupError("FHIR MDM match returned invalid match metadata")
        grade = next(
            (
                extension.get("valueCode")
                for extension in extensions
                if isinstance(extension, dict)
                and extension.get("url") == MATCH_GRADE_URL
            ),
            None,
        )
        if not isinstance(grade, str) or grade not in MATCH_GRADES:
            raise FhirMdmLookupError("FHIR MDM match returned an unknown match grade")
        matches.append({"resource": candidate, "grade": grade})

    return matches


def find_linked_golden_id(
    resource_type: str, source_id: str, fhir_base: str | None = None,
) -> str | None:
    fhir_base = fhir_base or MDM_BASE
    source_reference = f"{resource_type}/{source_id}"
    response = requests.get(
        f"{fhir_base.rstrip('/')}/$mdm-query-links",
        params={
            "resourceId": source_reference,
            "resourceType": resource_type,
            "matchResult": "MATCH",
            "_count": 2,
        },
        headers={"Accept": "application/fhir+json"},
        timeout=60,
    )
    response.raise_for_status()
    parameters = _link_parameters(response)
    golden_ids = []
    for parameter in parameters:
        if parameter.get("name") == "next":
            raise FhirMdmMatchConflictError(f"{resource_type} has too many confirmed MDM links.")
        if parameter.get("name") != "link":
            continue
        source, target = _confirmed_link_fields(parameter, resource_type)
        if source != source_reference:
            raise FhirMdmLookupError("FHIR MDM link query returned an invalid MATCH link")
        golden_ids.append(target.split("/", 1)[1])

    if len(golden_ids) > 1:
        raise FhirMdmMatchConflictError(
            f"{resource_type} does not have a unique confirmed link to a Golden Record."
        )
    return golden_ids[0] if golden_ids else None


def feed_mdm_demographics(resource: dict) -> str | None:
    """Upsert the demographic subset of a master-data resource into the MPI.

    A conditional update on the first business identifier keeps re-imports
    from creating duplicate source records in the MPI. Resources without an
    identifier are skipped (no deterministic upsert key) and None is returned.
    """
    resource_type = resource.get("resourceType")
    if resource_type not in MDM_RESOURCE_TYPES:
        raise ValueError("Unsupported MDM resourceType")
    identity = mpi_identity_identifiers(resource)
    upsert_tokens = [
        f"{_escape_search_token(item['system'])}|{_escape_search_token(item['value'])}"
        for item in identity
    ]
    if not upsert_tokens:
        return None

    demographics = {"resourceType": resource_type}
    demographics.update(
        {
            field: copy.deepcopy(resource[field])
            for field in MDM_DEMOGRAPHIC_FIELDS[resource_type]
            if field in resource
        }
    )
    # Nur die normalisierten, identitaetsrelevanten Identifier in den MPI.
    demographics["identifier"] = identity
    # Namens-Aliasse in deutscher Umschrift fuer Kandidatensuche und Matcher.
    aliases = name_matching_aliases(demographics.get("name"))
    if aliases:
        names = demographics["name"]
        demographics["name"] = ([names] if isinstance(names, dict) else list(names)) + aliases
    response = requests.put(
        f"{MDM_BASE.rstrip('/')}/{resource_type}",
        # Alle Identifier als UND-Bedingung: jede Quelle behaelt ihren eigenen
        # MPI-Source-Record; nur der identische Re-Import aktualisiert ihn.
        params={"identifier": upsert_tokens},
        json=demographics,
        headers={
            "Content-Type": "application/fhir+json",
            "Accept": "application/fhir+json",
        },
        timeout=60,
    )
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError as exc:
        raise FhirMdmLookupError("MPI demographics feed returned invalid JSON") from exc
    if not isinstance(payload, dict) or payload.get("resourceType") != resource_type:
        raise FhirMdmLookupError("MPI demographics feed returned an unexpected resource")
    return payload.get("id")


def find_clinical_by_identity(resource_type: str, *identifier_sets) -> dict | None:
    """Find the clinical-server record for an identity via business identifiers.

    Merges the given identifier lists (typically the incoming resource's and
    its MPI Golden Record's) and searches the clinical server. Raises
    FhirResourceMatchConflictError when the identifiers point at different
    clinical records.
    """
    identifiers, seen = [], set()
    for identifier_set in identifier_sets:
        items = identifier_set or []
        if isinstance(items, dict):
            items = [items]
        for item in items:
            if not isinstance(item, dict) or not item.get("system") or not item.get("value"):
                continue
            key = (item["system"], item["value"])
            if key in seen:
                continue
            seen.add(key)
            identifiers.append({"system": item["system"], "value": item["value"]})
    if not identifiers:
        return None
    return find_existing_resource_by_identifier(
        {"resourceType": resource_type, "identifier": identifiers}
    )


def resolve_mdm_clinical_match(resource: dict) -> dict | None:
    """Resolve a master-data resource to its clinical-server record via the MPI.

    The MPI answers identity ($mdm-match); the clinical record is then located
    through the merged business identifiers of the Golden Record and the
    incoming resource. Returns None without an MPI match or without an
    existing clinical record; possible matches and ambiguity raise conflicts.
    """
    golden = find_mdm_match(resource)
    if golden is None:
        return None
    return find_clinical_by_identity(
        resource["resourceType"], golden.get("identifier"), resource.get("identifier"),
    )


def make_mdm_same_patient_matcher():
    """Treat Patient references as the same person only when identical.

    Since the MPI split, clinical resources reference clinical Patients only;
    identity is resolved against the MPI before the write, so differing
    references mean different patients. Mixed source/golden references no
    longer exist in the clinical server.
    """

    def same_patient(existing_reference, incoming_reference):
        if not all(
            re.fullmatch(r"Patient/[A-Za-z0-9.-]{1,64}", reference)
            for reference in (existing_reference, incoming_reference)
        ):
            return False
        return existing_reference == incoming_reference

    return same_patient


def find_confirmed_patient_source_ids(golden_id: str) -> list[str]:
    golden_reference = f"Patient/{golden_id}"
    response = requests.get(
        f"{MDM_BASE.rstrip('/')}/$mdm-query-links",
        params={
            "goldenResourceId": golden_reference, "resourceType": "Patient",
            "matchResult": "MATCH", "_count": 50,
        },
        headers={"Accept": "application/fhir+json"},
        timeout=30,
        allow_redirects=False,
    )
    if response.status_code != 200:
        raise FhirMdmLookupError("FHIR MDM link query failed")
    parameters = _link_parameters(response)
    sources = set()
    for parameter in parameters:
        if parameter.get("name") == "next":
            raise FhirMdmLookupError("FHIR MDM source list is incomplete")
        if parameter.get("name") != "link":
            continue
        source, target = _confirmed_link_fields(parameter, "Patient")
        if target != golden_reference:
            raise FhirMdmLookupError("FHIR MDM returned a link for another Golden Patient")
        source_id = source.split("/", 1)[1]
        if source_id in sources:
            raise FhirMdmMatchConflictError("Patient has duplicate confirmed MDM links")
        sources.add(source_id)

    for source_id in sources:
        if find_linked_golden_id("Patient", source_id) != golden_id:
            raise FhirMdmMatchConflictError("Patient source has no unique confirmed Golden Patient")
    return sorted(sources)


def find_mdm_match(resource: dict, fhir_base: str | None = None):
    fhir_base = fhir_base or MDM_BASE
    matches = find_mdm_matches(resource, fhir_base=fhir_base)
    if not matches:
        return None

    resource_type = resource["resourceType"]
    certain_matches = [match for match in matches if match["grade"] == "certain"]
    possible_matches = [match for match in matches if match["grade"] != "certain"]
    # Ohne sicheren Treffer bleibt jeder moegliche Treffer ein Klaerungsfall.
    if not certain_matches:
        raise FhirMdmMatchConflictError(
            f"{resource_type} has a possible MDM match; import requires review."
        )

    def golden_id_of(candidate: dict) -> str | None:
        if any(
            tag.get("system") == MDM_RECORD_STATUS_SYSTEM and tag.get("code") == "GOLDEN_RECORD"
            for tag in candidate.get("meta", {}).get("tag", [])
        ):
            return candidate["id"]
        return find_linked_golden_id(resource_type, candidate["id"], fhir_base)

    golden_ids = set()
    for match in certain_matches:
        linked_id = golden_id_of(match["resource"])
        if linked_id is None:
            raise FhirMdmMatchConflictError(
                f"{resource_type} does not have a unique confirmed link to a Golden Record."
            )
        golden_ids.add(linked_id)

    if len(golden_ids) > 1:
        raise FhirMdmMatchConflictError(
            f"{resource_type} has certain MDM matches to multiple Golden Records."
        )
    golden_id = next(iter(golden_ids))

    # Seit ch-golden-v5 traegt der Golden Record keine Business-Identifier
    # mehr und erscheint daher als possible-Beitreffer. Moegliche Treffer
    # sind nur dann ein Klaerungsfall, wenn sie auf einen ANDEREN Golden
    # Record zeigen als die sicheren Treffer.
    for match in possible_matches:
        if golden_id_of(match["resource"]) != golden_id:
            raise FhirMdmMatchConflictError(
                f"{resource_type} has a possible MDM match; import requires review."
            )

    matches_by_id = {
        match["resource"]["id"]: match["resource"]
        for match in matches
    }
    if golden_id in matches_by_id:
        return matches_by_id[golden_id]

    response = requests.get(
        f"{fhir_base.rstrip('/')}/{resource_type}/{golden_id}",
        headers={"Accept": "application/fhir+json"},
        timeout=60,
    )
    response.raise_for_status()
    try:
        golden = response.json()
    except ValueError as exc:
        raise FhirMdmLookupError("FHIR Golden Record read returned invalid JSON") from exc
    if (
        not isinstance(golden, dict)
        or golden.get("resourceType") != resource_type
        or golden.get("id") != golden_id
    ):
        raise FhirMdmLookupError("FHIR Golden Record read returned an unexpected resource")
    return golden


def reconcile_mdm_resources(bundle: dict):
    if not isinstance(bundle, dict) or bundle.get("resourceType") != "Bundle":
        raise ValueError("FHIR Bundle expected")
    entries = bundle.get("entry") or []
    if not isinstance(entries, list):
        raise ValueError("FHIR Bundle entries must be a list")

    reference_map = {}
    entries_to_remove = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        resource = entry.get("resource")
        if not isinstance(resource, dict):
            continue
        resource_type = resource.get("resourceType")
        if resource_type not in MDM_RESOURCE_TYPES:
            continue

        # Grundsatz: AHVN13 im Importbundle immer ohne Punkte, damit der
        # klinische Server dieselbe Schreibweise wie der MPI traegt.
        normalize_resource_ahvn13(resource)

        existing = resolve_mdm_clinical_match(resource)
        feed_mdm_demographics(resource)
        if not existing:
            continue

        target_reference = f"{resource_type}/{existing['id']}"
        previous_id = resource.get("id")
        if previous_id:
            reference_map[f"{resource_type}/{previous_id}"] = target_reference
        if entry.get("fullUrl"):
            reference_map[entry["fullUrl"]] = target_reference
        entries_to_remove.add(id(entry))

    rewrite_bundle_references(bundle, reference_map)
    if entries_to_remove:
        bundle["entry"] = [
            entry for entry in entries if id(entry) not in entries_to_remove
        ]
    return reference_map
