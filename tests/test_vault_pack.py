import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from harness.pack import build_pack
from harness.runtime import parse_v1_models
from harness.vault import export_chat, search_vault


class VaultPackTests(unittest.TestCase):
    def test_search_and_export(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "nida.md").write_text("# Nida\nDawn photos on the spit.\n", encoding="utf-8")
            hits = search_vault(str(root), "nida dawn")
            self.assertTrue(hits)
            self.assertEqual(hits[0]["path"], "nida.md")
            path = export_chat(
                str(root),
                {"title": "Trip", "messages": [{"role": "user", "content": "hello"}]},
            )
            self.assertTrue(path.is_file())
            self.assertIn("hello", path.read_text(encoding="utf-8"))

    def test_pack_zip(self):
        with tempfile.TemporaryDirectory() as td:
            os.environ["HARNESS_LIBRARY"] = str(Path(td) / "lib")
            os.environ["HARNESS_MEMORY"] = str(Path(td) / "memory.json")
            Path(td, "lib").mkdir()
            Path(td, "lib", "a.json").write_text('{"id":"a","messages":[]}', encoding="utf-8")
            dest = Path(td) / "pack.zip"
            out = build_pack(str(Path(td) / "empty"), dest)
            self.assertTrue(out.is_file())
            with zipfile.ZipFile(out) as zf:
                names = zf.namelist()
            self.assertTrue(any(n.startswith("library/") for n in names))
            os.environ.pop("HARNESS_LIBRARY", None)
            os.environ.pop("HARNESS_MEMORY", None)

    def test_unpack_restores_and_blocks_slip(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            lib = td_path / "lib"
            lib.mkdir()
            os.environ["HARNESS_LIBRARY"] = str(lib)
            os.environ["HARNESS_MEMORY"] = str(td_path / "memory.json")
            os.environ["XDG_CONFIG_HOME"] = str(td_path / "xdg-config")
            vault = td_path / "vault"
            vault.mkdir()
            from harness import pack as packmod
            from harness.library import save_chat
            from harness.memory import remember

            save_chat("c1", {"id": "c1", "messages": [{"role": "user", "content": "packed hello"}]})
            remember("User prefers tea", kind="note", source="test")
            (vault / "note.md").write_text("vault note\n", encoding="utf-8")
            dest = td_path / "pack.zip"
            packmod.build_pack(str(vault), dest)
            with zipfile.ZipFile(dest, "a") as zf:
                zf.writestr("../etc/passwd", "nope")
                zf.writestr("vault/../../escape.txt", "nope")
            # wipe then restore
            for path in lib.glob("*.json"):
                path.unlink()
            Path(os.environ["HARNESS_MEMORY"]).unlink()
            (vault / "note.md").unlink()
            summary = packmod.unpack_pack(dest, str(vault))
            self.assertGreaterEqual(summary["chats"], 1)
            self.assertGreaterEqual(summary["memory"], 1)
            self.assertGreaterEqual(summary["vault"], 1)
            self.assertTrue((vault / "note.md").is_file())
            self.assertFalse((td_path / "escape.txt").exists())
            self.assertFalse((td_path / "etc" / "passwd").exists())
            os.environ.pop("HARNESS_LIBRARY", None)
            os.environ.pop("HARNESS_MEMORY", None)
            os.environ.pop("XDG_CONFIG_HOME", None)

    def test_gemma_is_vision(self):
        models = parse_v1_models(
            {
                "models": [
                    {
                        "key": "google/gemma-3-1b",
                        "display_name": "Gemma",
                        "type": "llm",
                        "loaded_instances": [],
                        "capabilities": {"vision": True},
                    }
                ]
            }
        )
        self.assertTrue(models[0].vision)


if __name__ == "__main__":
    unittest.main()
