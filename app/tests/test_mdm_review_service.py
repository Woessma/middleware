import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from main import app
from services.mdm_review_service import (
    backfill_mdm_from_clinical,
    list_possible_matches,
    update_possible_match,
)
from services.pmlc_auth_service import PmlcAuthError


def possible_link(source_ref, golden_ref):
    return {
        "name": "link",
        "part": [
            {"name": "sourceResourceId", "valueString": source_ref},
            {"name": "goldenResourceId", "valueString": golden_ref},
            {"name": "matchResult", "valueString": "POSSIBLE_MATCH"},
        ],
    }


class MdmReviewServiceTests(unittest.TestCase):
    @patch("services.mdm_review_service.MDM_BASE", "http://mpi-server:8080/fhir")
    @patch("services.mdm_review_service.requests.get")
    def test_lists_possible_links_with_demographics_of_both_sides(self, get):
        links_response = Mock(status_code=200)
        links_response.json.return_value = {
            "resourceType": "Parameters",
            "parameter": [possible_link("Patient/source-1", "Patient/golden-1")],
        }
        golden = Mock(status_code=200)
        golden.json.return_value = {
            "resourceType": "Patient", "id": "golden-1",
            "name": [{"family": "Muster"}], "birthDate": "1980-05-14",
            "photo": [{"data": "x"}],
        }
        source = Mock(status_code=200)
        source.json.return_value = {
            "resourceType": "Patient", "id": "source-1",
            "identifier": [{"system": "urn:a", "value": "1"}],
        }
        get.side_effect = [links_response, golden, source]

        pairs = list_possible_matches("Patient")

        self.assertEqual(
            get.call_args_list[0].args[0],
            "http://mpi-server:8080/fhir/$mdm-query-links",
        )
        self.assertEqual(
            get.call_args_list[0].kwargs["params"]["matchResult"], "POSSIBLE_MATCH",
        )
        self.assertEqual(pairs, [{
            "goldenResourceId": "Patient/golden-1",
            "sourceResourceId": "Patient/source-1",
            "golden": {
                "id": "golden-1", "name": [{"family": "Muster"}],
                "birthDate": "1980-05-14",
            },
            "source": {
                "id": "source-1",
                "identifier": [{"system": "urn:a", "value": "1"}],
            },
        }])

    def test_list_rejects_non_mdm_resource_types(self):
        with self.assertRaises(ValueError):
            list_possible_matches("Observation")

    @patch("services.mdm_review_service.MDM_BASE", "http://mpi-server:8080/fhir")
    @patch("services.mdm_review_service.requests.post")
    def test_decision_posts_mdm_update_link(self, post):
        outcome = update_possible_match("Patient/golden-1", "Patient/source-1", "NO_MATCH")

        self.assertEqual(
            post.call_args.args[0],
            "http://mpi-server:8080/fhir/$mdm-update-link",
        )
        self.assertEqual(post.call_args.kwargs["json"]["parameter"], [
            {"name": "goldenResourceId", "valueString": "Patient/golden-1"},
            {"name": "resourceId", "valueString": "Patient/source-1"},
            {"name": "matchResult", "valueString": "NO_MATCH"},
        ])
        self.assertEqual(outcome["matchResult"], "NO_MATCH")

    @patch("services.mdm_review_service.requests.post")
    def test_decision_validates_inputs_before_any_request(self, post):
        for golden, source, result in (
            ("Patient/golden-1", "Patient/source-1", "POSSIBLE_MATCH"),
            ("Patient/golden-1", "Observation/1", "MATCH"),
            ("Patient/../x", "Patient/source-1", "MATCH"),
            ("Organization/golden-1", "Patient/source-1", "MATCH"),
            (None, "Patient/source-1", "MATCH"),
        ):
            with self.assertRaises(ValueError):
                update_possible_match(golden, source, result)
        post.assert_not_called()

    @patch("services.mdm_review_service.feed_mdm_demographics")
    @patch("services.mdm_review_service.requests.get")
    def test_backfill_pages_through_clinical_resources_and_counts(self, get, feed):
        page1 = Mock(status_code=200)
        page1.json.return_value = {
            "resourceType": "Bundle",
            "entry": [
                {"resource": {"resourceType": "Patient", "id": "1", "identifier": [{}]}},
                {"resource": {"resourceType": "Patient", "id": "2"}},
            ],
            "link": [{"relation": "next", "url": "http://clinical/page2"}],
        }
        page2 = Mock(status_code=200)
        page2.json.return_value = {
            "resourceType": "Bundle",
            "entry": [{"resource": {"resourceType": "Patient", "id": "3"}}],
        }
        get.side_effect = [page1, page2]
        feed.side_effect = ["mpi-1", None, "mpi-3"]

        summary = backfill_mdm_from_clinical(resource_types=("Patient",))

        self.assertEqual(summary, {
            "Patient": {"fed": 2, "skippedWithoutIdentifier": 1},
        })
        self.assertEqual(get.call_args_list[1].args[0], "http://clinical/page2")


class MdmReviewEndpointTests(unittest.TestCase):
    def test_endpoints_reject_unauthorized_requests_without_mpi_calls(self):
        with (
            patch("main.authorize_mdm_review", side_effect=PmlcAuthError(401, "denied")),
            patch("main.list_possible_matches") as lister,
            patch("main.update_possible_match") as decider,
            patch("main.backfill_mdm_from_clinical") as backfill,
        ):
            client = TestClient(app)
            self.assertEqual(client.get("/mdm/review/links").status_code, 401)
            self.assertEqual(client.post("/mdm/review/links", json={}).status_code, 401)
            self.assertEqual(client.post("/mdm/review/backfill").status_code, 401)
        lister.assert_not_called()
        decider.assert_not_called()
        backfill.assert_not_called()

    def test_decision_endpoint_passes_payload_and_logs_actor(self):
        with (
            patch("main.authorize_mdm_review", return_value={"sub": "reviewer"}),
            patch("main.update_possible_match", return_value={
                "goldenResourceId": "Patient/g", "sourceResourceId": "Patient/s",
                "matchResult": "MATCH",
            }) as decider,
        ):
            response = TestClient(app).post(
                "/mdm/review/links",
                json={
                    "goldenResourceId": "Patient/g",
                    "sourceResourceId": "Patient/s",
                    "matchResult": "MATCH",
                },
                headers={"Authorization": "Bearer synthetic"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["matchResult"], "MATCH")
        decider.assert_called_once_with("Patient/g", "Patient/s", "MATCH")

    def test_review_page_is_served_with_keycloak_auth(self):
        response = TestClient(app).get("/mdm-review.html")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response.headers["content-type"])
        self.assertIn("keycloak-auth.js", response.text)
        self.assertIn("POSSIBLE_MATCH", response.text)


if __name__ == "__main__":
    unittest.main()
