import tempfile
import unittest
from pathlib import Path

from harness.permissions import (
    PermissionError_,
    bash_head,
    check_bash,
    env_for_bash,
    resolve_in_workspace,
)


class PermissionTests(unittest.TestCase):
    def test_relative_ok(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "a.txt").write_text("x", encoding="utf-8")
            path = resolve_in_workspace(ws, "a.txt")
            self.assertEqual(path, (ws / "a.txt").resolve())

    def test_escape_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            with self.assertRaises(PermissionError_):
                resolve_in_workspace(ws, "../secret")

    def test_absolute_outside_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            with self.assertRaises(PermissionError_):
                resolve_in_workspace(ws, "/etc/passwd")

    def test_net_blocked(self):
        with self.assertRaises(PermissionError_):
            check_bash("curl https://example.com", allow_net=False)
        check_bash("curl https://example.com", allow_net=True)

    def test_rm_root_blocked(self):
        with self.assertRaises(PermissionError_):
            check_bash("rm -rf /", allow_net=False)

    def test_sudo_blocked(self):
        with self.assertRaises(PermissionError_):
            check_bash("sudo ls", allow_net=False)

    def test_safe_ls(self):
        check_bash("ls -la", allow_net=False)

    def test_confirm_bash_asker(self):
        from harness.permissions import confirm_bash

        self.assertTrue(confirm_bash("ls", False))
        self.assertTrue(confirm_bash("ls", True, asker=lambda _c: True))
        self.assertFalse(confirm_bash("ls", True, asker=lambda _c: False))

    def test_home_path_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            with self.assertRaises(PermissionError_):
                resolve_in_workspace(ws, "~/Desktop/note.txt")
            with self.assertRaises(PermissionError_):
                resolve_in_workspace(ws, "~")

    def test_bash_env_scrubs_secrets(self):
        import os

        os.environ["OPENAI_API_KEY"] = "sk-test"
        os.environ["HARNESS_API_KEY"] = "local-secret"
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            env = env_for_bash(ws)
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("HARNESS_API_KEY", env)
        self.assertEqual(env["HOME"], str(ws))
        self.assertIn("PATH", env)
        os.environ.pop("OPENAI_API_KEY", None)
        os.environ.pop("HARNESS_API_KEY", None)

    def test_bash_abs_outside_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            with self.assertRaises(PermissionError_):
                check_bash("ls /etc", allow_net=False, workspace=ws)
            with self.assertRaises(PermissionError_):
                check_bash(
                    "cat /home/ignasxai/Desktop/linux-commons/README.md",
                    allow_net=False,
                    workspace=ws,
                )
            with self.assertRaises(PermissionError_):
                check_bash('ls "/etc/passwd"', allow_net=False, workspace=ws)
            with self.assertRaises(PermissionError_):
                check_bash("ls ~", allow_net=False, workspace=ws)
            with self.assertRaises(PermissionError_):
                check_bash("ls ..", allow_net=False, workspace=ws)
            with self.assertRaises(PermissionError_):
                check_bash("ls /usr/bin", allow_net=False, workspace=ws)

    def test_bash_workspace_relative_and_devnull_ok(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            check_bash("ls -la", allow_net=False, workspace=ws)
            check_bash("cat README.md", allow_net=False, workspace=ws)
            check_bash("ls 2>/dev/null", allow_net=False, workspace=ws)
            check_bash(f"ls {ws}", allow_net=False, workspace=ws)
            check_bash("/usr/bin/python3 -c 'print(1)'", allow_net=False, workspace=ws)

    def test_bash_head_ignores_paths(self):
        self.assertEqual(bash_head("ls /home/desktop"), "ls")
        self.assertEqual(bash_head("ls -la /home/ignasxai/Desktop/linux-commons/"), "ls")
        self.assertEqual(bash_head("FOO=1 cat README.md"), "cat")
        self.assertEqual(bash_head("/usr/bin/python3 -c 'print(1)'"), "python3")


if __name__ == "__main__":
    unittest.main()
