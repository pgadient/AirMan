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


    @unittest.skipUnless(sys.platform == "win32", "Windows task")
    def test_server_mode_keeps_the_login_icon_and_can_be_restarted(self) -> None:
        calls: list[list[str]] = []

        def run(args, **kwargs):
            calls.append(list(args))
            return mock.Mock(returncode=0)

        with mock.patch.object(autostart, "_set_run_key") as run_key, \
                mock.patch.object(autostart, "_elevated", return_value=0), \
                mock.patch.object(autostart, "_task_exists", return_value=True):
            self.assertTrue(autostart._windows(autostart.OFF, autostart.SERVER))
        run_key.assert_called_once_with(True)  # the control icon after logging in

        with mock.patch.object(autostart.subprocess, "run", side_effect=run):
            autostart.end_task()
            autostart.start_server()
        system32 = str(Path(autostart._tool("x")).parent).lower()
        self.assertEqual(calls[0][1:3], ["/End", "/TN"])
        self.assertEqual(calls[1][1:3], ["/Run", "/TN"])
        for call in calls:  # full path: no planted copy in the current folder runs
            self.assertEqual(str(Path(call[0]).parent).lower(), system32)


class ControlFileTests(unittest.IsolatedAsyncioTestCase):
    """The icon of the logged-in user may not end the background server's process
    (another Windows logon); it leaves a note the server reads."""

    async def test_server_quits_or_restarts_on_request(self) -> None:
        import asyncio

        from airman import __main__ as entry

        for command in ("quit", "restart"):
            with tempfile.TemporaryDirectory() as tmp:
                control = Path(tmp) / entry.CONTROL_FILE
                control.write_text("quit", encoding="utf-8")  # stale: must be ignored

                async def fake_serve(server, stop):
                    await stop.wait()

                with mock.patch.object(entry, "serve", fake_serve), \
                        mock.patch.object(entry, "CONTROL_CHECK", 0.01):
                    task = asyncio.create_task(entry._serve_until_stopped(None, 0, control))
                    await asyncio.sleep(0.05)
                    self.assertFalse(task.done())  # the old note was thrown away
                    control.write_text(command, encoding="utf-8")
                    self.assertEqual(await asyncio.wait_for(task, 2), command)
                self.assertFalse(control.exists())

    async def test_unknown_text_is_ignored(self) -> None:
        import asyncio

        from airman import __main__ as entry

        with tempfile.TemporaryDirectory() as tmp:
            control = Path(tmp) / entry.CONTROL_FILE

            async def fake_serve(server, stop):
                await stop.wait()

            with mock.patch.object(entry, "serve", fake_serve), \
                    mock.patch.object(entry, "CONTROL_CHECK", 0.01):
                task = asyncio.create_task(entry._serve_until_stopped(None, 0, control))
                await asyncio.sleep(0.03)
                control.write_text("format c:", encoding="utf-8")
                await asyncio.sleep(0.05)
                self.assertFalse(task.done())
                control.write_text("quit", encoding="utf-8")
                self.assertEqual(await asyncio.wait_for(task, 2), "quit")

class PortTests(unittest.TestCase):
    def test_port_in_use(self) -> None:
        import socket

        from airman import tray

        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen()
            port = server.getsockname()[1]
            self.assertTrue(tray._port_in_use(port))
        self.assertFalse(tray._port_in_use(port))


if __name__ == "__main__":
    unittest.main()
