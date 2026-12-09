import copy
import hashlib
import json
import logging
import os
import re
import traceback
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import unquote, urljoin, urlsplit

import requests

from fastapi import (
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from fhir.bundle import (
    build_bundle_entry,
    rewrite_bundle_references as _rewrite_bundle_references,
)
from parser.cda.constants import NS

from parser.cda.section_parser import (
    extract_sections,
    extract_code,
)
from parser.hl7v2.oru_r01_parser import parse_oru_r01, to_transaction_bundle

from builders.ch_core_patient_builder import (
    ensure_contact_address,
)

from converter.profile_detector import (
    detect_profile
)

from utils.fhir_utils import (
    cda_ts_to_fhir_date,
    cda_ts_to_fhir_datetime
)

from services.organization_service import (
    get_or_create_organization
)

from services.cda_bundle_service import (
    cda_to_fhir_bundle
)

from services.umzh_convert_service import (
    cda_to_etoc_document_bundle,
    cda_to_umzh_bundle,
)
from services.umzh_send_service import (
    send_umzh_bundle,
)
from services.vacd_send_service import (
    send_vacd_bundle,
    VacdValidationRejected,
    VACD_EHR_ID_SYSTEM,
    _embed_precreated_resource,
)
from services.emediplan_service import (
    build_ch_emed_validation_bundle,
    enrich_emediplan_bundle,
    emediplan_to_fhir_bundle,
    fhir_medications_to_epic_cda,
    fetch_medication_bundle_from_fhir_server,
)
from services.patient_service import (
    get_or_create_patient,
    PatientMatchConflictError,
    PatientLookupError,
    find_patient_by_id,
)
from services.fhir_duplicate_service import (
    FhirDuplicateLookupError,
    FhirResourceMatchConflictError,
    find_existing_resource_by_identifier,
)
from services.fhir_mdm_service import (
    FhirMdmLookupError,
    FhirMdmMatchConflictError,
    MDM_RESOURCE_TYPES,
    feed_mdm_demographics,
    find_clinical_by_identity,
    make_mdm_same_patient_matcher,
    reconcile_mdm_resources,
)
from services.cda_technical_identity import CdaTechnicalSourceConflict
from services.emediplan_qr_service import extract_emediplan_payload_from_file, resolve_emediplan_payload
from services.echosos_service import (
    extract_echosos_url,
    parse_echosos_data,
    to_poc_notfall_logobject,
    enrich_poc_notfall_logobject,
    EchoSosPatientMatchConflictError,
)
from services.echosos_review_service import (
    authorize_echosos, confirm_patient_review, start_patient_review,
)
from services.card_analysis_service import analyze_card
from services.terminology_service import (
    call_terminology_operation,
    enrich_bundle_terminology,
    validate_bundle_terminology,
)
from fhir.narrative import build_text_narrative, ensure_resource_narrative

# helpers
from parser.cda.helpers import (
    text_or_none,
    attr_or_none,
)

from config import (
    EPIC_JWKS_KID,
    EPIC_PUBLIC_KEY_PATH,
    FHIR_BASE,
    FHIR_EXTERNAL_BASE_URL,
    FHIR_EXTERNAL_TIMEOUT,
    MDM_BASE,
    TERMINOLOGY_BASE_URL,
    TERMINOLOGY_VALIDATION_MODE,
    VACD_SEND_BASE_URL,
    VACD_SEND_TIMEOUT,
)
from services.jwks_service import JwksConfigurationError, build_jwks
from services.fhir_validation_service import FhirValidationError, validate_fhir_bundle
from services.cda_validation_service import (
    CdaValidationError,
    MAX_CDA_BYTES,
    validate_cda_source,
)
from services.pmlc_service import PmlcServiceError, PmlcSourceError, generate_pmlc
from services.pmlc_auth_service import PmlcAuthError, authorize_pmlc
from services.mdm_review_service import (
    authorize_mdm_review,
    backfill_mdm_from_clinical,
    list_possible_matches,
    update_possible_match,
)
from services.mdm_federation_service import (
    federated_external_resources,
    federated_patient_everything,
    federated_patient_search,
    mdm_sources,
)
from services.refdata_service import RefdataRefreshError, refresh_partner_files
from services.emediplan_mapping_service import (
    EmediplanMappingRefreshError,
    refresh_emediplan_mappings,
)
from services.epic_vacd_service import build_vacd_source_bundle, is_epic_immunization_payload
from services.vacd_validation_service import VacdValidationError, validate_vacd_husky
from services.medication_import_validation_service import MedicationImportRejected, validate_medication_import


DEBUG_MODE = os.getenv(
    "DEBUG_MODE",
    "false"
).lower() == "true"

logger = logging.getLogger(__name__)

UMZH_SEND_BASE_URL = os.getenv("UMZH_SEND_BASE_URL", "")
UMZH_SEND_TIMEOUT = int(os.getenv("UMZH_SEND_TIMEOUT", "60"))
BRIDGELINK_CDA_URL = "https://api.omnilink.ch/v1/cda/convert"
# Ziel fuer /cda/import. Default ist uebergangsweise der bestehende
# BridgeLink-Convert-Kanal (der schreibt bereits nach HAPI). Sobald
# BridgeLink die Route /v1/cda/import bereitstellt, per Env umschalten:
# BRIDGELINK_CDA_IMPORT_URL=https://api.omnilink.ch/v1/cda/import
BRIDGELINK_CDA_IMPORT_URL = os.getenv(
    "BRIDGELINK_CDA_IMPORT_URL",
    BRIDGELINK_CDA_URL,
)
BRIDGELINK_EMEDIPLAN_IMPORT_URL = os.getenv(
    "BRIDGELINK_EMEDIPLAN_IMPORT_URL",
    "https://api.omnilink.ch/v1/emediplan/import",
)


def _validate_bundle(bundle):
    enrichment_report = enrich_bundle_terminology(bundle)
    logger.info(
        "Terminology enrichment: status=%s enriched=%s checked=%s",
        enrichment_report["status"],
        enrichment_report["enriched"],
        enrichment_report["checked"],
    )
    report = validate_bundle_terminology(bundle)
    logger.info(
        "Terminology validation: status=%s checked=%s",
        report["status"],
        report["checked"],
    )
    if TERMINOLOGY_VALIDATION_MODE == "strict" and report["status"] != "ok":
        raise ValueError("Terminology validation failed")
    return bundle


def _bundle_resource_identity(resource):
    if not isinstance(resource, dict):
        return ("invalid", str(resource))

    identifiers = resource.get("identifier", []) or []
    if isinstance(identifiers, dict):
        identifiers = [identifiers]

    normalized_identifiers = tuple(
        sorted(
            (
                str(identifier.get("system") or ""),
                str(identifier.get("value") or ""),
            )
            for identifier in identifiers
            if identifier.get("system") and identifier.get("value")
        )
    )

    if normalized_identifiers:
        return (
            "identifier",
            resource.get("resourceType"),
            normalized_identifiers,
        )

    payload = copy.deepcopy(resource)
    payload.pop("id", None)
    digest = hashlib.sha256(
        json.dumps(
            payload,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return ("payload", resource.get("resourceType"), digest)


def _stabilize_bundle(bundle, *, use_mdm=False):
    if not isinstance(bundle, dict) or not bundle.get("resourceType"):
        raise ValueError("FHIR Bundle or FHIR resource expected")

    if bundle.get("resourceType") != "Bundle":
        resource = copy.deepcopy(bundle)
        resource_type = resource["resourceType"]
        resource_id = resource.get("id")
        request = {
            "method": "PUT" if resource_id else "POST",
            "url": f"{resource_type}/{resource_id}" if resource_id else resource_type,
        }
        bundle = {
            "resourceType": "Bundle",
            "type": "transaction",
            "entry": [{"resource": resource, "request": request}],
        }

    entries = bundle.get("entry") or []
    if not isinstance(entries, list):
        raise ValueError("Bundle entry must be a list")

    if bundle.get("type") == "document":
        bundle = copy.deepcopy(bundle)
        bundle["type"] = "transaction"

    seen = set()
    stabilized_entries = []

    for entry in entries:
        if not isinstance(entry, dict):
            continue

        resource = entry.get("resource") or {}
        request = dict(entry.get("request") or {})
        method = request.get("method")

        if not request.get("method") or not request.get("url"):
            resource_type = resource.get("resourceType")
            resource_id = resource.get("id")
            if not resource_type:
                continue
            request = {
                "method": "PUT" if resource_id else "POST",
                "url": f"{resource_type}/{resource_id}" if resource_id else resource_type,
            }
            method = request["method"]

        identity = _bundle_resource_identity(resource)
        dedupe_identity = (
            ("id", resource.get("resourceType"), resource["id"])
            if resource.get("id")
            else identity
        )
        if (
            method == "POST"
            and identity[0] == "identifier"
            and (
                not use_mdm
                or resource.get("resourceType") not in MDM_RESOURCE_TYPES
            )
        ):
            if "ifNoneExist" not in request:
                identifier_values = [
                    (system, value)
                    for system, value in identity[2]
                    if system and value
                ]
                if identifier_values:
                    _, value = identifier_values[0]
                    request["ifNoneExist"] = f"identifier={value}"

        stabilized_entry = dict(entry)
        ensure_resource_narrative(resource)
        stabilized_entry["request"] = request

        if dedupe_identity in seen:
            logger.info("SKIP DUPLICATE BUNDLE RESOURCE: %s", dedupe_identity)
            continue

        seen.add(dedupe_identity)
        stabilized_entries.append(stabilized_entry)

    stabilized = copy.deepcopy(bundle)
    stabilized["entry"] = stabilized_entries
    return stabilized


def _reconcile_mdm_import_bundle(bundle):
    matched_references = reconcile_mdm_resources(bundle)
    included_patient_refs = {
        f"Patient/{(entry.get('resource') or {}).get('id')}"
        for entry in bundle.get("entry", [])
        if (entry.get("resource") or {}).get("resourceType") == "Patient"
        and (entry.get("resource") or {}).get("id")
    }
    known_patient_refs = {
        target
        for target in matched_references.values()
        if target.startswith("Patient/")
    }
    patient_refs = set()

    def collect_patient_references(value):
        if isinstance(value, dict):
            reference = value.get("reference")
            if isinstance(reference, str) and reference.startswith("Patient/"):
                patient_refs.add(reference.split("/_history/", 1)[0])
            for child in value.values():
                collect_patient_references(child)
        elif isinstance(value, list):
            for child in value:
                collect_patient_references(child)

    collect_patient_references(bundle)
    for patient_reference in patient_refs - included_patient_refs - known_patient_refs:
        patient_id = patient_reference.split("/", 1)[1]
        if not find_patient_by_id(patient_id):
            raise ValueError(
                f"Referenzierter FHIR Patient {patient_id} wurde nicht gefunden."
            )

    return bundle


def _resolve_existing_bundle_resources(bundle, *, match_procedure_patients=False):
    same_procedure_patient = make_mdm_same_patient_matcher()

    reference_map = {}
    for entry in bundle.get("entry", []):
        if not isinstance(entry, dict):
            continue
        resource = entry.get("resource")
        if not isinstance(resource, dict):
            continue
        resource_type = resource.get("resourceType")
        if resource_type in MDM_RESOURCE_TYPES:
            continue

        previous_id = resource.get("id")
        if match_procedure_patients and resource_type == "Procedure":
            resolved_entry = build_bundle_entry(
                resource, same_procedure_patient=same_procedure_patient,
            )
        else:
            resolved_entry = build_bundle_entry(resource)
        entry["request"] = resolved_entry["request"]
        current_id = resource.get("id")
        if previous_id and current_id and previous_id != current_id:
            reference_map[f"{resource_type}/{previous_id}"] = (
                f"{resource_type}/{current_id}"
            )

    _rewrite_bundle_references(bundle, reference_map)
    return bundle


def _rewrite_cda_transaction_references(bundle):
    reference_map = {}
    for entry in bundle.get("entry", []):
        resource = entry.get("resource", {})
        resource_type = resource.get("resourceType")
        resource_id = resource.get("id")
        full_url = entry.get("fullUrl")
        if not (resource_type and resource_id and full_url):
            continue
        reference = f"{resource_type}/{resource_id}"
        if reference in reference_map:
            raise FhirResourceMatchConflictError(
                "Ambiguous bundle resource identity; refusing to rewrite references"
            )
        reference_map[reference] = full_url
    _rewrite_bundle_references(bundle, reference_map)


def _reconcile_existing_emediplan_resources(bundle):
    reference_map = {}
    for entry in bundle.get("entry", []):
        resource = entry.get("resource") or {}
        resource_type = resource.get("resourceType")
        if resource_type not in {"Medication", "MedicationStatement"}:
            continue

        existing = find_existing_resource_by_identifier(resource)
        if not existing:
            continue

        existing_id = existing["id"]
        previous_id = resource.get("id")
        target_reference = f"{resource_type}/{existing_id}"
        if previous_id:
            reference_map[f"{resource_type}/{previous_id}"] = target_reference
        if entry.get("fullUrl"):
            reference_map[entry["fullUrl"]] = target_reference

        resource["id"] = existing_id
        entry["request"] = {"method": "PUT", "url": target_reference}
        logger.info(
            "eMediplan %s wiederverwendet: %s",
            resource_type,
            existing_id,
        )

    _rewrite_bundle_references(bundle, reference_map)
    return bundle


def _prepare_emediplan_import_bundle(bundle):
    bundle = _stabilize_bundle(bundle, use_mdm=True)
    bundle["type"] = "transaction"
    bundle = enrich_emediplan_bundle(bundle)
    bundle = _reconcile_mdm_import_bundle(bundle)
    bundle = _reconcile_existing_emediplan_resources(bundle)
    return validate_medication_import(
        _validate_bundle(_stabilize_bundle(bundle, use_mdm=True))
    )


app = FastAPI(

    docs_url=None,
    redoc_url=None,
    openapi_url=None
)


@app.exception_handler(MedicationImportRejected)
async def medication_import_rejected(request: Request, error: MedicationImportRejected):
    return JSONResponse(status_code=error.status_code, content=error.outcome,
                        media_type="application/fhir+json", headers={"Cache-Control": "no-store"})


@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": "OmniLink Python Middleware"
    }


@app.get("/.well-known/jwks.json")
def get_epic_jwks(response: Response):
    if not EPIC_PUBLIC_KEY_PATH:
        raise HTTPException(
            status_code=503,
            detail="JWKS is not configured",
        )

    try:
        jwks = build_jwks(EPIC_PUBLIC_KEY_PATH, EPIC_JWKS_KID)
    except JwksConfigurationError as exc:
        logger.error("Unable to provide Epic JWKS: %s", exc)
        raise HTTPException(
            status_code=503,
            detail="JWKS public key is unavailable or invalid",
        ) from exc

    response.headers["Cache-Control"] = "public, max-age=300"
    return jwks


cors_origins = [
    origin.strip()
    for origin in os.getenv(
        "CORS_ALLOW_ORIGINS",
        "http://localhost:8080,http://127.0.0.1:8080",
    ).split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _check_service(url):
    started_at = datetime.now(timezone.utc)
    try:
        response = requests.get(url, timeout=3)
        return {
            "status": "online" if response.ok else "degraded",
            "http_status": response.status_code,
            "latency_ms": round((datetime.now(timezone.utc) - started_at).total_seconds() * 1000),
        }
    except requests.RequestException as exc:
        return {
            "status": "offline",
            "error": str(exc),
            "latency_ms": round((datetime.now(timezone.utc) - started_at).total_seconds() * 1000),
        }


@app.get("/admin", response_class=HTMLResponse)
def admin_dashboard():
    dashboard_path = _html_file("admin_dashboard.html")
    with open(dashboard_path, encoding="utf-8") as dashboard_file:
        return dashboard_file.read()


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _html_file(filename):
    return os.path.join(os.path.dirname(__file__), "HTML", filename)


def _app_file(filename):
    candidates = [
        os.path.join(PROJECT_ROOT, filename),
        os.path.join(os.path.dirname(__file__), filename),
    ]
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    return os.path.join(os.path.dirname(__file__), filename)


ADMIN_DOCUMENTS = {
    "endpoints": {
        "title": "API-Endpunkte",
        "filename": "ENDPOINTS.md",
    },
    "architecture": {
        "title": "Technische Architektur",
        "filename": "architecture.md",
    },
}


def _documentation_file(filename):
    app_docs_path = os.path.join(os.path.dirname(__file__), "docs", filename)
    if os.path.isfile(app_docs_path):
        return app_docs_path

    return os.path.join(os.path.dirname(__file__), "..", "docs", filename)


@app.get("/test-client.html", response_class=FileResponse)
def test_client():
    return FileResponse(_html_file("test-client.html"), media_type="text/html")


@app.get("/echosos-fhir-test.html", response_class=FileResponse)
def echosos_fhir_test():
    return FileResponse(_html_file("echosos-fhir-test.html"), media_type="text/html")


@app.get("/echosos-poc-notfall-test.html", response_class=FileResponse)
def echosos_poc_notfall_test():
    return FileResponse(_html_file("echosos-poc-notfall-test.html"), media_type="text/html")


@app.get("/qr-reader.html", response_class=FileResponse, include_in_schema=False)
@app.get("/erezept-reader.html", response_class=FileResponse, include_in_schema=False)
@app.get("/erezept-emediplan-reader.html", response_class=FileResponse)
def erezept_emediplan_reader():
    return FileResponse(_html_file("erezept-emediplan-reader.html"), media_type="text/html")


@app.get("/fhir-query-client.html", response_class=FileResponse)
def fhir_query_client():
    return FileResponse(_html_file("fhir-query-client.html"), media_type="text/html")


@app.get("/oid-assignment.html", response_class=FileResponse, include_in_schema=False)
def oid_assignment():
    return FileResponse(_html_file("oid-assignment.html"), media_type="text/html")


@app.get("/fhir-patient-duplicate-test.html", response_class=FileResponse)
def fhir_patient_duplicate_test():
    return FileResponse(_html_file("fhir-patient-duplicate-test.html"), media_type="text/html")


@app.get("/epic-spital-emediplan-cda.html", response_class=FileResponse)
def epic_spital_emediplan_cda():
    return FileResponse(_html_file("epic-spital-emediplan-cda.html"), media_type="text/html")


@app.get("/card-analysis-test.html", response_class=FileResponse)
def card_analysis_test():
    return FileResponse(_html_file("card-analysis-test.html"), media_type="text/html")


@app.get("/keycloak-auth.js", response_class=FileResponse)
def keycloak_auth():
    return FileResponse(_app_file("keycloak-auth.js"), media_type="application/javascript")


@app.get("/mdm-review.html", response_class=FileResponse, include_in_schema=False)
def mdm_review_page():
    return FileResponse(_html_file("mdm-review.html"), media_type="text/html")


@app.get("/mdm-patient-search.html", response_class=FileResponse, include_in_schema=False)
def mdm_patient_search_page():
    return FileResponse(_html_file("mdm-patient-search.html"), media_type="text/html")


async def _authorize_mdm_review_request(request: Request) -> dict:
    try:
        return await run_in_threadpool(
            authorize_mdm_review, request.headers.get("authorization", "")
        )
    except PmlcAuthError as exc:
        headers = {"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else None
        raise HTTPException(
            status_code=exc.status_code, detail=str(exc), headers=headers
        ) from exc


@app.get("/mdm/review/links")
async def mdm_review_links(request: Request, resourceType: str = "Patient"):
    await _authorize_mdm_review_request(request)
    try:
        links = await run_in_threadpool(list_possible_matches, resourceType)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (FhirMdmLookupError, requests.RequestException) as exc:
        logger.warning("MDM review link query unavailable: %s", type(exc).__name__)
        raise HTTPException(
            status_code=502, detail="Offene MDM-Zuordnungen konnten nicht geladen werden."
        ) from exc
    return JSONResponse({"links": links}, headers={"Cache-Control": "no-store"})


@app.post("/mdm/review/links")
async def mdm_review_decision(request: Request):
    claims = await _authorize_mdm_review_request(request)
    try:
        payload = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Ungültige MDM-Entscheidung") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Ungültige MDM-Entscheidung")
    try:
        outcome = await run_in_threadpool(
            update_possible_match,
            payload.get("goldenResourceId"),
            payload.get("sourceResourceId"),
            payload.get("matchResult"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except requests.RequestException as exc:
        logger.warning("MDM review decision failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=502, detail="MDM-Entscheidung konnte nicht gespeichert werden."
        ) from exc
    logger.info(
        "MDM review decision: actor=%s %s -> %s (%s)",
        claims.get("sub"),
        outcome["sourceResourceId"],
        outcome["goldenResourceId"],
        outcome["matchResult"],
    )
    return JSONResponse(outcome, headers={"Cache-Control": "no-store"})


@app.post("/mdm/review/backfill")
async def mdm_review_backfill(request: Request):
    claims = await _authorize_mdm_review_request(request)
    try:
        summary = await run_in_threadpool(backfill_mdm_from_clinical)
    except (FhirMdmLookupError, requests.RequestException) as exc:
        logger.warning("MDM backfill failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=502, detail="Bestandsabgleich konnte nicht abgeschlossen werden."
        ) from exc
    logger.info("MDM backfill by actor=%s: %s", claims.get("sub"), summary)
    return JSONResponse(summary, headers={"Cache-Control": "no-store"})


@app.get("/mdm/patient/search")
async def mdm_patient_search(request: Request):
    await _authorize_mdm_review_request(request)
    criteria = {
        key: request.query_params.get(key, "").strip()
        for key in ("family", "given", "birthdate", "identifier")
    }
    try:
        results = await run_in_threadpool(
            federated_patient_search, {k: v for k, v in criteria.items() if v}
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (FhirMdmLookupError, requests.RequestException) as exc:
        logger.warning("MDM federated search unavailable: %s", type(exc).__name__)
        raise HTTPException(
            status_code=502, detail="MPI-Suche konnte nicht abgeschlossen werden."
        ) from exc
    return JSONResponse({"results": results}, headers={"Cache-Control": "no-store"})


@app.get("/mdm/patient/{golden_id}/everything")
async def mdm_patient_everything(golden_id: str, request: Request):
    await _authorize_mdm_review_request(request)
    if not re.fullmatch(r"[A-Za-z0-9.-]{1,64}", golden_id):
        raise HTTPException(status_code=400, detail="Ungültige goldenId")
    sources_param = request.query_params.get("sources", "").strip()
    source_keys = [s.strip() for s in sources_param.split(",") if s.strip()] or None
    try:
        result = await run_in_threadpool(
            federated_patient_everything, golden_id, source_keys
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (FhirMdmLookupError, requests.RequestException) as exc:
        logger.warning("MDM federated read unavailable: %s", type(exc).__name__)
        raise HTTPException(
            status_code=502, detail="Föderierter Abruf konnte nicht abgeschlossen werden."
        ) from exc
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@app.get("/admin/api/overview")
def admin_overview():
    return {
        "service": "python-middleware",
        "debug_mode": DEBUG_MODE,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "services": {
            "fhir": _check_service(f"{FHIR_BASE.rstrip('/')}/metadata"),
            "mdm": _check_service(f"{MDM_BASE.rstrip('/')}/metadata"),
            "terminology": _check_service(TERMINOLOGY_BASE_URL),
            "vacd_send": _check_service(f"{VACD_SEND_BASE_URL.rstrip('/')}/metadata"),
        },
        "configuration": {
            "fhir_base": FHIR_BASE,
            "mdm_base": MDM_BASE,
            "terminology_base": TERMINOLOGY_BASE_URL,
            "vacd_send_base": VACD_SEND_BASE_URL,
            "terminology_validation": TERMINOLOGY_VALIDATION_MODE,
            "vacd_send_configured": bool(VACD_SEND_BASE_URL),
            "refdata_configured": bool(os.getenv("REFDATA_API_KEY")),
        },
    }


@app.get("/admin/api/docs")
def admin_documents():
    return [
        {
            "id": document_id,
            "title": document["title"],
            "filename": document["filename"],
        }
        for document_id, document in ADMIN_DOCUMENTS.items()
    ]


@app.get("/admin/api/docs/{document_id}")
def admin_document(document_id: str):
    document = ADMIN_DOCUMENTS.get(document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Dokument nicht gefunden")

    document_path = _documentation_file(document["filename"])
    try:
        with open(document_path, encoding="utf-8") as document_file:
            content = document_file.read()
    except OSError as exc:
        logger.exception("Admin documentation unavailable: %s", document["filename"])
        raise HTTPException(status_code=404, detail="Dokument nicht verfügbar") from exc

    return {
        "id": document_id,
        "title": document["title"],
        "filename": document["filename"],
        "content": content,
    }


@app.post("/admin/api/refdata/refresh")
async def admin_refdata_refresh():
    """Downloads the full Refdata partner export (zip) and replaces the local
    NAT/JUR XML files. Intended to be triggered manually or by an external
    scheduler (e.g. a BridgeLink polling channel or cron)."""
    try:
        results = await run_in_threadpool(refresh_partner_files)
    except RefdataRefreshError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except requests.RequestException as exc:
        logger.exception("Refdata partner export download failed")
        raise HTTPException(
            status_code=502, detail=f"Refdata-Download fehlgeschlagen: {exc}"
        ) from exc

    return {
        "status": "ok",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "files": results,
    }


@app.post("/admin/api/emediplan-mappings/refresh")
async def admin_emediplan_mappings_refresh():
    """Fetches, validates, archives, and activates the latest eMediplan mappings."""
    try:
        result = await run_in_threadpool(refresh_emediplan_mappings)
    except EmediplanMappingRefreshError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    return {
        "status": "ok",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        **result,
    }


def _bridge_link_authorization(request: Request) -> str:
    authorization = request.headers.get("authorization", "")
    if not authorization.lower().startswith("bearer ") or not authorization[7:].strip():
        raise HTTPException(
            status_code=401,
            detail="A Keycloak ****** is required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return authorization


async def _bridge_link_post(
    request: Request,
    target_url: str,
    *,
    body: Optional[bytes] = None,
    content_type: Optional[str] = None,
    use_case: str = "CDA",
) -> Response:
    authorization = request.headers.get("authorization", "")
    if not authorization.lower().startswith("bearer ") or not authorization[7:].strip():
        raise HTTPException(
            status_code=401,
            detail="A Keycloak Bearer token is required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    headers = {"Authorization": _bridge_link_authorization(request)}
    for header_name in ("accept", "content-type"):
        header_value = request.headers.get(header_name)
        if header_value:
            headers[header_name.title()] = header_value
    if content_type:
        headers["Content-Type"] = content_type

    if body is None:
        body = await request.body()
    try:
        upstream = await run_in_threadpool(
            requests.post,
            target_url,
            data=body,
            headers=headers,
            timeout=300,
        )
    except requests.RequestException as exc:
        logger.warning("BridgeLink %s request failed: %s", use_case, exc)
        raise HTTPException(
            status_code=502,
            detail=f"BridgeLink {use_case} endpoint unavailable",
        ) from exc

    response_headers = {
        header_name: upstream.headers[header_name]
        for header_name in ("Content-Type", "WWW-Authenticate", "Retry-After", "Location")
        if header_name in upstream.headers
    }
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers=response_headers,
    )


async def _patient_duplicate_search_params(request: Request):
    try:
        params = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Ungültiger Such-Request") from exc
    if not isinstance(params, dict):
        raise HTTPException(status_code=400, detail="Suchparameter müssen ein JSON-Objekt sein")

    allowed_params = {"identifier", "family", "given", "birthdate", "_count"}
    if any(name not in allowed_params for name in params):
        raise HTTPException(status_code=400, detail="Nicht unterstützter Patientensuchparameter")
    if any(not isinstance(value, (str, int)) for value in params.values()):
        raise HTTPException(status_code=400, detail="Patientensuchparameter müssen Textwerte sein")

    params = {name: str(value) for name, value in params.items()}
    has_identifier = bool(params.get("identifier"))
    has_demographics = all(params.get(name) for name in ("family", "given", "birthdate"))
    if has_identifier == has_demographics:
        raise HTTPException(
            status_code=400,
            detail="Genau eine Suche per Identifier oder Name/Geburtsdatum angeben",
        )

    count_text = params.get("_count", "20")
    try:
        count = int(count_text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="_count muss eine Zahl sein") from exc
    if count < 1 or count > 100:
        raise HTTPException(status_code=400, detail="_count muss zwischen 1 und 100 liegen")
    params["_count"] = str(count)
    return params


async def _patient_duplicate_search(
    request: Request,
    base_url: str,
    headers: dict,
    timeout: float = FHIR_EXTERNAL_TIMEOUT,
):
    params = await _patient_duplicate_search_params(request)
    try:
        upstream = await run_in_threadpool(
            requests.get,
            f"{base_url.rstrip('/')}/Patient",
            params=params,
            headers=headers,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        logger.warning("FHIR-Patientensuche im Dubletten-Test fehlgeschlagen: %s", exc)
        raise HTTPException(status_code=502, detail="FHIR-Server nicht erreichbar") from exc

    response_headers = {
        name: upstream.headers[name]
        for name in ("Content-Type", "Retry-After")
        if name in upstream.headers
    }
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers=response_headers,
    )


async def _patient_duplicate_everything(request: Request, base_url: str, headers: dict):
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Ungültiger Request") from exc
    patient_id = body.get("patientId") if isinstance(body, dict) else None
    if not isinstance(patient_id, str) or not 1 <= len(patient_id) <= 64 or not all(
        character in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-"
        for character in patient_id
    ):
        raise HTTPException(status_code=400, detail="Ungültige Patient-ID")

    base_url = base_url.rstrip("/")
    patient_path = f"Patient/{patient_id}/$everything"
    try:
        upstream = await run_in_threadpool(
            requests.get,
            f"{base_url}/{patient_path}",
            params={"_count": "500"},
            headers=headers,
            timeout=30,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        logger.warning("FHIR-$everything-Abfrage fehlgeschlagen: %s", exc)
        raise HTTPException(status_code=502, detail="FHIR-Abfrage nicht verfügbar") from exc

    if upstream.status_code != 200:
        return Response(
            content=upstream.content,
            status_code=upstream.status_code,
            media_type=upstream.headers.get("Content-Type"),
        )

    try:
        def read_page(content):
            result = json.loads(content)
            if not isinstance(result, dict) or result.get("resourceType") != "Bundle":
                raise ValueError("$everything did not return a Bundle")
            for field in ("entry", "link"):
                items = result.get(field, [])
                if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
                    raise ValueError(f"Invalid $everything {field}")
            return result

        bundle = read_page(upstream.content)
        entries = list(bundle.get("entry", []))
        page = bundle
        base_parts = urlsplit(base_url)
        visited = set()
        while True:
            next_links = [
                link["url"] for link in page.get("link", [])
                if link.get("relation") == "next"
            ]
            if not next_links:
                break
            if len(next_links) != 1:
                raise ValueError("Ambiguous $everything next page")
            next_url = urljoin(base_url + "/", next_links[0])
            parts = urlsplit(next_url)
            allowed_paths = {
                base_parts.path, base_parts.path + "/",
                base_parts.path + "/" + patient_path,
            }
            if (
                (parts.scheme, parts.netloc) != (base_parts.scheme, base_parts.netloc)
                or parts.path not in allowed_paths
                or parts.fragment
                or next_url in visited
            ):
                raise ValueError("Invalid or repeated $everything next page")
            visited.add(next_url)
            next_response = await run_in_threadpool(
                requests.get,
                next_url,
                headers=headers,
                timeout=30,
                allow_redirects=False,
            )
            if next_response.status_code != 200:
                raise ValueError(
                    f"$everything next page returned HTTP {next_response.status_code}"
                )
            page = read_page(next_response.content)
            entries.extend(page.get("entry", []))

        if visited:
            bundle["entry"] = entries
            bundle["link"] = [
                link for link in bundle.get("link", [])
                if link.get("relation") == "self"
            ]
            return Response(
                content=json.dumps(bundle),
                media_type="application/fhir+json",
            )
    except (ValueError, KeyError, TypeError) as exc:
        logger.warning("FHIR-$everything-Antwort oder Pagination ungültig: %s", exc)
        raise HTTPException(
            status_code=502,
            detail="FHIR-Gesamtabfrage unvollständig oder ungültig.",
        ) from exc

    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        media_type=upstream.headers.get("Content-Type"),
    )


@app.post("/fhir/patient-duplicate-test/local-search")
async def local_patient_duplicate_search(request: Request):
    authorization = request.headers.get("authorization", "")
    if not authorization.lower().startswith("bearer ") or not authorization[7:].strip():
        raise HTTPException(
            status_code=401,
            detail="Bitte zuerst mit Keycloak anmelden.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return await _patient_duplicate_search(
        request,
        FHIR_BASE,
        {"Accept": "application/fhir+json, application/json", "Authorization": authorization},
        timeout=30,
    )


@app.post("/fhir/patient-duplicate-test/external-search")
async def external_patient_duplicate_search(request: Request):
    authorization = request.headers.get("authorization", "")
    if not authorization.lower().startswith("bearer ") or not authorization[7:].strip():
        raise HTTPException(
            status_code=401,
            detail="Bitte zuerst mit Keycloak anmelden.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not FHIR_EXTERNAL_BASE_URL:
        raise HTTPException(status_code=503, detail="Externer FHIR-Server nicht konfiguriert")

    external_authorization = request.headers.get("x-fhir-external-authorization", "")
    headers = {"Accept": "application/fhir+json, application/json"}
    if external_authorization:
        if not (
            external_authorization.lower().startswith("basic ")
            or external_authorization.lower().startswith("bearer ")
        ):
            raise HTTPException(status_code=400, detail="Ungültiger externer Authentifizierungstyp")
        headers["Authorization"] = external_authorization

    return await _patient_duplicate_search(request, FHIR_EXTERNAL_BASE_URL, headers)


@app.post("/fhir/patient-duplicate-test/local-everything")
async def local_patient_duplicate_everything(request: Request):
    authorization = request.headers.get("authorization", "")
    if not authorization.lower().startswith("bearer ") or not authorization[7:].strip():
        raise HTTPException(
            status_code=401,
            detail="Bitte zuerst mit Keycloak anmelden.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return await _patient_duplicate_everything(
        request,
        FHIR_BASE,
        {"Accept": "application/fhir+json, application/json", "Authorization": authorization},
    )


@app.post("/fhir/patient-duplicate-test/external-everything")
async def external_patient_duplicate_everything(request: Request):
    authorization = request.headers.get("authorization", "")
    if not authorization.lower().startswith("bearer ") or not authorization[7:].strip():
        raise HTTPException(
            status_code=401,
            detail="Bitte zuerst mit Keycloak anmelden.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not FHIR_EXTERNAL_BASE_URL:
        raise HTTPException(status_code=503, detail="Externer FHIR-Server nicht konfiguriert")

    headers = {"Accept": "application/fhir+json, application/json"}
    external_authorization = request.headers.get("x-fhir-external-authorization", "")
    if external_authorization:
        if not (
            external_authorization.lower().startswith("basic ")
            or external_authorization.lower().startswith("bearer ")
        ):
            raise HTTPException(status_code=400, detail="Ungültiger externer Authentifizierungstyp")
        headers["Authorization"] = external_authorization
    return await _patient_duplicate_everything(request, FHIR_EXTERNAL_BASE_URL, headers)


@app.post("/_proxy/bridge/cda")
async def bridge_link_cda_proxy(request: Request):
    return await _bridge_link_post(request, BRIDGELINK_CDA_URL)


@app.post("/echosos/preview")
async def echosos_preview(request: Request):
    authorization = request.headers.get("authorization", "")
    if not authorization.lower().startswith("bearer ") or not authorization[7:].strip():
        raise HTTPException(status_code=401, detail="Bitte zuerst mit Keycloak anmelden.")
    raw_bytes = await request.body()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Keine QR-Daten vorhanden.")
    try:
        url = await run_in_threadpool(
            extract_echosos_url, raw_bytes, request.headers.get("content-type"),
        )
        return parse_echosos_data(url)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


NOTFALL_LANGUAGES = ("de", "en", "fr", "it")


def _resolve_notfall_language(request: Request) -> str:
    """Explicit ?language= (legacy) > Accept-Language header > "de".

    An invalid ?language= is rejected with 400. Accept-Language is only a
    preference list (browsers send it automatically): unsupported or malformed
    entries are skipped and fall back to "de".
    """
    explicit = request.query_params.get("language")
    if explicit is not None:
        if explicit not in NOTFALL_LANGUAGES:
            raise HTTPException(status_code=400, detail="Unterstützte Sprachen: de, en, fr, it.")
        return explicit
    candidates = []
    for position, part in enumerate(request.headers.get("accept-language", "").split(",")):
        tag, *params = (item.strip() for item in part.split(";"))
        quality = 1.0
        for param in params:
            if param.lower().startswith("q="):
                try:
                    quality = float(param[2:])
                except ValueError:
                    quality = 0.0
        primary = tag.lower().split("-", maxsplit=1)[0]
        if quality > 0 and primary in NOTFALL_LANGUAGES:
            candidates.append((-quality, position, primary))
    return min(candidates)[2] if candidates else "de"


@app.post("/echosos/poc-notfall-logobject")
async def echosos_poc_notfall_logobject(request: Request):
    claims = await _authorize_echosos_read(request)
    language = _resolve_notfall_language(request)
    is_patient_selection = (
        request.headers.get("content-type", "").split(";", maxsplit=1)[0].strip().lower()
        == "application/json"
    )
    if is_patient_selection:
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Ungültiger Request") from exc
        patient_id = body.get("patientId") if isinstance(body, dict) else None
        golden_id = body.get("goldenId") if isinstance(body, dict) else None
        body = body if isinstance(body, dict) else {}

        # Kriterien-Formen (analog CDA Raw/File: eine Route, die
        # Middleware erkennt die Eingabe): sourceUrl, family+given+
        # birthdate oder identifier(System/Wert).
        provided = {
            key for key in (
                "patientId", "goldenId", "sourceUrl", "family", "given",
                "birthdate", "identifier", "identifierSystem", "identifierValue",
            ) if body.get(key)
        }
        criteria_forms = (
            {"sourceUrl"},
            {"family", "given", "birthdate"},
            {"identifier"},
            {"identifierSystem", "identifierValue"},
        )
        if provided in criteria_forms:
            if provided == {"sourceUrl"}:
                source_url = str(body["sourceUrl"]).strip()
                if not source_url.lower().startswith("https://eid.echosos.com/"):
                    raise HTTPException(
                        status_code=400,
                        detail="sourceUrl muss ein EchoSOS-Link (https://eid.echosos.com/…) sein",
                    )
                try:
                    data = parse_echosos_data(source_url)
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                logobject = await run_in_threadpool(to_poc_notfall_logobject, data, language)
                if not all(data.get(field) for field in ("given", "family", "birth_date")):
                    return JSONResponse(logobject, headers={"Cache-Control": "no-store"})
                return await _notfall_logobject_from_criteria(
                    {
                        "family": data["family"],
                        "given": data["given"],
                        "birthdate": data["birth_date"],
                    },
                    request, claims,
                    logobject=logobject, qr_fallback=True,
                    data=data, source_url=source_url,
                )
            if provided == {"identifierSystem", "identifierValue"}:
                criteria = {
                    "identifier": f"{str(body['identifierSystem']).strip()}|{str(body['identifierValue']).strip()}"
                }
            else:
                criteria = {key: str(body[key]).strip() for key in provided}
            return await _notfall_logobject_from_criteria(
                criteria, request, claims, logobject=to_poc_notfall_logobject({}),
            )

        def _valid_fhir_id(value):
            return (
                isinstance(value, str)
                and 1 <= len(value) <= 64
                and all(
                    character in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-"
                    for character in value
                )
            )

        if (patient_id is None) == (golden_id is None):
            raise HTTPException(
                status_code=400,
                detail=(
                    "Genau eine Eingabe angeben: patientId ODER goldenId ODER "
                    "sourceUrl ODER family+given+birthdate ODER identifier "
                    "(bzw. identifierSystem+identifierValue)"
                ),
            )
        if golden_id is not None:
            # MPI-only-Identität (kein klinischer Record): Akte kommt rein
            # aus den externen Quellen des föderierten Lesens.
            if not _valid_fhir_id(golden_id):
                raise HTTPException(status_code=400, detail="Ungültige Golden-ID")
            external_keys = [
                source["key"] for source in mdm_sources() if source["key"] != "intern"
            ]
            try:
                payload = await run_in_threadpool(
                    federated_patient_everything, golden_id, external_keys,
                )
            except ValueError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except (FhirMdmLookupError, requests.RequestException) as exc:
                logger.warning("Federated chart for golden %s failed: %s", golden_id, type(exc).__name__)
                raise HTTPException(status_code=502, detail="Föderierte Patientendaten konnten nicht geladen werden.") from exc
            try:
                enriched = await run_in_threadpool(
                    enrich_poc_notfall_logobject,
                    to_poc_notfall_logobject({}), {}, payload["bundle"], language,
                )
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                logger.warning("EchoSOS FHIR data could not be merged: %s", exc)
                raise HTTPException(status_code=502, detail="FHIR-Patientendaten ungültig") from exc
            return JSONResponse(enriched, headers={
                "Cache-Control": "no-store",
                "X-MDM-Sources": _mdm_sources_header(payload["sources"]),
            })
        if not _valid_fhir_id(patient_id):
            raise HTTPException(status_code=400, detail="Ungültige Patient-ID")
        logobject = to_poc_notfall_logobject({})
    else:
        raw_bytes = await request.body()
        if not raw_bytes:
            hint = (
                " Suchkriterien müssen als "
                'JSON-Body senden, z. B. {"family": "...", "given": "...", '
                '"birthdate": "YYYY-MM-DD"}.'
                if request.query_params else ""
            )
            raise HTTPException(
                status_code=400,
                detail=(
                    "Leerer Body: QR-Bild/PKPass, EchoSOS-Link (text/plain) "
                    "oder JSON-Kriterien erwartet." + hint
                ),
            )
        try:
            url = await run_in_threadpool(
                extract_echosos_url, raw_bytes, request.headers.get("content-type"),
            )
            data = parse_echosos_data(url)
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        logobject = await run_in_threadpool(to_poc_notfall_logobject, data, language)
        review_id = request.headers.get("x-echosos-review-id")
        candidate_id = request.headers.get("x-echosos-patient-id")
        verified = request.headers.get("x-echosos-identity-verified")
        if any(value is not None for value in (review_id, candidate_id, verified)):
            try:
                patient_id = await run_in_threadpool(
                    confirm_patient_review,
                    {"reviewId": review_id, "patientId": candidate_id, "identityVerified": verified == "true"},
                    data, url, claims, purpose="notfall",
                )
            except FhirMdmMatchConflictError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except (FhirMdmLookupError, requests.RequestException, TypeError, KeyError, AttributeError) as exc:
                logger.warning("EchoSOS Notfall review could not be verified: %s", type(exc).__name__)
                raise HTTPException(status_code=502, detail="Patientenvorschlag konnte nicht geprüft werden.") from exc
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        else:
            if not all(data.get(field) for field in ("given", "family", "birth_date")):
                return logobject
            # Identitätsklärung läuft ausschliesslich über den MPI; die
            # Server liefern danach nur noch die klinischen Daten.
            try:
                try:
                    results = await run_in_threadpool(
                        federated_patient_search,
                        {
                            "family": data["family"],
                            "given": data["given"],
                            "birthdate": data["birth_date"],
                        },
                    )
                    clinical = None
                    if len(results) > 1:
                        raise EchoSosPatientMatchConflictError(
                            "MPI-Suche mit Name und Geburtsdatum ist nicht eindeutig"
                        )
                    if results:
                        try:
                            clinical = await run_in_threadpool(
                                find_clinical_by_identity,
                                "Patient",
                                results[0]["identifiers"],
                            )
                        except FhirResourceMatchConflictError as exc:
                            raise EchoSosPatientMatchConflictError(str(exc)) from exc
                except EchoSosPatientMatchConflictError:
                    review = await run_in_threadpool(start_patient_review, data, url, claims, purpose="notfall")
                    return JSONResponse(review, status_code=409, headers={"Cache-Control": "no-store"})
            except FhirMdmMatchConflictError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except (FhirMdmLookupError, requests.RequestException, ValueError, TypeError, KeyError, AttributeError) as exc:
                logger.warning("EchoSOS Notfall patient search failed: %s", type(exc).__name__)
                raise HTTPException(status_code=502, detail="FHIR-Patientensuche nicht verfügbar") from exc

            if not results:
                # Keine MPI-Identität: POC-JSON rein aus den QR-Daten.
                return logobject
            if clinical is None:
                # Identität nur in externen Quellen bekannt: deren Daten
                # ergänzen das QR-Logobject (QR-Felder behalten Vorrang).
                return await _external_only_logobject(logobject, results[0]["goldenId"], language)
            patient_id = clinical.get("id")
            if not isinstance(patient_id, str) or not re.fullmatch(r"[A-Za-z0-9.-]{1,64}", patient_id):
                raise HTTPException(status_code=502, detail="FHIR-Patient ohne gültige ID gefunden")

    return await _notfall_chart_response(logobject, patient_id, request)


async def _notfall_chart_response(logobject: dict, patient_id: str, request: Request):
    """Interne Akte laden, föderiert ergänzen und als Logobject liefern."""
    bundle = await _load_echosos_mdm_chart(patient_id, request)
    federation_summary = await _extend_chart_with_federation(bundle)
    try:
        enriched = await run_in_threadpool(
            enrich_poc_notfall_logobject, logobject, {}, bundle,
            _resolve_notfall_language(request),
        )
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        logger.warning("EchoSOS FHIR data could not be merged: %s", exc)
        raise HTTPException(status_code=502, detail="FHIR-Patientendaten ungültig") from exc
    headers = {"Cache-Control": "no-store"}
    if federation_summary:
        # Die interne Akte ist an dieser Stelle bereits erfolgreich geladen.
        headers["X-MDM-Sources"] = _mdm_sources_header(
            [{"key": "intern", "status": "ok"}, *federation_summary]
        )
    return JSONResponse(enriched, headers=headers)


async def _notfall_logobject_from_criteria(
    criteria: dict,
    request: Request,
    claims: dict,
    *,
    logobject: dict,
    qr_fallback: bool = False,
    data: dict | None = None,
    source_url: str | None = None,
):
    """Identität via MPI klären und das Notfall-Logobject bauen.

    ``criteria`` ist das $mdm-match-Kriterienset (family/given/birthdate
    oder identifier). Nur der QR-Weg (``qr_fallback``) fällt ohne
    MPI-Treffer auf das reine QR-Logobject zurück und startet bei
    Mehrdeutigkeit den Review-Flow.
    """
    try:
        results = await run_in_threadpool(federated_patient_search, criteria)
        clinical = None
        if len(results) > 1:
            if qr_fallback:
                review = await run_in_threadpool(
                    start_patient_review, data, source_url, claims, purpose="notfall"
                )
                return JSONResponse(review, status_code=409, headers={"Cache-Control": "no-store"})
            raise HTTPException(
                status_code=409,
                detail="MPI-Suche ist nicht eindeutig; bitte Suche verfeinern.",
            )
        if results:
            try:
                clinical = await run_in_threadpool(
                    find_clinical_by_identity, "Patient", results[0]["identifiers"]
                )
            except FhirResourceMatchConflictError as exc:
                if qr_fallback:
                    review = await run_in_threadpool(
                        start_patient_review, data, source_url, claims, purpose="notfall"
                    )
                    return JSONResponse(review, status_code=409, headers={"Cache-Control": "no-store"})
                raise HTTPException(status_code=409, detail=str(exc)) from exc
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FhirMdmMatchConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (FhirMdmLookupError, requests.RequestException, TypeError, KeyError, AttributeError) as exc:
        logger.warning("EchoSOS Notfall criteria search failed: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="FHIR-Patientensuche nicht verfügbar") from exc

    if not results:
        if qr_fallback:
            return JSONResponse(logobject, headers={"Cache-Control": "no-store"})
        raise HTTPException(status_code=404, detail="Kein Patient im MPI gefunden.")
    if clinical is None:
        result = await _external_only_logobject(
            logobject, results[0]["goldenId"], _resolve_notfall_language(request)
        )
        if isinstance(result, dict):
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        return result
    patient_id = clinical.get("id")
    if not isinstance(patient_id, str) or not re.fullmatch(r"[A-Za-z0-9.-]{1,64}", patient_id):
        raise HTTPException(status_code=502, detail="FHIR-Patient ohne gültige ID gefunden")
    return await _notfall_chart_response(logobject, patient_id, request)
@app.post("/echosos/import")
async def echosos_import_proxy(request: Request):
    logger.warning("Disabled EchoSOS clinical import requested (/echosos/import)")
    return _validation_outcome_response(
        410,
        "not-supported",
        "EchoSOS import into the clinical server is disabled: EchoSOS provides "
        "no stable identifier, so imports conflict with the MPI concept. "
        "Use the read-only /echosos/poc-notfall-logobject flow.",
    )


async def _proxy_echosos_fhir_request(patient_path: str, request: Request, query_params=None):
    authorization = request.headers.get("authorization", "")
    if not authorization.lower().startswith("bearer ") or not authorization[7:].strip():
        raise HTTPException(
            status_code=401,
            detail="A Keycloak ****** is required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    segments = patient_path.split("/")
    valid_resource_path = segments == ["Patient"]
    if len(segments) in (2, 3) and segments[0] == "Patient":
        patient_id = segments[1]
        valid_patient_id = bool(patient_id) and all(
            character in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-"
            for character in patient_id
        )
        valid_resource_path = valid_patient_id and (
            len(segments) == 2 or segments[2] == "$everything"
        )
    if not valid_resource_path:
        raise HTTPException(status_code=404, detail="FHIR-Abfrage nicht verfügbar")

    headers = {
        "Accept": request.headers.get(
            "accept",
            "application/fhir+json, application/json",
        ),
        "Authorization": authorization,
    }
    try:
        upstream = await run_in_threadpool(
            requests.get,
            f"{FHIR_BASE.rstrip('/')}/{patient_path}",
            params=(
                list(request.query_params.multi_items())
                if query_params is None
                else query_params
            ),
            headers=headers,
            timeout=30,
        )
        if patient_path.endswith("/$everything") and upstream.status_code == 200:
            try:
                def read_page(content):
                    result = json.loads(content)
                    if not isinstance(result, dict) or result.get("resourceType") != "Bundle":
                        raise ValueError("$everything did not return a Bundle")
                    for field in ("entry", "link"):
                        items = result.get(field, [])
                        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
                            raise ValueError(f"Invalid $everything {field}")
                    return result

                bundle = read_page(upstream.content)
                entries = list(bundle.get("entry", []))
                page = bundle
                visited = set()
                base_url = FHIR_BASE.rstrip("/")
                base_parts = urlsplit(base_url)
                while True:
                    next_links = [
                        link["url"] for link in page.get("link", [])
                        if link.get("relation") == "next"
                    ]
                    if not next_links:
                        break
                    if len(next_links) != 1:
                        raise ValueError("Ambiguous $everything next page")
                    next_url = urljoin(base_url + "/", next_links[0])
                    parts = urlsplit(next_url)
                    allowed_paths = {
                        base_parts.path, base_parts.path + "/",
                        base_parts.path + "/" + patient_path,
                    }
                    if (
                        (parts.scheme, parts.netloc) != (base_parts.scheme, base_parts.netloc)
                        or parts.path not in allowed_paths
                        or parts.fragment
                        or next_url in visited
                    ):
                        raise ValueError("Invalid or repeated $everything next page")
                    visited.add(next_url)
                    next_response = await run_in_threadpool(
                        requests.get, next_url, headers=headers, timeout=30,
                        allow_redirects=False,
                    )
                    if next_response.status_code != 200:
                        raise ValueError(
                            f"$everything next page returned HTTP {next_response.status_code}"
                        )
                    page = read_page(next_response.content)
                    entries.extend(page.get("entry", []))
                if visited:
                    bundle["entry"] = entries
                    bundle["link"] = [
                        link for link in bundle.get("link", [])
                        if link.get("relation") == "self"
                    ]
                    return Response(
                        content=json.dumps(bundle),
                        media_type="application/fhir+json",
                    )
            except (ValueError, KeyError, TypeError) as exc:
                logger.warning("EchoSOS $everything response or pagination is invalid: %s", exc)
                raise HTTPException(
                    status_code=502,
                    detail="FHIR-Gesamtabfrage unvollständig oder ungültig; keine vollständigen Patientendaten geladen.",
                ) from exc
    except requests.RequestException as exc:
        logger.warning("EchoSOS FHIR query failed: %s", exc)
        raise HTTPException(
            status_code=502,
            detail="FHIR-Abfrage nicht verfügbar",
        ) from exc

    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        media_type=upstream.headers.get("Content-Type"),
    )


async def _authorize_echosos_read(request: Request):
    try:
        return await run_in_threadpool(authorize_echosos, request.headers.get("authorization", ""))
    except PmlcAuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@app.get("/echosos/poc-notfall-patients")
async def echosos_poc_notfall_patients(request: Request):
    await _authorize_echosos_read(request)
    criteria = request.query_params
    fields = set(criteria)
    if fields not in ({"identifier"}, {"family", "given", "birthdate"}) or any(
        len(criteria.getlist(field)) != 1 or not criteria[field].strip() for field in fields
    ):
        raise HTTPException(status_code=400, detail="Ungültige Suchkriterien")

    # Identitaetsklaerung ueber den MPI ($mdm-match); je Treffer wird der
    # klinische Record ueber die Business-Identifier aufgeloest. Treffer
    # ohne klinischen Record (z. B. reine Fremdsystem-Patienten) bleiben
    # waehlbar — der Abruf laeuft dann rein ueber die externen Quellen.
    try:
        results = await run_in_threadpool(
            federated_patient_search, {field: criteria[field].strip() for field in fields}
        )
        patients = []
        for result in results[:20]:
            entry = {
                "goldenId": result["goldenId"],
                "name": [{"text": result["name"]}] if result.get("name") else [],
                "sources": [
                    source["label"] for source in result["sources"] if source["known"]
                ],
            }
            for field in ("birthDate", "gender"):
                if result.get(field):
                    entry[field] = result[field]
            try:
                clinical = await run_in_threadpool(
                    find_clinical_by_identity, "Patient", result["identifiers"]
                )
            except FhirResourceMatchConflictError:
                clinical = None
                entry["ambiguous"] = True
            if clinical is not None:
                entry["id"] = clinical.get("id")
                for field in ("name", "birthDate", "gender"):
                    if clinical.get(field):
                        entry[field] = clinical[field]
            else:
                entry.setdefault("id", None)
            patients.append(entry)
        truncated = len(results) > 20
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FhirMdmMatchConflictError as exc:
        raise HTTPException(status_code=409, detail="MDM-Patientenzuordnung ist nicht eindeutig.") from exc
    except (FhirMdmLookupError, requests.RequestException, KeyError, TypeError) as exc:
        logger.warning("EchoSOS MDM patient search unavailable: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="Verknüpfte Patientensuche konnte nicht abgeschlossen werden.") from exc

    return JSONResponse(
        {"patients": patients, "truncated": truncated},
        headers={"Cache-Control": "no-store"},
    )


async def _load_echosos_mdm_chart(patient_id: str, request: Request) -> dict:
    try:
        # Seit der MPI-Trennung liegt die vollstaendige Akte unter genau einem
        # klinischen Patient; MPI-Quell-IDs sind hier nicht mehr aufloesbar.
        primary_id = patient_id
        entries = {}
        for selected_id in [primary_id]:
            response = await _proxy_echosos_fhir_request(
                f"Patient/{selected_id}/$everything", request, query_params=[("_count", "500")],
            )
            if selected_id == patient_id == primary_id and response.status_code == 404:
                raise HTTPException(status_code=404, detail="FHIR-Patient nicht gefunden.")
            if response.status_code != 200:
                raise FhirMdmLookupError("FHIR patient chart could not be loaded")
            bundle = json.loads(response.body)
            if (
                not isinstance(bundle, dict)
                or bundle.get("resourceType") != "Bundle"
                or bundle.get("type") != "searchset"
                or not isinstance(bundle.get("entry"), list)
            ):
                raise FhirMdmLookupError("FHIR patient chart did not return a Bundle")
            links = bundle.get("link", [])
            entries_on_page = bundle["entry"]
            total = bundle.get("total")
            if (
                not isinstance(links, list)
                or any(
                    not isinstance(link, dict) or not isinstance(link.get("relation"), str)
                    for link in links
                )
                or any(link["relation"] == "next" for link in links)
                or (total is not None and (
                    not isinstance(total, int)
                    or isinstance(total, bool)
                    or total != len(entries_on_page)
                ))
            ):
                raise FhirMdmLookupError("FHIR patient chart results are incomplete")
            selected_patient_found = False
            for entry in entries_on_page:
                resource = entry.get("resource") if isinstance(entry, dict) else None
                if (
                    not isinstance(resource, dict)
                    or resource.get("resourceType") == "OperationOutcome"
                ):
                    raise FhirMdmLookupError("FHIR patient chart contains an incomplete result")
                key = resource["resourceType"], resource["id"]
                if not all(isinstance(part, str) and part for part in key):
                    raise FhirMdmLookupError("FHIR patient chart entry has no resource identity")
                if key[0] == "Patient":
                    selected_patient_found |= key[1] == selected_id
                    if key[1] != primary_id:
                        continue
                entries.setdefault(key, entry)
            if not selected_patient_found:
                raise FhirMdmLookupError("FHIR patient chart did not contain the selected patient")
    except FhirMdmMatchConflictError as exc:
        raise HTTPException(status_code=409, detail="MDM-Patientenzuordnung ist nicht eindeutig.") from exc
    except (FhirMdmLookupError, requests.RequestException, ValueError, KeyError, TypeError) as exc:
        logger.warning("EchoSOS MDM patient chart unavailable: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="Verknüpfte Patientendaten konnten nicht vollständig geladen werden.") from exc

    return {"resourceType": "Bundle", "type": "searchset", "entry": list(entries.values())}


async def _extend_chart_with_federation(bundle: dict) -> list[dict]:
    """Externe MDM-Quellen (VACD, Epic) an die interne Akte anhängen.

    Best effort: Fehler degradieren zum Status je Quelle und lassen die
    interne Akte unangetastet. Rückgabe ist die Quellen-Zusammenfassung
    (für den ``X-MDM-Sources``-Antwort-Header).
    """
    try:
        patient = next(
            (
                entry.get("resource")
                for entry in bundle.get("entry", [])
                if isinstance(entry, dict)
                and (entry.get("resource") or {}).get("resourceType") == "Patient"
            ),
            None,
        )
        if patient is None:
            return []
        resources, summary = await run_in_threadpool(federated_external_resources, patient)
        bundle["entry"].extend({"resource": resource} for resource in resources)
        return summary
    except Exception as exc:
        logger.warning("MDM federation for EchoSOS chart failed: %s", type(exc).__name__)
        return [{"key": "federation", "status": f"Fehler: {type(exc).__name__}"}]


def _mdm_sources_header(summary: list[dict]) -> str:
    parts = []
    for item in summary:
        status = item.get("status", "")
        if item.get("resourceCount") is not None:
            status = f"{status}({item['resourceCount']})"
        parts.append(f"{item.get('key')}={status}")
    return ", ".join(parts)


async def _external_only_logobject(logobject: dict, golden_id: str, language: str = "de"):
    """QR-Logobject mit den externen MDM-Quellen anreichern (best effort).

    Für MPI-Identitäten ohne klinischen Record: klinische Daten kommen
    rein aus den externen Quellen; QR-Felder behalten Vorrang (``enrich``
    füllt nur leere Felder). Fehler degradieren zum reinen QR-Logobject.
    """
    try:
        external_keys = [
            source["key"] for source in mdm_sources() if source["key"] != "intern"
        ]
        payload = await run_in_threadpool(
            federated_patient_everything, golden_id, external_keys,
        )
        enriched = await run_in_threadpool(
            enrich_poc_notfall_logobject, logobject, {}, payload["bundle"], language,
        )
        return JSONResponse(enriched, headers={
            "Cache-Control": "no-store",
            "X-MDM-Sources": _mdm_sources_header(payload["sources"]),
        })
    except Exception as exc:
        logger.warning(
            "External-only MDM enrichment for EchoSOS failed: %s", type(exc).__name__
        )
        return logobject


@app.get("/echosos/fhir/Patient/{patient_id}/$mdm-everything")
async def echosos_mdm_everything(patient_id: str, request: Request):
    if not re.fullmatch(r"[A-Za-z0-9.-]{1,64}", patient_id):
        raise HTTPException(status_code=404, detail="FHIR-Abfrage nicht verfügbar")

    await _authorize_echosos_read(request)
    bundle = await _load_echosos_mdm_chart(patient_id, request)
    federation_summary = await _extend_chart_with_federation(bundle)
    headers = {"Cache-Control": "no-store"}
    if federation_summary:
        headers["X-MDM-Sources"] = _mdm_sources_header(
            [{"key": "intern", "status": "ok"}, *federation_summary]
        )
    return JSONResponse(bundle, media_type="application/fhir+json", headers=headers)


@app.get("/echosos/fhir/{patient_path:path}")
async def echosos_fhir_proxy(patient_path: str, request: Request):
    return await _proxy_echosos_fhir_request(patient_path, request)


@app.post("/fhir/stabilize")
async def fhir_stabilize(request: Request):
    try:
        payload = await request.json()
        stabilized = _stabilize_bundle(payload, use_mdm=True)
        await run_in_threadpool(_reconcile_mdm_import_bundle, stabilized)
        return stabilized
    except FhirMdmMatchConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (FhirMdmLookupError, PatientLookupError, requests.RequestException) as exc:
        logger.exception("FHIR MDM preflight failed during bundle stabilization")
        raise HTTPException(status_code=502, detail="FHIR MDM preflight unavailable") from exc
    except Exception as exc:
        logger.exception("Bundle stabilization failed")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/fhir/convert")
async def fhir_convert(request: Request):
    try:
        payload = await request.json()
        stabilized = _stabilize_bundle(payload, use_mdm=True)
        await run_in_threadpool(_reconcile_mdm_import_bundle, stabilized)
        stabilized = _validate_bundle(stabilized)
        return await run_in_threadpool(validate_medication_import, stabilized)
    except MedicationImportRejected:
        raise
    except FhirMdmMatchConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (FhirMdmLookupError, PatientLookupError, requests.RequestException) as exc:
        logger.exception("FHIR convert/send failed")
        raise HTTPException(status_code=502, detail="FHIR server unavailable") from exc
    except Exception as exc:
        logger.exception("FHIR convert failed")
        raise HTTPException(status_code=500, detail=str(exc)) from exc
@app.get("/", response_class=HTMLResponse)
def root():
    return admin_dashboard()
 
 
@app.get("/metadata")
def metadata():
 
    if not DEBUG_MODE:
        raise HTTPException(
            status_code=404,
            detail="Not Found"
        )

    return {
        "status": "debug-enabled"
    }


@app.post("/terminology/{resource_type}/{operation}")
async def terminology_operation(resource_type: str, operation: str, request: Request):
    try:
        parameters = await request.json()
        response = call_terminology_operation(resource_type, operation, parameters)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except requests.RequestException as exc:
        logger.exception("Terminology server request failed")
        raise HTTPException(status_code=502, detail="Terminology server unavailable") from exc

    return Response(
        content=response.content,
        status_code=response.status_code,
        media_type="application/fhir+json",
    )


@app.post("/hl7v2/convert")
async def hl7v2_convert(
    request: Request,
    file: Optional[UploadFile] = File(None),
    raw_hl7: Optional[str] = Form(None),
):
    if file is not None:
        message = (await file.read()).decode("utf-8-sig")
    elif raw_hl7:
        message = raw_hl7
    else:
        message = (await request.body()).decode("utf-8-sig")

    if not message.strip():
        raise HTTPException(status_code=400, detail="No HL7v2 message provided")

    try:
        return _validate_bundle(parse_oru_r01(message))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("HL7v2 conversion failed")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/hl7v2/import")
async def hl7v2_import(
    request: Request,
    file: Optional[UploadFile] = File(None),
    raw_hl7: Optional[str] = Form(None),
):
    if file is not None:
        message = (await file.read()).decode("utf-8-sig")
    elif raw_hl7:
        message = raw_hl7
    else:
        message = (await request.body()).decode("utf-8-sig")

    if not message.strip():
        raise HTTPException(status_code=400, detail="No HL7v2 message provided")

    try:
        bundle = to_transaction_bundle(parse_oru_r01(message))
        await run_in_threadpool(_reconcile_mdm_import_bundle, bundle)
        bundle = _validate_bundle(bundle)
        return bundle
    except FhirMdmMatchConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (FhirMdmLookupError, PatientLookupError, requests.RequestException) as exc:
        logger.exception("HL7v2 FHIR import failed")
        raise HTTPException(status_code=502, detail="FHIR server unavailable") from exc
    except Exception as exc:
        logger.exception("HL7v2 import failed")
        raise HTTPException(status_code=500, detail=str(exc)) from exc

 
def extract_patient(root):
    patient_role = root.find(".//hl7:recordTarget/hl7:patientRole", NS)
    patient_node = root.find(".//hl7:recordTarget/hl7:patientRole/hl7:patient", NS)
 
    patient_id = str(uuid.uuid4())
 
    patient = {
        "resourceType": "Patient",
        "id": patient_id,
        "name": [
            {
                "family": "Unknown",
                "given": ["Unknown"]
            }
        ]
    }
 
    if patient_role is None or patient_node is None:
        return patient
 
    # Identifier
    identifiers = []
 
    for id_node in patient_role.findall("hl7:id", NS):
        identifier_root = id_node.attrib.get("root")
        identifier_extension = id_node.attrib.get("extension")
 
        if identifier_root or identifier_extension:
            item = {
                "value": identifier_extension or identifier_root
            }
 
            if identifier_root:
                item["system"] = f"urn:oid:{identifier_root}"
 
            identifiers.append(item)
 
    if identifiers:
        patient["identifier"] = identifiers
 
    # Name
    name_node = patient_node.find("hl7:name", NS)
 
    if name_node is not None:
        family_node = name_node.find("hl7:family", NS)
        given_nodes = name_node.findall("hl7:given", NS)
 
        family = text_or_none(family_node)
        givens = []
 
        for g in given_nodes:
            g_text = text_or_none(g)
            if g_text:
                givens.append(g_text)
 
        patient["name"] = [
            {
                "family": family or "Unknown",
                "given": givens or ["Unknown"]
            }
        ]
 
    # Gender
    gender_node = patient_node.find("hl7:administrativeGenderCode", NS)
    gender_code = attr_or_none(gender_node, "code")
 
    if gender_code:
        gender_map = {
            "M": "male",
            "F": "female",
            "U": "unknown",
            "UN": "unknown"
        }
        patient["gender"] = gender_map.get(gender_code, "unknown")
 
    # Birthdate
    birth_node = patient_node.find("hl7:birthTime", NS)
    birth_value = attr_or_none(birth_node, "value")
    birth_date = cda_ts_to_fhir_date(birth_value)
 
    if birth_date:
        patient["birthDate"] = birth_date
 
    # Address
    addr_node = patient_role.find("hl7:addr", NS)
 
    if addr_node is not None:
        street = text_or_none(addr_node.find("hl7:streetAddressLine", NS))
        city = text_or_none(addr_node.find("hl7:city", NS))
        postal_code = text_or_none(addr_node.find("hl7:postalCode", NS))
        country = text_or_none(addr_node.find("hl7:country", NS))
 
        address = {}
 
        if street:
            address["line"] = [street]
 
        if city:
            address["city"] = city
 
        if postal_code:
            address["postalCode"] = postal_code
 
        if country:
            address["country"] = country
 
        if address:
            patient["address"] = [address]
 
    # Telecom
    telecoms = []
 
    for telecom in patient_role.findall("hl7:telecom", NS):
        value = telecom.attrib.get("value")
        use = telecom.attrib.get("use")
 
        if value:
            item = {}
 
            if value.startswith("tel:"):
                item["system"] = "phone"
                item["value"] = value.replace("tel:", "")
            elif value.startswith("mailto:"):
                item["system"] = "email"
                item["value"] = value.replace("mailto:", "")
            else:
                item["system"] = "other"
                item["value"] = value
 
            if use:
                use_map = {
                    "HP": "home",
                    "WP": "work",
                    "MC": "mobile"
                }
                item["use"] = use_map.get(use, "temp")
 
            telecoms.append(item)
 
    if telecoms:
        patient["telecom"] = telecoms
 
    return patient
 
 
def extract_cda_header(root):
    title = root.find("./hl7:title", NS)
    effective_time = root.find("./hl7:effectiveTime", NS)
    code = root.find("./hl7:code", NS)
 
    ids = []
 
    for id_node in root.findall("./hl7:id", NS):
        ids.append(
            {
                "root": id_node.attrib.get("root"),
                "extension": id_node.attrib.get("extension")
            }
        )
 
    template_ids = []
 
    for template in root.findall("./hl7:templateId", NS):
        template_ids.append(
            {
                "root": template.attrib.get("root"),
                "extension": template.attrib.get("extension")
            }
        )
 
    effective_raw = attr_or_none(effective_time, "value")
 
    return {
        "title": text_or_none(title),
        "effectiveTime": effective_raw,
        "effectiveDateTime": cda_ts_to_fhir_datetime(effective_raw),
        "code": extract_code(code),
        "ids": ids,
        "templateIds": template_ids
    }
 
 


 
 


def cda_debug_payload(xml_content):
 
    root = ET.fromstring(xml_content)
 
    profile = detect_profile(root)
 
    patient = extract_patient(root)
    header = extract_cda_header(root)
    sections = extract_sections(root)
 
    return {
        "profile": profile,
        "rootTag": root.tag,
        "document": header,
        "patient": patient,
        "sectionCount": len(sections),
        "sections": sections
    } 

@app.get("/test/patient")
def test_patient():
 
    patient = {
        "resourceType": "Patient",
        "identifier": [
            {
                "system": "urn:oid:1.2.3.4.5",
                "value": "33030032"
            }
        ],
        "name": [
            {
                "family": "Test",
                "given": ["Patient"]
            }
        ]
    }
 
    patient_id = get_or_create_patient(patient)
 
    return {
        "patient_id": patient_id
    }
 

@app.get("/test/organization")
def test_organization():
 
    organization_id = get_or_create_organization(
        identifier_system="urn:oid:1.2.3.4.5",
        identifier_value="12345",
        name="Test Organization"
    )
 
    return {
        "organization_id": organization_id
    }
  
@app.post("/cda/debug")
async def cda_debug(file: UploadFile = File(...)):
 
    if not DEBUG_MODE:
        raise HTTPException(
            status_code=404,
            detail="Not Found"
        )
 
    xml_content = await file.read()
 
    try:
        return cda_debug_payload(xml_content)
 
    except ET.ParseError as ex:
        raise HTTPException(
            status_code=400,
            detail=f"XML Parse Error: {str(ex)}"
        )
 
    except Exception as ex:
        raise HTTPException(
            status_code=500,
            detail=str(ex)
        )
 
 
VACD_SECTION_CODES = {
    "55108-5",
    "11369-6",
    "11450-4",
    "11348-0",
    "48765-2",
    "18727-8",
    "48767-8",
}

VACD_ALWAYS_ALLOWED_RESOURCE_TYPES = {
    "Composition",
    "Patient",
    "Immunization",
    "Practitioner",
    "Organization",
    "PractitionerRole",
}


def _mark_vacd_bundle(bundle):
    if not isinstance(bundle, dict):
        return bundle

    bundle["resourceType"] = bundle.get("resourceType", "Bundle")
    bundle["type"] = "document"

    meta = bundle.setdefault("meta", {})
    profiles = meta.get("profile") or []

    vacd_document_profile = (
        "http://fhir.ch/ig/ch-vacd/StructureDefinition/"
        "ch-vacd-document-immunization-administration"
    )

    if vacd_document_profile not in profiles:
        profiles.append(vacd_document_profile)

    ch_core_document_epr_profile = (
        "http://fhir.ch/ig/ch-core/StructureDefinition/ch-core-document-epr"
    )
    if ch_core_document_epr_profile not in profiles:
        profiles.append(ch_core_document_epr_profile)

    meta["profile"] = profiles

    meta.pop("tag", None)

    bundle_identifier = bundle.get("identifier") or {}
    if (
        bundle_identifier.get("system") != "urn:ietf:rfc:3986"
        or not str(bundle_identifier.get("value", "")).startswith("urn:uuid:")
    ):
        bundle["identifier"] = {
            "system": "urn:ietf:rfc:3986",
            "value": f"urn:uuid:{uuid.uuid4()}",
        }

    if "timestamp" not in bundle:
        bundle["timestamp"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    entries = bundle.get("entry") or []
    compositions = [
        entry.get("resource") or {}
        for entry in entries
        if (entry.get("resource") or {}).get("resourceType") == "Composition"
    ]

    allowed_sections = []
    section_references = set()

    for composition in compositions:
        for section in composition.get("section") or []:
            codes = {
                coding.get("code")
                for coding in (section.get("code") or {}).get("coding") or []
            }

            if not codes.intersection(VACD_SECTION_CODES):
                continue

            allowed_sections.append((composition, section))
            for section_entry in section.get("entry") or []:
                reference = section_entry.get("reference")
                if reference:
                    section_references.add(reference)

    for composition in compositions:
        composition["section"] = [
            section
            for current_composition, section in allowed_sections
            if current_composition is composition
        ]

    filtered_entries = []

    for entry in entries:
        resource = entry.get("resource") or {}
        resource_type = resource.get("resourceType")
        full_url = entry.get("fullUrl")
        resource_reference = (
            f"{resource_type}/{resource.get('id')}"
            if resource_type and resource.get("id")
            else None
        )

        if resource_type in VACD_ALWAYS_ALLOWED_RESOURCE_TYPES:
            filtered_entries.append(entry)
        elif resource_type in {"Basic", "Condition", "AllergyIntolerance", "Observation", "Medication"}:
            if full_url in section_references or resource_reference in section_references:
                filtered_entries.append(entry)

    bundle["entry"] = filtered_entries
    entries = filtered_entries

    for entry in entries:
        entry.pop("request", None)
        entry.pop("response", None)

    resource_full_urls = {}
    for entry in entries:
        resource = entry.get("resource") or {}
        resource_type = resource.get("resourceType")
        resource_id = resource.get("id")
        full_url = entry.get("fullUrl")
        if resource_type and resource_id and full_url:
            resource_full_urls[f"{resource_type}/{resource_id}"] = full_url

    def replace_references(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "reference" and item in resource_full_urls:
                    value[key] = resource_full_urls[item]
                else:
                    replace_references(item)
        elif isinstance(value, list):
            for item in value:
                replace_references(item)

    replace_references(bundle)

    resource_full_urls = {
        f"{(entry.get('resource') or {}).get('resourceType')}/"
        f"{(entry.get('resource') or {}).get('id')}": entry.get("fullUrl")
        for entry in entries
        if (entry.get("resource") or {}).get("resourceType")
        and (entry.get("resource") or {}).get("id")
        and entry.get("fullUrl")
    }

    for composition in compositions:
        author_references = []
        for author in composition.get("author") or []:
            if author.get("reference") in resource_full_urls.values():
                author_references.append(author)
        if author_references:
            composition["author"] = author_references
        else:
            subject_reference = composition.get("subject", {}).get("reference")
            if subject_reference:
                composition["author"] = [{"reference": subject_reference}]
            else:
                composition.pop("author", None)

        custodian = composition.get("custodian") or {}
        if custodian.get("reference") not in resource_full_urls.values():
            composition.pop("custodian", None)

        encounter = composition.get("encounter") or {}
        if encounter.get("reference") not in resource_full_urls.values():
            composition.pop("encounter", None)

    composition_identifier = bundle["identifier"]
    immunization_entries = [
        entry
        for entry in entries
        if (entry.get("resource") or {}).get("resourceType") == "Immunization"
    ]

    composition_profile = (
        "http://fhir.ch/ig/ch-vacd/StructureDefinition/"
        "ch-vacd-composition-immunization-administration"
    )
    immunization_profile = (
        "http://fhir.ch/ig/ch-vacd/StructureDefinition/ch-vacd-immunization"
    )

    reordered_entries = []
    other_entries = []

    for entry in entries:
        resource = entry.get("resource") or {}
        resource_type = resource.get("resourceType")

        if resource_type == "Composition":
            resource_meta = resource.setdefault("meta", {})
            resource_profiles = resource_meta.get("profile") or []
            resource_profiles = [
                profile
                for profile in resource_profiles
                if profile not in {
                    "http://fhir.ch/ig/ch-core/StructureDefinition/ch-core-composition",
                    "http://fhir.ch/ig/ch-core/StructureDefinition/ch-core-composition-epr",
                    "http://fhir.ch/ig/ch-ips/StructureDefinition/ch-ips-composition",
                }
            ]
            ch_core_composition_profile = (
                "http://fhir.ch/ig/ch-core/StructureDefinition/ch-core-composition"
            )
            ch_core_composition_epr_profile = (
                "http://fhir.ch/ig/ch-core/StructureDefinition/ch-core-composition-epr"
            )
            resource_profiles.insert(0, ch_core_composition_profile)
            resource_profiles.insert(1, ch_core_composition_epr_profile)
            if composition_profile not in resource_profiles:
                resource_profiles.append(composition_profile)
            resource_meta["profile"] = resource_profiles
            resource["identifier"] = copy.deepcopy(composition_identifier)
            resource["type"] = {
                "coding": [{
                    "system": "http://snomed.info/sct",
                    "code": "41000179103",
                    "display": "Immunization record",
                }]
            }
            resource["category"] = [{
                "coding": [{
                    "system": "urn:oid:2.16.756.5.30.1.127.3.10.10",
                    "code": "urn:che:epr:ch-vacd:immunization-administration:2022",
                    "display": "CH VACD Immunization Administration",
                }]
            }]
            resource["confidentiality"] = "N"
            resource["_confidentiality"] = {
                "extension": [{
                    "url": (
                        "http://fhir.ch/ig/ch-core/StructureDefinition/"
                        "ch-ext-epr-confidentialitycode"
                    ),
                    "valueCodeableConcept": {
                        "coding": [{
                            "system": "http://snomed.info/sct",
                            "code": "17621005",
                            "display": "Normal",
                        }]
                    },
                }]
            }

            for section in resource.get("section") or []:
                for coding in (section.get("code") or {}).get("coding") or []:
                    if coding.get("code") in VACD_SECTION_CODES:
                        coding["system"] = "http://loinc.org"

                if section.get("title") and not section.get("text"):
                    section["text"] = build_text_narrative(section["title"])

                section_code = {
                    coding.get("code")
                    for coding in (section.get("code") or {}).get("coding") or []
                }
                if "11369-6" in section_code and not section.get("entry"):
                    section["entry"] = [
                        {"reference": immunization_entry.get("fullUrl")}
                        for immunization_entry in immunization_entries
                        if immunization_entry.get("fullUrl")
                    ]

            reordered_entries.append(entry)
        else:
            if resource_type == "Immunization":
                resource_meta = resource.setdefault("meta", {})
                resource_profiles = resource_meta.get("profile") or []
                if immunization_profile not in resource_profiles:
                    resource_profiles.append(immunization_profile)
                resource_meta["profile"] = resource_profiles
                verification_url = (
                    "http://fhir.ch/ig/ch-vacd/StructureDefinition/"
                    "ch-vacd-ext-verification-status"
                )
                extensions = resource.setdefault("extension", [])
                if not any(item.get("url") == verification_url for item in extensions):
                    extensions.append({
                        "url": verification_url,
                        "valueCoding": {
                            "system": "http://snomed.info/sct",
                            "code": "76104008",
                            "display": "Not confirmed by (contextual qualifier) (qualifier value)",
                        },
                    })

            if resource_type == "Patient":
                resource_meta = resource.setdefault("meta", {})
                resource_profiles = resource_meta.get("profile") or []
                resource_meta["profile"] = [
                    "http://fhir.ch/ig/ch-core/StructureDefinition/ch-core-patient-epr"
                    if profile == "http://fhir.ch/ig/ch-core/StructureDefinition/ch-core-patient"
                    else profile
                    for profile in resource_profiles
                ]
                for contact in resource.get("contact") or []:
                    ensure_contact_address(contact)
                    contact.pop("telecom", None)
                    contact["extension"] = [
                        extension
                        for extension in contact.get("extension") or []
                        if extension.get("url")
                        != "https://fhir.omnilink.ch/fhir/StructureDefinition/patient-contact-identifier"
                    ]
                    if not contact["extension"]:
                        contact.pop("extension", None)

            other_entries.append(entry)

    bundle["entry"] = reordered_entries + other_entries

    return bundle


def _normalize_epic_vacd_bundle(bundle):
    bundle = copy.deepcopy(bundle)
    entries = bundle.get("entry") or []

    for entry in entries:
        resource = entry.get("resource") or {}
        resource_type = resource.get("resourceType")

        if resource_type == "Composition" and not resource.get("language"):
            resource["language"] = "en"

        if resource_type != "Immunization":
            continue

        for performer in resource.get("performer") or []:
            actor = performer.get("actor") or {}
            reference = actor.get("reference")
            if not isinstance(reference, str):
                continue

            reference_path = reference.split("?", 1)[0].split("#", 1)[0]
            reference_parts = reference_path.rstrip("/").split("/")
            if len(reference_parts) >= 2 and reference_parts[-2] == "Practitioner":
                actor.pop("reference", None)
                if not actor.get("display"):
                    actor["display"] = "Practitioner"

    return bundle


async def _read_cda_xml_content(
    request: Request,
    file: Optional[UploadFile],
    raw_xml: Optional[str],
):
    if file is not None:
        xml_content = await file.read()
    elif raw_xml:
        xml_content = raw_xml.encode("utf-8")
    else:
        xml_content = await request.body()
        if not xml_content:
            raise HTTPException(
                status_code=400,
                detail="No CDA content provided",
            )

    return xml_content


@app.post("/cda/convert")
async def cda_convert(
    request: Request,
    bundle_type: str = "transaction",
    file: Optional[UploadFile] = File(None),
    raw_xml: Optional[str] = Form(None),
):
    try:
        xml_content = await _read_cda_xml_content(request, file, raw_xml)
        normalized_bundle_type = bundle_type.strip().lower()
        if normalized_bundle_type not in {"transaction", "document"}:
            raise HTTPException(
                status_code=400,
                detail="bundle_type must be 'transaction' or 'document'",
            )
        bundle = cda_to_fhir_bundle(
            xml_content,
            bundle_type=normalized_bundle_type,
        )
        _warn_duplicate_observation_identifiers(bundle)
        return _validate_bundle(bundle)
    except HTTPException:
        raise
    except FhirResourceMatchConflictError as ex:
        raise HTTPException(status_code=409, detail=str(ex)) from ex
    except ET.ParseError as ex:
        raise HTTPException(
            status_code=400,
            detail=f"XML Parse Error: {str(ex)}",
        )
    except Exception as ex:
        traceback.print_exc()
        raise HTTPException(
            status_code=500,
            detail=str(ex)
        )


@app.post("/cda/vacd/convert")
async def cda_vacd_convert(
    request: Request,
    bundle_type: str = "document",
    file: Optional[UploadFile] = File(None),
    raw_xml: Optional[str] = Form(None),
):
    if file is not None:
        xml_content = await file.read()
    elif raw_xml:
        xml_content = raw_xml.encode("utf-8")
    else:
        xml_content = await request.body()
        if not xml_content:
            raise HTTPException(
                status_code=400,
                detail="No CDA content provided",
            )

    try:
        bundle = cda_to_fhir_bundle(
            xml_content,
            bundle_type="document",
        )
        return _validate_bundle(_mark_vacd_bundle(bundle))

    except ET.ParseError as ex:
        raise HTTPException(
            status_code=400,
            detail=f"XML Parse Error: {str(ex)}",
        )

    except Exception as ex:
        traceback.print_exc()
        raise HTTPException(
            status_code=500,
            detail=str(ex),
        )


@app.post("/fhir/vacd/convert")
async def fhir_vacd_convert(bundle: dict):
    bundle = _epic_vacd_source_document(bundle)

    try:
        converted_bundle = _validate_bundle(
            _mark_vacd_bundle(_normalize_epic_vacd_bundle(bundle))
        )
        return await _validate_converted_bundle(converted_bundle, include_bundle=True)
    except Exception as ex:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(ex))


def _epic_vacd_source_document(bundle: dict) -> dict:
    """Epic-Payload oder Document-Bundle zum CH-VACD-Quelldokument aufbereiten."""
    if is_epic_immunization_payload(bundle):
        # Epic Immunization.Search liefert ein searchset ohne Composition;
        # Patient und Dokumentstruktur werden hier synthetisiert.
        try:
            bundle = build_vacd_source_bundle(bundle)
        except ValueError as ex:
            raise HTTPException(status_code=400, detail=str(ex))

    if bundle.get("resourceType") != "Bundle" or not isinstance(bundle.get("entry"), list):
        raise HTTPException(
            status_code=400,
            detail="A FHIR Bundle with an entry array is required",
        )

    if not all(
        isinstance(entry, dict) and isinstance(entry.get("resource"), dict)
        for entry in bundle["entry"]
    ):
        raise HTTPException(
            status_code=400,
            detail="Every FHIR Bundle entry must contain a resource object",
        )

    resources = [entry["resource"] for entry in bundle["entry"]]
    resource_types = {
        resource.get("resourceType")
        for resource in resources
        if isinstance(resource.get("resourceType"), str)
    }
    if not {"Composition", "Patient", "Immunization"}.issubset(resource_types):
        raise HTTPException(
            status_code=400,
            detail=(
                "The FHIR Bundle must contain a Composition, Patient, "
                "and at least one Immunization"
            ),
        )
    return bundle


def _feed_vacd_assignment_to_mpi(bundle: dict, send_report: dict) -> None:
    """VACD-Zuordnung in den MPI zurückführen (best effort, blockiert nie).

    Quellen wie Epic haben keinen lokalen klinischen Patienten; die vom
    VACD-Ziel vergebene Patient-ID wird deshalb als
    ``urn:che:epr:ch-vacd:ehr-id``-Identifier an die MPI-Identität
    gehängt, damit die föderierte Suche die VACD-Quelle kennt.
    """
    try:
        assigned_id = ((send_report or {}).get("patient") or {}).get("assigned_id")
        if not assigned_id:
            return
        patient = next(
            (
                entry.get("resource")
                for entry in bundle.get("entry", [])
                if (entry.get("resource") or {}).get("resourceType") == "Patient"
            ),
            None,
        )
        if not patient:
            return
        feed = copy.deepcopy(patient)
        identifiers = feed.setdefault("identifier", [])
        if not any(
            isinstance(item, dict) and item.get("system") == VACD_EHR_ID_SYSTEM
            for item in identifiers
        ):
            identifiers.append({"system": VACD_EHR_ID_SYSTEM, "value": assigned_id})
        feed_mdm_demographics(feed)
    except Exception:
        logger.warning("MPI feedback after VACD send failed", exc_info=True)


@app.post("/fhir/vacd/send")
async def fhir_vacd_send(
    bundle: dict,
    destination_base_url: Optional[str] = Query(None),
    outbound_authorization: Optional[str] = Query(None),
):
    """Epic-Impfdaten (oder CH-VACD-Document-Bundle) konvertieren und an den
    VACD-Zielserver senden — gleiche Send-Pipeline wie /cda/vacd/send
    (Patient-Find-or-Create, Referenz-Rewriting, Dubletten-Abgleich,
    Import-Guard), anschliessend MPI-Rückverknüpfung der Ziel-Patient-ID."""
    resolved_destination = destination_base_url or VACD_SEND_BASE_URL
    if not resolved_destination:
        raise HTTPException(
            status_code=400,
            detail="destination_base_url is required (query param or VACD_SEND_BASE_URL env)",
        )

    source_bundle = _epic_vacd_source_document(bundle)

    try:
        converted = _validate_bundle(
            _mark_vacd_bundle(_normalize_epic_vacd_bundle(source_bundle))
        )
        send_report = await run_in_threadpool(
            send_vacd_bundle,
            bundle=converted,
            destination_base_url=resolved_destination,
            outbound_authorization=outbound_authorization,
            timeout_seconds=VACD_SEND_TIMEOUT,
        )
        _feed_vacd_assignment_to_mpi(converted, send_report)
        return {
            "convert": {
                "bundle_entry_count": len(converted.get("entry", [])),
            },
            "send": send_report,
        }
    except PatientMatchConflictError as ex:
        logger.warning("VACD send blocked: %s", ex)
        return _validation_outcome_response(409, "conflict", str(ex))
    except (FhirMdmMatchConflictError, FhirResourceMatchConflictError) as ex:
        logger.warning("VACD send blocked by duplicate/MDM conflict: %s", ex)
        return _validation_outcome_response(409, "conflict", str(ex))
    except (FhirMdmLookupError, FhirDuplicateLookupError) as ex:
        logger.error("FHIR lookup failed during VACD send: %s", type(ex).__name__)
        return _validation_outcome_response(502, "exception", "FHIR lookup unavailable; send blocked")
    except (PatientLookupError, requests.RequestException) as ex:
        logger.error("VACD destination lookup or write failed: %s", type(ex).__name__)
        return _validation_outcome_response(502, "exception", "VACD destination lookup or write failed; send blocked")
    except VacdValidationRejected as ex:
        logger.warning("VACD external send blocked by validation: phase=%s", ex.phase)
        outcome = copy.deepcopy(ex.outcome)
        if ex.phase == "before-bundle":
            outcome["issue"].append({
                "severity": "information",
                "code": "informational",
                "diagnostics": (
                    "Document not sent; destination patient step already completed. "
                    "A patient may have been created."
                ),
            })
        return JSONResponse(
            status_code=422,
            media_type="application/fhir+json",
            content=outcome,
            headers={"X-VACD-Validation-Phase": ex.phase},
        )
    except FhirValidationError as ex:
        logger.error("VACD external send blocked: %s", ex)
        return _validation_outcome_response(502, "exception", str(ex))
    except Exception as ex:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(ex))


def _validation_outcome_response(status_code, code, diagnostics):
    return JSONResponse(
        status_code=status_code,
        media_type="application/fhir+json",
        content={
            "resourceType": "OperationOutcome",
            "issue": [{"severity": "error", "code": code, "diagnostics": diagnostics}],
        },
    )


async def _validate_converted_bundle(bundle, *, include_bundle=False):
    try:
        status_code, outcome = await run_in_threadpool(validate_fhir_bundle, bundle)
    except ValueError as ex:
        response = _validation_outcome_response(400, "invalid", str(ex))
        if include_bundle:
            response.headers["Cache-Control"] = "no-store"
        return response
    except FhirValidationError as ex:
        logger.error("FHIR validation failed: %s", ex)
        response = _validation_outcome_response(502, "exception", str(ex))
        if include_bundle:
            response.headers["Cache-Control"] = "no-store"
        return response
    content = {"bundle": bundle, "validation": outcome} if include_bundle else outcome
    return JSONResponse(
        status_code=status_code,
        content=content,
        media_type="application/fhir+json",
        headers={"Cache-Control": "no-store"} if include_bundle else None,
    )


@app.post("/fhir/validate")
async def fhir_validate(bundle: dict):
    return await _validate_converted_bundle(bundle)


@app.post("/fhir/medications/pmlc/from-server")
async def pmlc_from_server(
    request: Request,
    patient_id: str = Query(..., pattern=r"^[A-Za-z0-9.-]{1,64}$"),
    language: str = Query("de-CH", pattern=r"^(de-CH|fr-CH|it-CH)$"),
    confidentiality: str = Query("restricted", pattern=r"^(normal|restricted|secret)$"),
):
    try:
        await run_in_threadpool(authorize_pmlc, request.headers.get("authorization", ""))
        result = await run_in_threadpool(generate_pmlc, patient_id, language, confidentiality)
    except PmlcAuthError as ex:
        logger.warning("PMLC authorization rejected: %s", ex)
        response = _validation_outcome_response(ex.status_code, "forbidden", str(ex))
        response.headers["Cache-Control"] = "no-store"
        if ex.status_code == 401:
            response.headers["WWW-Authenticate"] = "Bearer"
        return response
    except PmlcSourceError as ex:
        logger.warning("PMLC source rejected: %s", ex)
        return _validation_outcome_response(422, "invalid", str(ex))
    except PmlcServiceError as ex:
        logger.error("PMLC service failed: %s", ex)
        return _validation_outcome_response(502, "exception", str(ex))
    return JSONResponse(
        status_code=422 if result["status"] == "invalid" else 200,
        content=result, headers={"Cache-Control": "no-store"},
    )


@app.post("/cda/validate")
async def cda_validate(
    request: Request,
    bundle_type: str = Query("transaction", pattern="^(transaction|document)$"),
    file: Optional[UploadFile] = File(None),
    raw_xml: Optional[str] = Form(None),
):
    bundle = await cda_convert(request, bundle_type=bundle_type, file=file, raw_xml=raw_xml)
    return await _validate_converted_bundle(bundle)


@app.post("/cda/source/validate")
async def cda_source_validate(
    request: Request,
    level: str = Query("full", pattern="^(xsd|full)$"),
    file: Optional[UploadFile] = File(None),
    raw_xml: Optional[str] = Form(None),
):
    if file is not None:
        xml_content = await file.read(MAX_CDA_BYTES + 1)
    elif raw_xml is not None:
        xml_content = raw_xml.encode("utf-8")
    else:
        chunks = bytearray()
        async for chunk in request.stream():
            chunks.extend(chunk)
            if len(chunks) > MAX_CDA_BYTES:
                break
        xml_content = bytes(chunks)
    if len(xml_content) > MAX_CDA_BYTES:
        logger.warning("CDA source validation rejected oversized input")
        return _validation_outcome_response(413, "too-costly", "CDA exceeds 5 MiB")
    try:
        status_code, outcome = await run_in_threadpool(validate_cda_source, xml_content, level)
    except ValueError as ex:
        logger.warning("CDA source validation rejected input: %s", ex)
        return _validation_outcome_response(400, "invalid", str(ex))
    except CdaValidationError as ex:
        logger.error("CDA source validation failed: %s", ex)
        return _validation_outcome_response(502, "exception", str(ex))
    return JSONResponse(
        status_code=status_code, content=outcome, media_type="application/fhir+json"
    )


@app.post("/cda/vacd/validate")
async def cda_vacd_validate(
    request: Request,
    file: Optional[UploadFile] = File(None),
    raw_xml: Optional[str] = Form(None),
):
    bundle = await cda_vacd_convert(
        request, bundle_type="document", file=file, raw_xml=raw_xml
    )
    return await _validate_converted_bundle(bundle)


async def _validate_vacd_with_husky(bundle: dict):
    try:
        status_code, outcome = await run_in_threadpool(validate_vacd_husky, bundle)
    except ValueError as ex:
        logger.warning("Husky VACD validation rejected input: %s", ex)
        response = _validation_outcome_response(400, "invalid", str(ex))
        response.headers["Cache-Control"] = "no-store"
        return response
    except VacdValidationError as ex:
        logger.error("Husky VACD validation failed: %s", ex)
        response = _validation_outcome_response(502, "exception", str(ex))
        response.headers["Cache-Control"] = "no-store"
        return response
    return JSONResponse(
        status_code=status_code, content=outcome, media_type="application/fhir+json",
        headers={"Cache-Control": "no-store"},
    )


@app.post("/fhir/vacd/husky/validate")
async def fhir_vacd_husky_validate(bundle: dict):
    return await _validate_vacd_with_husky(bundle)


@app.post("/cda/vacd/husky/validate")
async def cda_vacd_husky_validate(
    request: Request,
    file: Optional[UploadFile] = File(None),
    raw_xml: Optional[str] = Form(None),
):
    bundle = await cda_vacd_convert(
        request, bundle_type="document", file=file, raw_xml=raw_xml
    )
    return await _validate_vacd_with_husky(bundle)


@app.post("/cda/vacd/import")
@app.post("/cda/vacd/prepare")
async def cda_vacd_prepare(
    request: Request,
    file: Optional[UploadFile] = File(None),
    raw_xml: Optional[str] = Form(None),
):
    logger.warning("Disabled VACD HAPI import requested")
    return _validation_outcome_response(
        410,
        "not-supported",
        "VACD HAPI import is disabled. Use /cda/vacd/validate without storage.",
    )


@app.post("/cda/vacd/send")
async def cda_vacd_send(
    request: Request,
    file: Optional[UploadFile] = File(None),
    raw_xml: Optional[str] = Form(None),
    destination_base_url: Optional[str] = Query(None),
    outbound_authorization: Optional[str] = Query(None),
):
    if file is not None:
        xml_content = await file.read()
    elif raw_xml:
        xml_content = raw_xml.encode("utf-8")
    else:
        xml_content = await request.body()
        if not xml_content:
            raise HTTPException(
                status_code=400,
                detail="No CDA content provided",
            )

    resolved_destination = destination_base_url or VACD_SEND_BASE_URL

    if not resolved_destination:
        raise HTTPException(
            status_code=400,
            detail="destination_base_url is required (query param or VACD_SEND_BASE_URL env)",
        )

    try:
        bundle = cda_to_fhir_bundle(
            xml_content,
            bundle_type="document",
        )

        # Embed "precreated" Practitioner/Organization resources (only stored on our own
        # FHIR_BASE by cda_bundle_service.py) before VACD-filtering, so Composition.author
        # and .custodian keep resolving to a self-contained bundle for the external target.
        composition = next(
            (
                entry.get("resource") or {}
                for entry in bundle.get("entry", [])
                if (entry.get("resource") or {}).get("resourceType") == "Composition"
            ),
            {},
        )
        for author in composition.get("author") or []:
            _embed_precreated_resource(bundle, author.get("reference"))
        _embed_precreated_resource(bundle, (composition.get("custodian") or {}).get("reference"))

        source_document_identifier = copy.deepcopy(composition.get("identifier"))
        bundle = _validate_bundle(_mark_vacd_bundle(bundle))

        send_report = await run_in_threadpool(
            send_vacd_bundle,
            bundle=bundle,
            destination_base_url=resolved_destination,
            outbound_authorization=outbound_authorization,
            timeout_seconds=VACD_SEND_TIMEOUT,
            source_document_hash=hashlib.sha256(xml_content).hexdigest(),
            source_document_identifier=source_document_identifier,
        )

        return {
            "convert": {
                "bundle_entry_count": len(bundle.get("entry", [])),
            },
            "send": send_report,
        }

    except PatientMatchConflictError as ex:
        logger.warning("VACD send blocked: %s", ex)
        return _validation_outcome_response(409, "conflict", str(ex))
    except (FhirMdmMatchConflictError, FhirResourceMatchConflictError) as ex:
        logger.warning("VACD send blocked by duplicate/MDM conflict: %s", ex)
        return _validation_outcome_response(409, "conflict", str(ex))
    except (FhirMdmLookupError, FhirDuplicateLookupError) as ex:
        logger.error("FHIR lookup failed during VACD send: %s", type(ex).__name__)
        return _validation_outcome_response(502, "exception", "FHIR lookup unavailable; send blocked")
    except (PatientLookupError, requests.RequestException) as ex:
        logger.error("VACD destination lookup or write failed: %s", type(ex).__name__)
        return _validation_outcome_response(502, "exception", "VACD destination lookup or write failed; send blocked")
    except VacdValidationRejected as ex:
        logger.warning("VACD external send blocked by validation: phase=%s", ex.phase)
        outcome = copy.deepcopy(ex.outcome)
        if ex.phase == "before-bundle":
            outcome["issue"].append({
                "severity": "information",
                "code": "informational",
                "diagnostics": (
                    "Document not sent; destination patient step already completed. "
                    "A patient may have been created."
                ),
            })
        return JSONResponse(
            status_code=422,
            media_type="application/fhir+json",
            content=outcome,
            headers={"X-VACD-Validation-Phase": ex.phase},
        )
    except FhirValidationError as ex:
        logger.error("VACD external send blocked: %s", ex)
        return _validation_outcome_response(502, "exception", str(ex))
    except ET.ParseError as ex:
        raise HTTPException(
            status_code=400,
            detail=f"XML Parse Error: {str(ex)}",
        )

    except Exception as ex:
        traceback.print_exc()
        raise HTTPException(
            status_code=500,
            detail=str(ex),
        )


def _warn_duplicate_observation_identifiers(bundle):
    obs_identifiers = {}

    for entry in bundle.get("entry", []):
        resource = entry.get("resource", {})

        if resource.get("resourceType") != "Observation":
            continue

        for identifier in resource.get("identifier", []):
            key = (
                identifier.get("system"),
                identifier.get("value"),
            )
            obs_identifiers[key] = obs_identifiers.get(key, 0) + 1

    for key, count in obs_identifiers.items():
        if count > 1:
            logger.warning(
                "DUPLICATE OBSERVATION IDENTIFIER: %s -> %s",
                key,
                count,
            )


@app.post("/cda/import")
async def cda_import_proxy(request: Request):
    """Importiert CDA ueber BridgeLink; BridgeLink schreibt das Bundle nach HAPI FHIR."""
    return await _bridge_link_post(request, BRIDGELINK_CDA_IMPORT_URL)


@app.post("/cda/prepare")
async def cda_prepare(
    request: Request,
    file: Optional[UploadFile] = File(None),
    raw_xml: Optional[str] = Form(None),
):
    _bridge_link_authorization(request)
    try:
        xml_content = await _read_cda_xml_content(request, file, raw_xml)
        bundle = await run_in_threadpool(
            cda_to_fhir_bundle,
            xml_content,
            bundle_type="transaction",
            resolve_existing=False,
            prepare_import=True,
        )
        _warn_duplicate_observation_identifiers(bundle)
        bundle = _validate_bundle(bundle)
        await run_in_threadpool(
            _resolve_existing_bundle_resources, bundle, match_procedure_patients=True,
        )
        _rewrite_cda_transaction_references(bundle)
        return await run_in_threadpool(validate_medication_import, bundle)
    except ET.ParseError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"XML Parse Error: {str(exc)}",
        ) from exc
    except (FhirMdmMatchConflictError, FhirResourceMatchConflictError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CdaTechnicalSourceConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (FhirMdmLookupError, FhirDuplicateLookupError, PatientLookupError, requests.RequestException) as exc:
        logger.exception("FHIR lookup failed during CDA preparation")
        raise HTTPException(status_code=502, detail="FHIR lookup unavailable") from exc


@app.post("/emediplan/convert")
async def emediplan_convert(
    request: Request,
    file: Optional[UploadFile] = File(None),
    raw_payload: Optional[str] = Form(None),
):
    if file is not None:
        payload = await file.read()
        content_type = file.content_type
    elif raw_payload:
        payload = raw_payload.encode("utf-8")
        content_type = None
    else:
        payload = await request.body()
        content_type = request.headers.get("content-type")

    if not payload:
        raise HTTPException(
            status_code=400,
            detail="No eMediplan payload provided",
        )

    try:
        payload = resolve_emediplan_payload(payload, content_type)
        return _validate_bundle(emediplan_to_fhir_bundle(payload))
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex))
    except Exception as ex:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(ex))


@app.post("/emediplan/validate")
async def emediplan_validate(
    request: Request,
    file: Optional[UploadFile] = File(None),
    raw_payload: Optional[str] = Form(None),
):
    bundle = await emediplan_convert(request, file=file, raw_payload=raw_payload)
    return await _validate_converted_bundle(build_ch_emed_validation_bundle(bundle))


@app.post("/emediplan/prepare")
async def emediplan_prepare(
    request: Request,
    file: Optional[UploadFile] = File(None),
    raw_payload: Optional[str] = Form(None),
):
    _bridge_link_authorization(request)
    if file is not None:
        payload = await file.read()
        content_type = file.content_type
    elif raw_payload:
        payload = raw_payload.encode("utf-8")
        content_type = None
    else:
        payload = await request.body()
        content_type = request.headers.get("content-type")

    if not payload:
        raise HTTPException(status_code=400, detail="No eMediplan payload provided")

    try:
        payload = resolve_emediplan_payload(payload, content_type)
        text = payload.decode("utf-8").strip()
        source = json.loads(text) if text.startswith("{") else None
        if isinstance(source, dict) and "resourceType" in source:
            bundle = source
        else:
            bundle = emediplan_to_fhir_bundle(payload)
        return _prepare_emediplan_import_bundle(bundle)
    except HTTPException:
        raise
    except (
        PatientMatchConflictError,
        FhirResourceMatchConflictError,
        FhirMdmMatchConflictError,
    ) as ex:
        raise HTTPException(status_code=409, detail=str(ex)) from ex
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex)) from ex
    except (
        requests.RequestException,
        PatientLookupError,
        FhirDuplicateLookupError,
        FhirMdmLookupError,
    ) as ex:
        logger.exception("FHIR preflight failed during eMediplan preparation")
        raise HTTPException(status_code=502, detail="FHIR preflight lookup unavailable") from ex
    except Exception as ex:
        logger.exception("eMediplan preparation failed")
        raise HTTPException(status_code=500, detail=str(ex)) from ex


@app.post("/emediplan/import")
async def emediplan_import(
    request: Request,
    file: Optional[UploadFile] = File(None),
    raw_payload: Optional[str] = Form(None),
):
    _bridge_link_authorization(request)
    if file is not None:
        payload = await file.read()
        content_type = file.content_type
    elif raw_payload:
        payload = raw_payload.encode("utf-8")
        content_type = None
    else:
        payload = await request.body()
        content_type = request.headers.get("content-type")

    if not payload:
        raise HTTPException(
            status_code=400,
            detail="No eMediplan payload provided",
        )

    try:
        payload = resolve_emediplan_payload(payload, content_type)
        bundle = _prepare_emediplan_import_bundle(emediplan_to_fhir_bundle(payload))
        bundle_body = json.dumps(bundle).encode("utf-8")
        return await _bridge_link_post(
            request,
            BRIDGELINK_EMEDIPLAN_IMPORT_URL,
            body=bundle_body,
            content_type="application/fhir+json",
            use_case="eMediplan import",
        )
    except HTTPException:
        raise
    except PatientMatchConflictError as ex:
        raise HTTPException(status_code=409, detail=str(ex)) from ex
    except FhirResourceMatchConflictError as ex:
        raise HTTPException(status_code=409, detail=str(ex)) from ex
    except FhirMdmMatchConflictError as ex:
        raise HTTPException(status_code=409, detail=str(ex)) from ex
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex))
    except (
        requests.RequestException,
        PatientLookupError,
        FhirDuplicateLookupError,
        FhirMdmLookupError,
    ) as ex:
        logger.exception("FHIR preflight failed during eMediplan import")
        raise HTTPException(status_code=502, detail="FHIR preflight lookup unavailable") from ex
    except Exception as ex:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(ex))


@app.post("/emediplan/import-bundle")
async def emediplan_import_bundle(
    request: Request,
    file: Optional[UploadFile] = File(None),
    raw_json: Optional[str] = Form(None),
):
    _bridge_link_authorization(request)
    if file is not None:
        raw_content = await file.read()
        json_payload = raw_content.decode("utf-8")
    elif raw_json:
        json_payload = raw_json
    else:
        json_payload = (await request.body()).decode("utf-8")

    if not json_payload.strip():
        raise HTTPException(
            status_code=400,
            detail="No FHIR bundle payload provided",
        )

    try:
        bundle = json.loads(json_payload)
    except Exception:
        raise HTTPException(
            status_code=400,
            detail="Payload must be valid FHIR Bundle JSON",
        )

    try:
        bundle = _prepare_emediplan_import_bundle(bundle)
        bundle_body = json.dumps(bundle).encode("utf-8")
        return await _bridge_link_post(
            request,
            BRIDGELINK_EMEDIPLAN_IMPORT_URL,
            body=bundle_body,
            content_type="application/fhir+json",
            use_case="eMediplan bundle import",
        )
    except HTTPException:
        raise
    except PatientMatchConflictError as ex:
        raise HTTPException(status_code=409, detail=str(ex)) from ex
    except FhirResourceMatchConflictError as ex:
        raise HTTPException(status_code=409, detail=str(ex)) from ex
    except FhirMdmMatchConflictError as ex:
        raise HTTPException(status_code=409, detail=str(ex)) from ex
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex))
    except (
        requests.RequestException,
        PatientLookupError,
        FhirDuplicateLookupError,
        FhirMdmLookupError,
    ) as ex:
        logger.exception("FHIR preflight failed during eMediplan bundle import")
        raise HTTPException(status_code=502, detail="FHIR preflight lookup unavailable") from ex
    except Exception as ex:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(ex))


@app.post("/emediplan/qr/convert")
async def emediplan_qr_convert(
    request: Request,
    file: Optional[UploadFile] = File(None),
):
    if file is not None:
        raw_bytes = await file.read()
        content_type = file.content_type
    else:
        raw_bytes = await request.body()
        content_type = request.headers.get("content-type")

    if not raw_bytes:
        raise HTTPException(
            status_code=400,
            detail="No file provided (PDF or QR code image)",
        )

    try:
        payload = extract_emediplan_payload_from_file(raw_bytes, content_type)
        return _validate_bundle(emediplan_to_fhir_bundle(payload))
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex))
    except Exception as ex:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(ex))


