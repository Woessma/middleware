import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from main import app
from services.fhir_mdm_service import MDM_RECORD_STATUS_SYSTEM
from services.mdm_federation_service import (
    EPIC_CEID_SYSTEMS,
    MDM_SOURCE_TAG_SYSTEM,
    _find_source_patient,
    _vaccine_display_mapping,
    federated_patient_everything,
    federated_patient_search,
)
from services.pmlc_auth_service import PmlcAuthError


def golden(golden_id, **fields):
    return {
        "resourceType": "Patient",
        "id": golden_id,
        "meta": {"tag": [{"system": MDM_RECORD_STATUS_SYSTEM, "code": "GOLDEN_RECORD"}]},
        **fields,
    }


class FindSourcePatientDirectIdTests(unittest.TestCase):
    SOURCE = {
        "key": "epic",
        "base": "https://epic.example/R4",
        "query_systems": ["urn:sys:ceid"],
        "direct_id_system": "urn:sys:fhir-id",
    }

    @patch("services.mdm_federation_service.requests.get")
    def test_direct_id_reads_patient_without_search(self, get):
        get.return_value = Mock(
            status_code=200,
            json=lambda: {"resourceType": "Patient", "id": "abc"},
        )
        result = _find_source_patient(
            self.SOURCE, [{"system": "urn:sys:fhir-id", "value": "abc"}],
        )
        self.assertEqual(result, "abc")
        get.assert_called_once()
        self.assertIn("/Patient/abc", get.call_args[0][0])

    @patch("services.mdm_federation_service.requests.get")
    def test_direct_id_miss_falls_back_to_identifier_search(self, get):
        search = Mock(status_code=200)
        search.json = lambda: {
            "entry": [{"resource": {"resourceType": "Patient", "id": "xyz"}}],
        }
        get.side_effect = [Mock(status_code=404), search]
        result = _find_source_patient(
            self.SOURCE,
            [
                {"system": "urn:sys:fhir-id", "value": "gone"},
                {"system": "urn:sys:ceid", "value": "C1"},
            ],
        )
        self.assertEqual(result, "xyz")
        self.assertEqual(get.call_count, 2)


class FederatedSearchTests(unittest.TestCase):
    @patch("services.mdm_federation_service.find_clinical_by_identity")
    @patch("services.mdm_federation_service.find_linked_golden_id", return_value="g1")
    @patch("services.mdm_federation_service.find_mdm_matches")
    def test_search_groups_by_golden_and_reports_known_sources(self, matches, linked, clinical):
        clinical.return_value = {"resourceType": "Patient", "id": "c1"}
        source = {
            "resourceType": "Patient", "id": "s1",
            "identifier": [
                {"system": "urn:oid:2.16.756.5.32", "value": "7560528012402"},
                {"system": "urn:che:epr:ch-vacd:ehr-id", "value": "urn:uuid:x"},
                {"system": EPIC_CEID_SYSTEMS[0], "value": "TEST-CEID"},
            ],
            "name": [{"family": "Joos", "given": ["Max"]}],
            "birthDate": "1975-11-15",
        }
        matches.return_value = [
            {"resource": source, "grade": "certain"},
            {"resource": golden("g1"), "grade": "possible"},
        ]

        results = federated_patient_search({"family": "Joos"})

        self.assertEqual(len(results), 1)
        result = results[0]
        self.assertEqual(result["goldenId"], "g1")
        self.assertEqual(result["grade"], "certain")
        self.assertEqual(result["name"], "Max Joos")
        by_key = {s["key"]: s for s in result["sources"]}
        self.assertTrue(by_key["intern"]["known"])
        self.assertTrue(by_key["vacd"]["known"])
        self.assertFalse(by_key["epic"]["known"])  # nicht konfiguriert
        self.assertEqual(by_key["epic"]["label"], "Epic_CEID")

    @patch("services.mdm_federation_service.find_clinical_by_identity", return_value=None)
    @patch("services.mdm_federation_service.find_linked_golden_id", return_value="g1")
    @patch("services.mdm_federation_service.find_mdm_matches")
    def test_intern_not_known_without_clinical_record(self, matches, linked, clinical):
        # Identitaet existiert nur im MPI (z. B. reiner Epic-Patient):
        # intern darf nicht als bekannt markiert werden.
        matches.return_value = [{
            "resource": {
                "resourceType": "Patient", "id": "s2",
                "identifier": [{
                    "system": "urn:oid:1.2.840.114350.1.13.0.1.7.3.688884.100",
                    "value": "FHRLKWL8GC2VVFS",
                }],
                "name": [{"family": "Mychart", "given": ["Theodore"]}],
            },
            "grade": "possible",
        }]

        by_key = {s["key"]: s for s in federated_patient_search({"family": "Mychart"})[0]["sources"]}
        self.assertFalse(by_key["intern"]["known"])
        clinical.assert_called_once()

    def test_search_requires_criteria(self):
        with self.assertRaises(ValueError):
            federated_patient_search({})


