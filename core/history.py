"""SQLite scan snapshot history and folder growth delta tracking."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


def _default_db_path() -> Path:
    """Resolve a writable history.db path (prefers LOCALAPPDATA, falls back to project data/ or temp)."""
    candidates = [
        Path(os.environ["LOCALAPPDATA"]) / "SSDmiRahatBirak" if os.environ.get("LOCALAPPDATA") else None,
        Path(__file__).resolve().parent.parent / "data",
        Path(tempfile.gettempdir()) / "SSDmiRahatBirak",
    ]
    for folder in candidates:
        if folder is None:
            continue
        try:
            folder.mkdir(parents=True, exist_ok=True)
            probe = folder / ".write_test"
            probe.touch()
            probe.unlink()
            return folder / "history.db"
        except OSError:
            continue
    return Path(tempfile.gettempdir()) / "ssdmi_rahat_birak_history.db"


class HistoryStore:
    """Persist scan summaries and top-level directory snapshots in SQLite."""

    def __init__(self, db_file: Path | None = None) -> None:
        self.db_file = db_file or _default_db_path()
        self._init_db()

    @contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_file)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._session() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS scans (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    root_path TEXT NOT NULL,
                    scanned_at REAL NOT NULL,
                    total_bytes INTEGER NOT NULL,
                    file_count INTEGER NOT NULL,
                    top_dirs_json TEXT NOT NULL
                )
                """
            )

    def save_snapshot(self, root_path: str, total_bytes: int, file_count: int, top_dirs: list[dict[str, Any]]) -> None:
        """Save a scan snapshot keeping the top 40 child directories."""
        compact = [{"name": d["name"], "path": d["path"], "size": d["size"]} for d in top_dirs[:40]]
        with self._session() as conn:
            conn.execute(
                "INSERT INTO scans (root_path, scanned_at, total_bytes, file_count, top_dirs_json) VALUES (?, ?, ?, ?, ?)",
                (root_path, time.time(), total_bytes, file_count, json.dumps(compact, ensure_ascii=False)),
            )

    def get_history_and_diff(self, root_path: str) -> dict[str, Any]:
        """Return recent scans for root_path and size deltas between the latest two scans."""
        with self._session() as conn:
            rows = conn.execute(
                "SELECT id, root_path, scanned_at, total_bytes, file_count, top_dirs_json FROM scans WHERE root_path = ? ORDER BY scanned_at DESC LIMIT 10",
                (root_path,),
            ).fetchall()

        scans = [
            {
                "id": r["id"],
                "scanned_at": r["scanned_at"],
                "total_bytes": r["total_bytes"],
                "file_count": r["file_count"],
            }
            for r in rows
        ]

        deltas: list[dict[str, Any]] = []
        total_delta = 0
        if len(rows) >= 2:
            latest = rows[0]
            prev = rows[1]
            total_delta = latest["total_bytes"] - prev["total_bytes"]
            cur_map = {d["path"]: d for d in json.loads(latest["top_dirs_json"])}
            prev_map = {d["path"]: d for d in json.loads(prev["top_dirs_json"])}
            for p in set(cur_map) | set(prev_map):
                c_sz = cur_map.get(p, {}).get("size", 0)
                p_sz = prev_map.get(p, {}).get("size", 0)
                diff = c_sz - p_sz
                if abs(diff) >= 5 * 1024 * 1024:
                    name = (cur_map.get(p) or prev_map.get(p) or {}).get("name", p)
                    deltas.append({"name": name, "path": p, "current": c_sz, "previous": p_sz, "delta": diff})
            deltas.sort(key=lambda d: abs(d["delta"]), reverse=True)

        return {
            "scans": scans,
            "total_delta": total_delta,
            "deltas": deltas[:25],
        }