@app.post("/emediplan/qr/import")
async def emediplan_qr_import(
    request: Request,
    file: Optional[UploadFile] = File(None),
):
    _bridge_link_authorization(request)
    if file is not None:
        raw_bytes = await file.read()
        content_type = file.content_type
    else:
        raw_bytes = await request.body()
        content_type = request.headers.get("content-type")

    if not raw_bytes:
        raise HTTPException(
            status_code=400,
            detail="No file provided (PDF or QR code image)",
        )

    try:
        payload = extract_emediplan_payload_from_file(raw_bytes, content_type)
        bundle = _prepare_emediplan_import_bundle(emediplan_to_fhir_bundle(payload))
        bundle_body = json.dumps(bundle).encode("utf-8")
        return await _bridge_link_post(
            request,
            BRIDGELINK_EMEDIPLAN_IMPORT_URL,
            body=bundle_body,
            content_type="application/fhir+json",
            use_case="eMediplan QR import",
        )
    except HTTPException:
        raise
    except PatientMatchConflictError as ex:
        raise HTTPException(status_code=409, detail=str(ex)) from ex
    except FhirResourceMatchConflictError as ex:
        raise HTTPException(status_code=409, detail=str(ex)) from ex
    except FhirMdmMatchConflictError as ex:
        raise HTTPException(status_code=409, detail=str(ex)) from ex
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex))
    except (
        requests.RequestException,
        PatientLookupError,
        FhirDuplicateLookupError,
        FhirMdmLookupError,
    ) as ex:
        logger.exception("FHIR preflight failed during eMediplan QR import")
        raise HTTPException(status_code=502, detail="FHIR preflight lookup unavailable") from ex
    except Exception as ex:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(ex))