class FederatedEverythingTests(unittest.TestCase):
    def test_vaccine_mapping_requires_unambiguous_curated_cvx_without_snomed(self):
        cvx = "http://hl7.org/fhir/sid/cvx"
        snomed = "http://snomed.info/sct"

        def vaccine(*codings):
            return {"resourceType": "Immunization", "vaccineCode": {"coding": list(codings)}}

        self.assertEqual(
            _vaccine_display_mapping(vaccine({"system": cvx, "code": "141"})),
            {"cvxCodes": ["141"], "snomedCode": "346524008"},
        )
        self.assertEqual(
            _vaccine_display_mapping(vaccine(
                {"system": cvx, "code": "140"}, {"system": cvx, "code": "141"}
            )),
            {"cvxCodes": ["140", "141"], "snomedCode": "346524008"},
        )
        for codings in (
            ({"system": cvx, "code": "167"},),
            ({"system": cvx, "code": "141"}, {"system": cvx, "code": "167"}),
            ({"system": cvx, "code": "141"}, {"system": cvx, "code": "09"}),
            ({"system": cvx, "code": "141"}, {"system": snomed, "code": "123"}),
            ({"system": cvx, "code": ["141"]},),
        ):
            with self.subTest(codings=codings):
                self.assertIsNone(_vaccine_display_mapping(vaccine(*codings)))

    @patch("services.mdm_federation_service._fetch_source_resources")
    @patch("services.mdm_federation_service._find_source_patient", return_value="synthetic-patient")
    @patch("services.mdm_federation_service.mdm_sources", return_value=[
        {"key": "epic", "label": "Epic", "configured": True},
    ])
    @patch("services.mdm_federation_service.find_confirmed_patient_source_ids", return_value=[])
    @patch("services.mdm_federation_service.requests.get")
    def test_everything_returns_vaccine_mapping_separately_from_original_bundle(
        self, get, source_ids, sources, find_pat, fetch,
    ):
        get.return_value.json.return_value = golden("g1")
        vaccine_code = {
            "text": "Original",
            "coding": [{"system": "http://hl7.org/fhir/sid/cvx", "code": "141"}],
        }
        fetch.return_value = [
            {"resourceType": "Patient", "id": "synthetic-patient"},
            {"resourceType": "Immunization", "id": "synthetic-vaccine", "vaccineCode": vaccine_code},
        ]

        result = federated_patient_everything("g1")

        self.assertEqual(result["vaccineDisplayMappings"], [
            {"entryIndex": 1, "cvxCodes": ["141"], "snomedCode": "346524008"},
        ])
        self.assertEqual(result["allergyDisplayTranslations"]["hives"], {
            "de": "Nesselsucht", "en": "Hives", "fr": "Urticaire", "it": "Orticaria",
        })
        self.assertEqual(result["bundle"]["entry"][1]["resource"]["vaccineCode"], vaccine_code)
        self.assertEqual(vaccine_code["coding"], [
            {"system": "http://hl7.org/fhir/sid/cvx", "code": "141"},
        ])

    @patch("services.mdm_federation_service._fetch_source_resources")
    @patch("services.mdm_federation_service._find_source_patient")
    @patch("services.mdm_federation_service.find_confirmed_patient_source_ids")
    @patch("services.mdm_federation_service.requests.get")
    def test_everything_aggregates_and_tags_sources(self, get, source_ids, find_pat, fetch):
        source_record = {
            "resourceType": "Patient", "id": "s1",
            "identifier": [{"system": "urn:oid:2.16.756.5.32", "value": "7560528012402"}],
            "name": [{"family": "Joos"}], "birthDate": "1975-11-15",
        }
        get.side_effect = [
            Mock(**{"json.return_value": golden("g1")}),
            Mock(**{"json.return_value": source_record}),
        ]
        source_ids.return_value = ["s1"]
        find_pat.side_effect = lambda source, identifiers, names=None: (
            "pat-1" if source["key"] == "intern" else None
        )
        fetch.return_value = [
            {"resourceType": "Patient", "id": "pat-1"},
            {"resourceType": "Observation", "id": "o1"},
        ]

        result = federated_patient_everything("g1")

        self.assertEqual(result["bundle"]["total"], 2)
        tags = {
            tag["code"]
            for entry in result["bundle"]["entry"]
            for tag in entry["resource"]["meta"]["tag"]
            if tag["system"] == MDM_SOURCE_TAG_SYSTEM
        }
        self.assertEqual(tags, {"intern"})
        statuses = {s["key"]: s["status"] for s in result["sources"]}
        self.assertEqual(statuses["intern"], "ok")
        self.assertEqual(statuses["vacd"], "nicht bekannt")
        self.assertEqual(statuses["epic"], "nicht konfiguriert")

    @patch("services.mdm_federation_service._find_source_patient",
           side_effect=RuntimeError("down"))
    @patch("services.mdm_federation_service.find_confirmed_patient_source_ids",
           return_value=[])
    @patch("services.mdm_federation_service.requests.get")
    def test_everything_tolerates_failing_source(self, get, source_ids, find_pat):
        get.return_value.json.return_value = golden(
            "g1", identifier=[{"system": "urn:oid:2.16.756.5.32", "value": "7560528012402"}],
        )

        result = federated_patient_everything("g1", source_keys=["intern"])

        self.assertEqual(result["bundle"]["total"], 0)
        self.assertTrue(result["sources"][0]["status"].startswith("Fehler:"))

    @patch("services.mdm_federation_service.requests.get")
    def test_everything_rejects_non_golden(self, get):
        get.return_value.json.return_value = {"resourceType": "Patient", "id": "s1"}
        with self.assertRaises(ValueError):
            federated_patient_everything("s1")

    @patch("services.mdm_federation_service.requests.get")
    def test_summary_mode_flattens_document_bundle(self, get):
        from services.mdm_federation_service import _fetch_source_resources

        get.return_value = Mock(status_code=200, **{"json.return_value": {
            "resourceType": "Bundle", "type": "document",
            "entry": [
                {"resource": {"resourceType": "Composition", "id": "c1"}},
                {"resource": {"resourceType": "Immunization", "id": "i1"}},
                {"resource": {"resourceType": "OperationOutcome"}},
            ],
        }})
        source = {"key": "epic", "base": "https://epic.example/R4",
                  "mode": "summary", "token": "tok"}

        resources = _fetch_source_resources(source, "pat-1")

        (url,), kwargs = get.call_args
        self.assertEqual(url, "https://epic.example/R4/Patient/pat-1/$summary")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer tok")
        self.assertEqual(
            [r["resourceType"] for r in resources], ["Composition", "Immunization"]
        )


