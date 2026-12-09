import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from main import app


class OidAssignmentPageTests(unittest.TestCase):
    def test_existing_html_routes_serve_pages_from_html_directory(self):
        pages = {
            "/admin": "admin_dashboard.html",
            "/test-client.html": "test-client.html",
            "/echosos-fhir-test.html": "echosos-fhir-test.html",
            "/echosos-poc-notfall-test.html": "echosos-poc-notfall-test.html",
            "/qr-reader.html": "erezept-emediplan-reader.html",
            "/erezept-reader.html": "erezept-emediplan-reader.html",
            "/erezept-emediplan-reader.html": "erezept-emediplan-reader.html",
            "/fhir-query-client.html": "fhir-query-client.html",
            "/oid-assignment.html": "oid-assignment.html",
            "/fhir-patient-duplicate-test.html": "fhir-patient-duplicate-test.html",
            "/epic-spital-emediplan-cda.html": "epic-spital-emediplan-cda.html",
            "/card-analysis-test.html": "card-analysis-test.html",
            "/mdm-review.html": "mdm-review.html",
            "/mdm-patient-search.html": "mdm-patient-search.html",
        }
        client = TestClient(app)
        html_dir = Path(__file__).resolve().parents[1] / "HTML"
        for route, filename in pages.items():
            with self.subTest(route=route):
                response = client.get(route)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.text, (html_dir / filename).read_text(encoding="utf-8"))
                self.assertTrue(response.headers["content-type"].startswith("text/html"))

    def test_assignment_page_is_served(self):
        response = TestClient(app).get("/oid-assignment.html")

        self.assertEqual(response.status_code, 200)
        self.assertIn("FHIR-Identifier-Systeme zuordnen", response.text)
        self.assertIn("nicht an die Middleware gesendet", response.text)
        self.assertIn("keycloak-auth.js", response.text)
        self.assertIn("keycloakLoginBtn", response.text)
        self.assertIn("create-system", response.text)

    def test_keycloak_pkce_helper_is_served_same_origin(self):
        response = TestClient(app).get("/keycloak-auth.js")

        self.assertEqual(response.status_code, 200)
        self.assertIn("keycloakAuthHeaders", response.text)
