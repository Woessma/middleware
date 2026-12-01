import unittest

from fastapi.testclient import TestClient

from main import app


class OidAssignmentPageTests(unittest.TestCase):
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
