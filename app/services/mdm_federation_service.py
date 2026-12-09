"""Föderiertes Lesen über den MPI.

Die Suche klärt Identität ausschliesslich über den MPI ($mdm-match);
klinische Daten werden anschliessend direkt aus den registrierten
Quellsystemen gezogen — mit dem je Quelle passenden Business-Identifier
als Abfrageschlüssel. Der MPI speichert dafür keine fremden
Resource-IDs, sondern nur die Identifier der Source-Records.

Quellen sind partial-tolerant: eine nicht erreichbare Quelle liefert
einen Fehlerstatus, bricht aber die Aggregation nicht ab.
"""

import copy
import logging
import os

import requests

from config import FHIR_BASE, MDM_BASE, VACD_SEND_BASE_URL
from services.epic_oauth_service import epic_access_token, epic_oauth_configured
from services.fhir_mdm_service import (
    MDM_RECORD_STATUS_SYSTEM,
    find_clinical_by_identity,
    find_confirmed_patient_source_ids,
    find_linked_golden_id,
    find_mdm_matches,
)
from terminology.allergy import ALLERGY_DISPLAY_TRANSLATIONS
from terminology.cvx import SYSTEM as CVX_SYSTEM, snomed_code_for_cvx
from terminology.echosos import SNOMED_SYSTEM

logger = logging.getLogger(__name__)

MDM_SOURCE_TAG_SYSTEM = "https://fhir.omnilink.ch/fhir/NamingSystem/mdm-source"

AHVN13 = "urn:oid:2.16.756.5.32"
EPIC_CEID_SYSTEMS = (
    "urn:oid:1.2.840.114350.1.13.521.3.7.3.688884.100",
    "urn:oid:1.2.840.114350.1.13.0.1.7.3.688884.100",
)
# Fallback-Systeme: die Epic-Sandbox findet nicht jeden Patienten über
# die CEID (z. B. Linda Ross), wohl aber über EPI/MRN-Identifier.
EPIC_FALLBACK_SYSTEMS = (
    "urn:oid:1.2.840.114350.1.13.0.1.7.5.737384.0",
    "urn:oid:1.2.840.114350.1.13.0.1.7.2.698084",
    "urn:oid:1.2.840.114350.1.13.0.1.7.5.737384.14",
)
# Epic liefert die eigene FHIR-ID als regulären Identifier aus; im MPI
# hinterlegt dient sie als Direktschlüssel (Patient/{id}-Read statt Suche).
EPIC_FHIR_ID_SYSTEM = "http://open.epic.com/FHIR/StructureDefinition/patient-fhir-id"
VACD_EHR_ID = "urn:che:epr:ch-vacd:ehr-id"


def mdm_sources() -> list[dict]:
    """Registrierte Quellsysteme für das föderierte Lesen.

    ``query_systems``: Identifier-Systeme, mit denen die Quelle abgefragt
    werden kann (Reihenfolge = Präferenz; None = alle Identifier).
    ``mode``: ``everything`` (Patient/$everything) oder ``resources``
    (gezielte Suchen je Ressourcentyp).
    """
    sources = [
        {
            "key": "intern",
            "label": "Interner klinischer FHIR-Server",
            "base": FHIR_BASE,
            "query_systems": None,
            "mode": "everything",
        },
        {
            "key": "vacd",
            "label": "Impfdossier (VACD)",
            "base": os.getenv("MDM_SOURCE_VACD_BASE") or VACD_SEND_BASE_URL,
            "query_systems": [VACD_EHR_ID, AHVN13],
            # Der offene /api/fhir-Alias des Demoservers unterstuetzt fuer
            # Patient nur die name-Suche; Kandidaten werden danach ueber die
            # Identifier-Schnittmenge mit dem MPI-Pool verifiziert.
            "search_by": "name",
            "mode": "resources",
            "resource_types": ["Immunization", "AllergyIntolerance", "Condition"],
        },
        {
            "key": "epic",
            "label": "Epic",
            "base": os.getenv("EPIC_FHIR_BASE_URL", ""),
            "query_systems": list(EPIC_CEID_SYSTEMS) + list(EPIC_FALLBACK_SYSTEMS),
            "direct_id_system": EPIC_FHIR_ID_SYSTEM,
            # Epic kennt kein Patient/$everything (404); Patient/$summary
            # liefert das kuratierte IPS-Dokument (Allergien, Impfungen,
            # Medikation, Probleme) in einem Aufruf. Die registrierten
            # Einzel-APIs ergaenzen, was das IPS nicht enthaelt
            # (Labs, Befunde, Prozeduren, Ziele, Medikationsangaben).
            "mode": "summary",
            "queries": [
                ("Observation", {"category": "laboratory"}),
                ("Observation", {"category": "vital-signs"}),
                ("Observation", {"category": "social-history"}),
                ("DiagnosticReport", {}),
                ("DocumentReference", {}),
                ("Procedure", {}),
                ("Goal", {}),
                ("Device", {}),
                ("MedicationStatement", {}),
            ],
            # Statisches Token hat Vorrang; sonst Backend-OAuth2 mit
            # JWT-Client-Assertion (epic_oauth_service).
            "token": os.getenv("EPIC_FHIR_TOKEN", ""),
            "oauth": "epic",
        },
    ]
    for source in sources:
        source["configured"] = bool(source["base"])
        if source.get("oauth") == "epic":
            source["configured"] = bool(source["base"]) and (
                bool(source.get("token")) or epic_oauth_configured()
            )
    return sources


