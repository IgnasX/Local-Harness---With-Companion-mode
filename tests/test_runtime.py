import unittest

from harness.config import Config, DEFAULT_ENDPOINTS
from harness.probe import ProbeResult, best
from harness.runtime import (
    apply_backend,
    lemonade_loaded_ids,
    lemonade_root,
    parse_lemonade_models,
)


class LemonadeParseTests(unittest.TestCase):
    def test_root_strips_api_v1(self):
        self.assertEqual(lemonade_root("http://127.0.0.1:13305/api/v1"), "http://127.0.0.1:13305")
        self.assertEqual(lemonade_root("http://127.0.0.1:13305/v1"), "http://127.0.0.1:13305")

    def test_catalog_and_health(self):
        payload = {
            "object": "list",
            "data": [
                {
                    "id": "Qwen3.6-35B-A3B-MTP-GGUF",
                    "labels": ["chat", "vision", "tool-calling"],
                    "size": 22.1,
                    "downloaded": True,
                },
                {
                    "id": "nomic-embed",
                    "labels": ["embedding"],
                    "size": 0.5,
                },
            ],
        }
        health = {
            "model_loaded": "Qwen3.6-35B-A3B-MTP-GGUF",
            "all_models_loaded": [
                {"model_name": "Qwen3.6-35B-A3B-MTP-GGUF", "type": "llm", "loaded": True, "status": "ready"}
            ],
        }
        loaded = lemonade_loaded_ids(health)
        models = parse_lemonade_models(payload, loaded)
        by_id = {m.id: m for m in models}
        qwen = by_id["Qwen3.6-35B-A3B-MTP-GGUF"]
        self.assertTrue(qwen.loaded)
        self.assertTrue(qwen.vision)
        self.assertEqual(qwen.type, "llm")
        self.assertGreater(qwen.size_bytes, 20 * 1024**3)
        self.assertEqual(by_id["nomic-embed"].type, "embedding")
        self.assertFalse(by_id["nomic-embed"].loaded)

    def test_default_endpoint_listed(self):
        urls = dict(DEFAULT_ENDPOINTS)
        self.assertEqual(urls["lemonade"], "http://127.0.0.1:13305/api/v1")

    def test_best_prefers_named_provider(self):
        results = [
            ProbeResult(ok=True, provider="lmstudio", endpoint="http://127.0.0.1:1234/v1", models=["a"]),
            ProbeResult(
                ok=True,
                provider="lemonade",
                endpoint="http://127.0.0.1:13305/api/v1",
                models=["Qwen3.6-35B-A3B-MTP-GGUF"],
            ),
        ]
        hit = best(results, preferred="lemonade")
        self.assertEqual(hit.provider, "lemonade")
        self.assertEqual(best(results).provider, "lmstudio")

    def test_apply_backend_lemonade(self):
        cfg = Config(provider="lmstudio", endpoint="http://127.0.0.1:1234/v1", api_key="local")
        apply_backend(cfg, provider="lemonade")
        self.assertEqual(cfg.provider, "lemonade")
        self.assertEqual(cfg.endpoint, dict(DEFAULT_ENDPOINTS)["lemonade"])
        self.assertEqual(cfg.api_key, "lemonade")

    def test_apply_backend_from_port(self):
        cfg = Config()
        apply_backend(cfg, endpoint="http://127.0.0.1:13305/api/v1")
        self.assertEqual(cfg.provider, "lemonade")

    def test_apply_backend_leaves_lemonade(self):
        cfg = Config(provider="lemonade", endpoint="http://127.0.0.1:13305/api/v1", api_key="lemonade")
        apply_backend(cfg, provider="lmstudio")
        self.assertEqual(cfg.provider, "lmstudio")
        self.assertEqual(cfg.endpoint, dict(DEFAULT_ENDPOINTS)["lmstudio"])
        self.assertEqual(cfg.api_key, "local")


if __name__ == "__main__":
    unittest.main()
