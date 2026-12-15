"""StreamClip Desktop App: native Windows WebView2 studio + system tray."""
from __future__ import annotations

import sys

if len(sys.argv) >= 3 and sys.argv[1] == "-m" and sys.argv[2] == "streamlink_cli":
    sys.argv = ["streamlink", *sys.argv[3:]]
    from streamlink_cli.main import main as _sl_main
    raise SystemExit(_sl_main())

import argparse
import ctypes
import multiprocessing
import os
import subprocess
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from streamclip import config
from streamclip.manager import Manager
from streamclip.web import create_app


def _setup_windowless_runtime(log_dir: Path) -> None:
    """Redirect missing stdio in GUI mode and hide child console windows."""
    if sys.stdout is None or sys.stderr is None:
        log_dir.mkdir(parents=True, exist_ok=True)
        fh = open(log_dir / "desktop.log", "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = fh
        if sys.stderr is None:
            sys.stderr = fh

    if sys.platform == "win32" and not getattr(subprocess.Popen, "_sc_patched", False):
        orig_init = subprocess.Popen.__init__
        no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

        def _quiet_popen_init(self, *args, **kwargs):
            kwargs.setdefault("creationflags", no_win)
            return orig_init(self, *args, **kwargs)

        subprocess.Popen.__init__ = _quiet_popen_init
        subprocess.Popen._sc_patched = True


def _set_app_id() -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("StreamClip.Studio.Desktop")
        except Exception:
            pass


def _asset_path(name: str) -> Path | None:
    candidates = [
        Path(__file__).resolve().parent / "streamclip" / "assets" / name,
        Path(getattr(sys, "_MEIPASS", "")) / "streamclip" / "assets" / name,
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        if sys.platform == "win32":
            import _winapi
            handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)
            try:
                return _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT
            finally:
                _winapi.CloseHandle(handle)
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (ProcessLookupError, OSError):
        return False


def _lock_alive(buf: Path) -> bool:
    lock = Path(buf) / ".watch.lock"
    if not lock.exists():
        return False
    try:
        pid = int(lock.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    return _is_pid_alive(pid)


def _acquire_watch_lock(buf: Path) -> Path:
    lock = Path(buf) / ".watch.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    if lock.exists():
        try:
            pid = int(lock.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            pid = None
        if pid and _is_pid_alive(pid):
            raise RuntimeError(f"streamclip watcher already running (pid {pid})")
        lock.unlink(missing_ok=True)
    lock.write_text(str(os.getpid()), encoding="utf-8")
    return lock


def _probe_url(url: str, timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/live", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def launch_app(config_path: str = "config.toml", live: bool = True, smoke_test: bool = False) -> int:
    _set_app_id()
    cfg = config.load(config_path)
    root = Path(cfg["_root"])
    _setup_windowless_runtime(root)

    out = config.resolve_dir(cfg, "output_dir")
    buf = config.resolve_dir(cfg, "buffer_dir")
    out.mkdir(parents=True, exist_ok=True)
    buf.mkdir(parents=True, exist_ok=True)

    host = cfg["web"].get("host", "127.0.0.1")
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    port = int(cfg["web"].get("port", 5000))
    existing_url = f"http://{host}:{port}"

    owns_backend = True
    lock: Path | None = None
    manager: Manager | None = None
    server = None
    srv_thread: threading.Thread | None = None

    if _lock_alive(buf) and _probe_url(existing_url, timeout=1.2):
        # Connect desktop window cleanly to already-running watcher/server
        owns_backend = False
        url = existing_url
    else:
        if live and not smoke_test:
            lock = _acquire_watch_lock(buf)
        manager = Manager(cfg, out, buf, live=(live and not smoke_test))
        app = create_app(cfg, out, buf, manager)

        from werkzeug.serving import make_server

        try:
            server = make_server(host, port, app, threaded=True)
        except OSError:
            server = make_server(host, 0, app, threaded=True)
            port = server.server_port
        url = f"http://{host}:{port}"
        srv_thread = threading.Thread(target=server.serve_forever, daemon=True, name="streamclip-web")
        srv_thread.start()

        deadline = time.time() + 10.0
        while time.time() < deadline:
            if _probe_url(url, timeout=0.5):
                break
            time.sleep(0.08)

    if smoke_test:
        ok = _probe_url(url, timeout=1.0)
        if server is not None:
            server.shutdown()
        if manager is not None:
            manager.stop()
        if lock is not None:
            lock.unlink(missing_ok=True)
        print(f"DESKTOP_SMOKE_OK {url}" if ok else f"DESKTOP_SMOKE_FAIL {url}")
        return 0 if ok else 1

    import webview

    webview.settings["ALLOW_DOWNLOADS"] = True
    ico_path = _asset_path("app.ico")
    png_path = _asset_path("app.png") or ico_path
    storage_dir = root / ".webview"
    storage_dir.mkdir(parents=True, exist_ok=True)

    win = webview.create_window(
        "StreamClip Studio — AI Auto-Clipper",
        url,
        width=1440,
        height=900,
        min_size=(960, 620),
        background_color="#05070A",
        text_select=True,
    )

    tray_icon = None

    def _start_tray() -> None:
        nonlocal tray_icon
        try:
            import pystray
            from PIL import Image

            if png_path and png_path.exists():
                img = Image.open(png_path)
            else:
                img = Image.new("RGBA", (64, 64), (196, 255, 0, 255))

            def _show(icon=None, item=None):
                try:
                    win.show()
                    win.restore()
                except Exception:
                    pass

            def _hide(icon=None, item=None):
                try:
                    win.hide()
                except Exception:
                    pass

            def _open_clips(icon=None, item=None):
                try:
                    os.startfile(str(out))
                except Exception:
                    pass

            def _open_browser(icon=None, item=None):
                webbrowser.open(url)

            def _quit(icon=None, item=None):
                try:
                    win.destroy()
                except Exception:
                    pass

            menu = pystray.Menu(
                pystray.MenuItem("Open StreamClip", _show, default=True),
                pystray.MenuItem("Minimize to Tray", _hide),
                pystray.MenuItem("Open Clips Folder", _open_clips),
                pystray.MenuItem("Open in Browser", _open_browser),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Quit StreamClip", _quit),
            )
            tray_icon = pystray.Icon("StreamClip", img, "StreamClip Studio", menu)
            threading.Thread(target=tray_icon.run, daemon=True, name="streamclip-tray").start()
        except Exception:
            tray_icon = None

    def _cleanup() -> None:
        nonlocal tray_icon
        if tray_icon is not None:
            try:
                tray_icon.stop()
            except Exception:
                pass
            tray_icon = None
        if owns_backend:
            if server is not None:
                try:
                    server.shutdown()
                except Exception:
                    pass
            if manager is not None:
                try:
                    manager.stop()
                except Exception:
                    pass
            if lock is not None:
                lock.unlink(missing_ok=True)

    win.events.closed += _cleanup
    try:
        webview.start(
            _start_tray,
            gui="edgechromium" if sys.platform == "win32" else None,
            private_mode=False,
            storage_path=str(storage_dir),
            icon=str(ico_path) if ico_path else None,
        )
    finally:
        _cleanup()
    return 0


def main() -> int:
    multiprocessing.freeze_support()
    ap = argparse.ArgumentParser(description="StreamClip Desktop App")
    ap.add_argument("--config", default="config.toml")
    ap.add_argument("--web-only", action="store_true", help="Dashboard only without live recording")
    ap.add_argument("--smoke-test", action="store_true", help="Start server, verify /api/live, and exit")
    args = ap.parse_args()
    return launch_app(args.config, live=not args.web_only, smoke_test=args.smoke_test)


if __name__ == "__main__":
    raise SystemExit(main())