def _headers(source: dict) -> dict:
    headers = {"Accept": "application/fhir+json"}
    if source.get("token"):
        headers["Authorization"] = f"Bearer {source['token']}"
    elif source.get("oauth") == "epic":
        headers["Authorization"] = f"Bearer {epic_access_token()}"
    return headers


def _is_golden(resource: dict) -> bool:
    return any(
        tag.get("system") == MDM_RECORD_STATUS_SYSTEM and tag.get("code") == "GOLDEN_RECORD"
        for tag in resource.get("meta", {}).get("tag", [])
    )


def _clean_identifiers(resources) -> list[dict]:
    identifiers, seen = [], set()
    for resource in resources:
        for item in resource.get("identifier") or []:
            if not isinstance(item, dict) or not item.get("system") or not item.get("value"):
                continue
            key = (item["system"], item["value"])
            if key in seen:
                continue
            seen.add(key)
            identifiers.append({"system": item["system"], "value": item["value"]})
    return identifiers


def _display(resource: dict) -> dict:
    names = resource.get("name") or []
    name = next((n for n in names if n.get("use") == "official"), names[0] if names else {})
    return {
        "name": name.get("text")
        or " ".join([*(name.get("given") or []), name.get("family") or ""]).strip(),
        "birthDate": resource.get("birthDate"),
        "gender": resource.get("gender"),
    }


def _sources_for(identifiers: list[dict]) -> list[dict]:
    systems = {item["system"] for item in identifiers}
    result = []
    for source in mdm_sources():
        wanted = source["query_systems"]
        label = source["label"]
        if wanted is None:
            # intern: nicht raten, sondern wirklich auf dem klinischen
            # Server nachschauen — der MPI kennt auch Identitaeten ohne
            # klinischen Record (z. B. reine Fremdsystem-Patienten).
            known = False
            if identifiers and source["configured"]:
                try:
                    known = find_clinical_by_identity("Patient", identifiers) is not None
                except Exception:
                    # Mehrdeutig oder nicht erreichbar: es existiert etwas.
                    known = True
        else:
            known = bool(systems.intersection(wanted))
            if source["key"] == "epic" and systems.intersection(EPIC_CEID_SYSTEMS):
                label = "Epic_CEID"
        result.append(
            {
                "key": source["key"],
                "label": label,
                "configured": source["configured"],
                "known": known and source["configured"],
            }
        )
    return result


