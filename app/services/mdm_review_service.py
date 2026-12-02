"""POSSIBLE_MATCH-Klärung und Bestandsabgleich gegen den separaten MPI.

Der MPI (``MDM_BASE``) hält Identität, Identifier und MDM-Links. Dieses Modul
liefert die offenen POSSIBLE_MATCH-Links zur fachlichen Klärung, schreibt die
Entscheidung über ``$mdm-update-link`` zurück und füllt den MPI initial aus
dem Bestand des klinischen Servers (``FHIR_BASE``).
"""

import logging
import os
import re

import requests

from config import FHIR_BASE, MDM_BASE, PMLC_KEYCLOAK_ISSUER
from services.fhir_mdm_service import (
    FhirMdmLookupError,
    MDM_DEMOGRAPHIC_FIELDS,
    MDM_RESOURCE_TYPES,
    _link_parameters,
    feed_mdm_demographics,
)
from services.pmlc_auth_service import authorize_keycloak

logger = logging.getLogger(__name__)

REVIEW_MATCH_RESULTS = {"MATCH", "NO_MATCH"}
_ID_PATTERN = r"[A-Za-z0-9.-]{1,64}"


def authorize_mdm_review(authorization: str) -> dict:
    return authorize_keycloak(
        authorization,
        issuer=os.getenv("MDM_REVIEW_KEYCLOAK_ISSUER", PMLC_KEYCLOAK_ISSUER),
        audience=os.getenv("MDM_REVIEW_KEYCLOAK_AUDIENCE", ""),
        clients=os.getenv("MDM_REVIEW_KEYCLOAK_ALLOWED_CLIENTS", "app-omnilink-cardtest"),
        required_role=os.getenv("MDM_REVIEW_KEYCLOAK_REQUIRED_ROLE", ""),
        purpose="MDM-Review",
    )


def _mpi_resource(reference: str) -> dict:
    resource_type = reference.split("/", 1)[0]
    response = requests.get(
        f"{MDM_BASE.rstrip('/')}/{reference}",
        headers={"Accept": "application/fhir+json"},
        timeout=30,
    )
    response.raise_for_status()
    try:
        resource = response.json()
    except ValueError as exc:
        raise FhirMdmLookupError("MPI resource read returned invalid JSON") from exc
    if not isinstance(resource, dict) or resource.get("resourceType") != resource_type:
        raise FhirMdmLookupError("MPI resource read returned an unexpected resource")
    return resource


def _display_subset(resource: dict) -> dict:
    fields = ("id",) + MDM_DEMOGRAPHIC_FIELDS[resource["resourceType"]]
    return {field: resource[field] for field in fields if field in resource}


def list_possible_matches(resource_type: str = "Patient", count: int = 50) -> list[dict]:
    """Offene POSSIBLE_MATCH-Links des MPI mit Demografie beider Seiten."""
    if resource_type not in MDM_RESOURCE_TYPES:
        raise ValueError("Unsupported MDM resourceType")
    response = requests.get(
        f"{MDM_BASE.rstrip('/')}/$mdm-query-links",
        params={
            "resourceType": resource_type,
            "matchResult": "POSSIBLE_MATCH",
            "_count": count,
        },
        headers={"Accept": "application/fhir+json"},
        timeout=60,
    )
    response.raise_for_status()
    reference_pattern = rf"{re.escape(resource_type)}/{_ID_PATTERN}"
    pairs = []
    for parameter in _link_parameters(response):
        if parameter.get("name") != "link":
            continue
        parts = parameter.get("part") or []
        fields = {
            part.get("name"): part.get("valueString")
            for part in parts
            if isinstance(part, dict)
        }
        source_ref = fields.get("sourceResourceId")
        golden_ref = fields.get("goldenResourceId")
        if not all(
            isinstance(ref, str) and re.fullmatch(reference_pattern, ref)
            for ref in (source_ref, golden_ref)
        ):
            raise FhirMdmLookupError("FHIR MDM link query returned an invalid link")
        pairs.append(
            {
                "goldenResourceId": golden_ref,
                "sourceResourceId": source_ref,
                "golden": _display_subset(_mpi_resource(golden_ref)),
                "source": _display_subset(_mpi_resource(source_ref)),
            }
        )
    return pairs


