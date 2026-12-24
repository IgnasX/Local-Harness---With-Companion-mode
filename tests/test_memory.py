import os
import tempfile
import unittest
from pathlib import Path

from harness import library, memory


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["HARNESS_MEMORY"] = str(Path(self.tmp.name) / "memory.json")
        os.environ["HARNESS_LIBRARY"] = str(Path(self.tmp.name) / "lib")
        Path(os.environ["HARNESS_LIBRARY"]).mkdir()

    def tearDown(self):
        os.environ.pop("HARNESS_MEMORY", None)
        os.environ.pop("HARNESS_LIBRARY", None)
        self.tmp.cleanup()

    def test_learn_and_retrieve(self):
        added = memory.learn_from_text("My name is Ignas. I prefer concise replies. Remember that this vault is Traveller.")
        self.assertTrue(added)
        hits = memory.retrieve_facts("what is my name", limit=8)
        blob = " ".join(f["text"].lower() for f in hits)
        self.assertIn("ignas", blob)

    def test_search_past_chats(self):
        library.save_chat(
            "c1",
            {"id": "c1", "title": "Nida trip", "messages": [{"role": "user", "content": "plan dawn photos in Nida"}]},
        )
        hits = memory.search_chats("nida photos")
        self.assertEqual(hits[0]["id"], "c1")

    def test_forget(self):
        fact = memory.remember("User uses Vulkan")
        self.assertTrue(memory.forget(fact["id"]))
        self.assertEqual(memory.list_facts(), [])


if __name__ == "__main__":
    unittest.main()
