import os
import tempfile
import unittest

from unittest.mock import patch

from harness.tui import (
    FAQ_LINES,
    Chat,
    Hit,
    apply_scroll,
    chat_copy_text,
    chat_from_library,
    chat_to_library,
    copy_to_clipboard,
    format_tps,
    last_tps,
    load_tui_chats,
    load_tui_session,
    refresh_chat_title,
    rename_chat,
    save_tui_session,
    should_persist_chat,
    visible_slice,
    wrap_text,
    _as_ms,
    _as_seconds,
    _chat_stamp,
    _chat_title,
    _chat_when,
    _short,
)
from harness.tui_font import banner


class TuiAssetTests(unittest.TestCase):
    def test_banner_fits_wide(self):
        lines = banner(120)
        self.assertGreaterEqual(len(lines), 5)
        self.assertGreaterEqual(max(len(line) for line in lines), 80)
        self.assertLessEqual(max(len(line) for line in lines), 120)

    def test_banner_narrow(self):
        lines = banner(40)
        self.assertEqual(lines, ["LINUX TRAVELLER"])

    def test_faq_is_short(self):
        self.assertGreaterEqual(len(FAQ_LINES), 8)
        self.assertTrue(any("Mount" in ln for ln in FAQ_LINES))
        self.assertTrue(any("Agent" in ln for ln in FAQ_LINES))
        self.assertTrue(any("rename" in ln.lower() for ln in FAQ_LINES))
        self.assertTrue(any("Copy" in ln for ln in FAQ_LINES) or any("copy" in ln.lower() for ln in FAQ_LINES))
        self.assertLessEqual(max(len(ln) for ln in FAQ_LINES), 40)

    def test_short(self):
        self.assertEqual(_short("abc", 10), "abc")
        self.assertTrue(_short("abcdefghijklmnop", 8).endswith("…"))

    def test_chat_title(self):
        self.assertEqual(_chat_title([]), "New chat")
        self.assertEqual(_chat_title([{"role": "assistant", "content": "hi"}]), "New chat")
        self.assertEqual(_chat_title([{"role": "user", "content": "write ping.txt"}]), "write ping.txt")

    def test_new_chat_keeps_previous(self):
        chats = [Chat(id="a", title="old", messages=[{"role": "user", "content": "hi"}])]
        chats.append(Chat(id="b", title="New chat"))
        self.assertEqual(len(chats), 2)
        self.assertEqual(chats[0].title, "old")
        self.assertTrue(chats[0].created)
        self.assertTrue(chats[1].created)

    def test_chat_stamp_and_when(self):
        now = 1_725_400_000.0
        self.assertRegex(_chat_stamp(now, now), r"^\d{2}:\d{2}$")
        self.assertRegex(_chat_stamp(now - 10 * 24 * 3600, now), r"^\d{2}-\d{2} \d{2}:\d{2}$")
        self.assertRegex(_chat_stamp(now - 400 * 24 * 3600, now), r"^\d{4}-\d{2}-\d{2}$")
        empty = Chat(id="x", created=now)
        self.assertEqual(_chat_when(empty), now)
        used = Chat(
            id="y",
            created=now - 100,
            messages=[{"role": "user", "content": "hi", "ts": now - 10}],
        )
        self.assertEqual(_chat_when(used), now - 10)

    def test_rename_survives_autosave_title(self):
        chat = Chat(id="a", title="New chat")
        refresh_chat_title(chat, [{"role": "user", "content": "write ping.txt"}])
        self.assertEqual(chat.title, "write ping.txt")
        self.assertTrue(rename_chat(chat, " ping job "))
        self.assertEqual(chat.title, "ping job")
        self.assertTrue(chat.renamed)
        refresh_chat_title(chat, [{"role": "user", "content": "something else"}])
        self.assertEqual(chat.title, "ping job")
        self.assertFalse(rename_chat(chat, "   "))

    def test_chats_list_scrolls(self):
        chats = [Chat(id=str(i), title=f"c{i}") for i in range(20)]
        tail = visible_slice(chats, 0, True, 5)
        self.assertEqual([c.id for c in tail], ["15", "16", "17", "18", "19"])
        older = visible_slice(chats, 5, False, 5)
        self.assertEqual([c.id for c in older], ["10", "11", "12", "13", "14"])
        top = visible_slice(chats, 10_000, False, 5)
        self.assertEqual([c.id for c in top], ["0", "1", "2", "3", "4"])
        scroll, pin = apply_scroll(0, True, 3, rows=20, view_h=5)
        self.assertFalse(pin)
        self.assertEqual(scroll, 3)

    def test_chat_row_fits_stamp_and_rename(self):
        box_w = 36
        title_w = max(4, box_w - 19)
        stamp_x = 4 + title_w
        rx = box_w - 3
        self.assertLessEqual(stamp_x + 11, rx)
        self.assertLessEqual(rx + 3, box_w)

    def test_wrap_fits_width(self):
        lines = wrap_text("alpha beta gamma delta epsilon", 10)
        self.assertTrue(lines)
        self.assertTrue(all(len(ln) <= 10 for ln in lines))
        long = wrap_text("x" * 25, 10)
        self.assertEqual(long, ["xxxxxxxxxx", "xxxxxxxxxx", "xxxxx"])

    def test_scroll_up_unpins(self):
        scroll, pin = apply_scroll(0, True, 3, rows=40, view_h=10)
        self.assertFalse(pin)
        self.assertEqual(scroll, 3)
        scroll, pin = apply_scroll(3, False, -3, rows=40, view_h=10)
        self.assertTrue(pin)
        self.assertEqual(scroll, 0)

    def test_format_tps(self):
        self.assertEqual(format_tps(0), "")
        self.assertEqual(format_tps(-1), "")
        self.assertEqual(format_tps(12.34), "12.3 tok/s")
        self.assertEqual(format_tps(142.2), "142 tok/s")

    def test_last_tps_from_assistant(self):
        self.assertEqual(last_tps([]), 0.0)
        msgs = [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "ok", "speed": {"tps": 18.5}},
        ]
        self.assertEqual(last_tps(msgs), 18.5)

    def test_chat_copy_prefers_last_model(self):
        msgs = [
            {"role": "user", "content": "write ping.txt"},
            {"role": "assistant", "content": "wrote ping.txt\n"},
        ]
        self.assertEqual(chat_copy_text(msgs), "wrote ping.txt")
        self.assertEqual(chat_copy_text([{"role": "user", "content": "hello"}]), "you:\nhello")
        self.assertEqual(chat_copy_text([]), "")

    def test_copy_to_clipboard_empty_and_tool(self):
        self.assertEqual(copy_to_clipboard(""), "nothing to copy")
        self.assertEqual(copy_to_clipboard("   "), "nothing to copy")
        with patch("harness.tui.shutil.which", return_value="/usr/bin/wl-copy"), patch(
            "harness.tui.subprocess.run"
        ) as run:
            self.assertEqual(copy_to_clipboard("hello"), "copied")
            run.assert_called_once()
            self.assertEqual(run.call_args.kwargs["input"], b"hello")
        with patch("harness.tui._copy_cli", return_value=False), patch(
            "harness.tui._copy_x11", return_value=True
        ):
            self.assertEqual(copy_to_clipboard("hello"), "copied")
        with patch("harness.tui._copy_cli", return_value=False), patch(
            "harness.tui._copy_x11", return_value=False
        ), patch("harness.tui._copy_osc52", return_value=False):
            self.assertEqual(copy_to_clipboard("hello"), "copy failed")

    def test_skip_empty_chat_persist(self):
        empty = Chat(id="a")
        self.assertFalse(should_persist_chat(empty))
        named = Chat(id="b", title="keep me", renamed=True)
        self.assertTrue(should_persist_chat(named))
        used = Chat(id="c", messages=[{"role": "user", "content": "hi"}])
        self.assertTrue(should_persist_chat(used))

    def test_ms_seconds_roundtrip(self):
        sec = 1_700_000_000.0
        self.assertEqual(_as_seconds(_as_ms(sec)), sec)
        self.assertEqual(_as_seconds(1_700_000_000_000), 1_700_000_000.0)

    def test_chats_reload_from_library(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        os.environ["HARNESS_LIBRARY"] = tmp.name
        os.environ["XDG_DATA_HOME"] = tmp.name
        self.addCleanup(lambda: os.environ.pop("HARNESS_LIBRARY", None))
        self.addCleanup(lambda: os.environ.pop("XDG_DATA_HOME", None))
        from harness.library import save_chat as write_library_chat

        first = Chat(
            id="abc123",
            title="ping job",
            renamed=True,
            created=1_700_000_000.0,
            messages=[
                {"role": "user", "content": "write ping.txt", "ts": 1_700_000_000.0},
                {"role": "assistant", "content": "wrote it", "ts": 1_700_000_001.0},
            ],
        )
        write_library_chat(first.id, chat_to_library(first))
        save_tui_session("abc123")
        loaded = load_tui_chats()
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].title, "ping job")
        self.assertTrue(loaded[0].renamed)
        self.assertEqual(loaded[0].messages[1]["content"], "wrote it")
        self.assertLess(loaded[0].messages[0]["ts"], 1e12)
        self.assertEqual(load_tui_session(), "abc123")
        back = chat_from_library(chat_to_library(loaded[0]))
        self.assertEqual(back.title, "ping job")
        self.assertTrue(back.renamed)

    def test_hit_contains(self):
        hit = Hit(10, 2, 18, 3, "send")
        self.assertTrue(hit.x0 <= 12 < hit.x1 and hit.y0 <= 2 < hit.y1)
        self.assertFalse(hit.x0 <= 9 < hit.x1)


if __name__ == "__main__":
    unittest.main()
