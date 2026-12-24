import unittest

from harness.client import (
    ThinkFilter,
    completion_stats,
    delta_reasoning,
    delta_text,
    delta_tool_calls,
    merge_tool_deltas,
    parse_sse_data,
)
from harness.config import Config, DEFAULT_WEB_PORT
from harness.runtime import loaded_llm, parse_v1_models
from harness.web import (
    bind_in_use_message,
    chat_messages,
    cors_origin,
    friendly_error,
    is_our_hud,
    note_context,
    resolve_web_port,
    status_payload,
    stop_generation,
)


class ErrorCopyTests(unittest.TestCase):
    def test_tool_json_parse_is_short(self):
        blob = (
            "HTTP 500 from http://127.0.0.1:13305/api/v1/chat/completions: "
            '{"error":{"message":"Failed to parse tool call arguments as JSON: '
            + ("x" * 4000)
            + '"}}'
        )
        text = friendly_error(blob)
        self.assertLess(len(text), 500)
        self.assertIn("Agent uplink", text)

    def test_long_error_truncated(self):
        text = friendly_error("boom " * 400)
        self.assertIn("truncated error", text)


class SseTests(unittest.TestCase):
    def test_done(self):
        self.assertEqual(parse_sse_data("data: [DONE]"), {"_done": True})

    def test_token(self):
        line = 'data: {"choices":[{"delta":{"content":"Hi"}}]}'
        payload = parse_sse_data(line)
        self.assertEqual(delta_text(payload), "Hi")

    def test_ignore_comment(self):
        self.assertIsNone(parse_sse_data(": keep-alive"))

    def test_tool_call_deltas_merge(self):
        acc = []
        first = {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "1",
                                "function": {"name": "write", "arguments": '{"p'},
                            }
                        ]
                    }
                }
            ]
        }
        merge_tool_deltas(acc, delta_tool_calls(first))
        second = {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "function": {"arguments": 'ath":"a.py"}'}}
                        ]
                    }
                }
            ]
        }
        merge_tool_deltas(acc, delta_tool_calls(second))
        self.assertEqual(acc[0]["function"]["name"], "write")
        self.assertIn("a.py", acc[0]["function"]["arguments"])

    def test_reasoning_delta(self):
        line = 'data: {"choices":[{"delta":{"reasoning_content":"plan","content":null}}]}'
        payload = parse_sse_data(line)
        self.assertEqual(delta_reasoning(payload), "plan")
        self.assertEqual(delta_text(payload), "")

    def test_think_tags_split(self):
        filt = ThinkFilter()
        vis, th = filt.feed("hi <think>secret")
        self.assertEqual(vis, "hi ")
        self.assertEqual(th, "secret")
        vis, th = filt.feed(" plan</th")
        self.assertEqual(vis, "")
        self.assertEqual(th, " plan")
        vis, th = filt.feed("ink>bye")
        self.assertEqual(vis, "bye")
        self.assertEqual(th, "")

    def test_completion_stats_timings(self):
        stats = completion_stats(
            timings={"predicted_n": 200, "predicted_ms": 4000, "predicted_per_second": 50.0},
            elapsed_s=9,
        )
        self.assertEqual(stats["tokens"], 200)
        self.assertEqual(stats["tps"], 50.0)
        self.assertEqual(stats["source"], "timings")

    def test_completion_stats_usage_and_estimate(self):
        usage = completion_stats(usage={"completion_tokens": 80}, elapsed_s=2)
        self.assertEqual(usage["tokens"], 80)
        self.assertEqual(usage["tps"], 40.0)
        self.assertEqual(usage["source"], "usage")
        est = completion_stats(out_chars=40, elapsed_s=1)
        self.assertEqual(est["tokens"], 10)
        self.assertEqual(est["tps"], 10.0)
        self.assertEqual(est["source"], "est")