@app.post("/echosos/qr")
async def echosos_qr_import(request: Request):
    # Rueckgebaut: EchoSOS liefert keinen stabilen Identifier; ein Schreib-
    # Import in den klinischen Server widerspricht dem MPI-Konzept
    # (Dubletten ohne deterministischen Upsert-Schluessel). Lesend bleibt
    # /echosos/poc-notfall-logobject.
    logger.warning("Disabled EchoSOS clinical import requested (/echosos/qr)")
    return _validation_outcome_response(
        410,
        "not-supported",
        "EchoSOS import into the clinical server is disabled: EchoSOS provides "
        "no stable identifier, so imports conflict with the MPI concept. "
        "Use the read-only /echosos/poc-notfall-logobject flow.",
    )


@app.post("/card/analyze")
async def card_analyze(
    request: Request,
    file: Optional[UploadFile] = File(None),
):
    if file is not None:
        raw_bytes = await file.read()
        content_type = file.content_type
    else:
        raw_bytes = await request.body()
        content_type = request.headers.get("content-type")

    if not raw_bytes:
        raise HTTPException(status_code=400, detail="No file or payload provided")

    try:
        return analyze_card(raw_bytes, content_type=content_type)
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex))
    except Exception as ex:
        traceback.print_exc()
        raise HTTPException(status_code=502, detail=f"Card analysis failed: {ex}")


