"""Tests für Epic Backend-OAuth2 (JWT-Client-Assertion)."""

import os
import tempfile
import unittest
from unittest import mock

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from services import epic_oauth_service
from services.epic_oauth_service import (
    CLIENT_ASSERTION_TYPE,
    EpicOAuthError,
    epic_access_token,
    epic_oauth_configured,
    reset_token_cache,
)


def _response(status=200, body=None):
    response = mock.Mock()
    response.status_code = status
    response.json.return_value = body if body is not None else {}
    return response


class EpicOAuthTests(unittest.TestCase):
    def setUp(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.public_pem = key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        handle = tempfile.NamedTemporaryFile(suffix=".pem", delete=False)
        handle.write(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        handle.close()
        self.key_path = handle.name
        self.env = mock.patch.dict(
            os.environ,
            {
                "EPIC_FHIR_CLIENT_ID": "client-123",
                "EPIC_PRIVATE_KEY_PATH": self.key_path,
                "EPIC_FHIR_TOKEN_URL": "https://epic.example/oauth2/token",
                "EPIC_JWKS_KID": "epic-key-1",
            },
        )
        self.env.start()
        reset_token_cache()

    def tearDown(self):
        self.env.stop()
        reset_token_cache()
        os.unlink(self.key_path)

    def test_unconfigured_raises(self):
        with mock.patch.dict(os.environ, {"EPIC_FHIR_CLIENT_ID": ""}):
            self.assertFalse(epic_oauth_configured())
            with self.assertRaises(EpicOAuthError):
                epic_access_token()

    def test_token_request_sends_signed_assertion(self):
        with mock.patch.object(
            epic_oauth_service.requests, "post",
            return_value=_response(body={"access_token": "tok-1", "expires_in": 3600}),
        ) as post:
            self.assertEqual(epic_access_token(), "tok-1")

        (url,), kwargs = post.call_args
        self.assertEqual(url, "https://epic.example/oauth2/token")
        data = kwargs["data"]
        self.assertEqual(data["grant_type"], "client_credentials")
        self.assertEqual(data["client_assertion_type"], CLIENT_ASSERTION_TYPE)

        claims = jwt.decode(
            data["client_assertion"], self.public_pem, algorithms=["RS256"],
            audience="https://epic.example/oauth2/token",
        )
        self.assertEqual(claims["iss"], "client-123")
        self.assertEqual(claims["sub"], "client-123")
        self.assertTrue(claims["jti"])
        self.assertEqual(claims["exp"] - claims["iat"], 300)
        header = jwt.get_unverified_header(data["client_assertion"])
        self.assertEqual(header["kid"], "epic-key-1")
        self.assertEqual(header["alg"], "RS256")

    def test_token_is_cached_until_expiry(self):
        with mock.patch.object(
            epic_oauth_service.requests, "post",
            return_value=_response(body={"access_token": "tok-1", "expires_in": 3600}),
        ) as post:
            epic_access_token()
            epic_access_token()
            self.assertEqual(post.call_count, 1)

        # Ablauf simulieren: naechster Aufruf holt ein frisches Token.
        epic_oauth_service._cache["expires_at"] = 0.0
        with mock.patch.object(
            epic_oauth_service.requests, "post",
            return_value=_response(body={"access_token": "tok-2", "expires_in": 3600}),
        ):
            self.assertEqual(epic_access_token(), "tok-2")

    def test_error_response_raises(self):
        with mock.patch.object(
            epic_oauth_service.requests, "post",
            return_value=_response(status=400, body={"error": "invalid_client"}),
        ):
            with self.assertRaises(EpicOAuthError) as ctx:
                epic_access_token()
        self.assertIn("invalid_client", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
