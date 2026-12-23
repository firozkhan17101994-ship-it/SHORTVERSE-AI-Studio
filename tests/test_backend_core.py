import unittest

from auto_producer_api import ProduceRequest, get_character_anchor, split_script, visual_prompt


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
