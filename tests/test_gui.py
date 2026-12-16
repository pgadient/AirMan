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


if __name__ == "__main__":
    unittest.main()
