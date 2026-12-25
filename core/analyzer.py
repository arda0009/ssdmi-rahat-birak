"""Rule-based disk bloat diagnostics, risk classification, and duplicate detection."""

from __future__ import annotations

import hashlib
import os
from collections import defaultdict
from pathlib import Path
from typing import Any

from core.cleaner import is_protected_fast

DEV_DIR_NAMES = {
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".gradle",
    "target",
    ".cargo",
    ".nuget",
    "dist",
    "build",
    ".next",
    ".nuxt",
    "vendor",
}

CACHE_DIR_NAMES = {
    "temp",
    "tmp",
    "cache",
    "cache2",
    "code cache",
    "gpucache",
    "shadercache",
    "dxcache",
    "glcache",
    "crashdumps",
    "prefetch",
    "pip",
    "npm-cache",
    "_cacache",
    "yarn",
    "pnpm-store",
    "thumbnails",
}

MEDIA_EXTS = {
    ".mp4", ".mkv", ".mov", ".avi", ".wmv", ".flv", ".webm", ".m4v",
    ".mp3", ".wav", ".flac", ".aac", ".psd", ".ai", ".raw", ".cr2",
}

ARCHIVE_EXTS = {
    ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso", ".img", ".cab", ".msi",
}

DEV_EXTS = {
    ".vhdx", ".vmdk", ".vdi", ".pdb", ".ilk", ".obj", ".o", ".a", ".lib",
    ".whl", ".egg", ".sqlite", ".db", ".log",
}

GAME_DIR_HINTS = {
    "steam", "steamapps", "epic games", "riot games", "xboxgames",
    "ubisoft", "ea games", "battle.net", "origin games",
}


def classify_path(path: str, name: str, is_dir: bool) -> tuple[str, str, str]:
    """
    Return (category, risk, reason) for a file or folder.
    - category: 'dev' | 'cache' | 'media' | 'games' | 'system' | 'other'
    - risk: 'safe' | 'caution' | 'system'
    """
    blocked, block_reason = is_protected_fast(path)
    if blocked:
        return "system", "system", block_reason

    lower_path = path.lower()
    lower_name = name.lower()
    dot_idx = lower_name.rfind(".")
    ext = lower_name[dot_idx:] if (not is_dir and dot_idx != -1) else ""

    if is_dir:
        if lower_name in {"node_modules", "__pycache__", ".pytest_cache", ".mypy_cache"}:
            return "dev", "safe", "Derleme / paket önbelleği"
        if lower_name in {".venv", "venv", ".gradle", "target", ".cargo", ".nuget"}:
            return "dev", "caution", "Geliştirme bağımlılıkları"
        if lower_name in CACHE_DIR_NAMES or "\\appdata\\local\\temp" in lower_path or "\\windows\\temp" in lower_path:
            return "cache", "safe", "Geçici önbellek"
        if any(g in lower_path for g in GAME_DIR_HINTS):
            return "games", "caution", "Oyun kurulumu"
        if "\\downloads" in lower_path or lower_name == "downloads":
            return "media", "caution", "İndirilenler"
        if "\\program files" in lower_path:
            return "games", "system", "Kurulu program"
        return "other", "caution", "Kullanıcı verisi"

    if ext in {".tmp", ".temp", ".log", ".dmp", ".bak", ".old"}:
        return "cache", "safe", "Geçici / günlük"
    if "\\temp\\" in lower_path or "\\cache\\" in lower_path or "\\shadercache\\" in lower_path:
        return "cache", "safe", "Önbellek dosyası"
    if ext == ".vhdx" or ext == ".vmdk":
        return "dev", "caution", "Sanal disk (WSL/Docker)"
    if ext in DEV_EXTS:
        return "dev", "caution", "Geliştirici dosyası"
    if ext in ARCHIVE_EXTS:
        return "media", "caution", "Arşiv / ISO"
    if ext in MEDIA_EXTS:
        return "media", "caution", "Medya / Video"
    if any(g in lower_path for g in GAME_DIR_HINTS):
        return "games", "caution", "Oyun verisi"
    return "other", "caution", "Büyük dosya"


def is_dev_or_cache_target(path: str, name: str) -> tuple[bool, str, str]:
    """Check if a folder is a prime developer artifact or cache cleanup target."""
    lower_name = name.lower()
    lower_path = path.lower().replace("/", "\\")

    if lower_name in DEV_DIR_NAMES:
        _, risk, reason = classify_path(path, name, True)
        return True, "dev", reason
    if lower_name in CACHE_DIR_NAMES:
        return True, "cache", "Uygulama veya sistem önbellek klasörü."
    if "\\appdata\\local\\pip\\cache" in lower_path or "\\npm-cache" in lower_path:
        return True, "cache", "Paket yöneticisi indirme önbelleği."
    if "\\windows\\softwaredistribution\\download" in lower_path:
        return True, "cache", "Windows Update eski kurulum önbelleği."
    return False, "", ""


def _partial_hash(path: str, size: int, chunk: int = 65536) -> str | None:
    """Hash first and last 64KB of a file using blake2b for fast pre-filtering."""
    try:
        h = hashlib.blake2b(digest_size=16)
        with open(path, "rb") as f:
            h.update(f.read(chunk))
            if size > chunk * 2:
                f.seek(max(0, size - chunk))
                h.update(f.read(chunk))
        return h.hexdigest()
    except OSError:
        return None