@app.post("/fhir/medications/epic-cda")
async def fhir_medications_epic_cda(
    request: Request,
    file: Optional[UploadFile] = File(None),
    raw_json: Optional[str] = Form(None),
):
    if file is not None:
        raw_content = await file.read()
        json_payload = raw_content.decode("utf-8")
    elif raw_json:
        json_payload = raw_json
    else:
        json_payload = (await request.body()).decode("utf-8")

    if not json_payload.strip():
        raise HTTPException(
            status_code=400,
            detail="No FHIR bundle payload provided",
        )

    try:
        bundle = json.loads(json_payload)
    except Exception:
        raise HTTPException(
            status_code=400,
            detail="Payload must be valid FHIR Bundle JSON",
        )

    try:
        cda_xml = fhir_medications_to_epic_cda(bundle)
        return Response(content=cda_xml, media_type="application/xml")
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex))
    except Exception as ex:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(ex))


@app.post("/emediplan/epic-cda")
async def emediplan_to_epic_cda(
    request: Request,
    file: Optional[UploadFile] = File(None),
    raw_payload: Optional[str] = Form(None),
):
    if file is not None:
        payload = await file.read()
        content_type = file.content_type
    elif raw_payload:
        payload = raw_payload.encode("utf-8")
        content_type = None
    else:
        payload = await request.body()
        content_type = request.headers.get("content-type")

    if not payload:
        raise HTTPException(
            status_code=400,
            detail="No eMediplan payload provided",
        )

    try:
        payload = resolve_emediplan_payload(payload, content_type)
        bundle = emediplan_to_fhir_bundle(payload)
        cda_xml = fhir_medications_to_epic_cda(bundle)
        return Response(content=cda_xml, media_type="application/xml")
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex))
    except Exception as ex:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(ex))


