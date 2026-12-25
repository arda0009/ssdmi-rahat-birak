"""Ultra-fast parallel Windows disk scanner using os.scandir and lock-minimal worker pool."""

from __future__ import annotations

import heapq
import os
import queue
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.analyzer import build_diagnosis_summary, classify_path, is_dev_or_cache_target
from core.cleaner import is_protected_fast

# Directories that contain tens of thousands of hardlinked OS manifests or OS-managed recycle/shadow data
FAST_SKIP_DIR_NAMES = {"winsxs", "$recycle.bin", "system volume information"}


def _is_link_or_junction(entry: os.DirEntry[str]) -> bool:
    """Fast reparse/symlink/junction check using cached DirEntry metadata (zero extra stat calls)."""
    try:
        if entry.is_symlink():
            return True
        is_junc = getattr(entry, "is_junction", None)
        if is_junc and is_junc():
            return True
    except OSError:
        return True
    return False


@dataclass
class DirNode:
    """In-memory directory node storing aggregated sizes and direct files."""

    name: str
    path: str
    parent_path: str | None = None
    depth: int = 0
    self_size: int = 0
    self_small_size: int = 0
    self_file_count: int = 0
    total_size: int = 0
    file_count: int = 0
    dir_count: int = 0
    children: list["DirNode"] = field(default_factory=list)
    top_files: list[dict[str, Any]] = field(default_factory=list)
    category: str = "other"
    risk: str = "caution"
    reason: str = ""