def update_possible_match(
    golden_reference: str, source_reference: str, match_result: str,
) -> dict:
    """Schreibt die fachliche Entscheidung (MATCH/NO_MATCH) in den MPI."""
    if match_result not in REVIEW_MATCH_RESULTS:
        raise ValueError("matchResult muss MATCH oder NO_MATCH sein")
    for reference in (golden_reference, source_reference):
        if not isinstance(reference, str) or not any(
            re.fullmatch(rf"{re.escape(resource_type)}/{_ID_PATTERN}", reference)
            for resource_type in MDM_RESOURCE_TYPES
        ):
            raise ValueError("Ungültige MPI-Referenz")
    if golden_reference.split("/", 1)[0] != source_reference.split("/", 1)[0]:
        raise ValueError("Golden- und Source-Referenz müssen denselben Typ haben")

    response = requests.post(
        f"{MDM_BASE.rstrip('/')}/$mdm-update-link",
        json={
            "resourceType": "Parameters",
            "parameter": [
                {"name": "goldenResourceId", "valueString": golden_reference},
                {"name": "resourceId", "valueString": source_reference},
                {"name": "matchResult", "valueString": match_result},
            ],
        },
        headers={
            "Content-Type": "application/fhir+json",
            "Accept": "application/fhir+json",
        },
        timeout=60,
    )
    response.raise_for_status()
    return {
        "goldenResourceId": golden_reference,
        "sourceResourceId": source_reference,
        "matchResult": match_result,
    }


def backfill_mdm_from_clinical(
    resource_types: tuple[str, ...] | None = None, page_size: int = 100,
) -> dict:
    """Füttert den MPI mit den Demografika des klinischen Bestands.

    Blättert über alle Patient-/Practitioner-/Organization-Ressourcen des
    klinischen Servers und schreibt sie über den konditionalen
    Demografie-Upsert in den MPI. Ressourcen ohne Identifier werden gezählt
    und übersprungen.
    """
    summary = {}
    for resource_type in resource_types or sorted(MDM_RESOURCE_TYPES):
        if resource_type not in MDM_RESOURCE_TYPES:
            raise ValueError("Unsupported MDM resourceType")
        fed = skipped = 0
        url = f"{FHIR_BASE.rstrip('/')}/{resource_type}"
        params = {"_count": str(page_size)}
        while url:
            response = requests.get(
                url,
                params=params,
                headers={"Accept": "application/fhir+json"},
                timeout=60,
            )
            params = None
            response.raise_for_status()
            try:
                bundle = response.json()
            except ValueError as exc:
                raise FhirMdmLookupError(
                    f"{resource_type} backfill search returned invalid JSON"
                ) from exc
            if not isinstance(bundle, dict) or bundle.get("resourceType") != "Bundle":
                raise FhirMdmLookupError(
                    f"{resource_type} backfill search returned no FHIR Bundle"
                )
            for entry in bundle.get("entry") or []:
                resource = entry.get("resource") if isinstance(entry, dict) else None
                if not isinstance(resource, dict) or resource.get("resourceType") != resource_type:
                    continue
                if feed_mdm_demographics(resource) is None:
                    skipped += 1
                else:
                    fed += 1
            url = next(
                (
                    link.get("url")
                    for link in bundle.get("link") or []
                    if isinstance(link, dict) and link.get("relation") == "next" and link.get("url")
                ),
                None,
            )
        summary[resource_type] = {"fed": fed, "skippedWithoutIdentifier": skipped}
        logger.info(
            "MDM backfill %s: fed=%s skipped=%s", resource_type, fed, skipped,
        )
    return summary