@app.get("/fhir/medications/epic-cda/from-server")
async def fhir_medications_epic_cda_from_server(
    patient_id: Optional[str] = Query(None),
    count: int = Query(100, ge=1, le=1000),
):
    try:
        bundle = fetch_medication_bundle_from_fhir_server(
            FHIR_BASE,
            patient_id=patient_id,
            count=count,
        )
        cda_xml = fhir_medications_to_epic_cda(bundle)
        return Response(content=cda_xml, media_type="application/xml")
    except requests.HTTPError as ex:
        raise HTTPException(
            status_code=502,
            detail=f"FHIR server request failed: {str(ex)}",
        )
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex))
    except Exception as ex:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(ex))


@app.post("/cda/umzh/convert")
async def cda_umzh_convert(
    request: Request,
    file: Optional[UploadFile] = File(None),
    raw_xml: Optional[str] = Form(None),
    workflow_stage: str = Query("initial", pattern="^(initial|updated|completed)$"),
    target: str = Query("default", pattern="^(default|sandbox-placer)$")
):

    if file is not None:

        xml_content = await file.read()

    elif raw_xml:

        xml_content = raw_xml.encode("utf-8")

    else:

        xml_content = await request.body()

        if not xml_content:
            raise HTTPException(
                status_code=400,
                detail="No CDA content provided"
            )

    try:
        return _validate_bundle(cda_to_umzh_bundle(
            xml_content,
            workflow_stage=workflow_stage,
            target=target,
        ))

    except ET.ParseError as ex:
        raise HTTPException(
            status_code=400,
            detail=f"XML Parse Error: {str(ex)}"
        )

    except Exception as ex:
        traceback.print_exc()
        raise HTTPException(
            status_code=500,
            detail=str(ex)
        )


