import base64
import tempfile
import unittest
from pathlib import Path

from harness.attach import (
    AttachError,
    attachment_brief,
    openai_parts,
    process_image,
    process_upload,
    sniff_image,
    sniff_video,
    stage_attachments,
)
from harness.config import Config
from harness.web import chat_messages

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
)


class AttachTests(unittest.TestCase):
    def test_png(self):
        self.assertEqual(sniff_image(PNG), "image/png")
        out = process_image("dot.png", PNG)
        self.assertEqual(out["kind"], "image")
        self.assertEqual(out["images"][0]["mime"], "image/png")

    def test_reject_garbage(self):
        with self.assertRaises(AttachError):
            process_upload("notes.txt", "text/plain", base64.b64encode(b"hello").decode())

    def test_sniff_mp4(self):
        blob = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 24
        self.assertEqual(sniff_video(blob), "video/mp4")
        self.assertIsNone(sniff_video(PNG))

    def test_video_without_ffmpeg_is_clear(self):
        import harness.attach as attach

        blob = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 64
        old = attach.shutil.which

        def fake_which(name: str):
            if name == "ffmpeg":
                return None
            return old(name)

        attach.shutil.which = fake_which
        try:
            with self.assertRaises(AttachError) as ctx:
                process_upload("clip.mp4", "video/mp4", base64.b64encode(blob).decode())
            self.assertIn("ffmpeg", str(ctx.exception).lower())
        finally:
            attach.shutil.which = old

    def test_video_parts_include_stills(self):
        b64 = base64.b64encode(PNG).decode()
        atts = [
            {
                "name": "clip.mp4",
                "kind": "video",
                "text": "Attached video `clip.mp4` (1.0s, 2 stills in time order).",
                "images": [
                    {"mime": "image/png", "data": b64},
                    {"mime": "image/png", "data": b64},
                ],
            }
        ]
        parts = openai_parts(atts)
        kinds = [p["type"] for p in parts]
        self.assertEqual(kinds.count("image_url"), 2)
        self.assertTrue(any("stills" in (p.get("text") or "") for p in parts))
        brief = attachment_brief(atts)
        self.assertIn("video", brief)

    def test_chat_messages_include_image(self):
        cfg = Config().apply_profile("tiny")
        b64 = base64.b64encode(PNG).decode()
        msgs = chat_messages(
            cfg,
            [{"role": "user", "content": "what is this?"}],
            attachments=[{"name": "dot.png", "kind": "image", "text": "", "images": [{"mime": "image/png", "data": b64}]}],
        )
        user = msgs[-1]
        self.assertIsInstance(user["content"], list)
        kinds = [p["type"] for p in user["content"]]
        self.assertIn("text", kinds)
        self.assertIn("image_url", kinds)

    def test_stage_and_brief(self):
        b64 = base64.b64encode(PNG).decode()
        atts = [{"name": "shot.png", "kind": "image", "text": "", "images": [{"mime": "image/png", "data": b64}]}]
        with tempfile.TemporaryDirectory() as td:
            saved = stage_attachments(Path(td), atts)
            self.assertEqual(saved, ["inbox/shot.png"])
            self.assertTrue((Path(td) / "inbox" / "shot.png").is_file())
        brief = attachment_brief(atts, saved)
        self.assertIn("THIS chat turn", brief)
        self.assertIn("Do not glob", brief)
        self.assertIn("inbox/shot.png", brief)


if __name__ == "__main__":
    unittest.main()
