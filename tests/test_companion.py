import unittest
from pathlib import Path

from harness.companion import (
    MOOD_IDS,
    catalog,
    normalize_options,
    parse_reply,
    system_prompt,
)
from harness.config import Config
from harness.web import chat_messages

STATIC = Path(__file__).resolve().parents[1] / "harness" / "static" / "companion"


class CompanionCatalogTests(unittest.TestCase):
    def test_at_least_thirty_moods(self):
        self.assertGreaterEqual(len(MOOD_IDS), 30)
        data = catalog()
        self.assertGreaterEqual(len(data["moods"]), 30)
        self.assertEqual(data["name"], "NICO")

    def test_every_mood_has_a_portrait(self):
        missing = [mid for mid in MOOD_IDS if not (STATIC / "moods" / f"{mid}.jpg").is_file()]
        self.assertEqual(missing, [])

    def test_idle_video_and_background(self):
        self.assertTrue((STATIC / "idle.mp4").is_file())
        self.assertTrue((STATIC / "bg.jpg").is_file())


class CompanionPromptTests(unittest.TestCase):
    def test_system_prompt_has_moods_and_snark(self):
        text = system_prompt({"name": "NICO", "user_name": "boss", "snark": "nuclear"})
        self.assertIn("NICO", text)
        self.assertIn("boss", text)
        self.assertIn("MOOD:", text)
        self.assertIn("idle", text)
        self.assertIn("neon", text)
        self.assertIn("Relentless", text)
        self.assertIn("Never mention being an AI", text)
        self.assertIn("attached images or video stills", text)

    def test_normalize_clamps(self):
        opt = normalize_options(
            {"snark": "nope", "verbosity": "essay", "temperature": 9, "locked_mood": "banana"}
        )
        self.assertEqual(opt["snark"], "classic")
        self.assertEqual(opt["verbosity"], "normal")
        self.assertEqual(opt["locked_mood"], "idle")
        self.assertLessEqual(opt["temperature"], 1.4)

    def test_parse_reply_strips_mood(self):
        mood, spoken = parse_reply("MOOD: smirk\nEasy, pal. I already knew.")
        self.assertEqual(mood, "smirk")
        self.assertEqual(spoken, "Easy, pal. I already knew.")
        self.assertNotIn("MOOD", spoken)

    def test_parse_reply_locked_overrides(self):
        mood, spoken = parse_reply("MOOD: laugh\nHa.", locked="deadpan")
        self.assertEqual(mood, "deadpan")
        self.assertEqual(spoken, "Ha.")

    def test_parse_reply_unknown_mood_stays_idle(self):
        mood, spoken = parse_reply("MOOD: exploding\nBoom.")
        self.assertEqual(mood, "idle")
        self.assertEqual(spoken, "Boom.")

    def test_chat_messages_override(self):
        cfg = Config().apply_profile("tiny")
        msgs = chat_messages(
            cfg,
            [{"role": "user", "content": "hey"}],
            system_override=system_prompt({"user_name": "pal"}),
        )
        self.assertEqual(msgs[0]["role"], "system")
        self.assertIn("leather jacket", msgs[0]["content"])
        self.assertIn("hey", msgs[-1]["content"])
        self.assertNotIn("helpful assistant", msgs[0]["content"])

    def test_companion_keeps_attached_image(self):
        import base64

        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
        )
        b64 = base64.b64encode(png).decode()
        cfg = Config().apply_profile("tiny")
        msgs = chat_messages(
            cfg,
            [{"role": "user", "content": "what is this?"}],
            system_override=system_prompt({}),
            attachments=[
                {"name": "dot.png", "kind": "image", "text": "", "images": [{"mime": "image/png", "data": b64}]}
            ],
        )
        user = msgs[-1]
        self.assertIsInstance(user["content"], list)
        self.assertIn("image_url", [p["type"] for p in user["content"]])
        self.assertIn("look at them", msgs[0]["content"].lower())


if __name__ == "__main__":
    unittest.main()
