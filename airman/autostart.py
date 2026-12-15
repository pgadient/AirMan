"""Start AirMan automatically: after logging in (with the tray icon), or as a
background server that starts with the computer, also without anybody logged in.

* Windows: "login" is the current user's Run key (no admin). "server" is a
  scheduled task at system start that runs as this user without a stored
  password (S4U); creating or removing it needs one admin confirmation (UAC).
* Linux: "login" is an XDG autostart entry, "server" a systemd user service with
  lingering, so it starts at boot.
* macOS: "login" is a LaunchAgent; a server without login would need root.
"""

from __future__ import annotations

import logging
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

_LOGGER = logging.getLogger(__name__)

OFF, LOGIN, SERVER = "off", "login", "server"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "AirMan"
TASK = "AirMan"
LINUX_DESKTOP = Path.home() / ".config" / "autostart" / "airman.desktop"
LINUX_UNIT = Path.home() / ".config" / "systemd" / "user" / "airman.service"
MAC_AGENT = Path.home() / "Library" / "LaunchAgents" / "org.airman.plist"


def _tool(name: str) -> str:
    from .config import windows_tool

    return windows_tool(name)


def _frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def modes() -> list[str]:
    """The ways AirMan can start automatically here ('off' first); just 'off' if none."""
    if sys.platform == "win32":
        return [OFF, LOGIN, SERVER] if _frozen() else [OFF]
    if sys.platform == "linux":
        return [OFF, LOGIN, SERVER]
    if sys.platform == "darwin":
        return [OFF, LOGIN]
    return [OFF]


def supported() -> bool:
    return len(modes()) > 1


def _command(flag: str, data_dir: Path | None) -> list[str]:
    args = [sys.executable] if _frozen() else [sys.executable, "-m", "airman"]
    args.append(flag)
    if data_dir is not None and not _frozen():
        args += ["--data", str(data_dir)]
    return args


def _run_value() -> str:
    # The program adds --tray itself when started without arguments.
    return f'"{sys.executable}"'


# ----- current mode -----------------------------------------------------------

def mode() -> str:
    try:
        if sys.platform == "win32" and _frozen():
            if _task_exists():
                return SERVER
            return LOGIN if _run_key() == _run_value() else OFF
        if sys.platform == "linux":
            if LINUX_UNIT.exists():
                return SERVER
            return LOGIN if LINUX_DESKTOP.exists() else OFF
        if sys.platform == "darwin":
            return LOGIN if MAC_AGENT.exists() else OFF
    except OSError as ex:
        _LOGGER.debug("Autostart state unknown: %s", ex)
    return OFF


def enabled() -> bool:
    return mode() != OFF


def set_mode(new: str, data_dir: Path | None = None) -> bool:
    """Switch to the new mode. Returns True when a background server was started
    that takes over from the running program (which should then quit)."""
    if new not in modes():
        raise OSError(f"Autostart '{new}' is not possible here")
    old = mode()
    if new == old:
        return False
    if sys.platform == "win32":
        started = _windows(old, new)
    elif sys.platform == "linux":
        started = _linux(new, data_dir)
    else:
        _mac(new, data_dir)
        started = False
    _LOGGER.info("Autostart: %s -> %s", old, new)
    return started


# The old one-switch API ("Start with Windows").
def set_enabled(on: bool) -> None:
    set_mode(LOGIN if on else OFF)


# ----- Windows -------------------------------------------------------------------

def _run_key() -> str | None:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return winreg.QueryValueEx(key, NAME)[0]
    except OSError:
        return None


def _set_run_key(on: bool) -> None:
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if on:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, _run_value())
        else:
            try:
                winreg.DeleteValue(key, NAME)
            except FileNotFoundError:
                pass