def _full_hash(path: str, chunk: int = 1048576) -> str | None:
    """Compute full blake2b hash for exact duplicate verification."""
    try:
        h = hashlib.blake2b(digest_size=20)
        with open(path, "rb") as f:
            while True:
                buf = f.read(chunk)
                if not buf:
                    break
                h.update(buf)
        return h.hexdigest()
    except OSError:
        return None


def find_duplicates(candidates: list[tuple[int, str]], max_groups: int = 40) -> dict[str, Any]:
    """
    Find exact duplicate files from (size, path) candidates >= 5 MB.
    Uses 3-stage filtering: size -> partial 64KB hash -> full hash.
    """
    by_size: dict[int, list[str]] = defaultdict(list)
    for size, path in candidates:
        if size >= 5 * 1024 * 1024:
            by_size[size].append(path)

    partial_groups: dict[tuple[int, str], list[str]] = defaultdict(list)
    for size, paths in by_size.items():
        if len(paths) < 2:
            continue
        for p in paths:
            ph = _partial_hash(p, size)
            if ph:
                partial_groups[(size, ph)].append(p)

    exact_groups: list[dict[str, Any]] = []
    total_wasted = 0

    for (size, _), paths in partial_groups.items():
        if len(paths) < 2:
            continue
        by_full: dict[str, list[str]] = defaultdict(list)
        for p in paths:
            fh = _full_hash(p)
            if fh:
                by_full[fh].append(p)
        for fh, dup_paths in by_full.items():
            if len(dup_paths) >= 2:
                dup_paths.sort()
                wasted = size * (len(dup_paths) - 1)
                total_wasted += wasted
                exact_groups.append(
                    {
                        "hash": fh[:12],
                        "size": size,
                        "wasted": wasted,
                        "count": len(dup_paths),
                        "files": dup_paths,
                    }
                )

    exact_groups.sort(key=lambda g: g["wasted"], reverse=True)
    return {
        "total_wasted": total_wasted,
        "group_count": len(exact_groups),
        "groups": exact_groups[:max_groups],
    }


def build_diagnosis_summary(
    total_bytes: int,
    categories: dict[str, int],
    largest_files: list[dict[str, Any]],
    dev_cache_items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Generate human-readable 'Why is my SSD full?' insight cards."""
    if total_bytes <= 0:
        return []

    insights: list[dict[str, Any]] = []
    dev_bytes = sum(i["size"] for i in dev_cache_items if i["kind"] == "dev")
    cache_bytes = sum(i["size"] for i in dev_cache_items if i["kind"] == "cache")
    media_bytes = categories.get("media", 0)
    games_bytes = categories.get("games", 0)
    system_bytes = categories.get("system", 0)

    if cache_bytes > 150 * 1024 * 1024:
        insights.append(
            {
                "id": "cache_bloat",
                "tone": "safe",
                "title": "Önbellek & Temp",
                "bytes": cache_bytes,
                "pct": round((cache_bytes / total_bytes) * 100, 1),
                "summary": "Güvenle temizlenebilir önbellekler",
                "action_tab": "devcache",
            }
        )

    if dev_bytes > 250 * 1024 * 1024:
        insights.append(
            {
                "id": "dev_bloat",
                "tone": "info",
                "title": "Geliştirici Kalıntıları",
                "bytes": dev_bytes,
                "pct": round((dev_bytes / total_bytes) * 100, 1),
                "summary": "node_modules / .venv / derleme",
                "action_tab": "devcache",
            }
        )

    if media_bytes > 400 * 1024 * 1024:
        insights.append(
            {
                "id": "media_bloat",
                "tone": "warn",
                "title": "Video, ISO & Arşivler",
                "bytes": media_bytes,
                "pct": round((media_bytes / total_bytes) * 100, 1),
                "summary": "Yüksek boyutlu medya ve kalıplar",
                "action_tab": "files",
            }
        )

    if games_bytes > 1024 * 1024 * 1024:
        insights.append(
            {
                "id": "games_bloat",
                "tone": "warn",
                "title": "Oyun & Uygulamalar",
                "bytes": games_bytes,
                "pct": round((games_bytes / total_bytes) * 100, 1),
                "summary": "Kurulu oyun ve masaüstü paketleri",
                "action_tab": "treemap",
            }
        )

    big_single = [f for f in largest_files if f["size"] >= 1024 * 1024 * 1024]
    if big_single:
        sum_big = sum(f["size"] for f in big_single)
        insights.append(
            {
                "id": "giant_files",
                "tone": "warn",
                "title": f"1 GB+ Dev Dosyalar ({len(big_single)})",
                "bytes": sum_big,
                "pct": round((sum_big / total_bytes) * 100, 1),
                "summary": big_single[0]["name"],
                "action_tab": "files",
            }
        )

    if system_bytes > 1024 * 1024 * 1024:
        insights.append(
            {
                "id": "system_space",
                "tone": "danger",
                "title": "Windows Sistem Alanı",
                "bytes": system_bytes,
                "pct": round((system_bytes / total_bytes) * 100, 1),
                "summary": "Korumalı işletim sistemi çekirdeği",
                "action_tab": "treemap",
            }
        )

    insights.sort(key=lambda x: x["bytes"], reverse=True)
    return insights
