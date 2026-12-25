"""Local HTTP API and static UI server for SSD'mi Rahat Bırak."""

from __future__ import annotations

import functools
import http.server
import json
import os
import socketserver
import threading
import urllib.parse
from pathlib import Path
from typing import Any

from core.analyzer import find_duplicates
from core.cleaner import get_drives, reveal_in_explorer, send_to_recycle_bin
from core.history import HistoryStore
from core.scanner import ScanSession


class AppState:
    """Thread-safe holder for the active scan session and history store."""

    def __init__(self, history: HistoryStore | None = None) -> None:
        self.lock = threading.Lock()
        self.session: ScanSession | None = None
        self.history = history or HistoryStore()
        self.snapshot_saved = False


def pick_folder_dialog() -> str | None:
    """Open native OS folder picker dialog using tkinter."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        selected = filedialog.askdirectory(title="Taranacak Klasörü Seçin")
        root.destroy()
        return selected or None
    except Exception:
        return None


class DesktopRequestHandler(http.server.SimpleHTTPRequestHandler):
    """Serves static UI assets and JSON endpoints for disk analysis."""

    state: AppState

    def log_message(self, format: str, *args: Any) -> None:
        # Keep console clean during desktop runs
        return

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0 or length > 1_000_000:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        route = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if route == "/api/drives":
            self._send_json(200, {"ok": True, "drives": get_drives()})
            return

        if route == "/api/scan/status":
            with self.state.lock:
                sess = self.state.session
                if not sess:
                    self._send_json(200, {"ok": True, "active": False})
                    return
                prog = sess.progress_dict()
                if sess.status == "done" and not self.state.snapshot_saved and sess.root_node:
                    top_dirs = [
                        {"name": c.name, "path": c.path, "size": c.total_size}
                        for c in sess.root_node.children[:40]
                    ]
                    self.state.history.save_snapshot(
                        sess.root_path,
                        sess.root_node.total_size,
                        sess.scanned_files,
                        top_dirs,
                    )
                    self.state.snapshot_saved = True
            self._send_json(200, {"ok": True, "active": True, "progress": prog})
            return

        if route == "/api/summary":
            with self.state.lock:
                sess = self.state.session
                if not sess or not sess.root_node:
                    self._send_json(404, {"ok": False, "error": "Henüz tamamlanmış tarama yok."})
                    return
                payload = {
                    "ok": True,
                    "root": sess.root_path,
                    "total_bytes": sess.root_node.total_size,
                    "file_count": sess.scanned_files,
                    "dir_count": sess.scanned_dirs,
                    "skipped_errors": sess.skipped_errors,
                    "categories": dict(sess.categories),
                    "insights": sess.insights,
                    "largest_files": sess.largest_files[:250],
                    "dev_cache": sess.dev_cache_items[:150],
                }
            self._send_json(200, payload)
            return

        if route == "/api/tree":
            target = (qs.get("path") or [None])[0]
            with self.state.lock:
                sess = self.state.session
                if not sess or not sess.root_node:
                    self._send_json(404, {"ok": False, "error": "Tarama verisi yok."})
                    return
                node_data = sess.serialize_node(target)
            self._send_json(200, {"ok": True, "node": node_data})
            return

        if route == "/api/duplicates":
            with self.state.lock:
                sess = self.state.session
                if not sess:
                    self._send_json(404, {"ok": False, "error": "Önce bir tarama yapın."})
                    return
                if sess.duplicates_cache is None:
                    sess.duplicates_cache = find_duplicates(sess.dup_candidates)
                res = sess.duplicates_cache
            self._send_json(200, {"ok": True, "duplicates": res})
            return

        if route == "/api/history":
            root_arg = (qs.get("root") or [None])[0]
            with self.state.lock:
                root_key = root_arg or (self.state.session.root_path if self.state.session else "")
            if not root_key:
                self._send_json(200, {"ok": True, "history": {"scans": [], "total_delta": 0, "deltas": []}})
                return
            hist = self.state.history.get_history_and_diff(root_key)
            self._send_json(200, {"ok": True, "history": hist})
            return

        super().do_GET()

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        route = parsed.path
        body = self._read_json()

        if route == "/api/pick-folder":
            selected = pick_folder_dialog()
            self._send_json(200, {"ok": True, "path": selected})
            return

        if route == "/api/scan/start":
            raw_path = str(body.get("path") or "").strip()
            fast_mode = bool(body.get("fast_mode", True))
            if not raw_path or not os.path.exists(raw_path):
                self._send_json(400, {"ok": False, "error": "Geçerli bir sürücü veya klasör yolu seçin."})
                return
            with self.state.lock:
                if self.state.session and self.state.session.status == "running":
                    self.state.session.cancel_event.set()
                sess = ScanSession(raw_path, fast_mode=fast_mode)
                self.state.session = sess
                self.state.snapshot_saved = False
                t = threading.Thread(target=sess.run, daemon=True)
                t.start()
            self._send_json(200, {"ok": True, "progress": sess.progress_dict()})
            return

        if route == "/api/scan/cancel":
            with self.state.lock:
                if self.state.session and self.state.session.status == "running":
                    self.state.session.cancel_event.set()
            self._send_json(200, {"ok": True})
            return

        if route == "/api/open-explorer":
            target = str(body.get("path") or "").strip()
            ok, msg = reveal_in_explorer(target)
            self._send_json(200 if ok else 400, {"ok": ok, "message": msg})
            return

        if route == "/api/trash":
            target = str(body.get("path") or "").strip()
            ok, msg = send_to_recycle_bin(target)
            if ok:
                with self.state.lock:
                    if self.state.session:
                        self.state.session.remove_path_from_cache(target)
                        self.state.session.duplicates_cache = None
            self._send_json(200 if ok else 400, {"ok": ok, "message": msg})
            return

        self._send_json(404, {"ok": False, "error": "Bilinmeyen uç nokta."})


class ThreadingTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """Multi-threaded HTTP server allowing concurrent UI polling during scans."""

    daemon_threads = True


def start_server(ui_dir: Path, state: AppState | None = None) -> tuple[ThreadingTCPServer, int, AppState]:
    """Start local HTTP server on 127.0.0.1 with an ephemeral free port."""
    app_state = state or AppState()

    class BoundHandler(DesktopRequestHandler):
        pass

    BoundHandler.state = app_state
    handler_factory = functools.partial(BoundHandler, directory=str(ui_dir))
    httpd = ThreadingTCPServer(("127.0.0.1", 0), handler_factory)
    port = int(httpd.server_address[1])
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port, app_state