def federated_patient_search(criteria: dict) -> list[dict]:
    """MPI-Suche: Identität + Übersicht, welche Quellen die Person kennen."""
    probe = {"resourceType": "Patient"}
    name = {}
    if criteria.get("family"):
        name["family"] = criteria["family"]
    if criteria.get("given"):
        name["given"] = [criteria["given"]]
    if name:
        probe["name"] = [name]
    if criteria.get("birthdate"):
        probe["birthDate"] = criteria["birthdate"]
    if criteria.get("identifier") and "|" in criteria["identifier"]:
        system, value = criteria["identifier"].split("|", 1)
        probe["identifier"] = [{"system": system, "value": value}]
    if len(probe) == 1:
        raise ValueError("Mindestens ein Suchkriterium angeben")

    matches = find_mdm_matches(probe)
    by_golden: dict[str, dict] = {}
    for match in matches:
        resource = match["resource"]
        golden_id = (
            resource["id"] if _is_golden(resource)
            else find_linked_golden_id("Patient", resource["id"])
        )
        if not golden_id:
            continue
        group = by_golden.setdefault(
            golden_id, {"goldenId": golden_id, "grade": match["grade"], "records": []}
        )
        group["records"].append(resource)
        if match["grade"] == "certain":
            group["grade"] = "certain"

    results = []
    for golden_id, group in by_golden.items():
        identifiers = _clean_identifiers(group["records"])
        display_source = next(
            (r for r in group["records"] if not _is_golden(r)), group["records"][0]
        )
        results.append(
            {
                "goldenId": golden_id,
                "grade": group["grade"],
                **_display(display_source),
                "identifiers": identifiers,
                "sources": _sources_for(identifiers),
            }
        )
    return results


def _tagged(resource: dict, source: dict) -> dict:
    tagged = copy.deepcopy(resource)
    meta = tagged.setdefault("meta", {})
    tags = [t for t in meta.get("tag", []) if t.get("system") != MDM_SOURCE_TAG_SYSTEM]
    tags.append(
        {"system": MDM_SOURCE_TAG_SYSTEM, "code": source["key"], "display": source["label"]}
    )
    meta["tag"] = tags
    return tagged


def _find_source_patient(
    source: dict, identifiers: list[dict], family_names: list[str] | None = None,
) -> str | None:
    wanted = source["query_systems"]
    identifier_keys = {(item["system"], item["value"]) for item in identifiers}

    # Direktschlüssel: quellenlokale FHIR-ID aus dem MPI (z. B. Epic
    # patient-fhir-id) erspart die Identifier-Suche; bei 404 o. ä. fällt
    # die Auflösung auf den Suchweg zurück.
    direct_system = source.get("direct_id_system")
    if direct_system:
        for item in identifiers:
            if item["system"] != direct_system or not item["value"]:
                continue
            response = requests.get(
                f"{source['base'].rstrip('/')}/Patient/{item['value']}",
                headers=_headers(source),
                timeout=15,
            )
            if response.status_code == 200:
                resource = response.json()
                if isinstance(resource, dict) and resource.get("resourceType") == "Patient":
                    return resource.get("id") or item["value"]
            break

    if source.get("search_by") == "name":
        # Suchweg Name (offener Demoserver); Identitaet wird ueber die
        # Identifier-Schnittmenge mit dem MPI-Pool verifiziert.
        verified_ids = set()
        for family in family_names or []:
            response = requests.get(
                f"{source['base'].rstrip('/')}/Patient",
                params={"name": family, "_count": 20},
                headers=_headers(source),
                timeout=15,
            )
            response.raise_for_status()
            for entry in response.json().get("entry") or []:
                resource = entry.get("resource") if isinstance(entry, dict) else None
                if not isinstance(resource, dict) or resource.get("resourceType") != "Patient":
                    continue
                candidate_keys = {
                    (item.get("system"), item.get("value"))
                    for item in resource.get("identifier") or []
                    if isinstance(item, dict)
                }
                if candidate_keys & identifier_keys and resource.get("id"):
                    verified_ids.add(resource["id"])
        if len(verified_ids) > 1:
            raise RuntimeError(f"Identitaet ist in {source['key']} nicht eindeutig")
        return next(iter(verified_ids), None)

    candidates = [
        item for item in identifiers if wanted is None or item["system"] in wanted
    ]
    if wanted is not None:
        candidates.sort(key=lambda item: wanted.index(item["system"]))
    for item in candidates:
        response = requests.get(
            f"{source['base'].rstrip('/')}/Patient",
            params={"identifier": f"{item['system']}|{item['value']}", "_count": 2},
            headers=_headers(source),
            timeout=15,
        )
        response.raise_for_status()
        bundle = response.json()
        entries = [
            entry["resource"]
            for entry in bundle.get("entry") or []
            if isinstance(entry, dict)
            and isinstance(entry.get("resource"), dict)
            and entry["resource"].get("resourceType") == "Patient"
        ]
        if len(entries) == 1 and entries[0].get("id"):
            return entries[0]["id"]
        if len(entries) > 1:
            raise RuntimeError(
                f"Identifier {item['system']}|{item['value']} ist in {source['key']} nicht eindeutig"
            )
    return None