def stop_server() -> None:
    """Stop the background server (Windows task) until it is started again or the
    computer restarts. Needs no admin rights: the task runs as this user."""
    subprocess.run([_tool("schtasks.exe"), "/End", "/TN", TASK], capture_output=True,
                   timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    if not _frozen():
        return
    # Ending the task stops AirMan.exe's starter; its program process may live on.
    subprocess.run([_tool("taskkill.exe"), "/F",
                    "/FI", f"IMAGENAME eq {Path(sys.executable).name}", "/FI", "SESSION eq 0"],
                   capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)


def start_server() -> None:
    result = subprocess.run([_tool("schtasks.exe"), "/Run", "/TN", TASK], capture_output=True,
                            timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode != 0:
        raise OSError("The background server could not be started")


def _task_exists() -> bool:
    result = subprocess.run([_tool("schtasks.exe"), "/Query", "/TN", TASK], capture_output=True,
                            timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
    return result.returncode == 0


def _task_xml() -> str:
    user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".lstrip("\\")
    exe = Path(sys.executable)
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>AirMan web player as a background server</Description></RegistrationInfo>
  <Triggers><BootTrigger><Enabled>true</Enabled><Delay>PT30S</Delay></BootTrigger></Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(user)}</UserId>
      <LogonType>S4U</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RestartOnFailure><Interval>PT1M</Interval><Count>5</Count></RestartOnFailure>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>
    <Priority>5</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(str(exe))}</Command>
      <Arguments>--headless</Arguments>
      <WorkingDirectory>{escape(str(exe.parent))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _elevated(command: str) -> int:
    """Run 'cmd /c command' after the user confirms the admin prompt (UAC)."""
    import ctypes
    from ctypes import wintypes

    class ShellExecuteInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong),
                    ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
                    ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                    ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int),
                    ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                    ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                    ("dwHotKey", wintypes.DWORD), ("hIcon", wintypes.HANDLE),
                    ("hProcess", wintypes.HANDLE)]

    info = ShellExecuteInfo(cbSize=ctypes.sizeof(ShellExecuteInfo), fMask=0x40,  # NOCLOSEPROCESS
                            lpVerb="runas", lpFile=_tool("cmd.exe"),
                            # cmd drops the outer quotes and keeps the inner ones
                            lpParameters=f'/c "{command}"',
                            nShow=0)
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)):
        raise OSError("The admin confirmation was declined")
    ctypes.windll.kernel32.WaitForSingleObject(info.hProcess, 120000)
    code = wintypes.DWORD()
    ctypes.windll.kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
    ctypes.windll.kernel32.CloseHandle(info.hProcess)
    return code.value


def _windows(old: str, new: str) -> bool:
    if old == SERVER:
        if _elevated(f'"{_tool("schtasks.exe")}" /End /TN {TASK} & '
                     f'"{_tool("schtasks.exe")}" /Delete /TN {TASK} /F') != 0 \
                or _task_exists():
            raise OSError("The background server could not be removed")
    if new == SERVER:
        # After logging in, AirMan.exe only shows an icon that controls the
        # background server (it finds the port taken), never a second server.
        _set_run_key(True)
        fd, xml = tempfile.mkstemp(suffix=".xml")
        os.close(fd)
        try:
            Path(xml).write_text(_task_xml(), encoding="utf-16")
            schtasks = _tool("schtasks.exe")
            code = _elevated(f'"{schtasks}" /Create /TN {TASK} /XML "{xml}" /F '
                             f'&& "{schtasks}" /Run /TN {TASK}')
        finally:
            Path(xml).unlink(missing_ok=True)
        if code != 0 or not _task_exists():
            raise OSError("The background server could not be set up")
        return True
    _set_run_key(new == LOGIN)
    return False


# ----- Linux ---------------------------------------------------------------------

def _systemctl(*args: str) -> None:
    subprocess.run(["systemctl", "--user", *args], check=True, capture_output=True, timeout=30)


def _linux(new: str, data_dir: Path | None) -> bool:
    if LINUX_UNIT.exists():
        subprocess.run(["systemctl", "--user", "disable", "--now", "airman.service"],
                       capture_output=True, timeout=30)
        LINUX_UNIT.unlink()
        _systemctl("daemon-reload")
    LINUX_DESKTOP.unlink(missing_ok=True)
    command = shlex.join(_command("--headless", data_dir))
    if new == LOGIN:
        LINUX_DESKTOP.parent.mkdir(parents=True, exist_ok=True)
        LINUX_DESKTOP.write_text("[Desktop Entry]\nType=Application\nName=AirMan\n"
                                 f"Exec={command}\nX-GNOME-Autostart-enabled=true\n",
                                 encoding="utf-8")
    elif new == SERVER:
        LINUX_UNIT.parent.mkdir(parents=True, exist_ok=True)
        LINUX_UNIT.write_text("[Unit]\nDescription=AirMan web player\n"
                              "After=network-online.target\n\n"
                              f"[Service]\nExecStart={command}\nRestart=on-failure\n\n"
                              "[Install]\nWantedBy=default.target\n", encoding="utf-8")
        _systemctl("daemon-reload")
        _systemctl("enable", "airman.service")
        # Start at boot, not only after logging in (may ask for confirmation).
        subprocess.run(["loginctl", "enable-linger"], capture_output=True, timeout=30)
    return False


# ----- macOS ---------------------------------------------------------------------

def _mac(new: str, data_dir: Path | None) -> None:
    import plistlib

    if new == LOGIN:
        MAC_AGENT.parent.mkdir(parents=True, exist_ok=True)
        MAC_AGENT.write_bytes(plistlib.dumps({
            "Label": "org.airman", "RunAtLoad": True,
            "ProgramArguments": _command("--tray", data_dir)}))
    else:
        MAC_AGENT.unlink(missing_ok=True)