class ChatPrepTests(unittest.TestCase):
    def test_wraps_system(self):
        cfg = Config().apply_profile("tiny")
        msgs = chat_messages(cfg, [{"role": "user", "content": "hello"}])
        self.assertEqual(msgs[0]["role"], "system")
        self.assertEqual(msgs[-1]["content"], "hello")
        self.assertFalse(any(m["role"] == "tool" for m in msgs))

    def test_system_override_replaces_default(self):
        cfg = Config().apply_profile("tiny")
        msgs = chat_messages(
            cfg,
            [{"role": "user", "content": "hey"}],
            system_override="You are NICO.",
        )
        self.assertEqual(msgs[0]["content"], "You are NICO.")

    def test_note_context(self):
        cfg = Config().apply_profile("tiny")
        extra = note_context({"note": {"path": "Welcome.md", "content": "hello vault"}})
        msgs = chat_messages(cfg, [{"role": "user", "content": "sum it up"}], extra_system=extra)
        self.assertIn("Welcome.md", msgs[0]["content"])
        self.assertIn("hello vault", msgs[0]["content"])

    def test_status_shape(self):
        cfg = Config(model="x")
        data = status_payload(cfg)
        self.assertIn("models", data)
        self.assertIn("hardware", data)
        self.assertIn("endpoint", data)
        self.assertIn("clock", data)
        self.assertIn("backends", data)
        self.assertIn("provider", data)
        self.assertRegex(data["clock"]["date"], r"^\d{4}-\d{2}-\d{2}$")


class WebPortTests(unittest.TestCase):
    def test_default_is_obscure(self):
        self.assertEqual(DEFAULT_WEB_PORT, 17411)
        self.assertNotEqual(DEFAULT_WEB_PORT, 7860)

    def test_resolve_explicit_is_fixed(self):
        args = type("A", (), {"port": 9001})()
        port, fixed = resolve_web_port(args, Config())
        self.assertEqual(port, 9001)
        self.assertTrue(fixed)

    def test_resolve_config_can_hop(self):
        args = type("A", (), {"port": None})()
        port, fixed = resolve_web_port(args, Config(web_port=17411))
        self.assertEqual(port, 17411)
        self.assertFalse(fixed)


class StopGenTests(unittest.TestCase):
    def test_unknown_id(self):
        self.assertFalse(stop_generation("nope"))
        self.assertFalse(stop_generation(""))


class HudReclaimTests(unittest.TestCase):
    def test_detects_harness_web(self):
        self.assertTrue(is_our_hud("python3 -m harness web"))
        self.assertTrue(is_our_hud("python3 -m harness web --open"))
        self.assertFalse(is_our_hud("python3 -m http.server 17411"))

    def test_hud_answers_false_when_nothing_listens(self):
        from harness.web import hud_answers

        self.assertFalse(hud_answers(1))


class BindErrorTests(unittest.TestCase):
    def test_lists_pid_and_other_port(self):
        text = bind_in_use_message("127.0.0.1", 7860, holders=[(7564, "python3 -m harness web")])
        self.assertIn("pid 7564", text)
        self.assertIn("kill 7564", text)
        self.assertIn("--port 7861", text)


class CorsTests(unittest.TestCase):
    def test_local_hud(self):
        self.assertEqual(cors_origin("http://127.0.0.1:7860"), "http://127.0.0.1:7860")
        self.assertEqual(cors_origin("http://localhost:7860"), "http://localhost:7860")

    def test_obsidian(self):
        self.assertEqual(cors_origin("app://obsidian.md"), "app://obsidian.md")

    def test_rejects_other_sites(self):
        self.assertIsNone(cors_origin("https://evil.example"))
        self.assertIsNone(cors_origin("*"))
        self.assertIsNone(cors_origin(None))


class RuntimeParseTests(unittest.TestCase):
    def test_v1_loaded_and_idle(self):
        payload = {
            "models": [
                {
                    "type": "llm",
                    "key": "google/gemma-3-1b",
                    "display_name": "Gemma 3 1B",
                    "loaded_instances": [{"id": "google/gemma-3-1b"}],
                    "size_bytes": 1,
                },
                {
                    "type": "llm",
                    "key": "liquid/lfm2.5-1.2b",
                    "display_name": "LFM",
                    "loaded_instances": [],
                    "size_bytes": 2,
                },
                {
                    "type": "embedding",
                    "key": "text-embedding-nomic-embed-text-v1.5",
                    "display_name": "embed",
                    "loaded_instances": [],
                },
            ]
        }
        models = parse_v1_models(payload)
        self.assertEqual(len(models), 3)
        self.assertTrue(models[0].loaded)
        self.assertFalse(models[1].loaded)
        self.assertEqual(loaded_llm(models), "google/gemma-3-1b")

    def test_v0_state_field(self):
        payload = {
            "data": [
                {"id": "liquid/lfm2.5-1.2b", "type": "llm", "state": "loaded"},
                {"id": "google/gemma-3-1b", "type": "llm", "state": "not-loaded"},
            ]
        }
        models = parse_v1_models(payload)
        self.assertEqual(loaded_llm(models), "liquid/lfm2.5-1.2b")


if __name__ == "__main__":
    unittest.main()

