import unittest
import json
import io
import zipfile
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient

from main import FHIR_BASE, app
from services.echosos_service import EchoSosPatientMatchConflictError, parse_echosos_data
from services.fhir_mdm_service import FhirMdmMatchConflictError
from services.pmlc_auth_service import PmlcAuthError


class EchoSosFhirProxyTests(unittest.TestCase):
    def test_mdm_chart_rejects_embedded_operation_outcome(self):
        body = {
            "resourceType": "Bundle",
            "type": "searchset",
            "entry": [
                {"resource": {"resourceType": "Patient", "id": "patient"}},
                {"resource": {
                    "resourceType": "OperationOutcome",
                    "issue": [{"severity": "error", "code": "exception"}],
                }},
            ],
        }
        with (
            patch("main.authorize_echosos"),
            patch("main._proxy_echosos_fhir_request", return_value=Mock(
                status_code=200, body=json.dumps(body).encode(),
            )),
        ):
            response = self.client.get(
                "/echosos/fhir/Patient/patient/$mdm-everything", headers=self.headers,
            )

        self.assertEqual(response.status_code, 502)
        self.assertIn("nicht vollständig", response.json()["detail"])

    def test_mdm_chart_loads_the_selected_clinical_patient_chart(self):
        def chart(path, *_args, **_kwargs):
            resources = [
                {"resourceType": "Patient", "id": "source"},
                {"resourceType": "Observation", "id": "o1", "subject": {"reference": "Patient/source"}},
                {"resourceType": "Practitioner", "id": "shared"},
            ]
            return Mock(status_code=200, body=json.dumps({
                "resourceType": "Bundle", "type": "searchset",
                "entry": [{"resource": r} for r in resources],
            }).encode())

        with (
            patch("main.authorize_echosos"),
            patch("main._proxy_echosos_fhir_request", side_effect=chart) as lookup,
        ):
            response = self.client.get("/echosos/fhir/Patient/source/$mdm-everything", headers=self.headers)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        resources = [entry["resource"] for entry in response.json()["entry"]]
        self.assertEqual([(r["resourceType"], r["id"]) for r in resources], [
            ("Patient", "source"), ("Observation", "o1"), ("Practitioner", "shared"),
        ])
        self.assertEqual([call.args[0] for call in lookup.await_args_list],
                         ["Patient/source/$everything"])

    def test_mdm_chart_rejects_unauthorized_requests_without_loading_chart(self):
        with (
            patch("main.authorize_echosos", side_effect=PmlcAuthError(401, "denied")),
            patch("main._proxy_echosos_fhir_request", new_callable=AsyncMock) as lookup,
        ):
            response = self.client.get("/echosos/fhir/Patient/golden/$mdm-everything")
        self.assertEqual(response.status_code, 401)
        lookup.assert_not_awaited()

    def test_poc_notfall_test_page_is_served_separately(self):
        response = self.client.get("/echosos-poc-notfall-test.html")

        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response.headers["content-type"])
        self.assertIn("Patientensuche", response.text)
        self.assertIn("Diesen Patienten auswählen", response.text)
        self.assertIn("EchoSOS-Eingabe", response.text)
        self.assertIn("sourceFile", response.text)
        self.assertIn("POC-JSON erzeugen", response.text)
        self.assertIn('id="request-progress"', response.text)
        self.assertIn('id="request-progress-label"', response.text)
        self.assertIn("function selectPatientAndLoad", response.text)
        self.assertIn("$('submit').hidden = patientMode;", response.text)

    def test_poc_search_resolves_mpi_results_to_clinical_records(self):
        results = [
            {
                "goldenId": "g1", "grade": "certain", "name": "Eva Beispiel",
                "birthDate": "1980-01-02", "gender": "female",
                "identifiers": [{"system": "urn:oid:2.16.756.5.32", "value": "756"}],
                "sources": [
                    {"key": "intern", "label": "Intern", "configured": True, "known": True},
                    {"key": "vacd", "label": "VACD", "configured": True, "known": True},
                ],
            },
            {
                "goldenId": "g2", "grade": "possible", "name": "Theo Extern",
                "birthDate": "1948-07-07", "gender": "male",
                "identifiers": [{"system": "ceid", "value": "X"}],
                "sources": [
                    {"key": "epic", "label": "Epic", "configured": True, "known": True},
                ],
            },
        ]
        clinical = {"resourceType": "Patient", "id": "c1",
                    "name": [{"family": "Beispiel", "given": ["Eva"]}],
                    "birthDate": "1980-01-02", "gender": "female"}
        with (
            patch("main.authorize_echosos"),
            patch("main.federated_patient_search", return_value=results) as search,
            patch("main.find_clinical_by_identity", side_effect=[clinical, None]),
        ):
            response = self.client.get(
                "/echosos/poc-notfall-patients",
                params={"family": "Beispiel", "given": "Eva", "birthdate": "1980-01-02"},
                headers=self.headers,
            )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload["truncated"])
        first, second = payload["patients"]
        self.assertEqual(first["id"], "c1")
        self.assertEqual(first["name"], clinical["name"])
        self.assertEqual(first["sources"], ["Intern", "VACD"])
        self.assertIsNone(second["id"])
        self.assertEqual(second["goldenId"], "g2")
        self.assertEqual(second["sources"], ["Epic"])
        search.assert_called_once_with(
            {"family": "Beispiel", "given": "Eva", "birthdate": "1980-01-02"}
        )

    def test_poc_search_marks_ambiguous_clinical_resolution(self):
        from services.fhir_duplicate_service import FhirResourceMatchConflictError

        results = [{
            "goldenId": "g1", "grade": "certain", "name": "Eva Beispiel",
            "identifiers": [], "sources": [],
        }]
        with (
            patch("main.authorize_echosos"),
            patch("main.federated_patient_search", return_value=results),
            patch("main.find_clinical_by_identity",
                  side_effect=FhirResourceMatchConflictError("ambiguous")),
        ):
            response = self.client.get(
                "/echosos/poc-notfall-patients",
                params={"identifier": "urn:test|1"}, headers=self.headers,
            )
        self.assertEqual(response.status_code, 200)
        patient = response.json()["patients"][0]
        self.assertIsNone(patient["id"])
        self.assertTrue(patient["ambiguous"])

    def test_poc_search_unavailable_mpi_returns_502(self):
        from services.fhir_mdm_service import FhirMdmLookupError

        with (
            patch("main.authorize_echosos"),
            patch("main.federated_patient_search", side_effect=FhirMdmLookupError("down")),
        ):
            response = self.client.get(
                "/echosos/poc-notfall-patients",
                params={"identifier": "urn:test|1"}, headers=self.headers,
            )
        self.assertEqual(response.status_code, 502)

    def test_poc_logobject_accepts_golden_id_for_external_only_identity(self):
        payload = {
            "sources": [{"key": "vacd", "label": "VACD", "status": "ok", "resourceCount": 1}],
            "bundle": {"resourceType": "Bundle", "type": "searchset", "entry": [
                {"resource": {"resourceType": "Patient", "id": "v1",
                              "name": [{"family": "Extern", "given": ["Theo"]}],
                              "birthDate": "1948-07-07", "gender": "male"}},
            ]},
        }
        with (
            patch("main.authorize_echosos"),
            patch("main.federated_patient_everything", return_value=payload) as everything,
        ):
            response = self.client.post(
                "/echosos/poc-notfall-logobject",
                json={"goldenId": "g2"},
                headers={**self.headers, "Content-Type": "application/json"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["X-MDM-Sources"], "vacd=ok(1)")
        self.assertEqual(response.json()["personal"]["lastName"], "Extern")
        self.assertEqual(everything.call_args.args[0], "g2")
        self.assertNotIn("intern", everything.call_args.args[1])

    def test_poc_language_reaches_all_chart_paths_and_rejects_invalid_values(self):
        condition = {"resourceType": "Condition", "code": {
            "text": "source",
            "coding": [{"system": "http://snomed.info/sct", "code": "195967001"}],
        }}
        bundle = {"entry": [
            {"resource": {"resourceType": "Patient", "id": "p1"}},
            {"resource": condition},
        ]}
        payload = {"bundle": bundle, "sources": []}
        results = [{"goldenId": "g1", "identifiers": []}]
        with (
            patch("main.authorize_echosos"),
            patch("main._load_echosos_mdm_chart", return_value=bundle),
            patch("main._extend_chart_with_federation", return_value=[]),
            patch("main.federated_patient_everything", return_value=payload),
            patch("main.federated_patient_search", return_value=results),
            patch("main.find_clinical_by_identity", return_value=None),
            patch("services.echosos_service._snomed_display",
                  side_effect=lambda code, language: f"display-{language}"),
        ):
            for language, body in (
                ("de", {"patientId": "p1"}),
                ("en", {"goldenId": "g1"}),
                ("fr", {"identifier": "urn:test|1"}),
            ):
                with self.subTest(language=language):
                    response = self.client.post(
                        "/echosos/poc-notfall-logobject",
                        params={"language": language}, json=body, headers=self.headers,
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["medical"]["preExistingConditions"],
                                     [f"display-{language}"])
            response = self.client.post(
                "/echosos/poc-notfall-logobject",
                params={"language": "es"}, json={"patientId": "p1"}, headers=self.headers,
            )
            self.assertEqual(response.status_code, 400)

    def test_poc_accept_language_priority_and_fallbacks(self):
        cases = (
            ({"Accept-Language": "fr"}, None, "fr"),
            ({"Accept-Language": "it-CH,en;q=0.5"}, None, "it"),
            ({"Accept-Language": "es,en;q=0.8,fr;q=0.9"}, None, "fr"),
            ({"Accept-Language": "fr;q=0,en;q=0.1"}, None, "en"),
            ({"Accept-Language": "es,*"}, None, "de"),
            ({"Accept-Language": "garbage;q=x,,;"}, None, "de"),
            ({}, None, "de"),
            ({"Accept-Language": "fr"}, "en", "en"),
        )
        bundle = {"entry": [{"resource": {"resourceType": "Patient", "id": "p1"}}]}
        for header, query, expected in cases:
            with self.subTest(header=header, query=query):
                with (
                    patch("main.authorize_echosos"),
                    patch("main._load_echosos_mdm_chart", return_value=bundle),
                    patch("main._extend_chart_with_federation", return_value=[]),
                    patch("main.enrich_poc_notfall_logobject",
                          side_effect=lambda lo, p, b, lang: lo) as enrich,
                ):
                    response = self.client.post(
                        "/echosos/poc-notfall-logobject",
                        params={"language": query} if query else None,
                        json={"patientId": "p1"}, headers={**self.headers, **header},
                    )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(enrich.call_args.args[3], expected)

    def test_poc_invalid_query_language_wins_over_valid_header(self):
        with patch("main.authorize_echosos"):
            response = self.client.post(
                "/echosos/poc-notfall-logobject", params={"language": "es"},
                json={"patientId": "p1"},
                headers={**self.headers, "Accept-Language": "fr"},
            )
        self.assertEqual(response.status_code, 400)

    def test_poc_qr_selections_use_requested_language_without_patient_match(self):
        with (
            patch("main.authorize_echosos"),
            patch("main.federated_patient_search", return_value=[]),
            patch("services.echosos_service._snomed_display", return_value="asma") as lookup,
        ):
            response = self.client.post(
                "/echosos/poc-notfall-logobject", params={"language": "it"},
                content="https://eid.echosos.com/#d=B&f=Eva&g=fGBP&l=Beispiel",
                headers={**self.headers, "Content-Type": "text/plain"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["medical"]["preExistingConditions"], ["asma"])
        lookup.assert_called_once_with("195967001", "it")

    def test_poc_logobject_rejects_both_or_no_selection_ids(self):
        with patch("main.authorize_echosos"):
            for body in ({}, {"patientId": "a", "goldenId": "b"}):
                response = self.client.post(
                    "/echosos/poc-notfall-logobject", json=body,
                    headers={**self.headers, "Content-Type": "application/json"},
                )
                self.assertEqual(response.status_code, 400)

    def test_poc_qr_without_internal_patient_uses_external_sources(self):
        url = "https://eid.echosos.com/#b=1&f=Eva&g=fGBP&l=Beispiel"
        results = [{
            "goldenId": "g9", "grade": "possible", "name": "Eva Beispiel",
            "identifiers": [],
            "sources": [{"key": "vacd", "label": "VACD", "configured": True, "known": True}],
        }]
        payload = {
            "sources": [{"key": "vacd", "label": "VACD", "status": "ok", "resourceCount": 1}],
            "bundle": {"resourceType": "Bundle", "type": "searchset", "entry": [
                {"resource": {"resourceType": "Condition",
                              "code": {"coding": [{"code": "x"}], "text": "Asthma"}}},
            ]},
        }
        with (
            patch("main.authorize_echosos"),
            patch("main.federated_patient_search", return_value=results),
            patch("main.find_clinical_by_identity", return_value=None),
            patch("main.federated_patient_everything", return_value=payload),
        ):
            response = self.client.post(
                "/echosos/poc-notfall-logobject", content=url,
                headers={**self.headers, "Content-Type": "text/plain"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["X-MDM-Sources"], "vacd=ok(1)")
        body = response.json()
        # QR-Demografie bleibt führend, externe Daten ergänzen.
        self.assertEqual(body["personal"]["lastName"], "Beispiel")
        self.assertIn("Asthma", body["medical"]["preExistingConditions"])

    def test_poc_qr_without_any_match_falls_back_to_qr_data(self):
        url = "https://eid.echosos.com/#b=1&f=Eva&g=fGBP&l=Beispiel"
        with (
            patch("main.authorize_echosos"),
            patch("main.federated_patient_search", return_value=[]),
        ):
            response = self.client.post(
                "/echosos/poc-notfall-logobject", content=url,
                headers={**self.headers, "Content-Type": "text/plain"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("X-MDM-Sources", response.headers)
        self.assertEqual(response.json()["personal"]["lastName"], "Beispiel")

    def test_poc_post_demographics_resolves_via_mpi_and_loads_chart(self):
        results = [{
            "goldenId": "g1", "grade": "certain", "name": "Eva Beispiel",
            "identifiers": [], "sources": [],
        }]
        clinical = {"resourceType": "Patient", "id": "p1"}
        chart = {"resourceType": "Bundle", "type": "searchset", "entry": [
            {"resource": {"resourceType": "Patient", "id": "p1",
                          "name": [{"family": "Beispiel", "given": ["Eva"]}],
                          "birthDate": "1980-01-02", "gender": "female"}},
        ]}
        with (
            patch("main.authorize_echosos"),
            patch("main.federated_patient_search", return_value=results) as search,
            patch("main.find_clinical_by_identity", return_value=clinical),
            patch("main._load_echosos_mdm_chart", return_value=chart),
            patch("main._extend_chart_with_federation",
                  return_value=[{"key": "vacd", "status": "ok", "resourceCount": 2}]),
        ):
            response = self.client.post(
                "/echosos/poc-notfall-logobject",
                json={"family": "Beispiel", "given": "Eva", "birthdate": "1980-01-02"},
                headers={**self.headers, "Content-Type": "application/json"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["X-MDM-Sources"], "intern=ok, vacd=ok(2)")
        self.assertEqual(response.json()["personal"]["lastName"], "Beispiel")
        search.assert_called_once_with(
            {"family": "Beispiel", "given": "Eva", "birthdate": "1980-01-02"}
        )

    def test_poc_post_identifier_pair_and_404_without_hit(self):
        with (
            patch("main.authorize_echosos"),
            patch("main.federated_patient_search", return_value=[]) as search,
        ):
            response = self.client.post(
                "/echosos/poc-notfall-logobject",
                json={"identifierSystem": "urn:oid:1.2", "identifierValue": "X1"},
                headers={**self.headers, "Content-Type": "application/json"},
            )
        self.assertEqual(response.status_code, 404)
        search.assert_called_once_with({"identifier": "urn:oid:1.2|X1"})


    def test_poc_post_source_url_json_falls_back_to_qr_logobject(self):
        with (
            patch("main.authorize_echosos"),
            patch("main.federated_patient_search", return_value=[]),
        ):
            response = self.client.post(
                "/echosos/poc-notfall-logobject",
                json={"sourceUrl": "https://eid.echosos.com/#b=1&f=Eva&g=fGBP&l=Beispiel"},
                headers={**self.headers, "Content-Type": "application/json"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["personal"]["lastName"], "Beispiel")

    def test_poc_post_rejects_mixed_or_missing_criteria(self):
        with patch("main.authorize_echosos"):
            for body in ({}, {"family": "x"}, {"identifier": "a|b", "family": "x"}):
                response = self.client.post(
                    "/echosos/poc-notfall-logobject", json=body,
                    headers={**self.headers, "Content-Type": "application/json"},
                )
                self.assertEqual(response.status_code, 400)


    def test_poc_post_ambiguous_mpi_returns_409(self):
        results = [
            {"goldenId": g, "grade": "possible", "name": "Eva", "identifiers": [], "sources": []}
            for g in ("g1", "g2")
        ]
        with (
            patch("main.authorize_echosos"),
            patch("main.federated_patient_search", return_value=results),
        ):
            response = self.client.post(
                "/echosos/poc-notfall-logobject",
                json={"identifier": "urn:oid:1.2|X1"},
                headers={**self.headers, "Content-Type": "application/json"},
            )
        self.assertEqual(response.status_code, 409)




    def _mock_poc_access(self):
        self.enterContext(patch("main.authorize_echosos"))

    def test_poc_notfall_rejects_unauthorized_requests_before_searching(self):
        with (
            patch("main.authorize_echosos", side_effect=PmlcAuthError(401, "denied")),
            patch("main.federated_patient_search") as patient_search,
        ):
            response = self.client.post(
                "/echosos/poc-notfall-logobject",
                content="https://eid.echosos.com/#b=1&f=Eva&g=fGBP&l=Beispiel",
                headers={"Content-Type": "text/plain"},
            )
        self.assertEqual(response.status_code, 401)
        patient_search.assert_not_called()

    @patch("main.federated_patient_search")
    @patch("main._proxy_echosos_fhir_request", new_callable=AsyncMock)
    def test_poc_notfall_logobject_is_created_from_selected_fhir_patient(
        self, everything, patient_search,
    ):
        self._mock_poc_access()
        patient = {
            "resourceType": "Patient",
            "id": "p1",
            "name": [{"given": ["Eva"], "family": "Beispiel"}],
            "birthDate": "1980-01-02",
            "gender": "female",
        }
        def chart(path, *_args, **_kwargs):
            resources = [
                patient,
                {
                    "resourceType": "Condition",
                    "id": "condition",
                    "subject": {"reference": "Patient/p1"},
                    "code": {"coding": [{"display": "Asthma"}]},
                },
            ]
            return Mock(status_code=200, body=json.dumps({
                "resourceType": "Bundle",
                "type": "searchset",
                "entry": [{"resource": r} for r in resources],
            }).encode())
        everything.side_effect = chart

        with patch("main.requests.post") as post, patch("main.requests.put") as put:
            response = self.client.post(
                "/echosos/poc-notfall-logobject",
                json={"patientId": "p1"},
                headers=self.headers,
            )
        post.assert_not_called()
        put.assert_not_called()

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["personal"]["firstName"], "Eva")
        self.assertEqual(data["personal"]["lastName"], "Beispiel")
        self.assertEqual(data["personal"]["dateOfBirth"], "1980-01-02")
        self.assertEqual(data["personal"]["sex"], "W")
        self.assertEqual(data["medical"]["preExistingConditions"], ["Asthma"])
        patient_search.assert_not_called()
        self.assertEqual([call.args[0] for call in everything.await_args_list],
                         ["Patient/p1/$everything"])

    @patch("main._proxy_echosos_fhir_request", new_callable=AsyncMock)
    def test_poc_notfall_logobject_rejects_invalid_selected_patient_id(self, everything):
        self._mock_poc_access()
        response = self.client.post(
            "/echosos/poc-notfall-logobject",
            json={"patientId": "../Observation/1"},
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 400)
        everything.assert_not_awaited()

    @patch("main._proxy_echosos_fhir_request", new_callable=AsyncMock)
    def test_poc_notfall_logobject_rejects_bundle_without_selected_patient(self, everything):
        self._mock_poc_access()
        everything.side_effect = [
            Mock(status_code=200, body=b'{"resourceType":"Bundle","type":"searchset","entry":[{"resource":{"resourceType":"Patient","id":"someone-else"}}]}'),
        ]

        response = self.client.post(
            "/echosos/poc-notfall-logobject",
            json={"patientId": "p1"},
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 502)
        self.assertIn("nicht vollständig", response.json()["detail"])

    def test_poc_notfall_qr_review_requires_bound_confirmation_and_preserves_scan_data(self):
        path = "/echosos/poc-notfall-logobject"
        url = "https://eid.echosos.com/#b=1&f=Eva&g=fGBP&l=Beispiel"
        headers = {**self.headers, "Content-Type": "text/plain"}
        candidates = {"golden": {"patientId": "golden", "name": "Eva Beispiel"}}
        chart = {"entry": [
            {"resource": {"resourceType": "Patient", "id": "golden", "gender": "female"}},
        ]}
        with (
            patch("main.authorize_echosos", return_value={"iss": "issuer", "sub": "reviewer", "azp": "client"}),
            patch("main.federated_patient_search", return_value=[
                {"goldenId": g, "grade": "possible", "name": "Eva Beispiel",
                 "identifiers": [], "sources": []}
                for g in ("g1", "g2")
            ]),
            patch("services.echosos_review_service._candidates", return_value=candidates),
            patch("main._load_echosos_mdm_chart", return_value=chart) as mdm_lookup,
            patch("main.requests.post") as post,
            patch("main.requests.put") as put,
        ):
            review = self.client.post(path, content=url, headers=headers)
            self.assertEqual(review.status_code, 409)
            self.assertEqual(review.json()["code"], "patient_review_required")
            self.assertEqual(review.json()["candidates"], list(candidates.values()))
            confirmation = {
                **headers,
                "X-EchoSOS-Review-ID": review.json()["reviewId"],
                "X-EchoSOS-Patient-ID": "golden",
                "X-EchoSOS-Identity-Verified": "true",
            }
            unverified = self.client.post(path, content=url, headers={
                **confirmation, "X-EchoSOS-Identity-Verified": "false",
            })
            self.assertEqual(unverified.status_code, 400)
            wrong_scan = self.client.post(path, content=url.replace("Eva", "Anne"), headers=confirmation)
            self.assertEqual(wrong_scan.status_code, 409)
            mdm_lookup.assert_not_awaited()

            confirmed = self.client.post(path, content=url, headers=confirmation)
            self.assertEqual(confirmed.status_code, 200)
            self.assertEqual(confirmed.json()["personal"]["firstName"], "Eva")
            self.assertEqual(confirmed.json()["personal"]["sex"], "W")
            replay = self.client.post(path, content=url, headers=confirmation)
            self.assertEqual(replay.status_code, 409)
            mdm_lookup.assert_awaited_once()
            self.assertEqual(mdm_lookup.await_args.args[0], "golden")
            post.assert_not_called()
            put.assert_not_called()

    @patch("main.federated_patient_search", return_value=[])
    def test_poc_notfall_logobject_endpoint_returns_target_json_without_fhir_match(
        self, _patient_search,
    ):
        self._mock_poc_access()
        url = (
            "https://eid.echosos.com/#b=1&f=Eva&g=fGBP&l=Beispiel"
            "&n1=Max%20Beispiel&p1=%2B41000000000"
        )

        with (
            patch("main.requests.post") as post,
            patch("main.requests.put") as put,
        ):
            response = self.client.post(
                "/echosos/poc-notfall-logobject",
                content=url.encode(),
                headers={**self.headers, "Content-Type": "text/plain"},
            )

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(
            set(data),
            {
                "createdAt",
                "personal",
                "emergencyContacts",
                "medical",
                "implants",
                "provision",
            },
        )
        self.assertEqual(data["personal"]["firstName"], "Eva")
        self.assertEqual(data["emergencyContacts"][0]["lastName"], "Beispiel")
        self.assertIsNone(data["personal"]["sex"])
        post.assert_not_called()
        put.assert_not_called()

    @patch("main._proxy_echosos_fhir_request", new_callable=AsyncMock)
    @patch("main.federated_patient_search")
    def test_poc_notfall_logobject_endpoint_enriches_from_fhir(
        self, patient_search, everything,
    ):
        self._mock_poc_access()
        patient = {
            "resourceType": "Patient",
            "id": "p1",
            "gender": "female",
        }
        patient_search.return_value = [{
            "goldenId": "g1", "grade": "certain", "name": "Eva Beispiel",
            "identifiers": [], "sources": [],
        }]
        self.enterContext(patch("main.find_clinical_by_identity", return_value=patient))
        everything.return_value = Mock(
            status_code=200,
            body=json.dumps({
                "resourceType": "Bundle",
                "type": "searchset",
                "entry": [
                    {"resource": patient},
                    {"resource": {
                        "resourceType": "Condition",
                        "id": "condition",
                        "code": {
                            "coding": [{"code": "195967001", "display": "Asthma"}],
                            "text": "Asthma",
                        },
                    }},
                ],
            }).encode(),
        )
        url = (
            "https://eid.echosos.com/#b=1&f=Eva&g=fGBP&l=Beispiel"
        )

        with (
            patch("main.requests.post") as post,
            patch("main.requests.put") as put,
        ):
            response = self.client.post(
                "/echosos/poc-notfall-logobject",
                content=url.encode(),
                headers={**self.headers, "Content-Type": "text/plain"},
            )

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["personal"]["sex"], "W")
        self.assertEqual(data["medical"]["preExistingConditions"], ["Asthma"])
        everything.assert_awaited_once()
        self.assertEqual(everything.call_args.args[0], "Patient/p1/$everything")
        self.assertEqual(everything.call_args.kwargs["query_params"], [("_count", "500")])
        post.assert_not_called()
        put.assert_not_called()

    def test_preview_decodes_all_fields_without_network_or_fhir_writes(self):
        url = (
            "https://eid.echosos.com/#a=BHKL&b=1&d=BS&f=Max&g=fGBP&l=Beispiel"
            "&m=BG&n1=Kontakt%201&p1=%2B41000000001"
            "&n2=Kontakt%202&p2=%2B41000000002"
            "&n3=Kontakt%203&p3=%2B41000000003&o=0&s=0&r=ACAE"
            "&i=Freitext%20%3Ctest%3E&custom=unbekannt"
        )
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as pkpass:
            pkpass.writestr("pass.json", json.dumps({"barcodes": [{"message": url}]}))
        with (
            patch("main.requests.get") as get,
            patch("main.requests.post") as post,
            patch("main.requests.put") as put,
        ):
            for body, content_type in (
                (url.encode(), "text/plain; charset=utf-8"),
                (archive.getvalue(), "application/vnd.apple.pkpass"),
            ):
                response = self.client.post(
                    "/echosos/preview", content=body,
                    headers={**self.headers, "Content-Type": content_type},
                )
                self.assertEqual(response.status_code, 200)
                data = response.json()
                self.assertEqual(data, parse_echosos_data(url))
                self.assertEqual(len(data["emergency_contacts"]), 3)
                self.assertEqual(len(data["allergy_selections"]), 4)
                self.assertEqual(data["medical_history_selections"], ["Asthma", "Diabetes"])
                self.assertEqual(data["medication_selections"], ["Antihypertensiva", "Antidepressiva"])
                self.assertEqual(data["other_information"], "Freitext <test>")
            get.assert_not_called()
            post.assert_not_called()
            put.assert_not_called()

    def test_preview_rejects_missing_auth_empty_or_invalid_payload(self):
        response = self.client.post("/echosos/preview", content=b"anything")
        self.assertEqual(response.status_code, 401)
        for body in (b"", b"https://example.org/#f=Test", b"not an image"):
            response = self.client.post(
                "/echosos/preview", content=body, headers=self.headers,
            )
            self.assertEqual(response.status_code, 400)

    def setUp(self):
        self.client = TestClient(app)
        self.headers = {"Authorization": "Bearer test-token"}

    @patch("main.requests.post")
    def test_echosos_import_is_disabled_with_410(self, mock_post):
        # Rueckgebaut: kein stabiler EchoSOS-Identifier -> kein klinischer
        # Import (MPI-Konzept). Es darf nichts an BridgeLink gehen.
        response = self.client.post(
            "/echosos/import",
            content=b"https://eid.echosos.com/#f=Test&l=Beispiel&g=fGBP",
            headers={**self.headers, "Content-Type": "text/plain; charset=utf-8"},
        )

        self.assertEqual(response.status_code, 410)
        outcome = response.json()
        self.assertEqual(outcome["resourceType"], "OperationOutcome")
        self.assertIn("MPI", outcome["issue"][0]["diagnostics"])
        mock_post.assert_not_called()

    @patch("main.requests.get")
    def test_proxies_patient_everything_query_with_auth_and_query_parameters(
        self,
        mock_get,
    ):
        upstream = Mock()
        upstream.status_code = 200
        upstream.content = b'{"resourceType":"Bundle","entry":[]}'
        upstream.headers = {"Content-Type": "application/fhir+json"}
        mock_get.return_value = upstream

        response = self.client.get(
            "/echosos/fhir/Patient/123/$everything?_count=500",
            headers={
                **self.headers,
                "Accept": "application/fhir+json, application/json",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, upstream.content)
        self.assertEqual(response.headers["content-type"], "application/fhir+json")
        mock_get.assert_called_once_with(
            f"{FHIR_BASE.rstrip('/')}/Patient/123/$everything",
            params=[("_count", "500")],
            headers={
                "Accept": "application/fhir+json, application/json",
                "Authorization": "Bearer test-token",
            },
            timeout=30,
        )

    @patch("main.requests.get")
    def test_everything_combines_all_pages_without_filtering_resource_types(self, mock_get):
        next_url = f"{FHIR_BASE.rstrip('/')}?_getpages=synthetic&_getpagesoffset=500"
        pages = [
            {
                "resourceType": "Bundle",
                "type": "searchset",
                "entry": [{"resource": {"resourceType": "Patient", "id": "123"}}] + [
                    {"resource": {"resourceType": "Observation", "id": str(index)}}
                    for index in range(499)
                ],
                "link": [{"relation": "next", "url": next_url}],
            },
            {
                "resourceType": "Bundle",
                "type": "searchset",
                "entry": [
                    {"resource": {"resourceType": resource_type, "id": str(index)}}
                    for index, resource_type in enumerate(
                        ["Encounter", "Composition", "CareTeam", "Observation"]
                    )
                ],
            },
        ]
        mock_get.side_effect = [
            Mock(status_code=200, content=json.dumps(page).encode())
            for page in pages
        ]

        response = self.client.get(
            "/echosos/fhir/Patient/123/$everything?_count=500", headers=self.headers,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["entry"]), 504)
        self.assertEqual(response.json()["link"], [])
        self.assertEqual(mock_get.call_count, 2)
        self.assertEqual(mock_get.call_args.args, (next_url,))
        self.assertEqual(mock_get.call_args.kwargs["headers"]["Authorization"], self.headers["Authorization"])
        self.assertFalse(mock_get.call_args.kwargs["allow_redirects"])

    @patch("main.requests.get")
    def test_everything_rejects_unsafe_or_cyclic_pagination(self, mock_get):
        for next_url in (
            "https://example.org/fhir?_getpages=foreign",
            f"{FHIR_BASE.rstrip('/')}/Observation",
            f"{FHIR_BASE.rstrip('/')}?_getpages=cycle",
        ):
            with self.subTest(next_url=next_url):
                page = {
                    "resourceType": "Bundle", "entry": [],
                    "link": [{"relation": "next", "url": next_url}],
                }
                mock_get.reset_mock()
                mock_get.side_effect = None
                mock_get.return_value = Mock(status_code=200, content=json.dumps(page).encode())
                response = self.client.get(
                    "/echosos/fhir/Patient/123/$everything?_count=500", headers=self.headers,
                )
                self.assertEqual(response.status_code, 502)
                self.assertLessEqual(mock_get.call_count, 2)

    @patch("main.requests.get")
    def test_everything_does_not_report_partial_results_as_success(self, mock_get):
        first = {
            "resourceType": "Bundle", "entry": [],
            "link": [{"relation": "next", "url": f"{FHIR_BASE.rstrip('/')}?_getpages=test"}],
        }
        for next_page in (
            Mock(status_code=500, content=b"unavailable"),
            Mock(status_code=200, content=b'{"resourceType":"OperationOutcome"}'),
            Mock(status_code=200, content=b"not JSON"),
            Mock(status_code=302, content=b"redirect"),
            Mock(status_code=200, content=b'{"resourceType":"Bundle","link":["invalid"]}'),
            Mock(status_code=200, content=b'{"resourceType":"Bundle","entry":null}'),
        ):
            with self.subTest(next_page=next_page):
                mock_get.side_effect = [
                    Mock(status_code=200, content=json.dumps(first).encode()), next_page,
                ]
                response = self.client.get(
                    "/echosos/fhir/Patient/123/$everything?_count=500", headers=self.headers,
                )
                self.assertEqual(response.status_code, 502)
                self.assertIn("unvollständig", response.json()["detail"])

    @patch("main.requests.get")
    def test_rejects_requests_without_bearer_token(self, mock_get):
        response = self.client.get("/echosos/fhir/Patient/123/$everything")

        self.assertEqual(response.status_code, 401)
        mock_get.assert_not_called()

    @patch("main.requests.get")
    def test_rejects_non_patient_fhir_paths(self, mock_get):
        response = self.client.get(
            "/echosos/fhir/Observation/123",
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 404)
        mock_get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
