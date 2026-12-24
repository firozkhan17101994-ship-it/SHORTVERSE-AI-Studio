import unittest

from fastapi.testclient import TestClient

from auto_producer_api import app, ProduceRequest, load_project


class ApiContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def test_root_identifies_studio(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["app"], "SHORTVERSE AI Studio")
        self.assertEqual(response.json()["status"], "online")

    def test_health_reports_unimplemented_ai_capabilities_honestly(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        health = response.json()
        self.assertTrue(health["storyboard_api"])
        self.assertTrue(health["manual_storyboard_fallback"])
        self.assertFalse(health["voice_cloning_api"])
        self.assertFalse(health["reference_conditioned_images"])
        self.assertFalse(health["ai_video_api"])

    def test_storyboard_request_rejects_out_of_range_scene_count(self):
        with self.assertRaises(ValueError):
            ProduceRequest(script="A sufficiently long story for validation.", scene_count=3)

    def test_storyboard_request_rejects_too_short_script(self):
        with self.assertRaises(ValueError):
            ProduceRequest(script="Too short", scene_count=4)

    def test_project_loader_rejects_path_like_project_ids(self):
        with self.assertRaises(Exception) as context:
            load_project("../outside")
        self.assertEqual(getattr(context.exception, "status_code", None), 400)


if __name__ == "__main__":
    unittest.main()
