import unittest

from harness.parse import fill_write_content, parse


class ParseTests(unittest.TestCase):
    def test_line_write(self):
        text = "call: write path=hello.txt\nhello\ncall: done summary=Wrote hello.txt\n"
        calls = parse(text)
        self.assertEqual([c.name for c in calls], ["write", "done"])
        self.assertEqual(calls[0].args["path"], "hello.txt")
        self.assertEqual(calls[0].args["content"].strip(), "hello")
        self.assertEqual(calls[1].args["summary"], "Wrote hello.txt")

    def test_line_bash(self):
        calls = parse("call: bash command=ls -la")
        self.assertEqual(calls[0].name, "bash")
        self.assertEqual(calls[0].args["command"], "ls -la")

    def test_line_bash_body(self):
        calls = parse("call: bash\nls -la workspace\n")
        self.assertEqual(calls[0].args["command"], "ls -la workspace")

    def test_xml(self):
        text = "<tool name=\"read\"><path>README.md</path></tool>"
        calls = parse(text)
        self.assertEqual(calls[0].name, "read")
        self.assertEqual(calls[0].args["path"], "README.md")

    def test_fence(self):
        text = "```bash\npython3 -m pytest\n```"
        calls = parse(text)
        self.assertEqual(calls[0].name, "bash")
        self.assertEqual(calls[0].args["command"], "python3 -m pytest")

    def test_fence_in_prose_not_a_call(self):
        text = (
            "You could try the following on your machine:\n"
            "```bash\nrm -rf /\n```\n"
            "and then tell me what happened. That is only an example."
        )
        calls = parse(text)
        self.assertFalse(calls)

    def test_native_keeps_call_id(self):
        native = [
            {
                "id": "call_read",
                "type": "function",
                "function": {"name": "read", "arguments": '{"path": "a.txt"}'},
            }
        ]
        calls = parse("", native)
        self.assertEqual(calls[0].call_id, "call_read")

    def test_native_json_args(self):
        native = [
            {
                "type": "function",
                "function": {
                    "name": "read",
                    "arguments": '{"path": "a.txt"}',
                },
            }
        ]
        calls = parse("ignored prose", native)
        self.assertEqual(calls[0].name, "read")
        self.assertEqual(calls[0].args["path"], "a.txt")
        self.assertEqual(calls[0].source, "native")

    def test_native_truncated_write_json(self):
        raw = '{"path":"showcase.html","content":"<!DOCTYPE html>\\n<html>\\n<style>\\n  body { color: red;'
        native = [
            {
                "id": "call_write",
                "type": "function",
                "function": {"name": "write", "arguments": raw},
            }
        ]
        calls = parse("", native)
        self.assertEqual(calls[0].name, "write")
        self.assertEqual(calls[0].args["path"], "showcase.html")
        self.assertIn("<!DOCTYPE html>", calls[0].args["content"])
        self.assertIn("body { color: red;", calls[0].args["content"])
        self.assertTrue(calls[0].args.get("_truncated"))

    def test_edit_split(self):
        text = "call: edit path=foo.py\nfind:\nold\nreplace:\nnew\n"
        calls = parse(text)
        self.assertEqual(calls[0].name, "edit")
        self.assertEqual(calls[0].args["find"].strip(), "old")
        self.assertEqual(calls[0].args["replace"].strip(), "new")

    def test_salvage_done(self):
        calls = parse("done. wrote the file.")
        self.assertEqual(calls[0].name, "done")

    def test_garbage_no_false_done_long(self):
        long = "I am thinking about many things. " * 40
        calls = parse(long)
        self.assertFalse(calls)

    def test_nemotron_tool_call_json(self):
        text = (
            '<tool_call>\n'
            '{"name": "write", "arguments": {"path": "nas/index.html", "content": "<html>nas</html>"}}\n'
            "</tool_call>"
        )
        calls = parse(text)
        self.assertEqual(calls[0].name, "write")
        self.assertEqual(calls[0].args["path"], "nas/index.html")
        self.assertIn("<html>nas</html>", calls[0].args["content"])

    def test_nemotron_tool_call_truncated(self):
        text = (
            '<tool_call>\n'
            '{"name": "write", "arguments": {"path": "nas/index.html", "content": "<!DOCTYPE html>\\n<html>\\n<body>hello'
        )
        calls = parse(text)
        self.assertEqual(calls[0].name, "write")
        self.assertEqual(calls[0].args["path"], "nas/index.html")
        self.assertIn("<!DOCTYPE html>", calls[0].args["content"])

    def test_qwen3_tool_call_function_write(self):
        text = (
            "<tool_call>\n"
            "<function=write>\n"
            "<parameter=path>\nnas/index.html\n</parameter>\n"
            "<parameter=content>\n<!DOCTYPE html>\n<html><body>NAS</body></html>\n</parameter>\n"
            "</function>\n"
            "</tool_call>"
        )
        calls = parse(text)
        self.assertEqual(calls[0].name, "write")
        self.assertEqual(calls[0].args["path"], "nas/index.html")
        self.assertIn("<html><body>NAS</body></html>", calls[0].args["content"])

    def test_qwen3_truncated_content_parameter(self):
        text = (
            "<tool_call>\n"
            "<function=write>\n"
            "<parameter=path>\nindex.html\n</parameter>\n"
            "<parameter=content>\n<!DOCTYPE html>\n<html><body>partial"
        )
        calls = parse(text)
        self.assertEqual(calls[0].name, "write")
        self.assertEqual(calls[0].args["path"], "index.html")
        self.assertIn("<!DOCTYPE html>", calls[0].args["content"])

    def test_function_parameter_xml(self):
        text = (
            "<function=ls>\n"
            "<parameter=path>ai-forumas</parameter>\n"
            "</function>"
        )
        calls = parse(text)
        self.assertEqual(calls[0].name, "ls")
        self.assertEqual(calls[0].args["path"], "ai-forumas")

    def test_fill_write_content_from_thinking_html(self):
        native = [
            {
                "type": "function",
                "function": {
                    "name": "write",
                    "arguments": '{"path": "nas-dashboard.html", "content": ""}',
                },
            }
        ]
        calls = parse("", native)
        self.assertEqual(calls[0].args.get("content"), "")
        fill_write_content(
            calls,
            "",
            "<!DOCTYPE html>\n<html><body><h1>NAS</h1><p>shares and disks</p></body></html>",
        )
        self.assertIn("<h1>NAS</h1>", calls[0].args["content"])

    def test_fenced_html_becomes_write(self):
        from harness.parse import salvage_file_dump, suggested_write_path

        text = "Sure, here you go:\n```html\n<!DOCTYPE html>\n<html><body><h1>NAS</h1></body></html>\n```\n"
        calls = salvage_file_dump(text, suggested_write_path("make a NAS website"))
        self.assertEqual(calls[0].name, "write")
        self.assertEqual(calls[0].args["path"], "nas-dashboard.html")
        self.assertIn("<h1>NAS</h1>", calls[0].args["content"])

    def test_html_dump_becomes_write(self):
        html = "<!DOCTYPE html>\n<html><body><h1>NAS</h1><p>shares and disks</p></body></html>"
        calls = parse("Sure, here is the site.\n" + html)
        self.assertEqual(calls[0].name, "write")
        self.assertEqual(calls[0].args["path"], "index.html")
        self.assertIn("<h1>NAS</h1>", calls[0].args["content"])


if __name__ == "__main__":
    unittest.main()
