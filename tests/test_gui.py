"""Simple dialogs: Windows' own message box where possible."""

from __future__ import annotations

import sys
import unittest
from unittest import mock

from airman import gui


class MessageTests(unittest.TestCase):
    def test_yes_no_uses_the_windows_box_when_there_is_one(self) -> None:
        with mock.patch.object(gui, "_windows_message", return_value=gui._IDYES) as box:
            self.assertTrue(gui.ask_yes_no("AirMan", "Restart?"))
        self.assertTrue(box.call_args.args[2] & gui._MB_YESNO)
        with mock.patch.object(gui, "_windows_message", return_value=7):  # No
            self.assertFalse(gui.ask_yes_no("AirMan", "Restart?"))

    @unittest.skipUnless(sys.platform == "win32", "Windows sessions")
    def test_no_box_for_the_background_server(self) -> None:
        import ctypes

        def session_zero(pid, ref):
            ctypes.cast(ref, ctypes.POINTER(ctypes.c_ulong)).contents.value = 0
            return 1

        kernel32 = ctypes.windll.kernel32
        with mock.patch.object(kernel32, "ProcessIdToSessionId", side_effect=session_zero), \
                mock.patch.object(ctypes.windll.user32, "MessageBoxW") as box:
            self.assertIsNone(gui._windows_message("AirMan", "hello", gui._MB_OK))
        box.assert_not_called()



class TrayActionTests(unittest.TestCase):
    def test_menu_actions_run_in_their_own_thread_one_at_a_time(self) -> None:
        import threading

        from airman import tray

        seen: list[str] = []
        release = threading.Event()
        done = threading.Event()

        def action(icon, item) -> None:
            seen.append(threading.current_thread().name)
            release.wait(2)
            done.set()

        run = tray._in_background(action)
        run("icon", "item")  # returns at once, the click is handed back to Windows
        run("icon", "item")  # a second click while the first is still open: ignored
        release.set()
        self.assertTrue(done.wait(2))
        self.assertEqual(seen, ["airman-tray-action"])


if __name__ == "__main__":
    unittest.main()
