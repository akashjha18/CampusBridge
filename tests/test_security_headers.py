"""Unit tests verifying additive browser security headers."""

import os
import unittest
from unittest.mock import patch


class SecurityHeadersTests(unittest.TestCase):
    def test_default_security_headers_are_attached(self):
        with patch.dict(os.environ, {"SECRET_KEY": "unit-test-only-key"}):
            import app as campus_app

        client = campus_app.app.test_client()
        response = client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(response.headers.get("X-Frame-Options"), "SAMEORIGIN")
        self.assertEqual(
            response.headers.get("Referrer-Policy"),
            "strict-origin-when-cross-origin",
        )
        self.assertEqual(
            response.headers.get("Permissions-Policy"),
            "geolocation=(), microphone=(), camera=()",
        )