class ScanSession:
    """Holds live scan progress, resulting directory tree, and analytics indices."""

    def __init__(self, root_path: str, fast_mode: bool = True) -> None:
        self.root_path = str(Path(root_path).resolve())
        self.fast_mode = fast_mode
        self.started_at = time.time()
        self.finished_at: float | None = None
        self.status = "running"  # running | done | cancelled | error
        self.error: str = ""
        self.cancel_event = threading.Event()

        self.scanned_files = 0
        self.scanned_dirs = 0
        self.skipped_errors = 0
        self.total_bytes = 0
        self.current_path = self.root_path

        self.root_node: DirNode | None = None
        self.node_index: dict[str, DirNode] = {}
        self.largest_files: list[dict[str, Any]] = []
        self.dev_cache_items: list[dict[str, Any]] = []
        self.categories: dict[str, int] = defaultdict(int)
        self.dup_candidates: list[tuple[int, str]] = []
        self.insights: list[dict[str, Any]] = []
        self.duplicates_cache: dict[str, Any] | None = None

    def progress_dict(self) -> dict[str, Any]:
        """Return lightweight JSON-serializable scan telemetry."""
        elapsed = (self.finished_at or time.time()) - self.started_at
        return {
            "root": self.root_path,
            "fast_mode": self.fast_mode,
            "status": self.status,
            "error": self.error,
            "scanned_files": self.scanned_files,
            "scanned_dirs": self.scanned_dirs,
            "skipped_errors": self.skipped_errors,
            "total_bytes": self.total_bytes,
            "current_path": self.current_path,
            "elapsed": round(elapsed, 2),
        }

    def run(self) -> None:
        """Execute parallel directory scan and bottom-up aggregation."""
        try:
            root_name = os.path.basename(self.root_path) or self.root_path
            cat, risk, reason = classify_path(self.root_path, root_name, True)
            root_node = DirNode(
                name=root_name,
                path=self.root_path,
                parent_path=None,
                depth=0,
                category=cat,
                risk=risk,
                reason=reason,
            )

            work_q: queue.Queue[DirNode | None] = queue.Queue()
            work_q.put(root_node)

            lock = threading.Lock()
            pending = 1
            all_nodes: list[DirNode] = [root_node]
            self.node_index[self.root_path] = root_node

            # Per-worker accumulators merged at the end to minimize lock contention
            worker_count = min(12, max(4, (os.cpu_count() or 4) * 2))
            worker_heaps: list[list[tuple[int, int, dict[str, Any]]]] = [[] for _ in range(worker_count)]
            worker_dups: list[list[tuple[int, str]]] = [[] for _ in range(worker_count)]
            worker_cats: list[dict[str, int]] = [defaultdict(int) for _ in range(worker_count)]
            worker_stats = [[0, 0, 0, 0] for _ in range(worker_count)]  # files, dirs, bytes, errors

            def worker(wid: int) -> None:
                nonlocal pending
                local_heap = worker_heaps[wid]
                local_dups = worker_dups[wid]
                local_cats = worker_cats[wid]
                stats = worker_stats[wid]
                seq = wid * 10_000_000

                while True:
                    node = work_q.get()
                    if node is None:
                        work_q.task_done()
                        return

                    try:
                        if self.cancel_event.is_set():
                            continue

                        stats[1] += 1
                        if (stats[1] & 63) == 0:
                            # Periodically publish progress without locking every file
                            self.current_path = node.path
                            self.scanned_files = sum(s[0] for s in worker_stats)
                            self.scanned_dirs = sum(s[1] for s in worker_stats)
                            self.total_bytes = sum(s[2] for s in worker_stats)
                            self.skipped_errors = sum(s[3] for s in worker_stats)

                        direct_big_files: list[dict[str, Any]] = []
                        new_children: list[DirNode] = []

                        try:
                            with os.scandir(node.path) as it:
                                for entry in it:
                                    if self.cancel_event.is_set():
                                        break
                                    try:
                                        if _is_link_or_junction(entry):
                                            continue
                                        if entry.is_file(follow_symlinks=False):
                                            sz = entry.stat(follow_symlinks=False).st_size
                                            node.self_size += sz
                                            node.self_file_count += 1
                                            stats[0] += 1
                                            stats[2] += sz

                                            if sz < 1_048_576:
                                                # Fast path: skip per-file string classification for tiny files
                                                node.self_small_size += sz
                                            else:
                                                fcat, frisk, freason = classify_path(entry.path, entry.name, False)
                                                local_cats[fcat] += sz
                                                if sz >= 5_242_880:
                                                    local_dups.append((sz, entry.path))

                                                f_info = {
                                                    "name": entry.name,
                                                    "path": entry.path,
                                                    "size": sz,
                                                    "category": fcat,
                                                    "risk": frisk,
                                                    "reason": freason,
                                                    "protected": is_protected_fast(entry.path)[0],
                                                }
                                                direct_big_files.append(f_info)
                                                seq += 1
                                                if len(local_heap) < 300:
                                                    heapq.heappush(local_heap, (sz, seq, f_info))
                                                elif sz > local_heap[0][0]:
                                                    heapq.heapreplace(local_heap, (sz, seq, f_info))
                                        elif entry.is_dir(follow_symlinks=False):
                                            if self.fast_mode and entry.name.lower() in FAST_SKIP_DIR_NAMES:
                                                continue
                                            ccat, crisk, creason = classify_path(entry.path, entry.name, True)
                                            child = DirNode(
                                                name=entry.name,
                                                path=entry.path,
                                                parent_path=node.path,
                                                depth=node.depth + 1,
                                                category=ccat,
                                                risk=crisk,
                                                reason=creason,
                                            )
                                            new_children.append(child)
                                    except OSError:
                                        stats[3] += 1
                        except OSError:
                            stats[3] += 1

                        if direct_big_files:
                            direct_big_files.sort(key=lambda f: f["size"], reverse=True)
                            node.top_files = direct_big_files[:60]

                        if new_children:
                            node.children = new_children
                            with lock:
                                for c in new_children:
                                    self.node_index[c.path] = c
                                    all_nodes.append(c)
                                pending += len(new_children)
                            for c in new_children:
                                work_q.put(c)
                    finally:
                        with lock:
                            pending -= 1
                            if pending == 0:
                                for _ in range(worker_count):
                                    work_q.put(None)
                        work_q.task_done()

            threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(worker_count)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            # Finalize metrics
            self.scanned_files = sum(s[0] for s in worker_stats)
            self.scanned_dirs = sum(s[1] for s in worker_stats)
            self.total_bytes = sum(s[2] for s in worker_stats)
            self.skipped_errors = sum(s[3] for s in worker_stats)

            for cat_map in worker_cats:
                for k, v in cat_map.items():
                    self.categories[k] += v

            # Bottom-up aggregation in reverse depth order
            all_nodes.sort(key=lambda n: n.depth, reverse=True)
            for node in all_nodes:
                if node.self_small_size:
                    self.categories[node.category] += node.self_small_size

                total_sz = node.self_size
                total_fc = node.self_file_count
                total_dc = 0
                for c in node.children:
                    total_sz += c.total_size
                    total_fc += c.file_count
                    total_dc += 1 + c.dir_count

                node.total_size = total_sz
                node.file_count = total_fc
                node.dir_count = total_dc
                if len(node.children) > 1:
                    node.children.sort(key=lambda c: c.total_size, reverse=True)

                if node.total_size >= 10_485_760:
                    is_target, kind, target_reason = is_dev_or_cache_target(node.path, node.name)
                    if is_target:
                        blocked, _ = is_protected_fast(node.path)
                        self.dev_cache_items.append(
                            {
                                "name": node.name,
                                "path": node.path,
                                "size": node.total_size,
                                "files": node.file_count,
                                "kind": kind,
                                "risk": "system" if blocked else ("safe" if kind == "cache" or node.name.lower() in {"node_modules", "__pycache__"} else "caution"),
                                "reason": target_reason,
                                "protected": blocked,
                            }
                        )

            merged_heap: list[tuple[int, int, dict[str, Any]]] = []
            for h in worker_heaps:
                merged_heap.extend(h)
            merged_heap.sort(key=lambda x: x[0], reverse=True)
            self.largest_files = [item[2] for item in merged_heap[:300]]

            for dl in worker_dups:
                self.dup_candidates.extend(dl)

            self.dev_cache_items.sort(key=lambda x: x["size"], reverse=True)
            self.root_node = root_node
            self.insights = build_diagnosis_summary(
                root_node.total_size,
                dict(self.categories),
                self.largest_files,
                self.dev_cache_items,
            )
            self.status = "cancelled" if self.cancel_event.is_set() else "done"
        except Exception as exc:
            self.status = "error"
            self.error = str(exc)
        finally:
            self.finished_at = time.time()

    def remove_path_from_cache(self, target_path: str) -> None:
        """Update in-memory indices after a file or folder is moved to Recycle Bin."""
        norm = str(Path(target_path).resolve())
        node = self.node_index.pop(norm, None)
        if node and node.parent_path and node.parent_path in self.node_index:
            parent = self.node_index[node.parent_path]
            parent.children = [c for c in parent.children if c.path != norm]
            delta = node.total_size
            cur: DirNode | None = parent
            while cur:
                cur.total_size = max(0, cur.total_size - delta)
                cur = self.node_index.get(cur.parent_path) if cur.parent_path else None
            self.total_bytes = max(0, self.total_bytes - delta)

        removed_file_size = 0
        new_largest = []
        for f in self.largest_files:
            if f["path"] == norm or f["path"].startswith(norm + os.sep):
                if not node:
                    removed_file_size += f["size"]
            else:
                new_largest.append(f)
        self.largest_files = new_largest
        self.dev_cache_items = [d for d in self.dev_cache_items if d["path"] != norm and not d["path"].startswith(norm + os.sep)]

        if not node and removed_file_size > 0:
            parent_dir = str(Path(norm).parent)
            cur = self.node_index.get(parent_dir)
            if cur:
                cur.self_size = max(0, cur.self_size - removed_file_size)
                cur.top_files = [f for f in cur.top_files if f["path"] != norm]
            while cur:
                cur.total_size = max(0, cur.total_size - removed_file_size)
                cur = self.node_index.get(cur.parent_path) if cur.parent_path else None
            self.total_bytes = max(0, self.total_bytes - removed_file_size)

    def serialize_node(self, target_path: str | None = None) -> dict[str, Any] | None:
        """Return node details, direct children folders, and top direct files for UI drill-down."""
        if not self.root_node:
            return None
        path_key = str(Path(target_path).resolve()) if target_path else self.root_path
        node = self.node_index.get(path_key, self.root_node)
        total = max(1, node.total_size)

        breadcrumbs = []
        cur: DirNode | None = node
        while cur:
            breadcrumbs.append({"name": cur.name, "path": cur.path})
            cur = self.node_index.get(cur.parent_path) if cur.parent_path else None
        breadcrumbs.reverse()

        children_out = [
            {
                "name": c.name,
                "path": c.path,
                "is_dir": True,
                "size": c.total_size,
                "pct": round((c.total_size / total) * 100, 1),
                "file_count": c.file_count,
                "category": c.category,
                "risk": c.risk,
                "reason": c.reason,
                "protected": is_protected_fast(c.path)[0],
            }
            for c in node.children[:120]
        ]

        files_out = [
            {
                **f,
                "is_dir": False,
                "pct": round((f["size"] / total) * 100, 1),
            }
            for f in node.top_files[:60]
        ]

        return {
            "name": node.name,
            "path": node.path,
            "total_size": node.total_size,
            "self_size": node.self_size,
            "file_count": node.file_count,
            "dir_count": node.dir_count,
            "breadcrumbs": breadcrumbs,
            "children": children_out,
            "files": files_out,
        }
