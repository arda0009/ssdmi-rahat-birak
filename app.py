"""Desktop launcher for SSD'mi Rahat Bırak."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import webbrowser
from pathlib import Path

from core.server import start_server

BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
UI_DIR = BASE_DIR / "ui"


def _find_edge_or_chrome() -> str | None:
    """Locate Edge or Chrome on Windows for standalone --app window fallback."""
    candidates = [
        os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(os.environ.get("ProgramFiles", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(os.environ.get("ProgramFiles", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return shutil.which("msedge") or shutil.which("chrome")


def _app_profile_dir() -> str:
    """Return a persistent, writable browser profile directory so Edge/Chrome stays attached to Popen."""
    if getattr(sys, "frozen", False):
        base = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "SSDmiRahatBirak"
    else:
        base = BASE_DIR / "data"
    profile = base / "app_profile"
    try:
        profile.mkdir(parents=True, exist_ok=True)
        return str(profile)
    except OSError:
        return tempfile.mkdtemp(prefix="srb_profile_")


def main() -> int:
    """Start local engine server and open the desktop application window."""
    httpd, port, _ = start_server(UI_DIR)
    url = f"http://127.0.0.1:{port}/"

    if "--no-gui" in sys.argv:
        print(f"Server running at {url}")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        return 0

    try:
        import webview  # type: ignore

        webview.create_window(
            "SSD'mi Rahat Bırak",
            url,
            width=1280,
            height=840,
            min_size=(940, 640),
        )
        webview.start()
        return 0
    except ImportError:
        browser_exe = _find_edge_or_chrome()
        if browser_exe:
            print(f"SSD'mi Rahat Bırak çalışıyor: {url}")
            profile_dir = _app_profile_dir()
            launched_at = time.monotonic()
            proc = subprocess.Popen(
                [
                    browser_exe,
                    f"--app={url}",
                    f"--user-data-dir={profile_dir}",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--window-size=1280,840",
                ]
            )
            proc.wait()
            # Eğer tarayıcı mevcut bir örneğe devredip anında çıktıysa sunucuyu açık tut
            if time.monotonic() - launched_at < 3.0:
                print("Pencere açıkken bu terminali kapatmayın (kapatmak için Ctrl+C)...")
                try:
                    while True:
                        time.sleep(1)
                except KeyboardInterrupt:
                    pass
            return 0

        print(f"Tarayıcıda açılıyor: {url}")
        webbrowser.open(url)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        return 0
    finally:
        httpd.shutdown()
        httpd.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
