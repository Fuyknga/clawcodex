import unittest
from display_profile import resolve


class DisplayContract(unittest.TestCase):
    def test_fallback(self):
        self.assertEqual(resolve({}, {}), {"brightness": 80, "autoplay": True, "footer": "Welcome"})

    def test_screen_override(self):
        self.assertIs(resolve({"autoplay": True}, {"autoplay": False})["autoplay"], False)

    def test_dark_mode(self):
        self.assertEqual(resolve({"brightness": 0}, {"brightness": None})["brightness"], 0)

    def test_blank_footer(self):
        self.assertEqual(resolve({"footer": "Hello"}, {"footer": ""})["footer"], "")

    def test_output_is_independent(self):
        site = {"footer": "Map", "music": "A"}
        screen = {"footer": None}
        result = resolve(site, screen)
        self.assertNotIn("music", result)
        self.assertEqual(result["footer"], "Map")
        result["footer"] = "Edited"
        self.assertEqual(site, {"footer": "Map", "music": "A"})
        self.assertEqual(screen, {"footer": None})
        self.assertEqual(resolve({}, {})["footer"], "Welcome")