class FederatedExternalResourcesTests(unittest.TestCase):
    @patch("services.mdm_federation_service._fetch_source_resources")
    @patch("services.mdm_federation_service._find_source_patient")
    @patch("services.mdm_federation_service.mdm_sources")
    def test_external_sources_skip_intern_and_patient_resources(self, sources, find_pat, fetch):
        from services.mdm_federation_service import federated_external_resources

        sources.return_value = [
            {"key": "intern", "label": "Intern", "configured": True, "query_systems": None},
            {"key": "vacd", "label": "VACD", "configured": True, "query_systems": ["s"]},
            {"key": "epic", "label": "Epic", "configured": False, "query_systems": ["s"]},
        ]
        find_pat.return_value = "v-1"
        fetch.return_value = [
            {"resourceType": "Patient", "id": "v-1"},
            {"resourceType": "Immunization", "id": "i-1"},
        ]
        patient = {
            "resourceType": "Patient", "id": "c1",
            "identifier": [{"system": "s", "value": "7560000000000"}],
            "name": [{"family": "Joos"}],
        }

        resources, summary = federated_external_resources(patient)

        # intern wird nicht abgefragt, fremde Patient-Ressource nicht übernommen
        self.assertEqual([r["resourceType"] for r in resources], ["Immunization"])
        self.assertTrue(any(
            t.get("code") == "vacd"
            for t in resources[0]["meta"]["tag"]
        ))
        by_key = {s["key"]: s for s in summary}
        self.assertNotIn("intern", by_key)
        self.assertEqual(by_key["vacd"]["status"], "ok")
        self.assertEqual(by_key["vacd"]["resourceCount"], 1)
        self.assertEqual(by_key["epic"]["status"], "nicht konfiguriert")

    @patch("services.mdm_federation_service._find_source_patient", side_effect=RuntimeError)
    @patch("services.mdm_federation_service.mdm_sources")
    def test_source_failure_degrades_to_status(self, sources, find_pat):
        from services.mdm_federation_service import federated_external_resources

        sources.return_value = [
            {"key": "vacd", "label": "VACD", "configured": True, "query_systems": ["s"]},
        ]
        resources, summary = federated_external_resources(
            {"resourceType": "Patient", "identifier": [{"system": "s", "value": "x"}]}
        )
        self.assertEqual(resources, [])
        self.assertEqual(summary[0]["status"], "Fehler: RuntimeError")


