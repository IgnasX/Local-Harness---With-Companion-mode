import tempfile
import threading
import unittest
from pathlib import Path

from harness.client import ChatResult, ClientError
from harness.config import Config
from harness.loop import Agent


class ScriptClient:
    def __init__(self, replies: list[ChatResult | str | Exception]):
        self.replies = list(replies)
        self.calls = []
        self.kwargs = []

    def chat(self, model, messages, **kwargs):
        self.calls.append(messages)
        self.kwargs.append(kwargs)
        if not self.replies:
            raise AssertionError("script exhausted")
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, str):
            return ChatResult(content=item)
        return item


class LoopTests(unittest.TestCase):
    def test_write_and_done(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy", profile="tiny", max_steps=8)
            cfg = cfg.apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            client = ScriptClient(
                [
                    "call: write path=hello.txt\nhello\n",
                    "call: done summary=Wrote hello.txt\n",
                ]
            )
            result = Agent(cfg, client=client, printer=lambda _s: None).run("write hello")
            self.assertTrue(result.ok)
            self.assertEqual((ws / "hello.txt").read_text(encoding="utf-8").strip(), "hello")
            self.assertIn("Wrote hello", result.summary)

    def test_agent_stream_keeps_code_in_tools_not_chat(self):
        from harness.client import StreamEvent

        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            events = []

            class StreamClient:
                def __init__(self):
                    self.n = 0

                def stream(self, *a, **k):
                    self.n += 1
                    if self.n == 1:
                        yield StreamEvent(kind="think", text="planning the page")
                        yield StreamEvent(kind="token", text="call: write path=x.html\n<html>secret</html>\n")
                        yield StreamEvent(kind="done")
                    else:
                        yield StreamEvent(kind="token", text="call: done summary=Wrote x.html\n")
                        yield StreamEvent(kind="done")

            result = Agent(
                cfg,
                client=StreamClient(),
                printer=lambda _s: None,
                live=events.append,
            ).run("make a website")
            self.assertTrue(result.ok)
            self.assertTrue((ws / "x.html").is_file())
            thinks = [e for e in events if e.get("type") == "think"]
            files = [e for e in events if e.get("type") == "file"]
            leaked = [e for e in events if e.get("type") == "token" and "secret" in str(e.get("text") or "")]
            self.assertTrue(thinks)
            self.assertTrue(files)
            self.assertFalse(leaked)

    def test_live_emits_write_file(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            events = []
            client = ScriptClient(
                [
                    "call: write path=hello.txt\nhello from agent\n",
                    "call: done summary=Wrote hello.txt\n",
                ]
            )
            result = Agent(
                cfg,
                client=client,
                printer=lambda _s: None,
                live=events.append,
            ).run("write hello")
            self.assertTrue(result.ok)
            files = [e for e in events if e.get("type") == "file"]
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0]["path"], "hello.txt")
            self.assertIn("hello from agent", files[0]["content"])

    def test_bash_asker_declined(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            cfg.ask_bash = True
            client = ScriptClient(
                [
                    "call: bash command=ls\n",
                    "call: done summary=skipped shell\n",
                ]
            )
            result = Agent(cfg, client=client, printer=lambda _s: None, bash_asker=lambda _c: False).run("list")
            self.assertTrue(result.ok)
            self.assertIn("skipped shell", result.summary)

    def test_repair_then_done(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            client = ScriptClient(
                [
                    "Hmm, I should maybe create a file I guess?",
                    "call: done summary=nothing to do\n",
                ]
            )
            result = Agent(cfg, client=client, printer=lambda _s: None).run("noop")
            self.assertTrue(result.ok)
            self.assertEqual(result.summary, "nothing to do")

    def test_long_prose_skips_repair(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            body = "Here is the module you asked for.\n\n" + ("x" * 160)
            client = ScriptClient([body])
            result = Agent(cfg, client=client, printer=lambda _s: None).run("explain the approach")
            self.assertTrue(result.ok)
            self.assertIn("Here is the module", result.summary)
            self.assertTrue(result.emit_summary)
            self.assertEqual(len(client.calls), 1)

    def test_code_fence_skips_repair(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            client = ScriptClient(["```python\nprint(1)\n```"])
            result = Agent(cfg, client=client, printer=lambda _s: None).run("code")
            self.assertTrue(result.ok)
            self.assertIn("print(1)", result.summary)
            self.assertEqual(len(client.calls), 1)

    def test_empty_after_repairs_errors(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            client = ScriptClient(["nope", "still no", ""])
            result = Agent(cfg, client=client, printer=lambda _s: None).run("do it")
            self.assertFalse(result.ok)
            self.assertIn("tool call", result.error)

    def test_repeat_stops(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            client = ScriptClient(
                [
                    "call: bash command=date\n",
                    "call: bash command=date\n",
                    "call: bash command=date\n",
                ]
            )
            result = Agent(cfg, client=client, printer=lambda _s: None).run("loop")
            self.assertFalse(result.ok)
            self.assertIn("repeating", result.error)

    def test_bash_ls_variants_keep_going(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            client = ScriptClient(
                [
                    "call: bash command=ls -la\n",
                    "call: bash command=ls -la desktop/\n",
                    "call: glob pattern=**/*website*\n",
                    "call: write path=nas/index.html\n<html>nas</html>\n",
                    "call: done summary=Wrote NAS site\n",
                ]
            )
            result = Agent(cfg, client=client, printer=lambda _s: None).run("make a NAS website")
            self.assertTrue(result.ok)
            self.assertTrue((ws / "nas" / "index.html").is_file())
            nudged = " ".join(str(m.get("content") or "") for m in client.calls[1])
            self.assertIn("Stop inspecting", nudged)

    def test_bash_abs_outside_errors(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            client = ScriptClient(
                [
                    "call: bash command=ls /home/ignasxai/Desktop/linux-commons/\n",
                    "call: done summary=stayed in workspace\n",
                ]
            )
            result = Agent(cfg, client=client, printer=lambda _s: None).run("inspect")
            self.assertTrue(result.ok)
            self.assertIn("escapes workspace", result.steps[0].results[0][1])

    def test_tilde_reads_stop_outside_workspace(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            client = ScriptClient(
                [
                    "call: read path=~/Desktop/message.txt\n"
                    "call: read path=~/Desktop/note.txt\n"
                    "call: read path=~/desktop/cat_story.txt\n",
                    "call: done summary=should not run\n",
                ]
            )
            result = Agent(cfg, client=client, printer=lambda _s: None).run("read desktop notes")
            self.assertFalse(result.ok)
            self.assertIn("outside workspace", result.error)
            self.assertIn("outside the workspace", result.summary)
            self.assertEqual(len(result.steps), 1)

    def test_repeat_read_variants_keep_going(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "note.txt").write_text("hi\n", encoding="utf-8")
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            client = ScriptClient(
                [
                    "call: read path=note.txt\n",
                    "call: read path=./note.txt\n",
                    "call: read path=note.txt\n",
                    "call: done summary=read it\n",
                ]
            )
            result = Agent(cfg, client=client, printer=lambda _s: None).run("read note")
            self.assertTrue(result.ok)
            self.assertIn("read it", result.summary)

    def test_python_twice_is_validation_not_a_loop(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "ok.py").write_text("print(1)\n", encoding="utf-8")
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            client = ScriptClient(
                [
                    "call: bash command=python3 ok.py\n",
                    "call: bash command=python3 ok.py\n",
                    "call: done summary=validated with python\n",
                ]
            )
            result = Agent(cfg, client=client, printer=lambda _s: None).run("validate")
            self.assertTrue(result.ok)
            self.assertIn("validated", result.summary)

    def test_inspect_streak_stops(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            cfg.max_steps = 12
            replies = [f"call: read path=file{i}.txt\n" for i in range(10)]
            client = ScriptClient(replies)
            result = Agent(cfg, client=client, printer=lambda _s: None).run("wander")
            self.assertFalse(result.ok)
            self.assertIn("inspecting", result.error)
            self.assertEqual(len(result.steps), 4)
            self.assertIn("look-around", result.summary)

    def test_inspect_nudge_then_write(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            cfg.max_steps = 8
            client = ScriptClient(
                [
                    "call: ls path=.\n",
                    "call: read path=ai-forumas/index.html\n",
                    "call: write path=nas/index.html\n<html>nas</html>\n",
                    "call: done summary=Wrote NAS site\n",
                ]
            )
            result = Agent(cfg, client=client, printer=lambda _s: None).run("make a NAS website")
            self.assertTrue(result.ok)
            self.assertTrue((ws / "nas" / "index.html").is_file())
            second = " ".join(str(m.get("content") or "") for m in client.calls[1])
            self.assertIn("Stop inspecting", second)
            self.assertIn("line protocol", second)

    def test_repair_switches_off_native_tools(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("large")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            client = ScriptClient(
                [
                    "not a tool call",
                    "call: write path=nas/index.html\n<html>ok</html>\n",
                    "call: done summary=Wrote nas\n",
                ]
            )
            result = Agent(cfg, client=client, printer=lambda _s: None).run("make a NAS website")
            self.assertTrue(result.ok)
            self.assertIsNone(client.kwargs[1].get("tools"))
            self.assertIsNone(client.kwargs[1].get("extra"))

    def test_html_dump_writes_file_not_chat(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            html = "<!DOCTYPE html>\n<html><body><h1>NAS dashboard</h1><p>shares</p></body></html>"
            client = ScriptClient([html])
            result = Agent(cfg, client=client, printer=lambda _s: None).run("make a NAS website")
            self.assertTrue(result.ok)
            self.assertTrue((ws / "nas-dashboard.html").is_file())
            self.assertIn("NAS dashboard", (ws / "nas-dashboard.html").read_text(encoding="utf-8"))
            self.assertIn("Wrote", result.summary)
            self.assertNotIn("<html>", result.summary)

    def test_empty_write_asks_for_body(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            client = ScriptClient(
                [
                    "call: write path=nas-dashboard.html\n",
                    "call: write path=nas-dashboard.html\n<!DOCTYPE html>\n<html><body>NAS</body></html>\n",
                    "call: done summary=Wrote dashboard\n",
                ]
            )
            result = Agent(cfg, client=client, printer=lambda _s: None).run("make a NAS website")
            self.assertTrue(result.ok)
            self.assertIn("NAS", (ws / "nas-dashboard.html").read_text(encoding="utf-8"))
            second = " ".join(str(m.get("content") or "") for m in client.calls[1])
            self.assertIn("empty", second.lower())

    def test_empty_repair_disables_thinking(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("large")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            client = ScriptClient(
                [
                    "",
                    "call: write path=index.html\n<html>ok</html>\n",
                    "call: done summary=Wrote it\n",
                ]
            )
            result = Agent(cfg, client=client, printer=lambda _s: None).run("make a website")
            self.assertTrue(result.ok)
            self.assertEqual(
                client.kwargs[1].get("extra"),
                {"chat_template_kwargs": {"enable_thinking": False}},
            )

    def test_thinking_tool_call_is_used(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            client = ScriptClient(
                [
                    ChatResult(
                        content="",
                        thinking='call: write path=nas/index.html\n<html>from think</html>\n',
                    ),
                    "call: done summary=Wrote from thinking\n",
                ]
            )
            result = Agent(cfg, client=client, printer=lambda _s: None).run("make nas site")
            self.assertTrue(result.ok)
            self.assertIn("from think", (ws / "nas" / "index.html").read_text(encoding="utf-8"))

    def test_create_task_long_plan_is_repaired(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            plan = "I will build a NAS dashboard with shares, disks, and users. " * 4
            client = ScriptClient(
                [
                    plan,
                    "call: write path=index.html\n<html>nas</html>\n",
                    "call: done summary=Wrote it\n",
                ]
            )
            result = Agent(cfg, client=client, printer=lambda _s: None).run("create a NAS website")
            self.assertTrue(result.ok)
            self.assertGreaterEqual(len(client.calls), 2)

    def test_native_tools(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "a.txt").write_text("payload", encoding="utf-8")
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("large")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            native = ChatResult(
                content="",
                tool_calls=[
                    {
                        "id": "1",
                        "type": "function",
                        "function": {"name": "read", "arguments": '{"path": "a.txt"}'},
                    }
                ],
            )
            client = ScriptClient(
                [native, "call: done summary=payload seen\n"]
            )
            result = Agent(cfg, client=client, printer=lambda _s: None).run("read it")
            self.assertTrue(result.ok)
            self.assertIn("payload", result.steps[0].results[0][1])
            second = client.calls[1]
            tool_msgs = [m for m in second if m.get("role") == "tool"]
            self.assertTrue(tool_msgs)
            self.assertEqual(tool_msgs[0]["tool_call_id"], "1")
            self.assertIn("payload", tool_msgs[0]["content"])
            self.assertFalse(
                any(m.get("role") == "user" and "Tool results:" in str(m.get("content")) for m in second)
            )

    def test_cancel_stops_between_steps(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            cancel = threading.Event()

            class FlagClient(ScriptClient):
                def chat(self, model, messages, **kwargs):
                    result = super().chat(model, messages, **kwargs)
                    cancel.set()
                    return result

            client = FlagClient(
                [
                    "call: write path=hello.txt\nhello\n",
                    "call: done summary=should not run\n",
                ]
            )
            result = Agent(cfg, client=client, printer=lambda _s: None, cancel=cancel).run("write")
            self.assertFalse(result.ok)
            self.assertEqual(result.error, "stopped")
            self.assertEqual((ws / "hello.txt").read_text(encoding="utf-8").strip(), "hello")
            self.assertEqual(len(client.calls), 1)

    def test_line_protocol_stays_text(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            client = ScriptClient(
                [
                    "call: write path=hello.txt\nhello\n",
                    "call: done summary=Wrote hello.txt\n",
                ]
            )
            Agent(cfg, client=client, printer=lambda _s: None).run("write hello")
            second = client.calls[1]
            self.assertTrue(any(m.get("role") == "user" and "Tool results:" in str(m.get("content")) for m in second))
            self.assertFalse(any(m.get("role") == "tool" for m in second))

    def test_native_json_fail_falls_back(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("large")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            client = ScriptClient(
                [
                    ClientError(
                        "HTTP 500 from http://127.0.0.1:13305/api/v1/chat/completions: "
                        "Failed to parse tool call arguments as JSON: [json.exception.parse_error.101]"
                    ),
                    "call: write path=page.html\n<html>ok</html>\n",
                    "call: done summary=Wrote page.html\n",
                ]
            )
            result = Agent(cfg, client=client, printer=lambda _s: None).run("make html")
            self.assertTrue(result.ok)
            self.assertEqual((ws / "page.html").read_text(encoding="utf-8").strip(), "<html>ok</html>")
            self.assertIsNone(client.kwargs[1].get("tools"))


if __name__ == "__main__":
    unittest.main()
