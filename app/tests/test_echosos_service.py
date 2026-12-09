import copy
import io
import json
import unittest
import zipfile
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from main import app
from services.echosos_service import (
    _blood_observations,
    _clinical_identity,
    _existing_resource_id,
    _echosos_allergy_resources,
    _echosos_condition_resources,
    _echosos_organ_donation_consents,
    _patient_search,
    _patient_resource,
    _transaction_entry,
    extract_echosos_url,
    import_echosos,
    parse_echosos_data,
    to_poc_notfall_logobject,
    enrich_poc_notfall_logobject,
)
from terminology.echosos import (
    ECHOSOS_ALLERGENS,
    ECHOSOS_ALLERGENS_REQUIRING_CONFIRMATION,
    ECHOSOS_ALLERGY_OPTIONS_WITHOUT_CODE,
    ECHOSOS_ALLERGY_REACTIONS,
    ECHOSOS_MEDICAL_HISTORY,
    SNOMED_SYSTEM,
)
from services.fhir_mdm_service import (
    FhirMdmLookupError,
    FhirMdmMatchConflictError,
    MDM_RECORD_STATUS_SYSTEM,
)
from services.pmlc_auth_service import PmlcAuthError


URL = (
    "https://eid.echosos.com/#b=1&f=Eva&g=fGBP&i=&l=Beispiel"
    "&n1=Notfallkontakt&p1=%2B41000000000"
)
COMPACT_QR_URL = (
    "https://eid.echosos.com/#a=BHKL&b=8&d=BS&f=Max&g=fGBP&l=Beispiel"
    "&m=BG&n1=Kontakt%201&p1=%2B41000000001"
    "&n2=Kontakt%202&p2=%2B41000000002"
    "&n3=Kontakt%203&p3=%2B41000000003&o=0&r=ACAE"
)


def _searchset(entries=(), **fields):
    return {
        "resourceType": "Bundle",
        "type": "searchset",
        "entry": list(entries),
        **fields,
    }


class EchoSosReviewTests(unittest.TestCase):
    def test_qr_import_endpoint_is_disabled_with_410(self):
        # Rueckgebaut: EchoSOS liefert keinen stabilen Identifier; der
        # klinische Import (inkl. Review-Bestaetigung) widerspricht dem
        # MPI-Konzept und ist deaktiviert.
        client = TestClient(app)
        for content, content_type in (
            (json.dumps({"action": "review", "sourceUrl": URL}), "application/json"),
            (b"\x89PNG\r\n\x1a\nsynthetic", "image/png"),
        ):
            response = client.post(
                "/echosos/qr", content=content,
                headers={"Authorization": "Bearer synthetic", "Content-Type": content_type},
            )
            self.assertEqual(response.status_code, 410)
            outcome = response.json()
            self.assertEqual(outcome["resourceType"], "OperationOutcome")
            self.assertIn("MPI", outcome["issue"][0]["diagnostics"])


class GatewayPayloadToleranceTests(unittest.TestCase):
    def test_extract_unwraps_base64_and_multipart_envelopes(self):
        import base64
        from services.echosos_service import extract_echosos_url

        link = b"https://eid.echosos.com/#b=1&f=Eva&g=fGBP&l=Beispiel"
        boundary = b"----brunoBoundary42"
        multipart = (b"--" + boundary + b"\r\n"
                     b'Content-Disposition: form-data; name="file"; filename="qr.txt"\r\n'
                     b"Content-Type: text/plain\r\n\r\n" + link + b"\r\n"
                     b"--" + boundary + b"--\r\n")
        # Roher Multipart-Umschlag und Base64(Multipart) wie ueber den
        # BridgeLink-Dispatcher liefern beide den Link.
        self.assertEqual(extract_echosos_url(multipart), link.decode())
        self.assertEqual(
            extract_echosos_url(base64.b64encode(multipart)), link.decode()
        )
        # Mirth liefert Base64 zeilenumgebrochen (encodebytes-Stil).
        self.assertEqual(
            extract_echosos_url(base64.encodebytes(multipart)), link.decode()
        )
        # Pures Base64 eines Links ebenso; Klartext bleibt unangetastet.
        self.assertEqual(extract_echosos_url(base64.b64encode(link)), link.decode())
        self.assertEqual(extract_echosos_url(link), link.decode())


