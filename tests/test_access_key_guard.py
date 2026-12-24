import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from auto_producer_api import app


class AccessKeyGuardTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_project_api_rejects_requests_without_configured_key(self):
        with patch("auto_producer_api.ACCESS_KEY", "test-secret"):
            response = self.client.get("/api/projects")
        self.assertEqual(response.status_code, 401)
        self.assertIn("access key", response.json()["detail"].lower())

    def test_project_api_accepts_valid_configured_key(self):
        with patch("auto_producer_api.ACCESS_KEY", "test-secret"):
            response = self.client.get(
                "/api/projects",
                headers={"x-shortverse-key": "test-secret"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("projects", response.json())

    def test_health_endpoint_remains_public_when_key_is_configured(self):
        with patch("auto_producer_api.ACCESS_KEY", "test-secret"):
            response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["access_key_required"])

    def test_root_endpoint_remains_public_when_key_is_configured(self):
        with patch("auto_producer_api.ACCESS_KEY", "test-secret"):
            response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["app"], "SHORTVERSE AI Studio")


if __name__ == "__main__":
    unittest.main()
