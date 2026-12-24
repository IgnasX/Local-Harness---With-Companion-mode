import tempfile
import unittest
from pathlib import Path

from harness import yaml
from harness.config import Config, load, save


class YamlTests(unittest.TestCase):
    def test_roundtrip(self):
        data = {"endpoint": "http://127.0.0.1:1234/v1", "tools": ["read", "bash"], "allow_net": False}
        text = yaml.safe_dump(data)
        back = yaml.safe_load(text)
        self.assertEqual(back["endpoint"], data["endpoint"])
        self.assertEqual(back["tools"], data["tools"])
        self.assertIs(back["allow_net"], False)

    def test_save_load(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.yaml"
            cfg = Config(model="google/gemma-3-1b").apply_profile("large")
            cfg.model = "google/gemma-3-1b"
            save(cfg, path)
            loaded = load(path)
            self.assertEqual(loaded.profile, "large")
            self.assertEqual(loaded.max_steps, 32)
            self.assertIn("edit", loaded.tools)
            self.assertEqual(loaded.model, "google/gemma-3-1b")

    def test_reprofile_keeps_model_and_workspace(self):
        cfg = Config(model="qwen/qwen3.8-27b", workspace="/vault", profile="tiny")
        cfg = cfg.apply_profile("large")
        self.assertEqual(cfg.model, "qwen/qwen3.8-27b")
        self.assertEqual(cfg.workspace, "/vault")
        self.assertEqual(cfg.profile, "large")
        self.assertIn("edit", cfg.tools)
        self.assertEqual(cfg.protocol, "native")


if __name__ == "__main__":
    unittest.main()
