import io
import unittest

from harness.cli import read_task


class Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


class Pipe(io.StringIO):
    def isatty(self) -> bool:
        return False


class ReadTaskTests(unittest.TestCase):
    def test_args_win(self):
        self.assertEqual(read_task(["create", "hello.txt"], stdin=Tty()), "create hello.txt")

    def test_tty_without_args_does_not_block(self):
        self.assertEqual(read_task([], stdin=Tty()), "")

    def test_pipe_without_args(self):
        self.assertEqual(read_task([], stdin=Pipe("from stdin\n")), "from stdin")


    def test_tui_rejects_non_tty(self):
        import sys
        from harness.cli import main

        old_out, old_err = sys.stdout, sys.stderr
        sys.stdout = Pipe()
        sys.stderr = Pipe()
        try:
            code = main(["tui"])
        finally:
            sys.stdout, sys.stderr = old_out, old_err
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