class FederationEndpointTests(unittest.TestCase):
    def test_endpoints_require_auth(self):
        with (
            patch("main.authorize_mdm_review", side_effect=PmlcAuthError(401, "denied")),
            patch("main.federated_patient_search") as search,
            patch("main.federated_patient_everything") as everything,
        ):
            client = TestClient(app)
            self.assertEqual(client.get("/mdm/patient/search?family=X").status_code, 401)
            self.assertEqual(client.get("/mdm/patient/g1/everything").status_code, 401)
        search.assert_not_called()
        everything.assert_not_called()

    def test_search_endpoint_passes_criteria(self):
        with (
            patch("main.authorize_mdm_review", return_value={"sub": "reader"}),
            patch("main.federated_patient_search", return_value=[]) as search,
        ):
            response = TestClient(app).get(
                "/mdm/patient/search",
                params={"family": "Joos", "birthdate": "1975-11-15"},
                headers={"Authorization": "Bearer synthetic"},
            )
        self.assertEqual(response.status_code, 200)
        search.assert_called_once_with({"family": "Joos", "birthdate": "1975-11-15"})

    def test_search_page_is_served_with_keycloak_auth(self):
        response = TestClient(app).get("/mdm-patient-search.html")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response.headers["content-type"])
        self.assertIn("keycloak-auth.js", response.text)
        self.assertIn("/mdm/patient/search", response.text)


if __name__ == "__main__":
    unittest.main()