def _fetch_source_resources(source: dict, patient_id: str) -> list[dict]:
    base = source["base"].rstrip("/")
    resources = []
    if source["mode"] == "everything":
        response = requests.get(
            f"{base}/Patient/{patient_id}/$everything",
            params={"_count": 500},
            headers=_headers(source),
            timeout=30,
        )
        response.raise_for_status()
        for entry in response.json().get("entry") or []:
            resource = entry.get("resource") if isinstance(entry, dict) else None
            if isinstance(resource, dict) and resource.get("resourceType") != "OperationOutcome":
                resources.append(resource)
        return resources

    if source["mode"] == "summary":
        # IPS-Dokument (Patient/$summary): Document-Bundle flach uebernehmen,
        # danach optionale Einzelabfragen (dedupliziert per Resource-ID).
        response = requests.get(
            f"{base}/Patient/{patient_id}/$summary",
            headers=_headers(source),
            timeout=60,
        )
        response.raise_for_status()
        for entry in response.json().get("entry") or []:
            resource = entry.get("resource") if isinstance(entry, dict) else None
            if isinstance(resource, dict) and resource.get("resourceType") != "OperationOutcome":
                resources.append(resource)
        seen = {(r.get("resourceType"), r.get("id")) for r in resources}
        for resource_type, extra_params in source.get("queries") or []:
            response = requests.get(
                f"{base}/{resource_type}",
                params={"patient": patient_id, "_count": 200, **extra_params},
                headers=_headers(source),
                timeout=30,
            )
            if response.status_code != 200:
                continue
            for entry in response.json().get("entry") or []:
                resource = entry.get("resource") if isinstance(entry, dict) else None
                if not isinstance(resource, dict) or resource.get("resourceType") != resource_type:
                    continue
                key = (resource.get("resourceType"), resource.get("id"))
                if key in seen:
                    continue
                seen.add(key)
                resources.append(resource)
        return resources

    # mode "resources": Patient + gezielte Suchen je Ressourcentyp
    patient = requests.get(
        f"{base}/Patient/{patient_id}", headers=_headers(source), timeout=15
    )
    patient.raise_for_status()
    resources.append(patient.json())
    for resource_type in source.get("resource_types") or []:
        response = requests.get(
            f"{base}/{resource_type}",
            params={"patient": patient_id, "_count": 200},
            headers=_headers(source),
            timeout=15,
        )
        if response.status_code != 200:
            continue
        for entry in response.json().get("entry") or []:
            resource = entry.get("resource") if isinstance(entry, dict) else None
            if isinstance(resource, dict) and resource.get("resourceType") == resource_type:
                resources.append(resource)
    return resources


def federated_external_resources(patient: dict) -> tuple[list[dict], list[dict]]:
    """Klinische Ressourcen aus den externen Quellen für einen klinischen Patienten.

    Identität über die Business-Identifier des klinischen Records (die
    MPI-Reconciliation hält sie synchron); ``intern`` wird ausgelassen,
    die interne Akte lädt der Aufrufer selbst. Fremde Patient-Ressourcen
    werden nicht übernommen (Demografie kommt vom internen Record).
    Fehler einer Quelle brechen nichts ab — Status je Quelle im zweiten
    Rückgabewert.
    """
    identifiers = _clean_identifiers([patient])
    family_names = [
        name["family"]
        for name in patient.get("name") or []
        if isinstance(name, dict) and name.get("family")
    ]
    resources, summary = [], []
    for source in mdm_sources():
        if source["key"] == "intern":
            continue
        entry = {"key": source["key"], "label": source["label"]}
        if not source["configured"]:
            entry["status"] = "nicht konfiguriert"
            summary.append(entry)
            continue
        try:
            source_patient_id = _find_source_patient(source, identifiers, family_names)
            if source_patient_id is None:
                entry["status"] = "nicht bekannt"
            else:
                fetched = [
                    resource
                    for resource in _fetch_source_resources(source, source_patient_id)
                    if resource.get("resourceType") != "Patient"
                ]
                resources.extend(_tagged(resource, source) for resource in fetched)
                entry.update({"status": "ok", "resourceCount": len(fetched)})
        except Exception as exc:  # Quelle darf die Aggregation nicht abbrechen
            logger.warning(
                "MDM federation source %s failed: %s", source["key"], type(exc).__name__
            )
            entry["status"] = f"Fehler: {type(exc).__name__}"
        summary.append(entry)
    return resources, summary


