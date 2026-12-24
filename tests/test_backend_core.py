import unittest
import subprocess
import struct
from types import SimpleNamespace

from auto_producer_api import ProduceRequest, TimelineClip, apply_character_bible, apply_character_profiles, character_details_for_scene, get_character_anchor, read_upload_limited, split_script, visual_prompt


class StoryboardCoreTests(unittest.TestCase):
    def test_split_script_preserves_all_story_text(self):
        story = "A man enters. He finds a letter. The king reads it. The city changes."
        scenes = split_script(story, 2)
        self.assertEqual(len(scenes), 2)
        self.assertEqual(" ".join(scenes), story)

    def test_split_script_handles_newline_separated_story(self):
        scenes = split_script("Opening scene\nSecond scene\nFinal scene", 3)
        self.assertEqual(scenes, ["Opening scene", "Second scene", "Final scene"])

    def test_split_script_empty_input_returns_no_scenes(self):
        self.assertEqual(split_script("  \n  ", 6), [])

    def test_character_bible_is_preserved_as_anchor(self):
        anchor = get_character_anchor("A story about Zaid.", "Zaid, 28, short black hair")
        self.assertIn("Zaid, 28, short black hair", anchor)
        self.assertIn("consistently", anchor)

    def test_character_anchor_falls_back_to_recurring_name(self):
        anchor = get_character_anchor("Zaid meets Amina. Zaid returns.")
        self.assertIn("Zaid", anchor)

    def test_scene_character_selection_includes_only_named_character(self):
        bible = "Zaid: navy coat, short black hair\\nAmina: red scarf, long dark hair"
        selected = character_details_for_scene(bible, "Zaid enters the palace.")
        self.assertEqual(selected, "Zaid: navy coat, short black hair")

    def test_scene_character_selection_includes_multiple_named_characters(self):
        bible = "Zaid: navy coat\\nAmina: red scarf\\nKing: gold crown"
        selected = character_details_for_scene(bible, "Amina meets Zaid.")
        self.assertEqual(selected, "Zaid: navy coat\nAmina: red scarf")

    def test_scene_character_selection_falls_back_when_no_name_matches(self):
        bible = "Zaid: navy coat\nAmina: red scarf"
        self.assertEqual(character_details_for_scene(bible, "The palace is empty."), bible)

    def test_scene_character_matching_is_case_insensitive_and_not_substring_based(self):
        bible = "Ann: blue dress\nAnna: green dress"
        self.assertEqual(character_details_for_scene(bible, "ANNA walks in."), "Anna: green dress")

    def test_unstructured_character_bible_is_preserved(self):
        bible = "An elderly man with a grey beard and a brown shawl."
        self.assertEqual(character_details_for_scene(bible, "A city street."), bible)

    def test_structured_profiles_only_add_matching_scene_characters(self):
        profiles = [
            {"name": "Zaid", "age": "28", "appearance": "short black hair", "clothing": "navy coat", "role": "traveller"},
            {"name": "Amina", "age": "25", "appearance": "long dark hair", "clothing": "red scarf", "role": "healer"},
        ]
        prompt = apply_character_profiles("A cinematic scene.", profiles, "Zaid enters the palace.")
        self.assertIn("Zaid", prompt)
        self.assertIn("navy coat", prompt)
        self.assertNotIn("Amina", prompt)

    def test_structured_profiles_do_not_match_substrings(self):
        profiles = [{"name": "Ann", "age": "30", "appearance": "blue dress"}]
        self.assertEqual(apply_character_profiles("Base prompt.", profiles, "Anna enters."), "Base prompt.")


    def test_visual_prompt_uses_requested_aspect_ratio(self):
        vertical = visual_prompt("A man enters a palace.", 1, 4, "9:16", "same character")
        wide = visual_prompt("A man enters a palace.", 1, 4, "16:9", "same character")
        self.assertIn("vertical portrait 9:16", vertical)
        self.assertIn("wide cinematic 16:9", wide)
        self.assertNotEqual(vertical, wide)

    def test_storyboard_request_rejects_unsupported_scene_count(self):
        with self.assertRaises(ValueError):
            ProduceRequest(script="A sufficiently long story for validation.", scene_count=3)


if __name__ == "__main__":
    unittest.main()


import json
import re
import tempfile
import zipfile
import io
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
import auto_producer_api
from PIL import Image


class ProjectLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.out = Path(self.temp.name)
        self.job_id = "a" * 32
        folder = self.out / self.job_id
        folder.mkdir()
        data = {
            "job_id": self.job_id,
            "project_name": "Test Project",
            "language": "Hindi",
            "aspect_ratio": "9:16",
            "script": "Test story",
            "scenes": [
                {"id": 1, "story_text": "First scene", "visual_prompt": "First visual prompt", "duration": 5},
                {"id": 2, "story_text": "Second scene", "visual_prompt": "Second visual prompt", "duration": 6},
            ],
        }
        (folder / "storyboard.json").write_text(json.dumps(data), encoding="utf-8")
        self.patch_out = patch.object(auto_producer_api, "OUT", self.out)
        self.patch_out.start()
        self.client = TestClient(auto_producer_api.app)

    def tearDown(self):
        self.patch_out.stop()
        self.temp.cleanup()

    def test_project_thumbnail_upload_and_download_round_trip(self):
        from io import BytesIO
        from PIL import Image
        buffer = BytesIO()
        Image.new("RGB", (1280, 720), "navy").save(buffer, format="PNG")
        uploaded = self.client.post(
            f"/api/projects/{self.job_id}/thumbnail",
            files={"thumbnail": ("thumbnail.png", buffer.getvalue(), "image/png")},
        )
        self.assertEqual(uploaded.status_code, 200, uploaded.text)
        self.assertTrue((self.out / self.job_id / "thumbnail.png").is_file())
        downloaded = self.client.get(f"/api/projects/{self.job_id}/thumbnail")
        self.assertEqual(downloaded.status_code, 200)
        self.assertEqual(downloaded.headers["content-type"], "image/png")
        with Image.open(BytesIO(downloaded.content)) as image:
            self.assertEqual(image.size, (1280, 720))

    def test_project_thumbnail_rejects_wrong_dimensions_and_non_png(self):
        from io import BytesIO
        from PIL import Image
        wrong_size = BytesIO()
        Image.new("RGB", (640, 480), "navy").save(wrong_size, format="PNG")
        response = self.client.post(
            f"/api/projects/{self.job_id}/thumbnail",
            files={"thumbnail": ("thumbnail.png", wrong_size.getvalue(), "image/png")},
        )
        self.assertEqual(response.status_code, 400)
        wrong_format = BytesIO()
        Image.new("RGB", (1280, 720), "navy").save(wrong_format, format="JPEG")
        response = self.client.post(
            f"/api/projects/{self.job_id}/thumbnail",
            files={"thumbnail": ("thumbnail.png", wrong_format.getvalue(), "image/png")},
        )
        self.assertEqual(response.status_code, 400)

    def test_mp4_download_serves_file_from_valid_project(self):
        video = self.out / self.job_id / "shortverse.mp4"
        video.write_bytes(b"mock mp4 bytes")
        response = self.client.get(f"/download/{self.job_id}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"mock mp4 bytes")
        self.assertEqual(response.headers["content-type"], "video/mp4")

    def test_mp4_download_rejects_invalid_project_id(self):
        response = self.client.get("/download/not-a-valid-project-id")
        self.assertEqual(response.status_code, 400)

    def test_pwa_app_route_serves_installable_shell_and_assets(self):
        if not auto_producer_api.STUDIO_ASSETS.is_dir():
            self.skipTest("PWA assets are not present in this checkout")
        app_page = self.client.get("/app/")
        self.assertEqual(app_page.status_code, 200)
        self.assertIn('rel="manifest"', app_page.text)
        manifest = self.client.get("/app/manifest.webmanifest")
        self.assertEqual(manifest.status_code, 200)
        self.assertEqual(manifest.json()["display"], "standalone")
        worker = self.client.get("/app/sw.js")
        self.assertEqual(worker.status_code, 200)
        self.assertIn("shortverse-shell-v2", worker.text)
        icon = self.client.get("/app/icon.svg")
        self.assertEqual(icon.status_code, 200)

    def test_character_bible_can_be_updated_and_persists(self):
        response = self.client.patch(
            f"/api/projects/{self.job_id}/character-bible",
            json={"character_description": "  Zaid: 28, navy coat, short black hair.  "},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["character_description"], "Zaid: 28, navy coat, short black hair.")
        loaded = self.client.get(f"/api/projects/{self.job_id}")
        self.assertEqual(loaded.json()["character_description"], "Zaid: 28, navy coat, short black hair.")

    def test_character_bible_rejects_more_than_2000_characters(self):
        response = self.client.patch(
            f"/api/projects/{self.job_id}/character-bible",
            json={"character_description": "x" * 2001},
        )
        self.assertEqual(response.status_code, 422)

    def test_project_read_and_rename(self):
        response = self.client.get(f"/api/projects/{self.job_id}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["project_name"], "Test Project")
        renamed = self.client.patch(f"/api/projects/{self.job_id}/name", json={"name": "  New   Name "})
        self.assertEqual(renamed.status_code, 200)
        self.assertEqual(renamed.json()["project_name"], "New Name")

    def test_scene_order_and_timeline_validation(self):
        reordered = self.client.patch(f"/api/projects/{self.job_id}/scene-order", json={"order": [2, 1]})
        self.assertEqual(reordered.status_code, 200)
        self.assertEqual(reordered.json()["order"], [2, 1])
        invalid = self.client.patch(f"/api/projects/{self.job_id}/scene-order", json={"order": [2, 2]})
        self.assertEqual(invalid.status_code, 400)
        saved = self.client.patch(f"/api/projects/{self.job_id}/timeline", json={"durations": [4.5, 7]})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["durations"], [4.5, 7.0])
        invalid_duration = self.client.patch(f"/api/projects/{self.job_id}/timeline", json={"durations": [0, 5]})
        self.assertEqual(invalid_duration.status_code, 400)

    def test_scene_content_duplicate_and_delete(self):
        edited = self.client.patch(
            f"/api/projects/{self.job_id}/scenes/1/content",
            json={"story_text": "Updated first scene", "speaker": "Zaid", "subtitle_text": "Updated subtitle"},
        )
        self.assertEqual(edited.status_code, 200)
        self.assertEqual(edited.json()["scene"]["speaker"], "Zaid")
        duplicated = self.client.post(f"/api/projects/{self.job_id}/scenes/1/duplicate")
        self.assertEqual(duplicated.status_code, 200)
        self.assertEqual(duplicated.json()["scene"]["id"], 3)
        deleted = self.client.delete(f"/api/projects/{self.job_id}/scenes/2")
        self.assertEqual(deleted.status_code, 200)
        project = self.client.get(f"/api/projects/{self.job_id}").json()
        self.assertEqual([s["id"] for s in project["scenes"]], [1, 3])

    def test_json_and_zip_backup_restore(self):
        rights = self.client.put(f"/api/projects/{self.job_id}/rights-notes", json={"notes": "Licensed music source: example licence record."})
        self.assertEqual(rights.status_code, 200, rights.text)
        exported = self.client.get(f"/api/projects/{self.job_id}/export")
        self.assertEqual(exported.status_code, 200)
        archive = self.client.get(f"/api/projects/{self.job_id}/export-archive")
        self.assertEqual(archive.status_code, 200)
        restored = self.client.post(
            "/api/projects/import-archive",
            files={"archive": ("backup.zip", archive.content, "application/zip")},
        )
        self.assertEqual(restored.status_code, 200)
        restored_id = restored.json()["job_id"]
        restored_project = self.client.get(f"/api/projects/{restored_id}")
        self.assertEqual(restored_project.status_code, 200)
        self.assertEqual(restored_project.json()["project_name"], "Test Project")
        restored_rights = self.client.get(f"/api/projects/{restored_id}/rights-notes")
        self.assertEqual(restored_rights.status_code, 200, restored_rights.text)
        self.assertEqual(restored_rights.json()["notes"], "Licensed music source: example licence record.")

    def test_srt_export_contains_real_line_breaks_and_sequential_timing(self):
        response = self.client.get(f"/download/{self.job_id}/subtitles")
        self.assertEqual(response.status_code, 200)
        content = response.content.decode("utf-8-sig")
        self.assertIn("1\n00:00:00,000 --> 00:00:05,000\nFirst scene", content)
        self.assertIn("2\n00:00:05,000 --> 00:00:11,000\nSecond scene", content)
        self.assertNotIn("\\n", content)

    def test_multitrack_defaults_and_persisted_overlapping_clips(self):
        response = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks")
        self.assertEqual(response.status_code, 200)
        tracks = response.json()["tracks"]
        self.assertEqual([track["track_type"] for track in tracks], ["video", "audio", "text", "overlay"])
        video = tracks[0]
        video["clips"].append({
            "clip_id": "broll-overlay", "kind": "video", "start": 2.0,
            "duration": 4.0, "source_in": 0.0, "source_out": 4.0,
            "scene_id": None, "content": "", "asset": "uploads/broll.mp4"
        })
        saved = self.client.put(
            f"/api/projects/{self.job_id}/timeline/tracks",
            json={"tracks": tracks},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["clip_count"], 5)
        loaded = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()
        self.assertEqual(loaded["tracks"][0]["clips"][-1]["start"], 2.0)

    def test_multitrack_rejects_duplicate_ids_and_unknown_scenes(self):
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"].append(dict(tracks[0]["clips"][0]))
        duplicate = self.client.put(
            f"/api/projects/{self.job_id}/timeline/tracks",
            json={"tracks": tracks},
        )
        self.assertEqual(duplicate.status_code, 400)
        tracks[0]["clips"].pop()
        tracks[0]["clips"].append({
            "clip_id": "bad-scene", "kind": "image", "start": 0,
            "duration": 2, "source_in": 0, "source_out": None,
            "scene_id": 999, "content": "", "asset": ""
        })
        invalid_scene = self.client.put(
            f"/api/projects/{self.job_id}/timeline/tracks",
            json={"tracks": tracks},
        )
        self.assertEqual(invalid_scene.status_code, 400)

    def test_multitrack_render_plan_sorts_clips_and_ignores_muted_tracks(self):
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"].append({
            "clip_id": "overlay-shot", "kind": "video", "start": 2,
            "duration": 4, "source_in": 1, "source_out": 4,
            "scene_id": None, "content": "", "asset": "overlay.mp4"
        })
        tracks[1]["muted"] = True
        saved = self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        self.assertEqual(saved.status_code, 200)
        plan = self.client.get(f"/api/projects/{self.job_id}/timeline/render-plan")
        self.assertEqual(plan.status_code, 200)
        payload = plan.json()
        self.assertEqual(payload["render_engine"], "timeline_plan_only")
        self.assertEqual(payload["track_count"], 3)
        self.assertEqual(payload["duration"], 11.0)
        video_clips = payload["tracks"][0]["clips"]
        overlay = next(clip for clip in video_clips if clip["clip_id"] == "overlay-shot")
        self.assertEqual(overlay["duration"], 3.0)
        self.assertEqual(overlay["source_out"], 4.0)

    def test_timeline_asset_upload_and_retrieval(self):
        response = self.client.post(
            f"/api/projects/{self.job_id}/timeline/assets",
            files={"asset": ("sample.mp3", b"fake audio bytes", "audio/mpeg")},
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["kind"], "audio")
        self.assertTrue(payload["asset"].startswith("timeline_assets/asset_"))
        filename = payload["asset"].split("/")[-1]
        download = self.client.get(f"/api/projects/{self.job_id}/timeline/assets/{filename}")
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.content, b"fake audio bytes")
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[1]["clips"].append({
            "clip_id": "uploaded-audio", "kind": "audio", "start": 1,
            "duration": 3, "source_in": 0, "source_out": None,
            "scene_id": None, "content": "", "asset": payload["asset"]
        })
        saved = self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        self.assertEqual(saved.status_code, 200)
        plan = self.client.get(f"/api/projects/{self.job_id}/timeline/render-plan").json()
        audio_clip = next(clip for track in plan["tracks"] for clip in track["clips"] if clip["clip_id"] == "uploaded-audio")
        self.assertEqual(audio_clip["asset_url"], f"/api/projects/{self.job_id}/timeline/assets/{filename}")

    def test_timeline_render_plan_preserves_keyframe_easing(self):
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "ease-in-out", "kind": "image", "start": 0, "duration": 2,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "", "asset": "",
            "keyframe_easing": "ease_in_out",
            "keyframes": [
                {"time": 0, "x": 0.2, "y": 0.5, "scale": 1, "opacity": 1},
                {"time": 2, "x": 0.8, "y": 0.5, "scale": 1.5, "opacity": 1},
            ],
        }]
        for track in tracks[1:]:
            track["clips"] = []
        saved = self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        self.assertEqual(saved.status_code, 200, saved.text)
        plan = self.client.get(f"/api/projects/{self.job_id}/timeline/render-plan").json()
        clip = plan["tracks"][0]["clips"][0]
        self.assertEqual(clip["keyframe_easing"], "ease_in_out")
        self.assertEqual(len(clip["keyframes"]), 2)

    def test_timeline_rejects_invalid_keyframe_easing(self):
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "invalid-easing", "kind": "image", "start": 0, "duration": 1,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "", "asset": "",
            "keyframe_easing": "bounce",
        }]
        for track in tracks[1:]:
            track["clips"] = []
        response = self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        self.assertEqual(response.status_code, 422)

    def test_timeline_rejects_out_of_range_keyframe_opacity(self):
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "invalid-opacity", "kind": "video", "start": 0, "duration": 1,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "", "asset": "",
            "keyframes": [{"time": 0, "x": 0.5, "y": 0.5, "scale": 1, "opacity": 1.5}]
        }]
        for track in tracks[1:]:
            track["clips"] = []
        response = self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        self.assertEqual(response.status_code, 422)

    def test_timeline_rejects_out_of_range_keyframe_scale(self):
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "invalid-scale", "kind": "video", "start": 0, "duration": 1,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "", "asset": "",
            "keyframes": [{"time": 0, "x": 0.5, "y": 0.5, "scale": 5, "opacity": 1}]
        }]
        for track in tracks[1:]:
            track["clips"] = []
        response = self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        self.assertEqual(response.status_code, 422)

    def test_timeline_rejects_keyframes_outside_clip_duration(self):
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "bad-keyframe-time", "kind": "video", "start": 0, "duration": 1,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "", "asset": "",
            "keyframes": [{"time": 1.5, "x": 0.5, "y": 0.5, "scale": 1, "opacity": 1}]
        }]
        for track in tracks[1:]:
            track["clips"] = []
        response = self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        self.assertEqual(response.status_code, 400)
        self.assertIn("outside its duration", response.json()["detail"])

    def test_timeline_rejects_non_increasing_keyframe_times(self):
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "unordered-keyframes", "kind": "video", "start": 0, "duration": 2,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "", "asset": "",
            "keyframes": [
                {"time": 1, "x": 0.2, "y": 0.5, "scale": 1, "opacity": 1},
                {"time": 0.5, "x": 0.8, "y": 0.5, "scale": 1.5, "opacity": 1}
            ]
        }]
        for track in tracks[1:]:
            track["clips"] = []
        response = self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        self.assertEqual(response.status_code, 400)
        self.assertIn("strictly increasing", response.json()["detail"])

    def test_timeline_rejects_duplicate_clip_ids_across_tracks(self):
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "duplicate-clip", "kind": "image", "start": 0, "duration": 2,
            "source_in": 0, "source_out": None, "scene_id": 1, "content": "", "asset": "scene_1.png"
        }]
        tracks[1]["clips"] = [{
            "clip_id": "duplicate-clip", "kind": "audio", "start": 0, "duration": 2,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "", "asset": ""
        }]
        for track in tracks[2:]:
            track["clips"] = []
        response = self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        self.assertEqual(response.status_code, 400)
        self.assertIn("unique across the entire timeline", response.json()["detail"])

    def test_multitrack_render_supports_landscape_1080p(self):
        scene_image = self.out / self.job_id / "scene_1.png"
        scene_image.write_bytes(b"test image bytes")
        data_path = self.out / self.job_id / "storyboard.json"
        data = json.loads(data_path.read_text(encoding="utf-8"))
        data["aspect_ratio"] = "16:9"
        data_path.write_text(json.dumps(data), encoding="utf-8")
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "landscape-scene", "kind": "image", "start": 0,
            "duration": 2, "source_in": 0, "source_out": None,
            "scene_id": 1, "content": "", "asset": "scene_1.png"
        }]
        for track in tracks[1:]:
            track["clips"] = []
        self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        commands = []

        def fake_process(command, capture_output=True, text=True, timeout=1800):
            commands.append(command)
            if command[0] == "/usr/bin/ffprobe":
                return SimpleNamespace(returncode=0, stdout=json.dumps({
                    "streams": [{"codec_type": "video", "width": 1920, "height": 1080}],
                    "format": {"duration": "2.0"}
                }), stderr="")
            Path(command[-1]).write_bytes(b"fake mp4")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch.object(auto_producer_api.shutil, "which", side_effect=lambda name: "/usr/bin/" + name), \
             patch.object(auto_producer_api.subprocess, "run", side_effect=fake_process):
            response = self.client.post(
                f"/api/projects/{self.job_id}/timeline/render", json={"quality": "1080p"}
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((response.json()["width"], response.json()["height"]), (1920, 1080))
        self.assertIn("color=c=black:s=1920x1080:r=25:d=2.0", commands[0])

    def test_storyboard_render_verifies_1080p_mp4_with_audio(self):
        folder = self.out / self.job_id
        data_path = folder / "storyboard.json"
        data = json.loads(data_path.read_text(encoding="utf-8"))
        for index, scene in enumerate(data["scenes"], 1):
            scene["audio_file"] = f"voice_{index}.mp3"
            (folder / scene["audio_file"]).write_bytes(b"fixture audio")
            (folder / f"scene_{scene['id']}.png").write_bytes(b"fixture image")
        data_path.write_text(json.dumps(data), encoding="utf-8")
        commands = []

        def fake_process(command, capture_output=True, text=True, timeout=None):
            commands.append(command)
            if command[0] == "/usr/bin/ffprobe":
                return SimpleNamespace(returncode=0, stdout=json.dumps({
                    "streams": [
                        {"codec_type": "video", "width": 1080, "height": 1920},
                        {"codec_type": "audio"}
                    ],
                    "format": {"duration": "11.0"}
                }), stderr="")
            Path(command[-1]).write_bytes(b"mock media")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch.object(auto_producer_api.shutil, "which", side_effect=lambda name: "/usr/bin/" + name), \
             patch.object(auto_producer_api.subprocess, "run", side_effect=fake_process):
            response = self.client.post(
                f"/api/render/{self.job_id}",
                json={"quality": "1080p", "subtitle_size": 32, "subtitle_position": "middle",
                      "subtitle_color": "yellow"},
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((response.json()["width"], response.json()["height"]), (1080, 1920))
        self.assertEqual(response.json()["duration"], 11.0)
        self.assertTrue((folder / "shortverse.mp4").is_file())
        self.assertTrue(any(command[0] == "/usr/bin/ffprobe" for command in commands))

    def test_storyboard_render_rejects_missing_audio_stream_and_deletes_mp4(self):
        folder = self.out / self.job_id
        data_path = folder / "storyboard.json"
        data = json.loads(data_path.read_text(encoding="utf-8"))
        for scene in data["scenes"]:
            scene["audio_file"] = "voice_fixture.wav"
            (folder / scene["audio_file"]).write_bytes(b"fixture audio")
            (folder / f"scene_{scene['id']}.png").write_bytes(b"fixture image")
        data_path.write_text(json.dumps(data), encoding="utf-8")

        def fake_process(command, capture_output=True, text=True, timeout=None):
            if command[0] == "/usr/bin/ffprobe":
                return SimpleNamespace(returncode=0, stdout=json.dumps({
                    "streams": [{"codec_type": "video", "width": 720, "height": 1280}],
                    "format": {"duration": "11.0"}
                }), stderr="")
            Path(command[-1]).write_bytes(b"invalid mp4 fixture")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch.object(auto_producer_api.shutil, "which", side_effect=lambda name: "/usr/bin/" + name), \
             patch.object(auto_producer_api.subprocess, "run", side_effect=fake_process):
            response = self.client.post(f"/api/render/{self.job_id}")
        self.assertEqual(response.status_code, 500)
        self.assertIn("failed video, audio, resolution or duration verification", response.json()["detail"])
        self.assertFalse((folder / "shortverse.mp4").exists())

    def test_storyboard_render_returns_gateway_timeout_when_scene_audio_stalls(self):
        folder = self.out / self.job_id
        data_path = folder / "storyboard.json"
        data = json.loads(data_path.read_text(encoding="utf-8"))
        data["scenes"][0]["audio_file"] = "voice_fixture.wav"
        (folder / "voice_fixture.wav").write_bytes(b"fixture audio")
        data_path.write_text(json.dumps(data), encoding="utf-8")

        def stalled_process(command, capture_output=True, text=True, timeout=None):
            raise subprocess.TimeoutExpired(command, timeout)

        with patch.object(auto_producer_api.shutil, "which", side_effect=lambda name: "/usr/bin/" + name), \
             patch.object(auto_producer_api.subprocess, "run", side_effect=stalled_process):
            response = self.client.post(f"/api/render/{self.job_id}")
        self.assertEqual(response.status_code, 504)
        self.assertIn("audio processing timed out", response.json()["detail"])

    def test_real_storyboard_render_produces_valid_portrait_mp4_with_audio(self):
        ffmpeg = auto_producer_api.shutil.which("ffmpeg")
        ffprobe = auto_producer_api.shutil.which("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("FFmpeg and FFprobe are required for the real storyboard integration test.")
        folder = self.out / self.job_id
        audio_source = folder / "voice_fixture.wav"
        subprocess.run([
            ffmpeg, "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
            "-c:a", "pcm_s16le", str(audio_source)
        ], check=True, capture_output=True, timeout=60)
        data_path = folder / "storyboard.json"
        data = json.loads(data_path.read_text(encoding="utf-8"))
        for scene in data["scenes"]:
            scene["duration"] = 1.0
            scene["audio_file"] = audio_source.name
            scene["subtitle_text"] = scene["story_text"]
            Image.new("RGB", (360, 640), (24, 48, 80)).save(folder / f"scene_{scene['id']}.png")
        data_path.write_text(json.dumps(data), encoding="utf-8")
        response = self.client.post(
            f"/api/render/{self.job_id}",
            json={"quality": "720p", "subtitle_size": 20, "subtitle_position": "bottom",
                  "subtitle_color": "white"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((response.json()["width"], response.json()["height"]), (720, 1280))
        output = folder / "shortverse.mp4"
        self.assertTrue(output.is_file())
        probe = subprocess.run([
            ffprobe, "-v", "error", "-show_entries",
            "stream=codec_type,width,height:format=duration", "-of", "json", str(output)
        ], check=True, capture_output=True, text=True, timeout=30)
        media = json.loads(probe.stdout)
        video_stream = next(s for s in media["streams"] if s["codec_type"] == "video")
        self.assertEqual((video_stream["width"], video_stream["height"]), (720, 1280))
        self.assertTrue(any(s["codec_type"] == "audio" for s in media["streams"]))
        self.assertGreater(float(media["format"]["duration"]), 0)

    def test_multitrack_render_rejects_unsupported_export_quality(self):
        response = self.client.post(
            f"/api/projects/{self.job_id}/timeline/render", json={"quality": "4k"}
        )
        self.assertEqual(response.status_code, 422)

    def test_multitrack_render_rejects_empty_timeline(self):
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        for track in tracks:
            track["clips"] = []
        saved = self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        self.assertEqual(saved.status_code, 200)
        with patch.object(auto_producer_api.shutil, "which", return_value="/usr/bin/ffmpeg"):
            response = self.client.post(f"/api/projects/{self.job_id}/timeline/render")
        self.assertEqual(response.status_code, 400)
        self.assertIn("at least one visible timeline clip", response.json()["detail"])

    def test_multitrack_render_creates_downloadable_mp4_with_scene_image(self):
        scene_image = self.out / self.job_id / "scene_1.png"
        scene_image.write_bytes(b"test image bytes")
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "scene-1", "kind": "image", "start": 0,
            "duration": 2, "source_in": 0, "source_out": None,
            "scene_id": 1, "content": "", "asset": "scene_1.png"
        }]
        for track in tracks[1:]:
            track["clips"] = []
        saved = self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        self.assertEqual(saved.status_code, 200)
        ffmpeg_commands = []
        def fake_process(command, capture_output=True, text=True, timeout=1800):
            ffmpeg_commands.append(command)
            if command[0] == "/usr/bin/ffprobe":
                if "-show_entries" in command and "format=duration:stream=codec_type,width,height" in command:
                    return SimpleNamespace(returncode=0, stdout=json.dumps({
                        "streams": [{"codec_type": "video", "width": 1080, "height": 1920}],
                        "format": {"duration": "2.0"}
                    }), stderr="")
                return SimpleNamespace(returncode=0, stdout="video\n", stderr="")
            output_path = Path(command[-1])
            output_path.write_bytes(b"fake mp4")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch.object(auto_producer_api.shutil, "which", side_effect=lambda name: "/usr/bin/"+name), \
             patch.object(auto_producer_api.subprocess, "run", side_effect=fake_process):
            response = self.client.post(f"/api/projects/{self.job_id}/timeline/render", json={"quality": "1080p"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "rendered")
        self.assertEqual(response.json()["width"], 1080)
        self.assertEqual(response.json()["height"], 1920)
        self.assertIn("color=c=black:s=1080x1920:r=25:d=2.0", ffmpeg_commands[0])
        download = self.client.get(response.json()["download_url"])
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.content, b"fake mp4")

    def test_real_ffmpeg_hidden_video_track_is_excluded_from_export(self):
        ffmpeg = auto_producer_api.shutil.which("ffmpeg")
        ffprobe = auto_producer_api.shutil.which("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("FFmpeg and FFprobe are required for the real media integration test.")
        paths = []
        for name, color in (("visible", "blue"), ("hidden", "red")):
            path = self.out / (name + "-track.mp4")
            subprocess.run([
                ffmpeg, "-y", "-f", "lavfi", "-i", f"color=c={color}:s=320x240:r=25:d=2",
                "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)
            ], check=True, capture_output=True, timeout=60)
            paths.append(path)
        uploads = []
        for path in paths:
            response = self.client.post(
                f"/api/projects/{self.job_id}/timeline/assets",
                files={"asset": (path.name, path.read_bytes(), "video/mp4")},
            )
            self.assertEqual(response.status_code, 200, response.text)
            uploads.append(response.json()["asset"])
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "visible-blue", "kind": "video", "start": 0, "duration": 2,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "", "asset": uploads[0]
        }]
        tracks[3]["visible"] = False
        tracks[3]["clips"] = [{
            "clip_id": "hidden-red", "kind": "video", "start": 0, "duration": 2,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "", "asset": uploads[1]
        }]
        for track in tracks[1:3]:
            track["clips"] = []
        saved = self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        self.assertEqual(saved.status_code, 200, saved.text)
        rendered = self.client.post(f"/api/projects/{self.job_id}/timeline/render")
        self.assertEqual(rendered.status_code, 200, rendered.text)
        output = self.out / self.job_id / "multitrack_render.mp4"
        pixel = subprocess.run([
            ffmpeg, "-ss", "0.8", "-i", str(output), "-frames:v", "1",
            "-vf", "crop=100:100:(iw-100)/2:(ih-100)/2,scale=1:1:flags=area,format=rgb24", "-f", "rawvideo", "-"
        ], capture_output=True, timeout=30, check=True)
        self.assertGreaterEqual(len(pixel.stdout), 3)
        red, green, blue = pixel.stdout[:3]
        self.assertGreater(blue, red + 40, f"Expected visible blue frame, got RGB {red},{green},{blue}")

    def test_real_ffmpeg_applies_audio_clip_fades_in_export(self):
        ffmpeg = auto_producer_api.shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("FFmpeg is required for the real media integration test.")
        video_source = self.out / "fade-video.mp4"
        audio_source = self.out / "fade-audio.wav"
        subprocess.run([
            ffmpeg, "-y", "-f", "lavfi", "-i", "color=c=green:s=320x240:r=25:d=2",
            "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video_source)
        ], check=True, capture_output=True, timeout=60)
        subprocess.run([
            ffmpeg, "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-c:a", "pcm_s16le", str(audio_source)
        ], check=True, capture_output=True, timeout=60)
        video_upload = self.client.post(
            f"/api/projects/{self.job_id}/timeline/assets",
            files={"asset": ("fade-video.mp4", video_source.read_bytes(), "video/mp4")},
        )
        audio_upload = self.client.post(
            f"/api/projects/{self.job_id}/timeline/assets",
            files={"asset": ("fade-audio.wav", audio_source.read_bytes(), "audio/wav")},
        )
        self.assertEqual(video_upload.status_code, 200, video_upload.text)
        self.assertEqual(audio_upload.status_code, 200, audio_upload.text)
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "fade-video", "kind": "video", "start": 0, "duration": 2,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "",
            "asset": video_upload.json()["asset"]
        }]
        tracks[1]["clips"] = [{
            "clip_id": "faded-audio", "kind": "audio", "start": 0.2, "duration": 1.6,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "",
            "asset": audio_upload.json()["asset"], "volume": 0.8,
            "fade_in": 0.4, "fade_out": 0.4
        }]
        for track in tracks[2:]:
            track["clips"] = []
        saved = self.client.put(
            f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks}
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        rendered = self.client.post(f"/api/projects/{self.job_id}/timeline/render")
        self.assertEqual(rendered.status_code, 200, rendered.text)
        output = self.out / self.job_id / "multitrack_render.mp4"
        decoded = subprocess.run([
            ffmpeg, "-i", str(output), "-map", "0:a:0", "-ac", "1", "-ar", "8000",
            "-f", "s16le", "-"
        ], capture_output=True, check=True, timeout=30).stdout
        samples = struct.unpack("<" + "h" * (len(decoded) // 2), decoded[:len(decoded) // 2 * 2])
        def rms_at(timestamp):
            start = int(timestamp * 8000)
            window = samples[start:start + 400]
            self.assertEqual(len(window), 400)
            return (sum(value * value for value in window) / len(window)) ** 0.5
        early, middle, late = rms_at(0.3), rms_at(1.0), rms_at(1.7)
        self.assertGreater(middle, early * 2.0, f"Fade-in not audible: early={early}, middle={middle}")
        self.assertGreater(middle, late * 2.0, f"Fade-out not audible: late={late}, middle={middle}")

    def test_real_ffmpeg_composites_two_video_layers(self):
        ffmpeg = auto_producer_api.shutil.which("ffmpeg")
        ffprobe = auto_producer_api.shutil.which("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("FFmpeg and FFprobe are required for the real media integration test.")
        sources = [self.out / "layer-blue.mp4", self.out / "layer-red.mp4"]
        for color, source in zip(("blue", "red"), sources):
            subprocess.run([
                ffmpeg, "-y", "-f", "lavfi", "-i", f"color=c={color}:s=320x240:r=25:d=2",
                "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source)
            ], check=True, capture_output=True, timeout=60)
        assets = []
        for source in sources:
            response = self.client.post(
                f"/api/projects/{self.job_id}/timeline/assets",
                files={"asset": (source.name, source.read_bytes(), "video/mp4")},
            )
            self.assertEqual(response.status_code, 200, response.text)
            assets.append(response.json()["asset"])
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "base-blue", "kind": "video", "start": 0, "duration": 2,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "", "asset": assets[0]
        }]
        tracks[1]["clips"] = []
        tracks[2]["clips"] = []
        tracks[3]["clips"] = [{
            "clip_id": "overlay-red", "kind": "video", "start": 0.5, "duration": 1,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "", "asset": assets[1]
        }]
        saved = self.client.put(
            f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks}
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        rendered = self.client.post(f"/api/projects/{self.job_id}/timeline/render")
        self.assertEqual(rendered.status_code, 200, rendered.text)
        output = self.out / self.job_id / "multitrack_render.mp4"
        probe = subprocess.run([
            ffprobe, "-v", "error", "-show_entries", "stream=codec_type:format=duration",
            "-of", "json", str(output)
        ], capture_output=True, text=True, check=True, timeout=30)
        info = json.loads(probe.stdout)
        self.assertTrue(any(stream["codec_type"] == "video" for stream in info["streams"]))
        self.assertGreater(float(info["format"]["duration"]), 1.8)
        self.assertGreater(output.stat().st_size, 1000)

    def test_real_ffmpeg_renders_timeline_text_overlay(self):
        ffmpeg = auto_producer_api.shutil.which("ffmpeg")
        ffprobe = auto_producer_api.shutil.which("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("FFmpeg and FFprobe are required for the real media integration test.")
        video_source = self.out / "text-overlay-video.mp4"
        subprocess.run([
            ffmpeg, "-y", "-f", "lavfi", "-i", "color=c=blue:s=320x240:r=25:d=2",
            "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video_source)
        ], check=True, capture_output=True, timeout=60)
        uploaded = self.client.post(
            f"/api/projects/{self.job_id}/timeline/assets",
            files={"asset": ("text-overlay-video.mp4", video_source.read_bytes(), "video/mp4")},
        )
        self.assertEqual(uploaded.status_code, 200, uploaded.text)
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "text-overlay-video", "kind": "video", "start": 0, "duration": 2,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "",
            "asset": uploaded.json()["asset"]
        }]
        tracks[1]["clips"] = []
        tracks[2]["clips"] = [{
            "clip_id": "text-overlay-title", "kind": "text", "start": 0.2, "duration": 1.5,
            "source_in": 0, "source_out": None, "scene_id": None,
            "content": "SHORTVERSE ORIGINAL STORY", "asset": "", "volume": 1,
            "fade_in": 0, "fade_out": 0, "text_animation": "fade"
        }]
        tracks[3]["clips"] = []
        saved = self.client.put(
            f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks}
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        rendered = self.client.post(f"/api/projects/{self.job_id}/timeline/render")
        self.assertEqual(rendered.status_code, 200, rendered.text)
        output = self.out / self.job_id / "multitrack_render.mp4"
        probe = subprocess.run([
            ffprobe, "-v", "error", "-show_entries", "stream=codec_type:format=duration",
            "-of", "json", str(output)
        ], capture_output=True, text=True, check=True, timeout=30)
        info = json.loads(probe.stdout)
        self.assertTrue(any(stream["codec_type"] == "video" for stream in info["streams"]))
        self.assertGreater(float(info["format"]["duration"]), 1.8)
        self.assertGreater(output.stat().st_size, 1000)

    def test_project_rights_notes_persist_and_reject_oversize(self):
        saved = self.client.put(
            f"/api/projects/{self.job_id}/rights-notes",
            json={"notes": "Music: licensed track; source URL recorded."},
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        loaded = self.client.get(f"/api/projects/{self.job_id}/rights-notes")
        self.assertEqual(loaded.status_code, 200, loaded.text)
        self.assertEqual(loaded.json()["notes"], "Music: licensed track; source URL recorded.")
        rejected = self.client.put(
            f"/api/projects/{self.job_id}/rights-notes", json={"notes": "x" * 5001}
        )
        self.assertEqual(rejected.status_code, 400)

    def test_real_ffmpeg_mixes_two_overlapping_audio_tracks(self):
        ffmpeg = auto_producer_api.shutil.which("ffmpeg")
        ffprobe = auto_producer_api.shutil.which("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("FFmpeg and FFprobe are required for the real media integration test.")
        video_source = self.out / "audio-mix-video.mp4"
        audio_sources = [self.out / "audio-mix-440.wav", self.out / "audio-mix-880.wav"]
        subprocess.run([
            ffmpeg, "-y", "-f", "lavfi", "-i", "color=c=green:s=320x240:r=25:d=2",
            "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video_source)
        ], check=True, capture_output=True, timeout=60)
        for frequency, source in zip((440, 880), audio_sources):
            subprocess.run([
                ffmpeg, "-y", "-f", "lavfi", "-i", f"sine=frequency={frequency}:duration=1.5",
                "-c:a", "pcm_s16le", str(source)
            ], check=True, capture_output=True, timeout=60)
        video_upload = self.client.post(
            f"/api/projects/{self.job_id}/timeline/assets",
            files={"asset": ("audio-mix-video.mp4", video_source.read_bytes(), "video/mp4")},
        )
        self.assertEqual(video_upload.status_code, 200, video_upload.text)
        audio_uploads = []
        for index, source in enumerate(audio_sources):
            response = self.client.post(
                f"/api/projects/{self.job_id}/timeline/assets",
                files={"asset": (source.name, source.read_bytes(), "audio/wav")},
            )
            self.assertEqual(response.status_code, 200, response.text)
            audio_uploads.append(response.json()["asset"])
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "audio-mix-video", "kind": "video", "start": 0, "duration": 2,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "",
            "asset": video_upload.json()["asset"]
        }]
        for index, asset in enumerate(audio_uploads):
            tracks[1]["clips"].append({
                "clip_id": f"audio-layer-{index}", "kind": "audio", "start": 0.25,
                "duration": 1.5, "source_in": 0, "source_out": None,
                "scene_id": None, "content": "", "asset": asset, "volume": 0.6
            })
        for track in tracks[2:]:
            track["clips"] = []
        saved = self.client.put(
            f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks}
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        rendered = self.client.post(f"/api/projects/{self.job_id}/timeline/render")
        self.assertEqual(rendered.status_code, 200, rendered.text)
        output = self.out / self.job_id / "multitrack_render.mp4"
        probe = subprocess.run([
            ffprobe, "-v", "error", "-show_entries", "stream=codec_type:format=duration",
            "-of", "json", str(output)
        ], capture_output=True, text=True, check=True, timeout=30)
        info = json.loads(probe.stdout)
        self.assertEqual(
            sum(stream["codec_type"] == "audio" for stream in info["streams"]), 1
        )
        self.assertGreater(float(info["format"]["duration"]), 1.8)
        audio_check = subprocess.run([
            ffmpeg, "-i", str(output), "-map", "0:a:0", "-af", "volumedetect",
            "-f", "null", "-"
        ], capture_output=True, text=True, timeout=30)
        self.assertEqual(audio_check.returncode, 0, audio_check.stderr)
        match = re.search(r"mean_volume:\s*(-?[0-9.]+) dB", audio_check.stderr)
        self.assertIsNotNone(match, audio_check.stderr)
        self.assertLess(float(match.group(1)), -15.0)

    def test_real_ffmpeg_muted_audio_track_is_excluded_from_export(self):
        ffmpeg = auto_producer_api.shutil.which("ffmpeg")
        ffprobe = auto_producer_api.shutil.which("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("FFmpeg and FFprobe are required for the real media integration test.")
        video_source = self.out / "mute-test.mp4"
        audio_source = self.out / "mute-test.wav"
        subprocess.run([
            ffmpeg, "-y", "-f", "lavfi", "-i", "color=c=green:s=320x240:r=25:d=2",
            "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video_source)
        ], check=True, capture_output=True, timeout=60)
        subprocess.run([
            ffmpeg, "-y", "-f", "lavfi", "-i", "sine=frequency=660:duration=2",
            "-c:a", "pcm_s16le", str(audio_source)
        ], check=True, capture_output=True, timeout=60)
        video_upload = self.client.post(
            f"/api/projects/{self.job_id}/timeline/assets",
            files={"asset": ("mute-test.mp4", video_source.read_bytes(), "video/mp4")},
        )
        audio_upload = self.client.post(
            f"/api/projects/{self.job_id}/timeline/assets",
            files={"asset": ("mute-test.wav", audio_source.read_bytes(), "audio/wav")},
        )
        self.assertEqual(video_upload.status_code, 200, video_upload.text)
        self.assertEqual(audio_upload.status_code, 200, audio_upload.text)
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "visible-video", "kind": "video", "start": 0, "duration": 2,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "",
            "asset": video_upload.json()["asset"]
        }]
        tracks[1]["muted"] = True
        tracks[1]["clips"] = [{
            "clip_id": "muted-audio", "kind": "audio", "start": 0, "duration": 2,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "",
            "asset": audio_upload.json()["asset"]
        }]
        for track in tracks[2:]:
            track["clips"] = []
        saved = self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        self.assertEqual(saved.status_code, 200, saved.text)
        rendered = self.client.post(f"/api/projects/{self.job_id}/timeline/render")
        self.assertEqual(rendered.status_code, 200, rendered.text)
        output = self.out / self.job_id / "multitrack_render.mp4"
        probe = subprocess.run([
            ffprobe, "-v", "error", "-show_entries", "stream=codec_type",
            "-of", "json", str(output)
        ], capture_output=True, text=True, check=True, timeout=30)
        stream_types = {stream["codec_type"] for stream in json.loads(probe.stdout)["streams"]}
        self.assertIn("video", stream_types)
        self.assertNotIn("audio", stream_types)

    def test_real_ffmpeg_overlapping_video_layers_and_text_overlay(self):
        ffmpeg = auto_producer_api.shutil.which("ffmpeg")
        ffprobe = auto_producer_api.shutil.which("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("FFmpeg and FFprobe are required for the real media integration test.")
        sources = []
        for name, color in (("red", "red"), ("blue", "blue")):
            path = self.out / (name + ".mp4")
            subprocess.run([
                ffmpeg, "-y", "-f", "lavfi", "-i", f"color=c={color}:s=320x240:r=25:d=2",
                "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)
            ], check=True, capture_output=True, timeout=60)
            sources.append(path)
        uploads = []
        for path in sources:
            response = self.client.post(
                f"/api/projects/{self.job_id}/timeline/assets",
                files={"asset": (path.name, path.read_bytes(), "video/mp4")},
            )
            self.assertEqual(response.status_code, 200, response.text)
            uploads.append(response.json()["asset"])
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "base-red", "kind": "video", "start": 0, "duration": 2,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "", "asset": uploads[0]
        }]
        tracks[3]["clips"] = [{
            "clip_id": "overlay-blue", "kind": "video", "start": 1, "duration": 1,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "", "asset": uploads[1],
            "video_transition": "fade", "transition_duration": 0.3,
            "keyframes": [
                {"time": 0, "x": 0.5, "y": 0.5, "scale": 0.8, "opacity": 0.4},
                {"time": 1, "x": 0.7, "y": 0.5, "scale": 1.0, "opacity": 1.0}
            ]
        }]
        tracks[2]["clips"] = [{
            "clip_id": "caption", "kind": "text", "start": 0.5, "duration": 1,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "SHORTVERSE TEST", "asset": "",
            "text_animation": "fade"
        }, {
            "clip_id": "caption-slide", "kind": "text", "start": 0.6, "duration": 0.8,
            "source_in": 0, "source_out": None, "scene_id": None, "content": "SLIDE UP TEST",
            "asset": "", "text_animation": "slide_up"
        }]
        saved = self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        self.assertEqual(saved.status_code, 200, saved.text)
        rendered = self.client.post(f"/api/projects/{self.job_id}/timeline/render")
        self.assertEqual(rendered.status_code, 200, rendered.text)
        output = self.out / self.job_id / "multitrack_render.mp4"
        probe = subprocess.run([
            ffprobe, "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration",
            "-of", "json", str(output)
        ], capture_output=True, text=True, check=True, timeout=30)
        info = json.loads(probe.stdout)
        self.assertTrue(any(s.get("codec_type") == "video" for s in info["streams"]))
        self.assertGreaterEqual(float(info["format"]["duration"]), 1.8)
        frame_hashes = []
        for timestamp in ("1.15", "1.85"):
            frame = subprocess.run([
                ffmpeg, "-ss", timestamp, "-i", str(output), "-frames:v", "1",
                "-vf", "scale=32:24,format=rgb24", "-f", "rawvideo", "-"
            ], capture_output=True, check=True, timeout=30)
            self.assertGreater(len(frame.stdout), 100)
            frame_hashes.append(frame.stdout)
        self.assertNotEqual(frame_hashes[0], frame_hashes[1], "Keyframed clip should visibly change between sampled timestamps.")
        channel_differences = []
        for timestamp in ("1.1", "1.9"):
            pixel_frame = subprocess.run([
                ffmpeg, "-ss", timestamp, "-i", str(output), "-frames:v", "1",
                "-vf", "scale=32:24,format=rgb24", "-f", "rawvideo", "-"
            ], capture_output=True, check=True, timeout=30).stdout
            pixel_count = len(pixel_frame) // 3
            mean_red = sum(pixel_frame[0::3]) / pixel_count
            mean_blue = sum(pixel_frame[2::3]) / pixel_count
            channel_differences.append(mean_blue - mean_red)
        self.assertGreater(
            channel_differences[1], channel_differences[0] + 5,
            "Increasing overlay opacity should increase blue contribution in the exported MP4."
        )

    def test_real_ffmpeg_multitrack_video_and_audio_export(self):
        ffmpeg = auto_producer_api.shutil.which("ffmpeg")
        ffprobe = auto_producer_api.shutil.which("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("FFmpeg and FFprobe are required for the real media integration test.")
        video_source = self.out / "fixture.mp4"
        audio_source = self.out / "fixture.wav"
        subprocess.run([
            ffmpeg, "-y", "-f", "lavfi", "-i", "color=c=blue:s=320x240:r=25:d=2",
            "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video_source)
        ], check=True, capture_output=True, timeout=60)
        subprocess.run([
            ffmpeg, "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-c:a", "pcm_s16le", str(audio_source)
        ], check=True, capture_output=True, timeout=60)
        uploaded_video = self.client.post(
            f"/api/projects/{self.job_id}/timeline/assets",
            files={"asset": ("fixture.mp4", video_source.read_bytes(), "video/mp4")},
        )
        uploaded_audio = self.client.post(
            f"/api/projects/{self.job_id}/timeline/assets",
            files={"asset": ("fixture.wav", audio_source.read_bytes(), "audio/wav")},
        )
        self.assertEqual(uploaded_video.status_code, 200, uploaded_video.text)
        self.assertEqual(uploaded_audio.status_code, 200, uploaded_audio.text)
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "real-video", "kind": "video", "start": 0,
            "duration": 2, "source_in": 0, "source_out": None,
            "scene_id": None, "content": "", "asset": uploaded_video.json()["asset"]
        }]
        tracks[1]["clips"] = [{
            "clip_id": "real-audio", "kind": "audio", "start": 0.5,
            "duration": 1.5, "source_in": 0, "source_out": None,
            "scene_id": None, "content": "", "asset": uploaded_audio.json()["asset"],
            "volume": 0.7, "fade_in": 0.2, "fade_out": 0.2
        }]
        for track in tracks[2:]:
            track["clips"] = []
        saved = self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        self.assertEqual(saved.status_code, 200, saved.text)
        rendered = self.client.post(f"/api/projects/{self.job_id}/timeline/render", json={"quality": "1080p"})
        self.assertEqual(rendered.status_code, 200, rendered.text)
        download = self.client.get(rendered.json()["download_url"])
        self.assertEqual(download.status_code, 200)
        self.assertEqual(rendered.json()["width"], 1080)
        self.assertEqual(rendered.json()["height"], 1920)
        output = self.out / self.job_id / "multitrack_render.mp4"
        probe = subprocess.run([
            ffprobe, "-v", "error", "-show_entries", "stream=codec_type,start_time,width,height:format=duration",
            "-of", "json", str(output)
        ], capture_output=True, text=True, check=True, timeout=30)
        info = json.loads(probe.stdout)
        stream_types = {stream["codec_type"] for stream in info["streams"]}
        self.assertIn("video", stream_types)
        self.assertIn("audio", stream_types)
        video_stream = next(stream for stream in info["streams"] if stream["codec_type"] == "video")
        self.assertEqual(video_stream["width"], 1080)
        self.assertEqual(video_stream["height"], 1920)
        self.assertGreater(float(info["format"]["duration"]), 1.8)
        silence_check = subprocess.run([
            ffmpeg, "-i", str(output), "-af", "silencedetect=noise=-35dB:d=0.1",
            "-f", "null", "-"
        ], capture_output=True, text=True, timeout=30)
        self.assertEqual(silence_check.returncode, 0, silence_check.stderr)
        match = re.search(r"silence_end:\s*([0-9.]+)", silence_check.stderr)
        self.assertIsNotNone(match, silence_check.stderr)
        self.assertGreaterEqual(float(match.group(1)), 0.35)
        self.assertLessEqual(float(match.group(1)), 0.7)

    def test_multitrack_render_rejects_invalid_final_mp4_and_removes_it(self):
        scene_image = self.out / self.job_id / "scene_1.png"
        scene_image.write_bytes(b"test image bytes")
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "scene-1", "kind": "image", "start": 0,
            "duration": 2, "source_in": 0, "source_out": None,
            "scene_id": 1, "content": "", "asset": "scene_1.png"
        }]
        for track in tracks[1:]:
            track["clips"] = []
        self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        def fake_process(command, capture_output=True, text=True, timeout=1800):
            if command[0] == "/usr/bin/ffprobe":
                return SimpleNamespace(returncode=0, stdout=json.dumps({
                    "streams": [], "format": {"duration": "0"}
                }), stderr="")
            Path(command[-1]).write_bytes(b"invalid mp4")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch.object(auto_producer_api.shutil, "which", side_effect=lambda name: "/usr/bin/" + name), \
             patch.object(auto_producer_api.subprocess, "run", side_effect=fake_process):
            response = self.client.post(f"/api/projects/{self.job_id}/timeline/render")
        self.assertEqual(response.status_code, 500)
        self.assertIn("failed MP4 verification", response.json()["detail"])
        self.assertFalse((self.out / self.job_id / "multitrack_render.mp4").exists())

    def test_multitrack_render_cleans_temporary_text_and_partial_output_on_ffmpeg_failure(self):
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = []
        tracks[1]["clips"] = []
        tracks[2]["clips"] = [{
            "clip_id": "cleanup-title", "kind": "text", "start": 0, "duration": 2,
            "source_in": 0, "source_out": None, "scene_id": None,
            "content": "Temporary render text", "asset": "", "volume": 1,
            "fade_in": 0, "fade_out": 0, "text_animation": "none"
        }]
        for track in tracks[3:]:
            track["clips"] = []
        saved = self.client.put(
            f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks}
        )
        self.assertEqual(saved.status_code, 200, saved.text)

        def fake_process(command, capture_output=True, text=True, timeout=1800):
            if command[0] == "/usr/bin/ffprobe":
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            Path(command[-1]).write_bytes(b"partial output")
            return SimpleNamespace(returncode=1, stdout="", stderr="simulated ffmpeg failure")

        with patch.object(auto_producer_api.shutil, "which", side_effect=lambda name: "/usr/bin/" + name), \
             patch.object(auto_producer_api.subprocess, "run", side_effect=fake_process):
            response = self.client.post(f"/api/projects/{self.job_id}/timeline/render")
        self.assertEqual(response.status_code, 500)
        self.assertFalse((self.out / self.job_id / "multitrack_render.mp4").exists())
        self.assertEqual(list((self.out / self.job_id).glob("timeline_text_*.txt")), [])

    def test_multitrack_render_cleans_partial_output_and_text_on_ffmpeg_timeout(self):
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = []
        tracks[1]["clips"] = []
        tracks[2]["clips"] = [{
            "clip_id": "timeout-title", "kind": "text", "start": 0, "duration": 2,
            "source_in": 0, "source_out": None, "scene_id": None,
            "content": "Timeout cleanup", "asset": "", "volume": 1,
            "fade_in": 0, "fade_out": 0, "text_animation": "none"
        }]
        for track in tracks[3:]:
            track["clips"] = []
        self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})

        def fake_process(command, capture_output=True, text=True, timeout=1800):
            Path(command[-1]).write_bytes(b"partial output")
            raise subprocess.TimeoutExpired(command, timeout)

        with patch.object(auto_producer_api.shutil, "which", side_effect=lambda name: "/usr/bin/" + name), \
             patch.object(auto_producer_api.subprocess, "run", side_effect=fake_process):
            response = self.client.post(f"/api/projects/{self.job_id}/timeline/render")
        self.assertEqual(response.status_code, 504)
        self.assertFalse((self.out / self.job_id / "multitrack_render.mp4").exists())
        self.assertEqual(list((self.out / self.job_id).glob("timeline_text_*.txt")), [])

    def test_multitrack_render_handles_ffprobe_timeout(self):
        project_folder = self.out / self.job_id
        asset_dir = project_folder / "timeline_assets"
        asset_dir.mkdir(exist_ok=True)
        filename = "asset_" + "c" * 32 + ".mp4"
        (asset_dir / filename).write_bytes(b"video bytes")
        data_path = project_folder / "storyboard.json"
        data = json.loads(data_path.read_text(encoding="utf-8"))
        data["timeline_assets"] = [{"filename": filename, "kind": "video", "size": 11}]
        data_path.write_text(json.dumps(data), encoding="utf-8")
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "slow-probe", "kind": "video", "start": 0,
            "duration": 2, "source_in": 0, "source_out": None,
            "scene_id": None, "content": "", "asset": "timeline_assets/" + filename
        }]
        for track in tracks[1:]:
            track["clips"] = []
        self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        with patch.object(auto_producer_api.shutil, "which", side_effect=lambda name: "/usr/bin/" + name), \
             patch.object(auto_producer_api.subprocess, "run", side_effect=auto_producer_api.subprocess.TimeoutExpired("ffprobe", 30)):
            response = self.client.post(f"/api/projects/{self.job_id}/timeline/render")
        self.assertEqual(response.status_code, 504)
        self.assertIn("inspection timed out", response.json()["detail"])

    def test_multitrack_render_rejects_video_file_without_video_stream(self):
        project_folder = self.out / self.job_id
        asset_dir = project_folder / "timeline_assets"
        asset_dir.mkdir(exist_ok=True)
        filename = "asset_" + "b" * 32 + ".mp4"
        (asset_dir / filename).write_bytes(b"not a video")
        data_path = project_folder / "storyboard.json"
        data = json.loads(data_path.read_text(encoding="utf-8"))
        data["timeline_assets"] = [{"filename": filename, "kind": "video", "size": 10}]
        data_path.write_text(json.dumps(data), encoding="utf-8")
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "bad-video", "kind": "video", "start": 0,
            "duration": 2, "source_in": 0, "source_out": None,
            "scene_id": None, "content": "", "asset": "timeline_assets/" + filename
        }]
        for track in tracks[1:]:
            track["clips"] = []
        self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        def fake_probe(command, capture_output=True, text=True, timeout=30):
            return SimpleNamespace(returncode=0, stdout="audio\n", stderr="")
        with patch.object(auto_producer_api.shutil, "which", side_effect=lambda name: "/usr/bin/"+name), \
             patch.object(auto_producer_api.subprocess, "run", side_effect=fake_probe):
            response = self.client.post(f"/api/projects/{self.job_id}/timeline/render")
        self.assertEqual(response.status_code, 400)
        self.assertIn("no video stream", response.json()["detail"])

    def test_multitrack_render_rejects_unregistered_media_asset(self):
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"] = [{
            "clip_id": "missing-video", "kind": "video", "start": 0,
            "duration": 2, "source_in": 0, "source_out": None,
            "scene_id": None, "content": "", "asset": "timeline_assets/asset_" + "a" * 32 + ".mp4"
        }]
        saved = self.client.put(f"/api/projects/{self.job_id}/timeline/tracks", json={"tracks": tracks})
        self.assertEqual(saved.status_code, 200)
        with patch.object(auto_producer_api.shutil, "which", return_value="/usr/bin/ffmpeg"):
            response = self.client.post(f"/api/projects/{self.job_id}/timeline/render")
        self.assertEqual(response.status_code, 400)
        self.assertIn("unregistered asset", response.json()["detail"])

    def test_timeline_asset_download_rejects_unregistered_or_invalid_filename(self):
        invalid = self.client.get(
            f"/api/projects/{self.job_id}/timeline/assets/../../storyboard.json"
        )
        self.assertIn(invalid.status_code, (400, 404, 405))
        unregistered = self.client.get(
            f"/api/projects/{self.job_id}/timeline/assets/asset_" + "a" * 32 + ".mp4"
        )
        self.assertEqual(unregistered.status_code, 404)

    def test_timeline_asset_upload_rejects_unsupported_extension(self):
        response = self.client.post(
            f"/api/projects/{self.job_id}/timeline/assets",
            files={"asset": ("payload.exe", b"not media", "application/octet-stream")},
        )
        self.assertEqual(response.status_code, 400)

    def test_multitrack_rejects_unsafe_asset_paths(self):
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"][0]["asset"] = "../../outside.mp4"
        response = self.client.put(
            f"/api/projects/{self.job_id}/timeline/tracks",
            json={"tracks": tracks},
        )
        self.assertEqual(response.status_code, 400)

    def test_multitrack_rejects_invalid_source_trim_range(self):
        tracks = self.client.get(f"/api/projects/{self.job_id}/timeline/tracks").json()["tracks"]
        tracks[0]["clips"][0]["source_in"] = 8
        tracks[0]["clips"][0]["source_out"] = 7
        response = self.client.put(
            f"/api/projects/{self.job_id}/timeline/tracks",
            json={"tracks": tracks},
        )
        self.assertEqual(response.status_code, 400)

    def test_scene_audio_waveform_returns_bounded_peak_samples(self):
        folder = self.out / self.job_id
        audio_dir = folder / "scene_audio"
        audio_dir.mkdir()
        (audio_dir / "scene_1.wav").write_bytes(b"fake audio bytes")
        data_path = folder / "storyboard.json"
        data = json.loads(data_path.read_text(encoding="utf-8"))
        data["scenes"][0]["audio_file"] = "scene_audio/scene_1.wav"
        data_path.write_text(json.dumps(data), encoding="utf-8")
        import struct
        pcm = struct.pack("<" + "h" * 800, *([0] * 400 + [16384] * 400))
        fake_result = type("Completed", (), {"returncode": 0, "stdout": pcm})()
        with patch.object(auto_producer_api.shutil, "which", return_value="/usr/bin/ffmpeg"), patch.object(
            auto_producer_api.subprocess, "run", return_value=fake_result
        ):
            response = self.client.get(f"/api/projects/{self.job_id}/scenes/1/audio/waveform?points=32")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(len(payload["points"]), 32)
        self.assertEqual(payload["duration"], 0.1)
        self.assertAlmostEqual(payload["peak"], 0.5, places=2)
        self.assertTrue(all(0 <= value <= 1 for value in payload["points"]))

    def test_scene_audio_waveform_rejects_missing_audio(self):
        response = self.client.get(f"/api/projects/{self.job_id}/scenes/1/audio/waveform")
        self.assertEqual(response.status_code, 404)

    def test_optional_access_key_protects_project_api_but_keeps_health_public(self):
        with patch.object(auto_producer_api, "ACCESS_KEY", "test-secret"):
            health = self.client.get("/health")
            self.assertEqual(health.status_code, 200)
            denied = self.client.get("/api/projects")
            self.assertEqual(denied.status_code, 401)
            wrong = self.client.get("/api/projects", headers={"X-Shortverse-Key": "wrong"})
            self.assertEqual(wrong.status_code, 401)
            allowed = self.client.get("/api/projects", headers={"X-Shortverse-Key": "test-secret"})
            self.assertEqual(allowed.status_code, 200)

    def test_scene_image_upload_validates_and_replaces_scene_image(self):
        from io import BytesIO
        from PIL import Image
        buffer = BytesIO()
        Image.new("RGB", (128, 128), "navy").save(buffer, format="PNG")
        response = self.client.post(
            f"/api/projects/{self.job_id}/scenes/1/image",
            files={"image": ("scene.png", buffer.getvalue(), "image/png")},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "uploaded")
        image_path = self.out / self.job_id / "scene_1.png"
        self.assertTrue(image_path.is_file())
        with Image.open(image_path) as saved:
            self.assertEqual(saved.size, (128, 128))
        data = json.loads((self.out / self.job_id / "storyboard.json").read_text(encoding="utf-8"))
        self.assertEqual(data["scenes"][0]["status"], "uploaded")

    def test_scene_image_upload_rejects_invalid_image_bytes(self):
        response = self.client.post(
            f"/api/projects/{self.job_id}/scenes/1/image",
            files={"image": ("scene.png", b"not an image", "image/png")},
        )
        self.assertEqual(response.status_code, 400)

    def test_scene_image_upload_rejects_unsupported_extension(self):
        response = self.client.post(
            f"/api/projects/{self.job_id}/scenes/1/image",
            files={"image": ("scene.svg", b"<svg/>", "image/svg+xml")},
        )
        self.assertEqual(response.status_code, 400)

    def test_restore_rejects_zip_path_traversal(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("../outside.txt", "unsafe")
            archive.writestr("storyboard.json", json.dumps({"scenes": [{"id": 1}]}))
        response = self.client.post(
            "/api/projects/import-archive",
            files={"archive": ("unsafe.zip", buffer.getvalue(), "application/zip")},
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse((self.out.parent / "outside.txt").exists())


    def test_restore_rejects_windows_style_path_separators(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(r"folder\\..\\outside.txt", "unsafe")
            archive.writestr("storyboard.json", json.dumps({"scenes": [{"id": 1}]}))
        response = self.client.post(
            "/api/projects/import-archive",
            files={"archive": ("unsafe.zip", buffer.getvalue(), "application/zip")},
        )
        self.assertEqual(response.status_code, 400)

    def test_restore_rejects_duplicate_archive_paths(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("storyboard.json", json.dumps({"scenes": [{"id": 1}]}))
            archive.writestr("storyboard.json", json.dumps({"scenes": [{"id": 2}]}))
        response = self.client.post(
            "/api/projects/import-archive",
            files={"archive": ("duplicate.zip", buffer.getvalue(), "application/zip")},
        )
        self.assertEqual(response.status_code, 400)


class ManualStoryboardFallbackTests(unittest.TestCase):
    def test_storyboard_without_provider_creates_manual_image_placeholders(self):
        with tempfile.TemporaryDirectory() as folder:
            with (
                patch.object(auto_producer_api, "OUT", Path(folder)),
                patch.object(auto_producer_api, "POLLINATIONS_KEY", ""),
                patch.object(auto_producer_api, "split_script", return_value=["Scene one", "Scene two", "Scene three", "Scene four"]),
                patch.object(auto_producer_api, "visual_prompt", return_value="cinematic scene"),
            ):
                request = auto_producer_api.StoryboardRequest(script="A complete story with enough words for storyboard generation.", scene_count=4, aspect_ratio="9:16")
                result = auto_producer_api.create_storyboard(request)
                self.assertEqual(len(result["scenes"]), 4)
                self.assertTrue(all(scene["status"] == "needs_image" for scene in result["scenes"]))
                for scene in result["scenes"]:
                    image = Path(folder) / result["job_id"] / f"scene_{scene['id']}.png"
                    self.assertTrue(image.is_file())
                    with Image.open(image) as opened:
                        self.assertEqual(opened.size, (768, 1365))

    def test_ai_image_provider_failure_falls_back_to_manual_placeholders(self):
        with tempfile.TemporaryDirectory() as folder:
            with (
                patch.object(auto_producer_api, "OUT", Path(folder)),
                patch.object(auto_producer_api, "POLLINATIONS_KEY", "configured-key"),
                patch.object(auto_producer_api, "split_script", return_value=["Scene one", "Scene two", "Scene three", "Scene four"]),
                patch.object(auto_producer_api, "visual_prompt", return_value="cinematic scene"),
                patch.object(auto_producer_api, "make_ai_image", side_effect=RuntimeError("provider unavailable")),
            ):
                request = auto_producer_api.StoryboardRequest(script="A complete story with enough words for storyboard generation.", scene_count=4, aspect_ratio="16:9")
                result = auto_producer_api.create_storyboard(request)
                self.assertTrue(all(scene["status"] == "needs_image" for scene in result["scenes"]))
                for scene in result["scenes"]:
                    self.assertTrue((Path(folder) / result["job_id"] / f"scene_{scene['id']}.png").is_file())

    def test_storyboard_renderer_blocks_unreplaced_manual_placeholders(self):
        with tempfile.TemporaryDirectory() as folder:
            job_id = "b" * 32
            project = Path(folder) / job_id
            project.mkdir()
            (project / "storyboard.json").write_text(json.dumps({"job_id": job_id, "scenes": [{"id": 1, "status": "needs_image"}]}), encoding="utf-8")
            with patch.object(auto_producer_api, "OUT", Path(folder)):
                with self.assertRaises(auto_producer_api.HTTPException) as raised:
                    auto_producer_api.render_storyboard(job_id)
            self.assertEqual(raised.exception.status_code, 400)


class TimelineClipGroupingTests(unittest.TestCase):
    def test_group_id_is_preserved_when_timeline_clip_is_serialized(self):
        clip = TimelineClip(clip_id="clip-a", kind="video", start=0, duration=3, group_id="group-123")
        self.assertEqual(clip.model_dump()["group_id"], "group-123")

    def test_group_id_rejects_unsafe_characters(self):
        with self.assertRaises(ValueError):
            TimelineClip(clip_id="clip-a", kind="video", start=0, duration=3, group_id="group/unsafe")


class AIImageProviderReliabilityTests(unittest.TestCase):
    def test_transient_provider_failure_retries_and_saves_valid_image(self):
        import tempfile
        from io import BytesIO
        from pathlib import Path
        from unittest.mock import patch
        from PIL import Image
        import auto_producer_api as backend

        buffer = BytesIO()
        Image.effect_noise((128, 128), 100).convert("RGB").save(buffer, format="PNG")
        payload = buffer.getvalue()
        response = SimpleNamespace(
            status_code=200,
            headers={"content-type": "image/png"},
            content=payload,
            raise_for_status=lambda: None,
        )
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "scene.png"
            with patch.object(backend, "POLLINATIONS_KEY", "test-key"), \
                 patch.object(backend.requests, "get", side_effect=[backend.requests.ConnectionError("temporary"), response]) as get, \
                 patch.object(backend.time, "sleep"):
                backend.make_ai_image("test prompt", target, 128, 128)
            self.assertEqual(get.call_count, 2)
            self.assertEqual(target.read_bytes(), payload)

    def test_non_image_provider_response_does_not_create_scene_file(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import auto_producer_api as backend

        response = SimpleNamespace(
            status_code=200,
            headers={"content-type": "text/html"},
            content=b"x" * 6000,
            raise_for_status=lambda: None,
        )
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "scene.png"
            with patch.object(backend, "POLLINATIONS_KEY", "test-key"), \
                 patch.object(backend.requests, "get", return_value=response):
                with self.assertRaisesRegex(RuntimeError, "did not return an image"):
                    backend.make_ai_image("test prompt", target, 128, 128)
            self.assertFalse(target.exists())

class CharacterBibleRegenerationTests(unittest.TestCase):
    def test_speaker_gets_only_matching_character_entry(self):
        bible = "Zaid: 28, short black hair, navy coat.\nAmina: 25, long dark hair, emerald dress."
        details = auto_producer_api.character_details_for_speaker(bible, "Amina")
        self.assertEqual(details, "Amina: 25, long dark hair, emerald dress.")
        self.assertNotIn("Zaid:", details)

    def test_unknown_speaker_falls_back_to_full_character_bible(self):
        bible = "Zaid: 28, navy coat.\nAmina: 25, emerald dress."
        self.assertEqual(auto_producer_api.character_details_for_speaker(bible, "Narrator"), bible)

    def test_speaker_match_is_case_insensitive(self):
        bible = "Zaid: 28, navy coat."
        self.assertEqual(auto_producer_api.character_details_for_speaker(bible, "ZAID"), bible)

    def test_regenerated_scene_prompt_keeps_project_character_description(self):
        bible = "Zaid: 28 years old, short black hair, navy sherwani, small scar on left eyebrow."
        prompt = apply_character_bible("A close-up of Zaid entering the palace.", bible)
        self.assertIn("PROJECT CHARACTER BIBLE", prompt)
        self.assertIn(bible, prompt)

    def test_character_bible_is_not_duplicated_in_prompt(self):
        prompt = "Scene prompt. PROJECT CHARACTER BIBLE (preserve these details exactly across every scene): Zaid, navy sherwani."
        self.assertEqual(apply_character_bible(prompt, "Zaid, navy sherwani."), prompt)

    def test_empty_character_description_leaves_prompt_unchanged(self):
        prompt = "A wide shot of a palace courtyard."
        self.assertEqual(apply_character_bible(prompt, "  "), prompt)



class BoundedUploadReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_upload_reader_requests_only_limit_plus_one_byte(self):
        class FakeUpload:
            def __init__(self):
                self.requested = None
            async def read(self, size):
                self.requested = size
                return b"abc"
        upload = FakeUpload()
        payload = await read_upload_limited(upload, 3, "Test file")
        self.assertEqual(payload, b"abc")
        self.assertEqual(upload.requested, 4)

    async def test_upload_reader_rejects_oversized_payload(self):
        from fastapi import HTTPException
        class FakeUpload:
            async def read(self, size):
                return b"abcd"
        with self.assertRaises(HTTPException) as raised:
            await read_upload_limited(FakeUpload(), 3, "Test file")
        self.assertEqual(raised.exception.status_code, 413)

    async def test_upload_reader_rejects_empty_payload(self):
        from fastapi import HTTPException
        class FakeUpload:
            async def read(self, size):
                return b""
        with self.assertRaises(HTTPException) as raised:
            await read_upload_limited(FakeUpload(), 3, "Test file")
        self.assertEqual(raised.exception.status_code, 413)
