import tempfile
import unittest
from pathlib import Path

from harness.config import Config
from harness.eval import load_cases, run_case
from harness.loop import Agent
from tests.test_loop import ScriptClient


class EvalTests(unittest.TestCase):
    def test_load_smoke(self):
        root = Path(__file__).resolve().parents[1] / "evals" / "smoke.yaml"
        cases = load_cases(root)
        self.assertGreaterEqual(len(cases), 3)
        self.assertEqual(cases[0]["name"], "echo-file")

    def test_echo_file_fixture(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            cfg = Config(workspace=str(ws), model="dummy").apply_profile("tiny")
            cfg.workspace = str(ws)
            cfg.model = "dummy"
            client = ScriptClient(
                ["call: write path=hello.txt\nhello\ncall: done summary=ok\n"]
            )
            agent = Agent(cfg, client=client, printer=lambda _s: None)
            case = {
                "name": "echo-file",
                "prompt": "write hello",
                "expect": {"done": True, "files": {"hello.txt": "hello"}},
            }
            result = run_case(cfg, case, ws, agent=agent)
            self.assertTrue(result.ok, result.checks)


if __name__ == "__main__":
    unittest.main()