@app.post("/cda/umzh/send")
async def cda_umzh_send(
    request: Request,
    file: Optional[UploadFile] = File(None),
    raw_xml: Optional[str] = Form(None),
    workflow_stage: str = Query("initial", pattern="^(initial|updated|completed)$"),
    target: str = Query("default", pattern="^(default|sandbox-placer)$"),
    destination_base_url: Optional[str] = Query(None),
    outbound_authorization: Optional[str] = Query(None),
):

    if file is not None:

        xml_content = await file.read()

    elif raw_xml:

        xml_content = raw_xml.encode("utf-8")

    else:

        xml_content = await request.body()

        if not xml_content:
            raise HTTPException(
                status_code=400,
                detail="No CDA content provided"
            )

    resolved_destination = destination_base_url or UMZH_SEND_BASE_URL

    if not resolved_destination:
        raise HTTPException(
            status_code=400,
            detail="destination_base_url is required (query param or UMZH_SEND_BASE_URL env)",
        )

    try:
        bundle = cda_to_umzh_bundle(
            xml_content,
            workflow_stage=workflow_stage,
            target=target,
        )
        _validate_bundle(bundle)

        send_report = send_umzh_bundle(
            bundle=bundle,
            destination_base_url=resolved_destination,
            timeout_seconds=UMZH_SEND_TIMEOUT,
            outbound_authorization=outbound_authorization,
        )

        return {
            "convert": {
                "workflow_stage": workflow_stage,
                "target": target,
                "bundle_entry_count": len(bundle.get("entry", [])),
            },
            "send": send_report,
        }

    except ET.ParseError as ex:
        raise HTTPException(
            status_code=400,
            detail=f"XML Parse Error: {str(ex)}"
        )

    except Exception as ex:
        traceback.print_exc()
        raise HTTPException(
            status_code=500,
            detail=str(ex)
        )


@app.post("/cda/etoc/convert")
async def cda_etoc_convert(
    request: Request,
    file: Optional[UploadFile] = File(None),
    raw_xml: Optional[str] = Form(None),
    workflow_stage: str = Query("initial", pattern="^(initial|updated|completed)$"),
    target: str = Query("default", pattern="^(default|sandbox-placer)$"),
):

    if file is not None:

        xml_content = await file.read()

    elif raw_xml:

        xml_content = raw_xml.encode("utf-8")

    else:

        xml_content = await request.body()

        if not xml_content:
            raise HTTPException(
                status_code=400,
                detail="No CDA content provided"
            )

    try:
        return _validate_bundle(cda_to_etoc_document_bundle(
            xml_content,
            workflow_stage=workflow_stage,
            target=target,
        ))

    except ET.ParseError as ex:
        raise HTTPException(
            status_code=400,
            detail=f"XML Parse Error: {str(ex)}"
        )

    except Exception as ex:
        traceback.print_exc()
        raise HTTPException(
            status_code=500,
            detail=str(ex)
        )
