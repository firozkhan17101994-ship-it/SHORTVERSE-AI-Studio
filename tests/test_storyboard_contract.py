import unittest

from auto_producer_api import (
    apply_character_profiles,
    get_character_anchor,
    split_script,
    visual_prompt,
)


class StoryboardContractTests(unittest.TestCase):
    def test_script_is_grouped_into_requested_scene_count(self):
        scenes = split_script("First. Second. Third. Fourth.", 2)
        self.assertEqual(len(scenes), 2)
        self.assertIn("First.", scenes[0])
        self.assertIn("Fourth.", scenes[1])

    def test_character_bible_is_preserved_in_anchor(self):
        anchor = get_character_anchor(
            "Ali enters the room.",
            "Ali: middle-aged man, navy coat",
        )
        self.assertIn("Ali: middle-aged man, navy coat", anchor)

    def test_visual_prompt_respects_requested_aspect_ratio(self):
        portrait = visual_prompt("A traveller enters a city.", 1, 4, "9:16", "same traveller")
        landscape = visual_prompt("A traveller enters a city.", 1, 4, "16:9", "same traveller")
        self.assertIn("vertical portrait 9:16 composition", portrait)
        self.assertIn("wide cinematic 16:9 composition", landscape)

    def test_only_named_scene_characters_are_appended(self):
        profiles = [
            {"name": "Ali", "age": "35", "appearance": "dark hair",
             "clothing": "navy coat", "role": "traveller"},
            {"name": "Sara", "age": "28", "appearance": "brown eyes",
             "clothing": "green scarf", "role": "guide"},
        ]
        prompt = apply_character_profiles("Scene: Ali enters the market.", profiles,
                                          "Ali enters the market.")
        self.assertIn("Ali (age: 35", prompt)
        self.assertNotIn("Sara (", prompt)

    def test_character_name_matching_uses_word_boundaries(self):
        profiles = [
            {"name": "Ali", "age": "35", "appearance": "", "clothing": "", "role": ""},
        ]
        prompt = apply_character_profiles("Scene: Alice walks.", profiles, "Alice walks.")
        self.assertEqual(prompt, "Scene: Alice walks.")


if __name__ == "__main__":
    unittest.main()
