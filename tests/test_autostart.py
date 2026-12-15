"""Autostart after login or as a background server."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from airman import autostart


class AutostartTests(unittest.TestCase):
    def test_windows_task_runs_headless_without_time_limit(self) -> None:
        with mock.patch.dict("os.environ", {"USERDOMAIN": "PC", "USERNAME": "Alex & Co"}):
            xml = autostart._task_xml()
        self.assertIn("<LogonType>S4U</LogonType>", xml)  # no stored password
        self.assertIn("<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>", xml)
        self.assertIn("<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>", xml)
        self.assertIn("<Arguments>--headless</Arguments>", xml)
        self.assertIn("PC\\Alex &amp; Co", xml)
        self.assertIn("<BootTrigger>", xml)

    def test_modes_per_system(self) -> None:
        with mock.patch.object(autostart.sys, "platform", "darwin"):
            self.assertEqual(autostart.modes(), ["off", "login"])
        with mock.patch.object(autostart.sys, "platform", "linux"):
            self.assertEqual(autostart.modes(), ["off", "login", "server"])
        with mock.patch.object(autostart.sys, "platform", "win32"), \
                mock.patch.object(autostart, "_frozen", return_value=False):
            self.assertEqual(autostart.modes(), ["off"])

    def test_linux_login_and_server(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            desktop, unit = Path(tmp, "airman.desktop"), Path(tmp, "airman.service")
            with mock.patch.object(autostart.sys, "platform", "linux"), \
                    mock.patch.object(autostart, "LINUX_DESKTOP", desktop), \
                    mock.patch.object(autostart, "LINUX_UNIT", unit), \
                    mock.patch.object(autostart.subprocess, "run") as run:
                self.assertEqual(autostart.mode(), "off")
                autostart.set_mode("login", Path(tmp))
                self.assertIn("--headless", desktop.read_text(encoding="utf-8"))
                self.assertEqual(autostart.mode(), "login")
                autostart.set_mode("server", Path(tmp))
                self.assertFalse(desktop.exists())
                self.assertIn("Restart=on-failure", unit.read_text(encoding="utf-8"))
                self.assertEqual(autostart.mode(), "server")
                commands = [c.args[0] for c in run.call_args_list]
                self.assertIn(["loginctl", "enable-linger"], commands)
                autostart.set_mode("off")
                self.assertFalse(unit.exists())

    def test_impossible_mode_is_refused(self) -> None:
        with mock.patch.object(autostart.sys, "platform", "darwin"):
            with self.assertRaises(OSError):
                autostart.set_mode("server")


if __name__ == "__main__":
    unittest.main()
