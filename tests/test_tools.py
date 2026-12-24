import tempfile
import unittest
from pathlib import Path

from harness.parse import ToolCall
from harness.tools import dispatch, openai_tools


class ToolTests(unittest.TestCase):
    def test_write_read_edit(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            allowed = ["read", "write", "edit", "done"]
            opts = {"tool_output_chars": 8000}
            out = dispatch(ToolCall("write", {"path": "a.txt", "content": "alpha"}), ws, opts, allowed)
            self.assertIn("wrote", out)
            out = dispatch(ToolCall("read", {"path": "a.txt"}), ws, opts, allowed)
            self.assertEqual(out, "alpha")
            out = dispatch(
                ToolCall("edit", {"path": "a.txt", "find": "alpha", "replace": "beta"}),
                ws,
                opts,
                allowed,
            )
            self.assertIn("edited", out)
            self.assertEqual((ws / "a.txt").read_text(encoding="utf-8"), "beta")

    def test_write_salvages_truncated_json(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            raw = '{"path":"page.html","content":"<html>\\n<body>hi'
            recovered = dispatch(
                ToolCall("write", {"_raw": raw}),
                ws,
                {"tool_output_chars": 8000},
                ["write"],
            )
            self.assertIn("wrote", recovered)
            self.assertIn("truncated", recovered)
            text = (ws / "page.html").read_text(encoding="utf-8")
            self.assertIn("<html>", text)

    def test_write_rejects_empty_body(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            out = dispatch(
                ToolCall("write", {"path": "a.html", "content": ""}),
                ws,
                {"tool_output_chars": 8000},
                ["write"],
            )
            self.assertTrue(out.startswith("ERROR:"))
            self.assertFalse((ws / "a.html").exists())

    def test_unknown_tool(self):
        with tempfile.TemporaryDirectory() as td:
            out = dispatch(ToolCall("explode", {}), Path(td), {}, ["read"])
            self.assertTrue(out.startswith("ERROR:"))

    def test_openai_tools_include_done(self):
        names = [t["function"]["name"] for t in openai_tools(["read", "write", "done"])]
        self.assertEqual(names, ["read", "write", "done"])

    def test_bash_refuses_absolute_outside_workspace(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            out = dispatch(
                ToolCall("bash", {"command": "ls /etc"}),
                ws,
                {"allow_net": False, "tool_output_chars": 8000},
                ["bash"],
            )
            self.assertTrue(out.startswith("ERROR:"))
            self.assertIn("escapes workspace", out)


if __name__ == "__main__":
    unittest.main()
