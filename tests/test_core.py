"""Automated unit and HTTP API tests for SSD'mi Rahat Bırak."""

from __future__ import annotations

import json
import re
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.analyzer import classify_path, find_duplicates
from core.cleaner import is_protected_path
from core.history import HistoryStore
from core.scanner import ScanSession
from core.server import AppState, start_server


class CoreTests(unittest.TestCase):
    def test_protected_paths_guard(self) -> None:
        self.assertTrue(is_protected_path("C:\\")[0])
        self.assertTrue(is_protected_path("C:\\Windows\\System32")[0])
        self.assertTrue(is_protected_path("C:\\Users\\Test\\hiberfil.sys")[0])
        self.assertFalse(is_protected_path("C:\\Windows\\Temp\\old.tmp")[0])
        self.assertFalse(is_protected_path("C:\\Users\\ARDA\\Downloads\\setup.exe")[0])

    def test_classification(self) -> None:
        cat, risk, _ = classify_path("C:\\proj\\node_modules", "node_modules", True)
        self.assertEqual((cat, risk), ("dev", "safe"))
        cat2, risk2, _ = classify_path("C:\\Users\\ARDA\\Videos\\clip.mp4", "clip.mp4", False)
        self.assertEqual((cat2, risk2), ("media", "caution"))

    def test_scanner_and_duplicates_and_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            nm = base / "proj" / "node_modules"
            nm.mkdir(parents=True)
            (nm / "bundle.bin").write_bytes(b"A" * (11 * 1024 * 1024))

            dup_payload = b"XYZ123" * (1024 * 1024)  # ~6 MB
            (base / "copy1.bin").write_bytes(dup_payload)
            (base / "proj" / "copy2.bin").write_bytes(dup_payload)

            sess = ScanSession(str(base))
            sess.run()
            self.assertEqual(sess.status, "done")
            self.assertGreater(sess.total_bytes, 20 * 1024 * 1024)
            self.assertTrue(any(d["name"] == "node_modules" for d in sess.dev_cache_items))

            dups = find_duplicates(sess.dup_candidates)
            self.assertEqual(dups["group_count"], 1)
            self.assertEqual(dups["total_wasted"], len(dup_payload))

            hist = HistoryStore(base / "hist.db")
            hist.save_snapshot(str(base), 100_000_000, 10, [{"name": "proj", "path": str(base / "proj"), "size": 50_000_000}])
            hist.save_snapshot(str(base), 140_000_000, 15, [{"name": "proj", "path": str(base / "proj"), "size": 80_000_000}])
            diff = hist.get_history_and_diff(str(base))
            self.assertEqual(diff["total_delta"], 40_000_000)
            self.assertEqual(diff["deltas"][0]["delta"], 30_000_000)

    def test_ui_dom_ids_match(self) -> None:
        html = (ROOT / "ui" / "index.html").read_text("utf-8")
        js = (ROOT / "ui" / "app.js").read_text("utf-8")
        ids = sorted(set(re.findall(r'el\("([^"]+)"\)', js)))
        missing = [i for i in ids if f'id="{i}"' not in html]
        self.assertEqual(missing, [])
        self.assertGreater(len(ids), 20)

    def test_http_server_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            scan_root = base / "scan_root"
            scan_root.mkdir()
            (scan_root / "big.dat").write_bytes(b"B" * (2 * 1024 * 1024))
            state = AppState(history=HistoryStore(base / "api_hist.db"))
            httpd, port, _ = start_server(ROOT / "ui", state=state)
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(f"http://127.0.0.1:{port}/") as r:
                    self.assertEqual(r.status, 200)

                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/scan/start",
                    data=json.dumps({"path": str(scan_root)}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with opener.open(req) as r:
                    self.assertTrue(json.loads(r.read())["ok"])

                for _ in range(40):
                    with opener.open(f"http://127.0.0.1:{port}/api/scan/status") as r:
                        st = json.loads(r.read())
                        if st["progress"]["status"] == "done":
                            break
                    time.sleep(0.05)

                with opener.open(f"http://127.0.0.1:{port}/api/summary") as r:
                    summary = json.loads(r.read())
                    self.assertTrue(summary["ok"])
                    self.assertEqual(summary["file_count"], 1)

                with opener.open(f"http://127.0.0.1:{port}/api/tree") as r:
                    tree = json.loads(r.read())
                    self.assertTrue(tree["ok"])
                    self.assertEqual(len(tree["node"]["files"]), 1)
            finally:
                httpd.shutdown()
                httpd.server_close()


if __name__ == "__main__":
    unittest.main()
