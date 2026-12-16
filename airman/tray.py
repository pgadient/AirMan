"""System tray mode: the web server runs in the background, the icon in front.

Started by double-clicking AirMan.exe or with `python -m airman --tray`.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import TYPE_CHECKING


from . import __version__, gui
from .config import relaunch_env

if TYPE_CHECKING:
    from .__main__ import Server

_LOGGER = logging.getLogger(__name__)

ICON = Path(__file__).resolve().parent / "static" / "icons" / "classic" / "icon-192.png"
TOOLTIP = f"AirMan {__version__} – Your speakers, your music"


class BackgroundServer:
    """Runs the aiohttp app on its own event loop in a background thread."""

    def __init__(self, server: "Server") -> None:
        self.server = server
        self.loop = asyncio.new_event_loop()
        self.started = threading.Event()
        self.error: BaseException | None = None
        self._stop: asyncio.Event | None = None
        self._thread = threading.Thread(target=self._run, name="airman-server", daemon=True)

    def start(self, timeout: float = 30) -> None:
        self._thread.start()
        self.started.wait(timeout)
        if self.error:
            raise self.error

    def stop(self) -> None:
        if self._stop is not None:
            self.loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(timeout=15)

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._serve())
        except BaseException as ex:  # noqa: BLE001 - reported to the main thread
            self.error = ex
            self.started.set()
        finally:
            self.loop.close()

    async def _serve(self) -> None:
        from .__main__ import serve

        self._stop = asyncio.Event()
        serving = asyncio.ensure_future(serve(self.server, self._stop))
        # serve() only ends this early if a port is taken: report that, else carry on.
        await asyncio.wait([serving], timeout=5)
        if serving.done():
            serving.result()
            return
        _LOGGER.info("Tray mode: serving on port %d", self.server.port)
        self.started.set()
        await serving


def _open_folder(path: Path) -> None:
    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.run(["open", str(path)], check=False)
    else:
        subprocess.run(["xdg-open", str(path)], check=False)


def _restart_command() -> list[str]:
    args = [a for a in sys.argv[1:] if a != "--tray"]
    if getattr(sys, "frozen", False):
        return [sys.executable, "--tray", *args]
    return [sys.executable, "-m", "airman", "--tray", *args]


def _port_in_use(port: int) -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _anything_playing(server: "Server") -> bool:
    from .web import APP_KEY_SPEAKERS

    speakers = server.app[APP_KEY_SPEAKERS].speakers.values()
    return any(s.status in ("playing", "loading") for s in speakers)


_ACTION_LOCK = threading.Lock()


def _in_background(action):
    """Run a tray menu action in its own thread. pystray calls actions while
    Windows is still handing over the click on the icon; a window opened right
    there shows and highlights, but takes no clicks, keys or focus. One action at
    a time, so a double click does not open two questions."""
    def run(icon, item=None) -> None:
        def work() -> None:
            if not _ACTION_LOCK.acquire(blocking=False):
                return
            try:
                action(icon, item)
            except Exception:  # noqa: BLE001 - never take the tray icon down
                _LOGGER.exception("Tray action failed")
            finally:
                _ACTION_LOCK.release()

        threading.Thread(target=work, name="airman-tray-action", daemon=True).start()

    return run


def _control_icon(server: "Server", pystray, Image) -> int:
    """AirMan runs as a background server (Windows task, also without anybody
    logged in). This icon only controls it: open, restart, quit, or go back to
    the tray program."""
    from . import autostart

    def open_airman(icon=None, item=None) -> None:
        webbrowser.open(server.local_url)

    from .__main__ import CONTROL_CHECK, CONTROL_FILE

    control = server.data_dir / CONTROL_FILE

    def tell_server(command: str) -> bool:
        """Leave the background server a note; True once it has picked it up."""
        control.write_text(command, encoding="utf-8")
        for _ in range(int(10 / CONTROL_CHECK) + 2):
            time.sleep(CONTROL_CHECK)
            if not control.exists():
                return True
        control.unlink(missing_ok=True)  # nobody read it: an older or a stuck server
        return False

    def restart_server(icon=None, item=None) -> None:
        if not gui.ask_yes_no("AirMan", "Restart the AirMan background server?\n\n"
                                        "Music that is playing stops for a moment."):
            return
        _LOGGER.info("Background server restart from the tray")
        if not tell_server("restart"):
            # An older or stuck server: Windows can end the task, but not always its
            # program, which runs under the task's own logon.
            autostart.end_task()
            time.sleep(3)
            if _port_in_use(server.port):
                gui.show_error("AirMan", "The background server does not respond. Restart "
                                         "the computer, or end AirMan.exe in the Task "
                                         "Manager as administrator.")
                return
            try:
                autostart.start_server()
            except (OSError, subprocess.SubprocessError) as ex:
                gui.show_error("AirMan", f"Could not restart the background server:\n{ex}")
                return
        icon.notify("The background server starts again.", "AirMan")

    def quit_server(icon, item=None) -> None:
        if not gui.ask_yes_no("AirMan", "Quit the AirMan background server?\n\nMusic stops. "
                                        "It starts again with the next computer start, or "
                                        "when you open AirMan again."):
            return
        _LOGGER.info("Background server stopped from the tray")
        if not tell_server("quit"):
            autostart.end_task()
        icon.stop()

    def to_tray(icon, item=None) -> None:
        if not gui.ask_yes_no("AirMan", "Stop the background server and run AirMan with "
                                        "the tray icon after logging in instead?"):
            return
        try:
            autostart.set_mode(autostart.LOGIN, server.data_dir)
        except OSError as err:
            gui.show_error("AirMan", f"Could not change autostart:\n{err}")
            return
        subprocess.Popen(_restart_command(), close_fds=True, env=relaunch_env())  # noqa: S603
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem("Open AirMan", _in_background(open_airman), default=True),
        pystray.MenuItem("Restart AirMan", _in_background(restart_server)),
        pystray.MenuItem("Use the tray program instead…", _in_background(to_tray)),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit AirMan", _in_background(quit_server)),
    )
    icon = pystray.Icon("AirMan", Image.open(ICON), f"{TOOLTIP} (background server)", menu)
    _LOGGER.info("Background server runs; showing its control icon")
    icon.run(setup=lambda icon: setattr(icon, "visible", True))
    return 0


def run(server: "Server") -> int:
    try:
        import pystray
        from PIL import Image
        # pystray converts the icon to .ico/.png; Pillow loads these writers lazily,
        # so name them here or PyInstaller leaves them out of AirMan.exe.
        from PIL import IcoImagePlugin, PngImagePlugin  # noqa: F401
    except ImportError:
        gui.show_error("AirMan", "The tray icon needs the packages in requirements-tray.txt.")
        return 1

    from . import autostart, deps, updater
    from .config import Config

    if updater.can_update():
        updater.cleanup()  # leftovers of a previous update

    if sys.platform == "win32" and autostart.mode() == autostart.SERVER:
        # The background server owns AirMan; this program only controls it. Start
        # it if it is not running yet (after restarting itself it runs outside the
        # task, so ask the port, not the task).
        if not _port_in_use(server.port):
            try:
                autostart.start_server()
            except (OSError, subprocess.SubprocessError) as ex:
                _LOGGER.warning("Could not start the background server: %s", ex)
        return _control_icon(server, pystray, Image)

    background = BackgroundServer(server)
    try:
        background.start()
    except OSError as ex:
        _LOGGER.warning("Could not start the web server: %s", ex)
        # Most likely AirMan is already running: just open it.
        webbrowser.open(server.local_url)
        gui.show_info("AirMan", f"AirMan is already running (or port {server.port} is in use).\n"
                                f"Opening {server.local_url}")
        return 0

    config_file = server.data_dir / "config.json"
    state: dict = {"update": None, "restart": False}
    icon_ref: dict = {}

    def restart() -> None:
        state["restart"] = True
        icon_ref["icon"].stop()

    def open_airman(icon=None, item=None) -> None:
        webbrowser.open(server.local_url)

    def change_password(icon=None, item=None) -> None:
        password = gui.ask_new_password()
        if password:
            server.auth.set_password(password)
            gui.show_info("AirMan", "Password changed. All devices have been logged out.")

    def install_components() -> bool:
        missing = deps.missing(Config.load(config_file))
        if not missing:
            gui.show_info("AirMan", "ffmpeg and Deno are installed.")
            return False

        manual = [i for i in missing if isinstance(i, deps.Manual)]
        if manual:
            gui.show_info("AirMan", "\n".join(f"• {i.describe()}" for i in manual))
        installable = [i for i in missing if not isinstance(i, deps.Manual)]
        if not installable:
            return False

        def work(progress):
            for item in installable:
                deps.install_any(item, progress)

        try:
            gui.run_with_progress("AirMan – installing", work)
        except Exception as ex:  # noqa: BLE001
            _LOGGER.warning("Installing components failed: %s", ex)
            gui.show_error("AirMan", f"Installing failed:\n{ex}")
            return False
        return True

    def settings(icon=None, item=None) -> None:
        config = Config.load(config_file)
        values = {
            "port": config.port, "https": config.https, "http_port": config.http_port,
            "media_dirs": list(config.media_dirs),
            "support_email": config.support_email, "auto_update": config.auto_update,
            "autostart": autostart.mode(), "keep_songs": config.offline_max_mb == 0,
        }
        components = [("ffmpeg", bool(config.ffmpeg())), ("Deno", bool(config.deno()))]
        installed_now: dict = {}

        def on_install() -> None:
            installed_now["done"] = install_components()

        result = gui.settings_dialog(values, components, autostart.modes(),
                                     updater.can_update(),
                                     on_install if deps.supported() else None)
        if result is None:
            if installed_now.get("done"):
                restart()
            return
        keep = result.pop("keep_songs")
        if keep:
            config.offline_max_mb = 0
        elif config.offline_max_mb == 0:
            config.offline_max_mb = 20000
        handed_over = False
        new_mode = result.pop("autostart")
        if new_mode != values["autostart"]:
            try:
                handed_over = autostart.set_mode(new_mode, server.data_dir)
            except OSError as ex:
                gui.show_error("AirMan", f"Could not change autostart:\n{ex}")
        for key, value in result.items():
            setattr(config, key, value)
        try:
            config.validate()
        except ValueError as ex:
            gui.show_error("AirMan", str(ex))
            return
        config.save(config_file)
        if handed_over:
            # The background server takes over as soon as this program frees the port.
            _LOGGER.info("Settings saved, the background server takes over")
            gui.show_info("AirMan", "AirMan now runs as a background server, also when nobody "
                                    "is logged in. The tray icon stays, to open, restart or "
                                    "quit it.", close_after=15)
            restart()  # frees the port; the new program finds the server and controls it
            return
        _LOGGER.info("Settings saved, restarting")
        restart()

    def check_updates(icon=None, item=None) -> None:
        find_update(manual=True)

    def install_update(icon=None, item=None) -> None:
        update = state["update"]
        if update is None:
            return
        try:
            data = gui.run_with_progress(
                "AirMan – update",
                lambda progress: (progress(f"Downloading AirMan {update.version}", 0.3),
                                  updater.download(update))[1])
            updater.install(data)
        except Exception as ex:  # noqa: BLE001
            _LOGGER.warning("Update failed: %s", ex)
            gui.show_error("AirMan", f"The update could not be installed:\n{ex}")
            return
        restart()

    def find_update(manual: bool = False) -> None:
        if not updater.can_update():
            if manual:
                gui.show_info("AirMan", "Updates are only available for the AirMan.exe program.")
            return
        try:
            update = updater.check()
        except Exception as ex:  # noqa: BLE001 - offline, repository not public yet, ...
            _LOGGER.info("Update check failed: %s", ex)
            if manual:
                gui.show_error("AirMan", f"Could not check for updates:\n{ex}")
            return
        state["update"] = update
        icon_ref["icon"].update_menu()
        if update is None:
            if manual:
                gui.show_info("AirMan", "AirMan is up to date.")
            return
        _LOGGER.info("Update available: %s", update.version)
        if manual:
            if gui.ask_yes_no("AirMan", f"AirMan {update.version} is available. Install now?"):
                install_update()
            return
        try:
            icon_ref["icon"].notify(f"AirMan {update.version} is available.", "Update")
        except Exception:  # noqa: BLE001
            pass

    def update_loop() -> None:
        import time

        time.sleep(60)
        while not state["restart"]:
            # Once a day: look for a new release. Only tell (tray message and menu)
            # unless automatic updates are switched on in the settings.
            auto = Config.load(config_file).auto_update
            find_update()
            update = state["update"]
            if auto:
                # Never interrupt music: install only while nothing plays.
                if update is not None and not _anything_playing(server):
                    try:
                        updater.install(updater.download(update))
                        _LOGGER.info("Automatic update to %s installed", update.version)
                        restart()
                        return
                    except Exception as ex:  # noqa: BLE001
                        _LOGGER.warning("Automatic update failed: %s", ex)
            time.sleep(3600 if auto and state["update"] else 24 * 3600)

    def open_data(icon=None, item=None) -> None:
        _open_folder(server.data_dir)

    def quit_airman(icon, item=None) -> None:
        _LOGGER.info("Quit from tray")
        icon.stop()

    def restart_airman(icon=None, item=None) -> None:
        if _anything_playing(server) and not gui.ask_yes_no(
                "AirMan", "Music is playing and stops for a moment. Restart AirMan?"):
            return
        _LOGGER.info("Restart from tray")
        restart()

    menu = pystray.Menu(
        pystray.MenuItem("Open AirMan", _in_background(open_airman), default=True),
        pystray.MenuItem("Settings…", _in_background(settings)),
        pystray.MenuItem("Change password…", _in_background(change_password)),
        pystray.MenuItem(lambda item: f"Install update {state['update'].version}"
                         if state["update"] else "Install update",
                         _in_background(install_update),
                         visible=lambda item: state["update"] is not None),
        pystray.MenuItem("Check for updates", _in_background(check_updates),
                         visible=lambda item: updater.can_update()),
        pystray.MenuItem("Open data folder", _in_background(open_data)),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Restart AirMan", _in_background(restart_airman)),
        pystray.MenuItem("Quit", _in_background(quit_airman)),
    )
    _LOGGER.info("Creating tray icon (%s)", ICON)
    icon = pystray.Icon("AirMan", Image.open(ICON), TOOLTIP, menu)
    icon_ref["icon"] = icon

    def ready(icon) -> None:
        try:
            icon.visible = True
            _LOGGER.info("Tray icon visible")
        except Exception:
            _LOGGER.exception("Could not show the tray icon")
            raise
        try:
            icon.notify(f"Open {server.phone_url} on your phone.", "AirMan is running")
        except Exception:  # noqa: BLE001 - notifications are optional
            pass
        if updater.can_update():
            threading.Thread(target=update_loop, name="airman-update", daemon=True).start()

    try:
        icon.run(setup=ready)
    except Exception:
        _LOGGER.exception("Tray icon failed")
        raise
    finally:
        _LOGGER.info("Tray icon stopped")
    background.stop()
    if state["restart"]:
        _LOGGER.info("Restarting: %s", " ".join(_restart_command()))
        subprocess.Popen(_restart_command(), close_fds=True, env=relaunch_env())  # noqa: S603
    return 0