class EchoSosServiceTests(unittest.TestCase):
    def test_poc_notfall_logobject_maps_available_data_and_leaves_unknowns_null(self):
        data = parse_echosos_data(
            "https://eid.echosos.com/#a=B&b=1&d=B&f=Max&g=fGBP&r=A"
            "&i=Behandlung%20in%20Spezialklinik&l=Mustermann"
            "&m=B&n1=Max%20Mustermann&p1=%2B41000000000&o=0"
        )

        result = to_poc_notfall_logobject(data)

        self.assertEqual(result["personal"]["firstName"], "Max")
        self.assertEqual(result["personal"]["lastName"], "Mustermann")
        self.assertEqual(result["personal"]["dateOfBirth"], data["birth_date"])
        self.assertIsNone(result["personal"]["sex"])
        self.assertEqual(result["emergencyContacts"], [{
            "firstName": "Max",
            "lastName": "Mustermann",
            "phone": "+41000000000",
            "relationship": None,
            "isHealthcareProxy": None,
            "isHearingImpairedOrRestricted": None,
        }])
        self.assertEqual(result["medical"]["bloodGroup"], "A+")
        self.assertEqual(result["medical"]["preExistingConditions"], ["Asthma"])
        self.assertEqual(result["medical"]["allergies"], [{
            "substance": "Penizillin",
            "reaction": "Hautrötung",
        }])
        self.assertEqual(result["medical"]["medications"], ["Antihypertensiva"])
        self.assertEqual(result["medical"]["specialNotes"], "Behandlung in Spezialklinik")
        self.assertIsNone(result["medical"]["pregnancy"])
        self.assertIsNone(result["implants"]["pacemaker"])
        self.assertTrue(result["provision"]["organDonor"])
        self.assertIsNone(result["provision"]["hasDependents"])

    def test_poc_notfall_logobject_does_not_infer_negative_organ_donation(self):
        data = parse_echosos_data("https://eid.echosos.com/#s=1&o=2")

        result = to_poc_notfall_logobject(data)

        self.assertIsNone(result["provision"]["organDonor"])
        self.assertEqual(result["emergencyContacts"], [])

    def test_poc_notfall_logobject_enrichment_preserves_echo_values_and_adds_fhir_data(self):
        data = parse_echosos_data(
            "https://eid.echosos.com/#a=B&b=1&d=B&f=Eva&g=fGBP"
            "&l=Beispiel&n1=Max%20Mustermann&o=2"
        )
        logobject = to_poc_notfall_logobject(data)
        patient = {
            "resourceType": "Patient",
            "id": "p1",
            "gender": "female",
            "identifier": [{
                "type": {"coding": [{"code": "MB"}]},
                "value": "7788",
            }],
            "contact": [{
                "relationship": [{
                    "coding": [{"code": "ECON"}],
                    "text": "Notfallkontakt",
                }],
                "name": {"given": ["Max"], "family": "Mustermann"},
                "telecom": [{"system": "phone", "value": "+41000000000"}],
            }],
        }
        bundle = {
            "resourceType": "Bundle",
            "entry": [
                {"resource": patient},
                {"resource": {
                    "resourceType": "Condition",
                    "code": {
                        "coding": [{"code": "44054006", "display": "Diabetes mellitus"}],
                        "text": "Diabetes mellitus",
                    },
                }},
                {"resource": {
                    "resourceType": "MedicationStatement",
                    "status": "active",
                    "medicationCodeableConcept": {"text": "Metformin"},
                    "dosage": [{"text": "1000 mg 1-0-1"}],
                }},
                {"resource": {
                    "resourceType": "MedicationStatement",
                    "status": "completed",
                    "medicationCodeableConcept": {"text": "Abgeschlossene Medikation"},
                }},
                {"resource": {
                    "resourceType": "MedicationRequest",
                    "status": "on-hold",
                    "medicationCodeableConcept": {"text": "Pausierte Medikation"},
                }},
                {"resource": {
                    "resourceType": "MedicationStatement",
                    "medicationCodeableConcept": {"text": "Status unbekannt"},
                }},
                {"resource": {
                    "resourceType": "AllergyIntolerance",
                    "code": {"text": "Penizillin"},
                    "reaction": [{
                        "manifestation": [{"text": "Hautausschlag"}],
                    }],
                }},
                {"resource": {
                    "resourceType": "Observation",
                    "code": {"coding": [{"code": "882-1"}]},
                    "valueCodeableConcept": {"text": "B Rh-"},
                }},
                {"resource": {
                    "resourceType": "Observation",
                    "code": {"coding": [{"code": "82810-3"}]},
                    "valueCodeableConcept": {
                        "coding": [{"code": "60001007", "display": "Not pregnant"}],
                    },
                }},
                {"resource": {
                    "resourceType": "Consent",
                    "status": "active",
                    "category": [{"coding": [{"code": "42348-3"}]}],
                    "provision": {"type": "permit"},
                }},
                {"resource": {
                    "resourceType": "RelatedPerson",
                    "relationship": {"coding": [{"code": "CHILD", "display": "Child"}]},
                }},
                {"resource": {
                    "resourceType": "Device",
                    "type": {"text": "Insulin pump"},
                }},
            ],
        }

        result = enrich_poc_notfall_logobject(logobject, patient, bundle)

        self.assertEqual(result["personal"]["sex"], "W")
        self.assertEqual(result["personal"]["memberNumber"], "7788")
        self.assertEqual(result["emergencyContacts"][0]["phone"], "+41000000000")
        self.assertEqual(result["emergencyContacts"][0]["relationship"], "Notfallkontakt")
        self.assertEqual(result["medical"]["bloodGroup"], "A+")
        self.assertIn("Diabetes mellitus", result["medical"]["preExistingConditions"])
        self.assertEqual(result["medical"]["medications"], ["Metformin 1000 mg 1-0-1"])
        self.assertEqual(result["medical"]["allergies"][0]["reaction"], "Hautausschlag")
        self.assertFalse(result["medical"]["pregnancy"])
        self.assertTrue(result["provision"]["organDonor"])
        self.assertTrue(result["provision"]["hasDependents"])
        self.assertTrue(result["implants"]["insulinPump"])

    @patch("services.echosos_service._snomed_display", return_value="Asthma bronchiale")
    def test_poc_logobject_uses_german_snomed_display_without_changing_fhir_source(self, lookup):
        bundle = {
            "entry": [{
                "resource": {
                    "resourceType": "Condition",
                    "code": {
                        "coding": [{
                            "system": SNOMED_SYSTEM,
                            "code": "195967001",
                            "display": "Asthma",
                        }],
                        "text": "Asthma",
                    },
                },
            }],
        }

        result = enrich_poc_notfall_logobject(
            to_poc_notfall_logobject({}), {}, bundle,
        )

        self.assertEqual(
            result["medical"]["preExistingConditions"],
            ["Asthma bronchiale"],
        )
        self.assertEqual(bundle["entry"][0]["resource"]["code"]["text"], "Asthma")
        lookup.assert_called_once_with("195967001", "de")

    @patch("services.echosos_service._snomed_display", return_value="Penicillinallergie")
    def test_poc_logobject_localizes_allergies_and_known_text_labels(self, lookup):
        bundle = {
            "entry": [
                {"resource": {
                    "resourceType": "AllergyIntolerance",
                    "code": {
                        "coding": [{
                            "system": SNOMED_SYSTEM,
                            "code": "91936005",
                            "display": "Allergy to penicillin",
                        }],
                        "text": "Allergy to penicillin",
                    },
                    "reaction": [{
                        "manifestation": [{
                            "coding": [{
                                "system": SNOMED_SYSTEM,
                                "code": "Hives",
                                "display": "Hives",
                            }],
                            "text": "Hives",
                        }],
                    }],
                }},
                {"resource": {
                    "resourceType": "AllergyIntolerance",
                    "code": {"text": "Iodine"},
                }},
            ],
        }

        result = enrich_poc_notfall_logobject(
            to_poc_notfall_logobject({}), {}, bundle,
        )

        self.assertEqual(
            result["medical"]["allergies"],
            [
                {"substance": "Penicillinallergie", "reaction": "Nesselsucht"},
                {"substance": "Jod", "reaction": None},
            ],
        )
        self.assertEqual(bundle["entry"][0]["resource"]["code"]["text"], "Allergy to penicillin")
        lookup.assert_called_once_with("91936005", "de")

    @patch("services.echosos_service._snomed_display")
    def test_poc_displays_selected_language_and_preserves_unknown_text(self, lookup):
        displays = {"de": "Asthma bronchiale", "en": "Asthma", "fr": "asthme", "it": "asma"}
        lookup.side_effect = lambda code, language: displays[language] if code == "195967001" else None
        bundle = {"entry": [
            {"resource": {"resourceType": "Condition", "code": {
                "text": "Source asthma",
                "coding": [{"system": SNOMED_SYSTEM, "code": "195967001"}],
            }}},
            {"resource": {"resourceType": "Condition", "code": {
                "text": "Free text",
                "coding": [{"system": SNOMED_SYSTEM, "code": "999999"}],
            }}},
            {"resource": {"resourceType": "AllergyIntolerance", "code": {"text": "Iodine"},
                          "reaction": [{"manifestation": [{"text": "Hives"}]}]}},
        ]}
        allergy_displays = {
            "de": ("Jod", "Nesselsucht"), "en": ("Iodine", "Hives"),
            "fr": ("Iode", "Urticaire"), "it": ("Iodio", "Orticaria"),
        }
        for language, display in displays.items():
            with self.subTest(language=language):
                result = enrich_poc_notfall_logobject(
                    to_poc_notfall_logobject({}), {}, bundle, language,
                )
                self.assertEqual(result["medical"]["preExistingConditions"], [display, "Free text"])
                substance, reaction = allergy_displays[language]
                self.assertEqual(result["medical"]["allergies"], [
                    {"substance": substance, "reaction": reaction},
                ])
        self.assertEqual(bundle["entry"][0]["resource"]["code"]["text"], "Source asthma")

    @patch("services.echosos_service.lookup_display")
    def test_snomed_cache_is_separate_for_each_language(self, lookup):
        from services.echosos_service import _snomed_display

        _snomed_display.cache_clear()
        self.addCleanup(_snomed_display.cache_clear)
        lookup.side_effect = lambda coding, display_language, timeout: {
            "status": "enriched", "display": display_language,
        }
        self.assertEqual(_snomed_display("195967001", "fr"), "fr")
        self.assertEqual(_snomed_display("195967001", "it"), "it")
        self.assertEqual(_snomed_display("195967001", "fr"), "fr")
        self.assertEqual(lookup.call_count, 2)

    @patch("services.echosos_service._snomed_display")
    def test_qr_coded_selections_use_requested_language_and_preserve_free_text(self, lookup):
        lookup.side_effect = lambda code, language: {
            "195967001": "asma",
            "91936005": "allergia alla penicillina",
            "444827008": "eritema",
        }.get(code)
        data = {
            "medical_history_selections": ["Asthma", "Nierenversagen/Dialyse"],
            "allergy_selections": [{"allergen": "Penizillin", "reaction": "Hautrötung"}],
            "medications": "Freitext",
        }
        result = to_poc_notfall_logobject(data, "it")
        self.assertEqual(result["medical"]["preExistingConditions"], ["asma", "Nierenversagen/Dialyse"])
        self.assertEqual(result["medical"]["allergies"], [
            {"substance": "allergia alla penicillina", "reaction": "eritema"},
        ])
        self.assertEqual(result["medical"]["medications"], ["Freitext"])

    @patch("services.echosos_service.warn_if_external_patient_duplicate")
    @patch("services.echosos_service.requests.get")
    def test_patient_search_checks_external_server_with_same_name_and_birthdate(
        self, mock_get, mock_external_check
    ):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "resourceType": "Bundle",
            "type": "searchset",
            "total": 0,
            "entry": [],
        }
        mock_get.return_value = response
        data = {
            "family": "Beispiel",
            "given": "Eva",
            "birth_date": "1990-01-15",
        }

        self.assertIsNone(_patient_search(data))
        mock_external_check.assert_called_once_with(
            {
                "family": "Beispiel",
                "given": "Eva",
                "birthdate": "1990-01-15",
            },
            "family-given-birthdate",
        )

    @patch("services.echosos_service.warn_if_external_patient_duplicate")
    @patch("services.echosos_service.requests.get")
    def test_patient_search_rejects_http_200_operation_outcome(self, mock_get, duplicate_check):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "resourceType": "OperationOutcome",
            "issue": [{"severity": "error", "code": "exception"}],
        }
        mock_get.return_value = response

        with self.assertRaises(FhirMdmLookupError):
            _patient_search({
                "family": "Beispiel",
                "given": "Eva",
                "birth_date": "1990-01-15",
            })

        duplicate_check.assert_not_called()

    @patch("services.echosos_service.requests.get")
    def test_existing_resource_search_rejects_operation_outcome_entry(self, mock_get):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = _searchset([{
            "resource": {
                "resourceType": "OperationOutcome",
                "issue": [{"severity": "error", "code": "exception"}],
            },
        }])
        mock_get.return_value = response

        with self.assertRaises(FhirMdmLookupError):
            _existing_resource_id({
                "resourceType": "Condition",
                "identifier": [{"system": "urn:test", "value": "condition-1"}],
            })

    @patch("services.echosos_service.requests.get")
    def test_existing_resource_search_rejects_unloaded_next_page(self, mock_get):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = _searchset(
            [], link=[{"relation": "next", "url": "https://fhir.example/next"}],
        )
        mock_get.return_value = response

        with self.assertRaises(FhirMdmLookupError):
            _existing_resource_id({
                "resourceType": "Condition",
                "identifier": [{"system": "urn:test", "value": "condition-1"}],
            })

    @patch("services.echosos_service.validate_coding", return_value={"status": "validated"})
    def test_all_generated_resource_identifiers_ignore_unrelated_qr_changes(self, _validate):
        data = parse_echosos_data(COMPACT_QR_URL)
        data["blood_group"] = "A+"
        changed = copy.deepcopy(data)
        changed["source_url"] += "&i=updated"
        changed["allergy_selections"].reverse()
        changed["medical_history_selections"].reverse()
        for builder in (
            lambda item: _blood_observations(item, "123", "patient"),
            lambda item: _echosos_organ_donation_consents(item, "123"),
            lambda item: _echosos_allergy_resources(item, "123"),
            lambda item: _echosos_condition_resources(item, "123"),
        ):
            with self.subTest(builder=builder):
                original = builder(data)
                updated = builder(changed)
                self.assertEqual(
                    sorted(item["identifier"][0]["value"] for item in original),
                    sorted(item["identifier"][0]["value"] for item in updated),
                )

    @patch("services.echosos_service.requests.get")
    @patch("services.echosos_service.validate_coding", return_value={"status": "validated"})
    def test_blood_and_consent_reuse_legacy_ids_without_merging_different_content(self, _validate, get):
        data = parse_echosos_data(URL + "&o=0")
        resources = _blood_observations(data, "123", "patient") + _echosos_organ_donation_consents(data, "123")
        for resource in resources:
            with self.subTest(resource_type=resource["resourceType"]):
                legacy = copy.deepcopy(resource)
                legacy["id"] = "legacy"
                legacy["identifier"][0]["value"] = "old-url"
                if resource["resourceType"] == "Observation":
                    legacy["effectiveDateTime"] = legacy["issued"] = "2020-01-01T00:00:00Z"
                different = copy.deepcopy(legacy)
                different["id"] = "different"
                if resource["resourceType"] == "Observation":
                    different["valueCodeableConcept"]["text"] = "B-"
                else:
                    different["provision"]["type"] = "deny"
                other_source = copy.deepcopy(legacy)
                other_source["identifier"][0]["system"] = "https://example.org/other"
                get.side_effect = [
                    Mock(json=lambda: _searchset()),
                    Mock(json=lambda: _searchset(
                        [{"resource": item} for item in (different, other_source, legacy)]
                    )),
                ]
                entry = _transaction_entry(resource)
                self.assertEqual(entry["request"], {"method": "PUT", "url": resource["resourceType"] + "/legacy"})
                self.assertIn(legacy["identifier"][0], resource["identifier"])
                if resource["resourceType"] == "Observation":
                    self.assertEqual(resource["effectiveDateTime"], "2020-01-01T00:00:00Z")
                    self.assertEqual(resource["issued"], resource["effectiveDateTime"])

    def test_patient_contacts_are_idempotent(self):
        data = parse_echosos_data(COMPACT_QR_URL)
        first = _patient_resource(data)
        self.assertEqual(_patient_resource(data, first), first)
        self.assertEqual(len(first["contact"]), 3)

    @patch("services.echosos_service.validate_coding", return_value={"status": "validated"})
    def test_blood_identity_only_ignores_echosos_import_timestamps(self, _validate):
        original = _blood_observations(parse_echosos_data(URL), "123", "patient")[0]
        changed_time = copy.deepcopy(original)
        changed_time["issued"] = changed_time["effectiveDateTime"] = "2020-01-01T00:00:00Z"
        self.assertEqual(_clinical_identity(original), _clinical_identity(changed_time))
        for item in (original, changed_time):
            item["identifier"][0]["system"] = "https://example.org/another-source"
        self.assertNotEqual(_clinical_identity(original), _clinical_identity(changed_time))

    @patch("services.echosos_service.validate_coding", return_value={"status": "validated"})
    def test_blood_and_consent_identifiers_separate_patients_and_values(self, _validate):
        data = parse_echosos_data(URL + "&o=0")
        for builder in (
            lambda item: _blood_observations(item, "123", "patient")[0],
            lambda item: _echosos_organ_donation_consents(item, "123")[0],
        ):
            original = builder(data)["identifier"]
            other = copy.deepcopy(data)
            other["birth_date"] = "1991-01-15"
            self.assertNotEqual(original, builder(other)["identifier"])
            other = copy.deepcopy(data)
            other["blood_group"] = "B-"
            other["organ_donation"]["outside_switzerland"] = "no"
            self.assertNotEqual(original, builder(other)["identifier"])

    def test_condition_identifier_ignores_url_changes_and_selection_order(self):
        data = parse_echosos_data(COMPACT_QR_URL)
        original = _echosos_condition_resources(data, "123")
        changed = copy.deepcopy(data)
        changed["source_url"] += "&i=changed"
        changed["medical_history_selections"].reverse()
        reordered = _echosos_condition_resources(changed, "123")
        self.assertEqual(
            {item["code"]["text"]: item["identifier"] for item in original},
            {item["code"]["text"]: item["identifier"] for item in reordered},
        )
        changed["birth_date"] = "1991-01-15"
        other_patient = _echosos_condition_resources(changed, "456")
        self.assertNotEqual(reordered[0]["identifier"], other_patient[0]["identifier"])

    @patch("services.echosos_service.requests.get")
    def test_condition_reimport_reuses_legacy_record_and_preserves_identifiers(self, get):
        condition = _echosos_condition_resources(parse_echosos_data(COMPACT_QR_URL), "123")[0]
        legacy = copy.deepcopy(condition)
        legacy["id"] = "old-1"
        legacy["identifier"][0]["value"] = "old-url-hash"
        duplicate = copy.deepcopy(legacy)
        duplicate["id"] = "old-2"
        duplicate["identifier"][0]["value"] = "another-old-url-hash"
        get.side_effect = [
            Mock(json=lambda: _searchset()),
            Mock(json=lambda: _searchset([{"resource": duplicate}, {"resource": legacy}])),
        ]

        entry = _transaction_entry(condition)

        self.assertEqual(entry["request"], {"method": "PUT", "url": "Condition/old-1"})
        self.assertIn(legacy["identifier"][0], entry["resource"]["identifier"])
        self.assertEqual(len(entry["resource"]["identifier"]), 2)
        self.assertEqual(get.call_args.kwargs["params"]["patient"], "Patient/123")

    @patch("services.echosos_service.requests.get")
    def test_condition_legacy_match_preserves_other_sources_patients_and_clinical_details(self, get):
        condition = _echosos_condition_resources(parse_echosos_data(COMPACT_QR_URL), "123")[0]
        other_source = copy.deepcopy(condition)
        other_source["identifier"][0]["system"] = "https://example.org/other"
        other_patient = copy.deepcopy(condition)
        other_patient["subject"]["reference"] = "Patient/456"
        other_status = copy.deepcopy(condition)
        other_status["clinicalStatus"] = {"coding": [{"code": "resolved"}]}
        get.side_effect = [
            Mock(json=lambda: _searchset()),
            Mock(json=lambda: _searchset([
                {"resource": item} for item in (other_source, other_patient, other_status)
            ])),
        ]

        entry = _transaction_entry(condition)

        self.assertEqual(entry["request"]["method"], "POST")
        self.assertIn("ifNoneExist", entry["request"])

    @patch("services.echosos_service.requests.get")
    def test_condition_reimport_uses_stable_identifier(self, get):
        condition = _echosos_condition_resources(parse_echosos_data(COMPACT_QR_URL), "123")[0]
        existing = copy.deepcopy(condition)
        existing["id"] = "existing"
        get.return_value = Mock(json=lambda: _searchset([{"resource": existing}]))

        self.assertEqual(
            _transaction_entry(condition)["request"],
            {"method": "PUT", "url": "Condition/existing"},
        )
        get.assert_called_once()

    def test_allergy_identifier_ignores_url_changes_and_selection_order(self):
        data = parse_echosos_data(COMPACT_QR_URL)
        original = _echosos_allergy_resources(data, "123")
        changed = copy.deepcopy(data)
        changed["source_url"] += "&i=changed"
        changed["allergy_selections"].reverse()
        reordered = _echosos_allergy_resources(changed, "123")
        self.assertEqual(
            {item["code"]["text"]: item["identifier"] for item in original},
            {item["code"]["text"]: item["identifier"] for item in reordered},
        )
        changed["birth_date"] = "1991-01-15"
        other_patient = _echosos_allergy_resources(changed, "456")
        self.assertNotEqual(reordered[0]["identifier"], other_patient[0]["identifier"])

    @patch("services.echosos_service.requests.get")
    def test_reimport_reuses_legacy_allergy_and_preserves_identifiers(self, get):
        allergy = _echosos_allergy_resources(parse_echosos_data(COMPACT_QR_URL), "123")[0]
        legacy = copy.deepcopy(allergy)
        legacy["verificationStatus"]["coding"][0]["code"] = "confirmed"
        legacy.pop("asserter")
        legacy["id"] = "old-1"
        legacy["identifier"][0]["value"] = "old-url-hash"
        duplicate = copy.deepcopy(legacy)
        duplicate["id"] = "old-2"
        duplicate["identifier"][0]["value"] = "another-old-url-hash"
        get.side_effect = [
            Mock(json=lambda: _searchset()),
            Mock(json=lambda: _searchset([{"resource": legacy}, {"resource": duplicate}])),
        ]

        entry = _transaction_entry(allergy)

        self.assertEqual(entry["request"], {"method": "PUT", "url": "AllergyIntolerance/old-1"})
        self.assertEqual(len(entry["resource"]["identifier"]), 2)
        self.assertIn(legacy["identifier"][0], entry["resource"]["identifier"])
        self.assertEqual(get.call_args.kwargs["params"]["patient"], "Patient/123")

    @patch("services.echosos_service.requests.get")
    def test_legacy_match_does_not_merge_other_sources_or_different_reactions(self, get):
        allergy = _echosos_allergy_resources(parse_echosos_data(COMPACT_QR_URL), "123")[0]
        other_source = copy.deepcopy(allergy)
        other_source["id"] = "other-source"
        other_source["identifier"][0]["system"] = "https://example.org/other"
        other_reaction = copy.deepcopy(allergy)
        other_reaction["id"] = "other-reaction"
        other_reaction["reaction"] = []
        get.side_effect = [
            Mock(json=lambda: _searchset()),
            Mock(json=lambda: _searchset([
                {"resource": other_source}, {"resource": other_reaction},
            ])),
        ]

        entry = _transaction_entry(allergy)

        self.assertEqual(entry["request"]["method"], "POST")
        self.assertIn("ifNoneExist", entry["request"])

    @patch("services.echosos_service.requests.get")
    def test_reimport_uses_stable_identifier_without_legacy_search(self, get):
        allergy = _echosos_allergy_resources(parse_echosos_data(COMPACT_QR_URL), "123")[0]
        existing = copy.deepcopy(allergy)
        existing["id"] = "existing"
        get.return_value = Mock(json=lambda: _searchset([{"resource": existing}]))

        entry = _transaction_entry(allergy)

        self.assertEqual(entry["request"], {"method": "PUT", "url": "AllergyIntolerance/existing"})
        get.assert_called_once()

    def test_patient_allergy_assertions_are_unconfirmed(self):
        for data in (
            parse_echosos_data(COMPACT_QR_URL),
            {"given": "Test", "family": "Example", "birth_date": "1990-01-01",
             "allergy_selections": [], "no_known_allergies": True},
        ):
            allergies = _echosos_allergy_resources(data, "123")
            self.assertTrue(allergies)
            for allergy in allergies:
                self.assertEqual(allergy["verificationStatus"]["coding"][0]["code"], "unconfirmed")
                self.assertEqual(allergy["asserter"], {"reference": "Patient/123"})

    @patch("services.echosos_service.requests.get")
    def test_reimport_preserves_existing_allergy_assessment_and_source(self, get):
        for status in ("confirmed", "refuted", "entered-in-error", "unconfirmed"):
            allergy = _echosos_allergy_resources(parse_echosos_data(COMPACT_QR_URL), "123")[0]
            existing = copy.deepcopy(allergy)
            existing["id"] = "existing"
            existing["verificationStatus"]["coding"][0]["code"] = status
            existing["asserter"] = {"reference": "Practitioner/doctor"}
            existing["recorder"] = {"reference": "Practitioner/recorder"}
            get.return_value = Mock(json=lambda: _searchset([{"resource": existing}]))
            result = _transaction_entry(allergy)["resource"]
            for key in ("verificationStatus", "asserter", "recorder"):
                self.assertEqual(result[key], existing[key])

    def test_medical_history_mapping_uses_only_snomed(self):
        self.assertEqual(len(ECHOSOS_MEDICAL_HISTORY), 17)

        for mapping in ECHOSOS_MEDICAL_HISTORY.values():
            codings = mapping.get("alternatives", (mapping,))
            self.assertTrue(codings)
            self.assertTrue(all(coding["system"] == SNOMED_SYSTEM for coding in codings))

        self.assertTrue(
            ECHOSOS_MEDICAL_HISTORY["Nierenversagen/Dialyse"]["requires_disambiguation"]
        )
        self.assertTrue(
            ECHOSOS_MEDICAL_HISTORY["Herzschrittmacher/Defibrillator"]["requires_disambiguation"]
        )

    def test_allergy_mapping_uses_only_snomed(self):
        self.assertEqual(sum(len(options) for options in ECHOSOS_ALLERGENS.values()), 12)
        self.assertEqual(len(ECHOSOS_ALLERGY_REACTIONS), 5)

        for category in ECHOSOS_ALLERGENS.values():
            for coding in category.values():
                if coding is not None:
                    self.assertEqual(coding["system"], SNOMED_SYSTEM)

        self.assertTrue(
            all(coding["system"] == SNOMED_SYSTEM for coding in ECHOSOS_ALLERGY_REACTIONS.values())
        )
        self.assertEqual(ECHOSOS_ALLERGENS["Weitere"]["Andere"], None)
        self.assertIn("Keine", ECHOSOS_ALLERGY_OPTIONS_WITHOUT_CODE)
        self.assertTrue(ECHOSOS_ALLERGENS_REQUIRING_CONFIRMATION)

    def test_decodes_echo_sos_fields(self):
        data = parse_echosos_data(URL)

        self.assertEqual(data["given"], "Eva")
        self.assertEqual(data["family"], "Beispiel")
        self.assertEqual(data["birth_date"], "1990-01-15")
        self.assertEqual(data["blood_group"], "A+")
        self.assertEqual(data["emergency_contact"]["phone"], "+41000000000")

    def test_decodes_synthetic_qr_image_fixture(self):
        image_path = __file__.replace(
            "test_echosos_service.py",
            "data/EchoSOS.synthetic.png",
        )
        with open(image_path, "rb") as image_file:
            url = extract_echosos_url(image_file.read(), "image/png")

        data = parse_echosos_data(url)

        self.assertEqual(data["given"], "Max")
        self.assertEqual(data["family"], "Beispiel")
        self.assertEqual(data["birth_date"], "1990-01-15")
        self.assertEqual(len(data["allergy_selections"]), 4)
        self.assertEqual(len(data["medical_history_selections"]), 2)

    def test_decodes_compact_qr_selections_and_all_emergency_contacts(self):
        data = parse_echosos_data(COMPACT_QR_URL)

        self.assertEqual(data["blood_group"], "Unbekannt")
        self.assertEqual(
            data["allergy_selections"],
            [
                {"allergen": "Penizillin", "reaction": "Hautrötung"},
                {"allergen": "Erdnüsse", "reaction": "Atemnot"},
                {"allergen": "Bienenstich", "reaction": "Hautrötung"},
                {"allergen": "Wespenstich", "reaction": "Anaphylaxie"},
            ],
        )
        self.assertEqual(data["medication_selections"], ["Antihypertensiva", "Antidepressiva"])
        self.assertEqual(data["medical_history_selections"], ["Asthma", "Diabetes"])
        self.assertEqual(data["organ_donation"]["outside_switzerland"], "yes")
        self.assertEqual(len(data["emergency_contacts"]), 3)
        self.assertEqual(data["emergency_contacts"][2]["name"], "Kontakt 3")

        patient = _patient_resource(data)
        self.assertEqual(len(patient["contact"]), 3)
        self.assertEqual(
            [contact["name"]["text"] for contact in patient["contact"]],
            ["Kontakt 1", "Kontakt 2", "Kontakt 3"],
        )

    def test_builds_fhir_allergies_with_snomed_reaction_and_patient_recorder(self):
        data = parse_echosos_data(COMPACT_QR_URL)

        allergies = _echosos_allergy_resources(data, "123")

        self.assertEqual(len(allergies), 4)
        self.assertEqual(allergies[0]["resourceType"], "AllergyIntolerance")
        self.assertEqual(allergies[0]["code"]["coding"][0]["system"], SNOMED_SYSTEM)
        self.assertEqual(
            allergies[0]["reaction"][0]["manifestation"][0]["coding"][0]["code"],
            ECHOSOS_ALLERGY_REACTIONS["Hautrötung"]["code"],
        )
        self.assertEqual(allergies[0]["recorder"]["reference"], "Patient/123")

    def test_builds_fhir_conditions_with_snomed_and_patient_asserter(self):
        data = parse_echosos_data(COMPACT_QR_URL)

        conditions = _echosos_condition_resources(data, "123")

        self.assertEqual(len(conditions), 2)
        self.assertEqual(conditions[0]["resourceType"], "Condition")
        self.assertEqual(conditions[0]["code"]["coding"][0]["system"], SNOMED_SYSTEM)
        self.assertEqual(conditions[0]["asserter"]["reference"], "Patient/123")

    def test_builds_no_known_allergy_as_snomed_absence_assertion(self):
        allergies = _echosos_allergy_resources(
            {
                "given": "Max",
                "family": "Beispiel",
                "birth_date": "1990-01-15",
                "source_url": "https://eid.echosos.com/#a=A",
                "allergy_selections": [],
                "no_known_allergies": True,
            },
            "123",
        )

        self.assertEqual(len(allergies), 1)
        self.assertEqual(allergies[0]["code"]["coding"][0]["code"], "716186003")
        self.assertEqual(allergies[0]["code"]["coding"][0]["system"], SNOMED_SYSTEM)

    def test_preserves_combined_history_label_without_asserting_both_snomed_alternatives(self):
        conditions = _echosos_condition_resources(
            {
                "given": "Max",
                "family": "Beispiel",
                "birth_date": "1990-01-15",
                "source_url": "https://eid.echosos.com/#d=L",
                "medical_history_selections": ["Nierenversagen/Dialyse"],
            },
            "123",
        )

        self.assertEqual(conditions[0]["code"], {"text": "Nierenversagen/Dialyse"})

    def test_builds_consent_for_explicit_organ_donation_choices_only(self):
        consent_data = {
            **parse_echosos_data(URL),
            "source_url": "https://eid.echosos.com/#o=0",
            "organ_donation": {"outside_switzerland": "yes", "swiss_registry": None},
        }

        yes_consent = _echosos_organ_donation_consents(consent_data, "123")[0]
        no_consent = _echosos_organ_donation_consents(
            {
                **parse_echosos_data(URL),
                "source_url": "https://eid.echosos.com/#o=1",
                "organ_donation": {"outside_switzerland": "no", "swiss_registry": None},
            },
            "123",
        )[0]

        self.assertEqual(yes_consent["resourceType"], "Consent")
        self.assertEqual(yes_consent["scope"]["coding"][0]["code"], "adr")
        self.assertEqual(yes_consent["category"][0]["coding"][0]["code"], "42348-3")
        self.assertEqual(yes_consent["patient"]["reference"], "Patient/123")
        self.assertEqual(yes_consent["performer"][0]["reference"], "Patient/123")
        self.assertEqual(yes_consent["provision"]["type"], "permit")
        self.assertEqual(no_consent["provision"]["type"], "deny")
        self.assertNotEqual(yes_consent["identifier"], no_consent["identifier"])

        for status in ("no_information", None):
            self.assertEqual(
                _echosos_organ_donation_consents(
                    {
                        "source_url": "https://eid.echosos.com/#o=2",
                        "organ_donation": {
                            "outside_switzerland": status,
                            "swiss_registry": None,
                        },
                    },
                    "123",
                ),
                [],
            )

        self.assertEqual(
            _echosos_organ_donation_consents(
                {
                    "source_url": "https://eid.echosos.com/#s=1",
                    "organ_donation": {
                        "outside_switzerland": None,
                        "swiss_registry": "no_entry",
                    },
                },
                "123",
            ),
            [],
        )
        swiss_registry_consent = _echosos_organ_donation_consents(
            {
                **parse_echosos_data(URL),
                "source_url": "https://eid.echosos.com/#s=0",
                "organ_donation": {
                    "outside_switzerland": None,
                    "swiss_registry": "registered",
                },
            },
            "123",
        )[0]
        self.assertEqual(swiss_registry_consent["provision"]["type"], "permit")

    def test_reads_pkpass_barcode(self):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("pass.json", json.dumps({"barcodes": [{"message": URL}]}))

        self.assertEqual(
            extract_echosos_url(output.getvalue(), "application/vnd.apple.pkpass"),
            URL,
        )

    @patch("services.echosos_service.validate_coding", return_value={"status": "validated"})
    def test_blood_observation_has_import_date_and_patient_performer(self, _validate_coding):
        observation = _blood_observations(
            {**parse_echosos_data(URL), "blood_group": "A+", "source_url": URL},
            "3323",
            "test-user",
        )[0]

        self.assertEqual(observation["performer"][0]["reference"], "Patient/3323")
        self.assertEqual(
            observation["category"][0]["coding"][0]["code"],
            "laboratory",
        )
        self.assertTrue(observation["effectiveDateTime"].endswith("Z"))
        self.assertEqual(observation["issued"], observation["effectiveDateTime"])

    def test_import_returns_transaction_bundle_for_new_patient(self):
        data = {
            "given": "Eva",
            "family": "Beispiel",
            "birth_date": "1990-01-15",
            "source_url": URL,
            "blood_group": "A+",
            "emergency_contacts": [],
            "allergy_selections": [],
            "medical_history_selections": [],
            "organ_donation": {},
        }
        with (
            patch("services.echosos_service.extract_echosos_url", return_value=URL),
            patch("services.echosos_service.parse_echosos_data", return_value=data),
            patch("services.echosos_service.resolve_mdm_clinical_match", return_value=None),
            patch("services.echosos_service.feed_mdm_demographics", return_value=None),
            patch("services.echosos_service._existing_resource_id", return_value=None),
            patch("services.echosos_service.validate_coding", return_value={"status": "validated"}),
            patch("services.echosos_service.requests.post") as post,
            patch("services.echosos_service.requests.put") as put,
        ):
            bundle = import_echosos(b"qr")

        patient_entry = bundle["entry"][0]
        patient_reference = patient_entry["fullUrl"]
        self.assertEqual(bundle["resourceType"], "Bundle")
        self.assertEqual(bundle["type"], "transaction")
        self.assertEqual(patient_entry["request"]["method"], "POST")
        self.assertEqual(patient_entry["request"]["url"], "Patient")
        self.assertNotIn("ifNoneExist", patient_entry["request"])
        self.assertEqual(bundle["entry"][1]["resource"]["subject"]["reference"], patient_reference)
        for entry in bundle["entry"]:
            self.assertEqual(entry["resource"]["text"]["status"], "generated")
        post.assert_not_called()
        put.assert_not_called()

    def test_import_reuses_existing_clinical_patient(self):
        data = {
            "given": "Max",
            "family": "Beispiel",
            "birth_date": "1990-01-15",
            "source_url": COMPACT_QR_URL,
            "blood_group": None,
            "emergency_contacts": [],
            "allergy_selections": [{"allergen": "Penizillin", "reaction": None}],
            "no_known_allergies": False,
            "medical_history_selections": [],
            "organ_donation": {},
        }
        existing = {
            "resourceType": "Patient",
            "id": "123",
            "name": [{"family": "Beispiel", "given": ["Max"]}],
            "birthDate": "1990-01-15",
        }
        with (
            patch("services.echosos_service.extract_echosos_url", return_value=COMPACT_QR_URL),
            patch("services.echosos_service.parse_echosos_data", return_value=data),
            patch("services.echosos_service.resolve_mdm_clinical_match", return_value=existing),
            patch("services.echosos_service.feed_mdm_demographics", return_value=None),
            patch("services.echosos_service._existing_resource_id", return_value=None),
            patch("services.echosos_service.requests.post") as post,
            patch("services.echosos_service.requests.put") as put,
        ):
            bundle = import_echosos(b"qr")

        self.assertFalse(any(
            entry["resource"].get("resourceType") == "Patient"
            for entry in bundle["entry"]
        ))
        self.assertTrue(any(
            entry["resource"].get("patient", {}).get("reference") == "Patient/123"
            for entry in bundle["entry"]
        ))
        post.assert_not_called()
        put.assert_not_called()


if __name__ == "__main__":
    unittest.main()
