import os
import tempfile
import unittest

from harness import library


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["HARNESS_LIBRARY"] = self.tmp.name

    def tearDown(self):
        os.environ.pop("HARNESS_LIBRARY", None)
        self.tmp.cleanup()

    def test_save_list_rename_delete(self):
        chat = library.save_chat(
            "abc123",
            {"id": "abc123", "title": "", "messages": [{"role": "user", "content": "hello vault"}]},
        )
        self.assertEqual(chat["id"], "abc123")
        rows = library.list_chats()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "hello vault")
        renamed = library.rename_chat("abc123", "Vault notes")
        self.assertEqual(renamed["title"], "Vault notes")
        self.assertEqual(library.get_chat("abc123")["title"], "Vault notes")
        self.assertTrue(library.delete_chat("abc123"))
        self.assertEqual(library.list_chats(), [])

    def test_keeps_renamed_flag(self):
        chat = library.save_chat(
            "r1",
            {"id": "r1", "title": "custom", "renamed": True, "messages": [{"role": "user", "content": "hi"}]},
        )
        self.assertTrue(chat.get("renamed"))
        loaded = library.get_chat("r1")
        self.assertTrue(loaded.get("renamed"))
        self.assertEqual(loaded["title"], "custom")

    def test_rejects_bad_id(self):
        with self.assertRaises(ValueError):
            library.save_chat("../etc", {"messages": []})

    def test_keeps_assistant_model(self):
        chat = library.save_chat(
            "m1",
            {
                "id": "m1",
                "messages": [
                    {"role": "user", "content": "hi"},
                    {"role": "assistant", "content": "hello", "model": "google/gemma-3-1b"},
                    {"role": "assistant", "content": "also", "model": "x" * 400},
                    {"role": "user", "content": "later", "model": "should-not-keep"},
                ],
            },
        )
        msgs = chat["messages"]
        self.assertEqual(msgs[1]["model"], "google/gemma-3-1b")
        self.assertEqual(len(msgs[2]["model"]), 200)
        self.assertNotIn("model", msgs[3])

    def test_keeps_message_timestamp(self):
        chat = library.save_chat(
            "t1",
            {
                "id": "t1",
                "messages": [
                    {"role": "user", "content": "hi", "ts": 1700000000000},
                    {"role": "assistant", "content": "yo", "ts": "nope"},
                ],
            },
        )
        self.assertEqual(chat["messages"][0]["ts"], 1700000000000)
        self.assertNotIn("ts", chat["messages"][1])

    def test_keeps_thinking_and_steps(self):
        chat = library.save_chat(
            "th1",
            {
                "id": "th1",
                "messages": [
                    {"role": "user", "content": "hi"},
                    {
                        "role": "assistant",
                        "content": "ok",
                        "thinking": "consider the vault",
                        "steps": ["waiting on gemma…", "searched vault"],
                    },
                ],
            },
        )
        asst = chat["messages"][1]
        self.assertEqual(asst["thinking"], "consider the vault")
        self.assertEqual(asst["steps"], ["waiting on gemma…", "searched vault"])

    def test_keeps_speed(self):
        chat = library.save_chat(
            "sp1",
            {
                "id": "sp1",
                "messages": [
                    {"role": "user", "content": "hi"},
                    {
                        "role": "assistant",
                        "content": "ok",
                        "speed": {"tps": 42.18, "tokens": 318, "elapsed_ms": 7520, "source": "timings"},
                    },
                ],
            },
        )
        speed = chat["messages"][1]["speed"]
        self.assertEqual(speed["tps"], 42.2)
        self.assertEqual(speed["tokens"], 318)
        self.assertEqual(speed["source"], "timings")


if __name__ == "__main__":
    unittest.main()
