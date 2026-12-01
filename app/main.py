"""
Synk desktop app entry point.

    ./venv/bin/python app/main.py            # native window (pywebview)
    ./venv/bin/python app/main.py --browser  # use your default browser instead
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import sys
import threading
import urllib.request
import webbrowser
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from service import ROOT_DIR, STATE_DIR, AppState, Reminder, SynkService  # noqa: E402
from server import SynkServer  # noqa: E402
from version import APP_VERSION  # noqa: E402

INSTANCE_LOCK = STATE_DIR / "instance.lock"
INSTANCE_INFO = STATE_DIR / "instance.json"

ICON_PATHS = [
    Path.home() / "Applications" / "Synk.app" / "Contents" / "Resources" / "Synk.icns",  # --install moves it here
    APP_DIR / "dist" / "Synk.app" / "Contents" / "Resources" / "Synk.icns",
    APP_DIR / "static" / "icon.png",
]


def _macos_branding() -> None:
    """Best effort: show 'Synk' (not 'Python') in the menu bar and Dock."""
    if sys.platform != "darwin":
        return
    try:
        from Foundation import NSBundle  # type: ignore
        info = NSBundle.mainBundle().localizedInfoDictionary() or NSBundle.mainBundle().infoDictionary()
        if info is not None:
            info["CFBundleName"] = "Synk"
    except Exception:
        pass


def _macos_dock_icon() -> None:
    if sys.platform != "darwin":
        return
    try:
        from AppKit import NSApplication, NSImage  # type: ignore
        for path in ICON_PATHS:
            if path.exists():
                image = NSImage.alloc().initWithContentsOfFile_(str(path))
                if image is not None:
                    NSApplication.sharedApplication().setApplicationIconImage_(image)
                    return
    except Exception:
        pass


def _focus_window(window) -> None:
    try:
        window.restore()
        window.show()
    except Exception:
        pass
    if sys.platform == "darwin":
        try:
            from AppKit import NSApplication  # type: ignore
            from PyObjCTools import AppHelper  # type: ignore
            AppHelper.callAfter(lambda: NSApplication.sharedApplication().activateIgnoringOtherApps_(True))
        except Exception:
            pass


def _acquire_single_instance():
    """Returns a held lock file handle, or None if Synk is already running."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    handle = open(INSTANCE_LOCK, "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except OSError:
        handle.close()
        return None


def _write_instance_info(server: SynkServer) -> None:
    fd = os.open(str(INSTANCE_INFO), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"port": server.port, "token": server.token, "pid": os.getpid()}, f)


def _focus_running_instance() -> bool:
    """Asks the already-running Synk to bring its window to the front."""
    try:
        info = json.loads(INSTANCE_INFO.read_text())
        request = urllib.request.Request(
            f"http://127.0.0.1:{info['port']}/api/focus", data=b"{}", method="POST",
            headers={"X-Synk-Token": info["token"], "Content-Type": "application/json"})
        urllib.request.urlopen(request, timeout=3).close()
        return True
    except Exception:
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Synk desktop app")
    parser.add_argument("--browser", action="store_true", help="open in the default browser instead of a native window")
    parser.add_argument("--port", type=int, default=0, help="port for the local server (default: random)")
    parser.add_argument("--serve-only", action="store_true", help="only run the local server and print its URL (for development)")
    parser.add_argument("--no-reminder", action="store_true", help="don't run the background reminder")
    args = parser.parse_args()

    os.chdir(ROOT_DIR)  # the original modules expect to run from the repo root

    # One Synk at a time: a second launch (Dock, Spotlight, clicking a reminder)
    # just brings the running window to the front.
    lock = None
    if not args.serve_only:
        lock = _acquire_single_instance()
        if lock is None:
            if _focus_running_instance():
                return
            print("Another Synk instance seems to be running but isn't responding.")
            sys.exit(1)

    service = SynkService(app_state=AppState())
    reminder = Reminder(service, service.app_state)
    server = SynkServer(service, reminder, port=args.port)
    server.start()
    if lock is not None:
        _write_instance_info(server)

    def connect_then_check():
        service.connect()
        reminder.poke()

    service.connecting = True
    threading.Thread(target=connect_then_check, name="synk-connect", daemon=True).start()
    if not args.no_reminder:
        reminder.start()

    webview = None
    if not (args.browser or args.serve_only):
        try:
            import webview  # type: ignore
        except ImportError:
            print("pywebview is not installed; opening Synk in your browser instead.")
            print("Install it by running: ./app/build_macos_app.sh  (it also upgrades pip, which old venvs need)")

    if webview is None:
        print(f"Synk is running at {server.url}")
        print("Press Ctrl+C to quit.", flush=True)
        if not args.serve_only:
            server.on_focus = lambda: webbrowser.open(server.url)
            webbrowser.open(server.url)
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            print("\nSynk stopped. Goodbye! 👋")
        return

    _macos_branding()
    window = webview.create_window(
        f"Synk (v{APP_VERSION})",
        server.url,
        width=1240,
        height=820,
        min_size=(960, 620),
        background_color="#F5F5F8",  # same as --bg in app.css, so the launch screen appears without a flash
        text_select=True,
    )
    server.on_focus = lambda: _focus_window(window)
    webview.start(_macos_dock_icon)
    server.stop()


if __name__ == "__main__":
    main()
