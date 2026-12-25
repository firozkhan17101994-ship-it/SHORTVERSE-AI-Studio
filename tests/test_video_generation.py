import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import auto_producer_api as api


class FakeVideoResponse:
    def __init__(self, content, content_type="video/mp4"):
        self.content = content
        self.headers = {"content-type": content_type}

    def raise_for_status(self):
        return None


class VideoGenerationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_video_out = api.VIDEO_OUT
        api.VIDEO_OUT = Path(self.temp_dir.name)
        self.old_key = api.POLLINATIONS_KEY
        api.POLLINATIONS_KEY = "test-key"

    def tearDown(self):
        api.VIDEO_OUT = self.old_video_out
        api.POLLINATIONS_KEY = self.old_key
        self.temp_dir.cleanup()

    def test_missing_provider_key_has_safe_configuration_diagnostic(self):
        api.POLLINATIONS_KEY = ""
        with self.assertRaises(api.HTTPException) as caught:
            api.free_video_models()
        self.assertEqual(caught.exception.status_code, 503)
        self.assertIn("CONFIG_MISSING", caught.exception.detail)

    def test_invalid_provider_key_has_safe_diagnostic(self):
        class DeniedResponse:
            status_code = 401
            def raise_for_status(self):
                import requests
                raise requests.HTTPError("unauthorized")

        with patch.object(api.requests, "get", return_value=DeniedResponse()):
            with self.assertRaises(api.HTTPException) as caught:
                api.free_video_models()
        self.assertEqual(caught.exception.status_code, 401)
        self.assertIn("KEY_OR_ACCOUNT_DENIED", caught.exception.detail)

    def test_empty_free_catalogue_is_not_replaced_with_paid_models(self):
        class EmptyCatalogueResponse:
            def raise_for_status(self):
                return None
            def json(self):
                return {"models": []}

        with patch.object(api.requests, "get", return_value=EmptyCatalogueResponse()) as provider:
            models = api.free_video_models()
        self.assertEqual(models, [])
        self.assertEqual(provider.call_args.kwargs["params"], {"free": "true"})

    def test_malformed_free_catalogue_payload_returns_safe_diagnostic(self):
        class MalformedCatalogueResponse:
            def raise_for_status(self):
                return None
            def json(self):
                return "unexpected-provider-payload"

        with patch.object(api.requests, "get", return_value=MalformedCatalogueResponse()):
            with self.assertRaises(api.HTTPException) as caught:
                api.free_video_models()
        self.assertEqual(caught.exception.status_code, 502)
        self.assertIn("INVALID_CATALOGUE", caught.exception.detail)

    def test_catalogue_request_is_explicitly_free_only(self):
        class CatalogueResponse:
            def raise_for_status(self):
                return None
            def json(self):
                return {"models": [{"id": "publisher/free-video"}]}

        with patch.object(api.requests, "get", return_value=CatalogueResponse()) as provider:
            models = api.free_video_models()
        self.assertEqual(models[0]["id"], "publisher/free-video")
        self.assertEqual(provider.call_args.kwargs["params"], {"free": "true"})

    def test_free_model_duration_and_ratio_are_checked_before_provider_call(self):
        job_id = "a" * 32
        with patch.object(api, "free_video_models", return_value=[{
            "id": "publisher/free-video",
            "allowed_durations": [4, 6],
            "aspect_ratios": ["9:16"],
        }]), patch.object(api.requests, "get") as provider:
            api.run_ai_video_job(job_id, {
                "model": "publisher/free-video",
                "duration": 8,
                "aspect_ratio": "16:9",
                "prompt": "A cinematic sunrise over mountains",
            })
        provider.assert_not_called()
        state = json.loads((Path(self.temp_dir.name) / job_id / "job.json").read_text())
        self.assertEqual(state["status"], "failed")
        self.assertIn("duration", state["message"].lower())

    def test_direct_mp4_response_is_saved_and_job_completes(self):
        job_id = "b" * 32
        mp4 = b"\x00\x00\x00\x18ftypisom" + b"0" * 4096
        with patch.object(api, "free_video_models", return_value=[{
            "id": "publisher/free-video",
            "allowed_durations": [4],
            "aspect_ratios": ["9:16", "16:9"],
        }]), patch.object(api.requests, "get", return_value=FakeVideoResponse(mp4)) as provider:
            api.run_ai_video_job(job_id, {
                "model": "publisher/free-video",
                "duration": 4,
                "aspect_ratio": "9:16",
                "prompt": "A cinematic sunrise over mountains",
            })
        self.assertEqual(provider.call_count, 1)
        target = Path(self.temp_dir.name) / job_id / "generated.mp4"
        self.assertEqual(target.read_bytes(), mp4)
        state = json.loads((Path(self.temp_dir.name) / job_id / "job.json").read_text())
        self.assertEqual(state["status"], "completed")
        self.assertEqual(state["size_bytes"], len(mp4))



    def test_async_provider_job_is_polled_and_mp4_result_is_saved(self):
        job_id = "h" * 32
        mp4 = bytes([0, 0, 0, 24]) + b"ftypisom" + b"async-video" * 400
        provider_job_id = "provider-job_123"

        class AsyncSubmitResponse(FakeVideoResponse):
            status_code = 202
            def __init__(self):
                super().__init__(json.dumps({"id": provider_job_id, "status": "pending"}).encode(), "application/json")

        class JobStatusResponse:
            def __init__(self):
                self.poll_count = 0
            def raise_for_status(self):
                return None
            def json(self):
                self.poll_count += 1
                return {"id": provider_job_id, "status": "pending" if self.poll_count == 1 else "succeeded"}

        result_response = FakeVideoResponse(mp4)
        status_response = JobStatusResponse()
        def provider_get(url, **kwargs):
            if url.endswith("/video/A%20cinematic%20sunrise%20over%20mountains"):
                return AsyncSubmitResponse()
            if url.endswith("/v1/jobs/" + provider_job_id):
                return status_response
            if url.endswith("/v1/jobs/" + provider_job_id + "/result"):
                return result_response
            raise AssertionError("Unexpected provider URL: " + url)

        with patch.object(api, "free_video_models", return_value=[{
            "id": "publisher/free-video", "allowed_durations": [4],
            "aspect_ratios": ["9:16"],
        }]), patch.object(api.requests, "get", side_effect=provider_get) as provider, patch.object(api.time, "sleep") as sleeper:
            api.run_ai_video_job(job_id, {
                "model": "publisher/free-video", "duration": 4,
                "aspect_ratio": "9:16", "prompt": "A cinematic sunrise over mountains",
            })

        target = Path(self.temp_dir.name) / job_id / "generated.mp4"
        state = json.loads((Path(self.temp_dir.name) / job_id / "job.json").read_text())
        self.assertEqual(target.read_bytes(), mp4)
        self.assertEqual(state["status"], "completed")
        submit_call = provider.call_args_list[0]
        self.assertEqual(submit_call.kwargs["headers"]["Prefer"], "respond-async")
        self.assertEqual(provider.call_count, 4)
        sleeper.assert_called_once_with(5)

    def test_json_base64_mp4_response_is_saved_and_job_completes(self):
        job_id = "c" * 32
        import base64

        mp4 = bytes([0, 0, 0, 24]) + b"ftypisom" + b"1" * 4096

        class JsonVideoResponse(FakeVideoResponse):
            def __init__(self, body):
                super().__init__(json.dumps(body).encode(), "application/json")
                self.body = body

            def json(self):
                return self.body

        response = JsonVideoResponse({"data": [{"b64_json": base64.b64encode(mp4).decode()}]})
        with patch.object(api, "free_video_models", return_value=[{
            "id": "publisher/free-video",
            "allowed_durations": [4],
            "aspect_ratios": ["9:16"],
        }]), patch.object(api.requests, "get", return_value=response) as provider:
            api.run_ai_video_job(job_id, {
                "model": "publisher/free-video", "duration": 4,
                "aspect_ratio": "9:16", "prompt": "A cinematic sunrise over mountains",
            })

        target = Path(self.temp_dir.name) / job_id / "generated.mp4"
        state = json.loads((Path(self.temp_dir.name) / job_id / "job.json").read_text())
        self.assertEqual(provider.call_count, 1)
        self.assertEqual(target.read_bytes(), mp4)
        self.assertEqual(state["status"], "completed")

    def test_invalid_provider_payload_never_creates_downloadable_mp4(self):
        job_id = "d" * 32
        with patch.object(api, "free_video_models", return_value=[{
            "id": "publisher/free-video",
            "allowed_durations": [4],
            "aspect_ratios": ["9:16"],
        }]), patch.object(api.requests, "get", return_value=FakeVideoResponse(b"not-an-mp4" * 500)):
            api.run_ai_video_job(job_id, {
                "model": "publisher/free-video", "duration": 4,
                "aspect_ratio": "9:16", "prompt": "A cinematic sunrise over mountains",
            })

        target = Path(self.temp_dir.name) / job_id / "generated.mp4"
        state = json.loads((Path(self.temp_dir.name) / job_id / "job.json").read_text())
        self.assertFalse(target.exists())
        self.assertEqual(state["status"], "failed")


    def test_request_schema_accepts_provider_supported_clips_over_ten_seconds(self):
        request = api.VideoGenerationRequest(
            prompt="A cinematic sunrise over mountains",
            model="publisher/free-video",
            duration=15,
            aspect_ratio="16:9",
        )
        self.assertEqual(request.duration, 15)

    def test_provider_video_response_limit_matches_documented_20_mb_cap(self):
        self.assertEqual(api.MAX_VIDEO_BYTES, 20 * 1024 * 1024)

    def test_declared_content_length_over_limit_is_rejected_before_streaming(self):
        class LargeDeclaredResponse:
            headers = {"content-length": "17"}
            stream_started = False

            def iter_content(self, chunk_size):
                self.stream_started = True
                yield b"x"

        response = LargeDeclaredResponse()
        with self.assertRaisesRegex(RuntimeError, "configured provider response limit"):
            api.read_video_response_limited(response, limit=16)
        self.assertFalse(response.stream_started)

    def test_streaming_video_response_stops_at_configured_limit(self):
        class ChunkedResponse:
            headers = {}

            def iter_content(self, chunk_size):
                yield b"12345678"
                yield b"abcdefgh"
                yield b"overflow"

        with self.assertRaisesRegex(RuntimeError, "configured provider response limit"):
            api.read_video_response_limited(ChunkedResponse(), limit=16)

    def test_oversized_provider_video_is_rejected_without_buffering_large_response(self):
        job_id = "g" * 32
        with patch.object(api, "free_video_models", return_value=[{
            "id": "publisher/free-video", "allowed_durations": [4],
            "aspect_ratios": ["9:16"],
        }]), patch.object(api.requests, "get", return_value=FakeVideoResponse(b"unused")), patch.object(
            api, "read_video_response_limited",
            side_effect=RuntimeError("Generated video exceeds the configured provider response limit.")
        ):
            api.run_ai_video_job(job_id, {
                "model": "publisher/free-video", "duration": 4,
                "aspect_ratio": "9:16", "prompt": "A cinematic sunrise over mountains",
            })
        target = Path(self.temp_dir.name) / job_id / "generated.mp4"
        state = json.loads((Path(self.temp_dir.name) / job_id / "job.json").read_text())
        self.assertFalse(target.exists())
        self.assertEqual(state["status"], "failed")
        self.assertIn("configured provider response limit", state["message"])


    def test_image_to_video_passes_start_frame_url_to_provider(self):
        job_id = "e" * 32
        mp4 = bytes([0, 0, 0, 24]) + b"ftypisom" + b"2" * 4096
        image_url = "https://studio.example/api/video/input/" + ("f" * 32)
        with patch.object(api, "free_video_models", return_value=[{
            "id": "publisher/free-video", "allowed_durations": [4],
            "aspect_ratios": ["9:16"],
            "video_capabilities": {"start_frame": True},
        }]), patch.object(api.requests, "get", return_value=FakeVideoResponse(mp4)) as provider:
            api.run_ai_video_job(job_id, {
                "model": "publisher/free-video", "duration": 4,
                "aspect_ratio": "9:16", "prompt": "Animate this still with gentle camera motion",
                "image_url": image_url,
            })
        self.assertEqual(provider.call_count, 1)
        self.assertEqual(provider.call_args.kwargs["params"]["image"], image_url)
        state = json.loads((Path(self.temp_dir.name) / job_id / "job.json").read_text())
        self.assertEqual(state["status"], "completed")


    def test_image_to_video_rejects_model_without_start_frame_capability(self):
        job_id = "f" * 32
        with patch.object(api, "free_video_models", return_value=[{
            "id": "publisher/text-only-video", "allowed_durations": [4],
            "aspect_ratios": ["9:16"],
        }]), patch.object(api.requests, "get") as provider:
            api.run_ai_video_job(job_id, {
                "model": "publisher/text-only-video", "duration": 4,
                "aspect_ratio": "9:16", "prompt": "Animate this still with gentle camera motion",
                "image_url": "https://studio.example/api/video/input/" + ("a" * 32),
            })
        provider.assert_not_called()
        state = json.loads((Path(self.temp_dir.name) / job_id / "job.json").read_text())
        self.assertEqual(state["status"], "failed")
        self.assertIn("image-to-video", state["message"].lower())


    def test_provider_media_url_requires_public_https(self):
        self.assertEqual(
            api.validate_provider_media_url("https://cdn.example.com/video.mp4"),
            "https://cdn.example.com/video.mp4",
        )
        for url in (
            "http://cdn.example.com/video.mp4",
            "https://localhost/video.mp4",
            "https://127.0.0.1/video.mp4",
            "https://192.168.1.10/video.mp4",
            "file:///tmp/video.mp4",
        ):
            with self.subTest(url=url):
                with self.assertRaisesRegex(RuntimeError, "unsafe or invalid"):
                    api.validate_provider_media_url(url)

    def test_provider_async_failure_is_reported_without_mp4(self):
        job_id = "i" * 32

        class AsyncSubmitResponse(FakeVideoResponse):
            status_code = 202
            def __init__(self):
                super().__init__(json.dumps({"id": "failed-job"}).encode(), "application/json")

        class FailedJobResponse:
            def raise_for_status(self):
                return None
            def json(self):
                return {"status": "failed", "error": "Provider rejected generation"}

        def provider_get(url, **kwargs):
            if "/video/" in url:
                return AsyncSubmitResponse()
            if url.endswith("/v1/jobs/failed-job"):
                return FailedJobResponse()
            raise AssertionError("Unexpected provider URL: " + url)

        with patch.object(api, "free_video_models", return_value=[{
            "id": "publisher/free-video", "allowed_durations": [4],
            "aspect_ratios": ["9:16"],
        }]), patch.object(api.requests, "get", side_effect=provider_get):
            api.run_ai_video_job(job_id, {
                "model": "publisher/free-video", "duration": 4,
                "aspect_ratio": "9:16", "prompt": "A cinematic sunrise over mountains",
            })

        target = Path(self.temp_dir.name) / job_id / "generated.mp4"
        state = json.loads((Path(self.temp_dir.name) / job_id / "job.json").read_text())
        self.assertFalse(target.exists())
        self.assertEqual(state["status"], "failed")
        self.assertIn("Provider rejected generation", state["message"])

    def test_base64_json_video_is_also_limited_to_provider_cap(self):
        import base64
        original_limit = api.MAX_VIDEO_BYTES
        api.MAX_VIDEO_BYTES = 16
        try:
            job_id = "j" * 32
            oversized = bytes([0, 0, 0, 24]) + b"ftypisom" + b"x" * 32
            body = {"data": [{"b64_json": base64.b64encode(oversized).decode()}]}

            class JsonVideoResponse(FakeVideoResponse):
                def __init__(self):
                    super().__init__(json.dumps(body).encode(), "application/json")

            with patch.object(api, "free_video_models", return_value=[{
                "id": "publisher/free-video", "allowed_durations": [4],
                "aspect_ratios": ["9:16"],
            }]), patch.object(api.requests, "get", return_value=JsonVideoResponse()):
                api.run_ai_video_job(job_id, {
                    "model": "publisher/free-video", "duration": 4,
                    "aspect_ratio": "9:16", "prompt": "A cinematic sunrise over mountains",
                })

            target = Path(self.temp_dir.name) / job_id / "generated.mp4"
            state = json.loads((Path(self.temp_dir.name) / job_id / "job.json").read_text())
            self.assertFalse(target.exists())
            self.assertEqual(state["status"], "failed")
            self.assertIn("configured provider response limit", state["message"])
        finally:
            api.MAX_VIDEO_BYTES = original_limit

if __name__ == "__main__":
    unittest.main()