def _vaccine_display_mapping(resource: dict) -> dict | None:
    if resource.get("resourceType") != "Immunization":
        return None
    vaccine_code = resource.get("vaccineCode")
    if not isinstance(vaccine_code, dict) or not isinstance(vaccine_code.get("coding"), list):
        return None
    codings = vaccine_code["coding"]
    if any(isinstance(coding, dict) and coding.get("system") == SNOMED_SYSTEM for coding in codings):
        return None
    cvx_values = [
        coding.get("code")
        for coding in codings
        if isinstance(coding, dict) and coding.get("system") == CVX_SYSTEM
    ]
    if not cvx_values or any(
        not isinstance(code, str) or not code.isascii() or not code.isdigit()
        for code in cvx_values
    ):
        return None
    cvx_codes = set(cvx_values)
    snomed_codes = {snomed_code_for_cvx(code) for code in cvx_codes}
    if None in snomed_codes or len(snomed_codes) != 1:
        return None
    return {"cvxCodes": sorted(cvx_codes), "snomedCode": snomed_codes.pop()}


def federated_patient_everything(golden_id: str, source_keys: list[str] | None = None) -> dict:
    """Klinische Daten einer Identität aus allen bekannten Quellen."""
    response = requests.get(
        f"{MDM_BASE.rstrip('/')}/Patient/{golden_id}",
        headers={"Accept": "application/fhir+json"},
        timeout=15,
    )
    response.raise_for_status()
    golden = response.json()
    if not isinstance(golden, dict) or golden.get("resourceType") != "Patient" or not _is_golden(golden):
        raise ValueError("goldenId verweist nicht auf einen Golden Record im MPI")

    records = [golden]
    for source_id in find_confirmed_patient_source_ids(golden_id):
        record = requests.get(
            f"{MDM_BASE.rstrip('/')}/Patient/{source_id}",
            headers={"Accept": "application/fhir+json"},
            timeout=15,
        )
        record.raise_for_status()
        records.append(record.json())
    identifiers = _clean_identifiers(records)
    family_names = []
    for record in records:
        for name in record.get("name") or []:
            family = name.get("family") if isinstance(name, dict) else None
            if family and family not in family_names:
                family_names.append(family)

    entries, source_summary = [], []
    for source in mdm_sources():
        if source_keys and source["key"] not in source_keys:
            continue
        summary = {"key": source["key"], "label": source["label"]}
        if not source["configured"]:
            summary["status"] = "nicht konfiguriert"
            source_summary.append(summary)
            continue
        try:
            patient_id = _find_source_patient(source, identifiers, family_names)
            if patient_id is None:
                summary["status"] = "nicht bekannt"
            else:
                resources = _fetch_source_resources(source, patient_id)
                entries.extend(
                    {"resource": _tagged(resource, source)} for resource in resources
                )
                summary.update(
                    {"status": "ok", "patientId": patient_id, "resourceCount": len(resources)}
                )
        except Exception as exc:  # Quelle darf die Aggregation nicht abbrechen
            logger.warning("MDM federation source %s failed: %s", source["key"], type(exc).__name__)
            summary["status"] = f"Fehler: {type(exc).__name__}"
        source_summary.append(summary)

    vaccine_display_mappings = []
    for index, entry in enumerate(entries):
        mapping = _vaccine_display_mapping(entry["resource"])
        if mapping is not None:
            vaccine_display_mappings.append({"entryIndex": index, **mapping})

    return {
        "goldenId": golden_id,
        **_display(records[1] if len(records) > 1 else golden),
        "identifiers": identifiers,
        "sources": source_summary,
        "allergyDisplayTranslations": ALLERGY_DISPLAY_TRANSLATIONS,
        "vaccineDisplayMappings": vaccine_display_mappings,
        "bundle": {
            "resourceType": "Bundle",
            "type": "searchset",
            "total": len(entries),
            "entry": entries,
        },
    }
