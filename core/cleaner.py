"""Windows-safe drive discovery, Explorer reveal, and Recycle Bin cleanup."""

from __future__ import annotations

import ctypes
import os
import shutil
import stat
import string
import subprocess
from ctypes import wintypes
from pathlib import Path
from typing import Any

# Critical Windows paths that must never be deleted via the app
PROTECTED_EXACT = {
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    "system volume information",
    "$recycle.bin",
    "recovery",
    "boot",
    "efi",
}


class SHFILEOPSTRUCTW(ctypes.Structure):
    """Win32 SHFILEOPSTRUCTW structure for Recycle Bin operations."""

    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", wintypes.WORD),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", wintypes.LPVOID),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


FO_DELETE = 0x0003
FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_ALLOWUNDO = 0x0040
FOF_NOERRORUI = 0x0400


def is_protected_fast(path_str: str) -> tuple[bool, str]:
    """Fast string-only protection check without disk syscalls (for hot scan loops)."""
    norm = os.path.normpath(path_str).lower()
    if len(norm) <= 3 and norm.endswith(":\\"):
        return True, "Sürücü kök dizini"

    sys_drive = os.environ.get("SystemDrive", "C:").lower()
    if norm.startswith(sys_drive + "\\"):
        rel = norm[len(sys_drive) + 1 :]
        top = rel.split("\\", 1)[0]
        if top in PROTECTED_EXACT:
            allowed_sub = (
                rel.startswith("windows\\temp\\")
                or rel.startswith("windows\\softwaredistribution\\download\\")
                or rel.startswith("windows\\prefetch\\")
            )
            if not allowed_sub:
                return True, f"Sistem ({top})"

    name = norm.rsplit("\\", 1)[-1]
    if name in {"pagefile.sys", "hiberfil.sys", "swapfile.sys", "bootmgr", "ntuser.dat"}:
        return True, "Sistem dosyası"
    return False, ""


def is_protected_path(raw_path: str) -> tuple[bool, str]:
    """Return (True, reason) if path is a drive root or critical Windows system path."""
    try:
        resolved = Path(raw_path).resolve()
    except OSError:
        resolved = Path(os.path.abspath(raw_path))
    return is_protected_fast(str(resolved))


def _get_volume_label(drive_root: str) -> str:
    """Read Windows volume label for a drive root like C:\\."""
    if os.name != "nt":
        return ""
    buf = ctypes.create_unicode_buffer(261)
    try:
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(drive_root),
            buf,
            len(buf),
            None,
            None,
            None,
            None,
            0,
        )
        return buf.value.strip() if ok else ""
    except Exception:
        return ""


def get_drives() -> list[dict[str, Any]]:
    """Return available drives with capacity and usage metrics."""
    drives: list[dict[str, Any]] = []
    if os.name == "nt":
        bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        for idx, letter in enumerate(string.ascii_uppercase):
            if not (bitmask & (1 << idx)):
                continue
            root = f"{letter}:\\"
            drive_type = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root))
            # 2 = Removable, 3 = Fixed, 4 = Network, 6 = RAMDisk (skip CD-ROM=5, unknown=0/1)
            if drive_type not in (2, 3, 4, 6):
                continue
            try:
                usage = shutil.disk_usage(root)
            except OSError:
                continue
            label = _get_volume_label(root) or ("Sistem Diski" if letter == "C" else "Yerel Disk")
            used = usage.used
            total = usage.total
            pct = round((used / total) * 100, 1) if total > 0 else 0.0
            drives.append(
                {
                    "path": root,
                    "letter": letter,
                    "label": label,
                    "total": total,
                    "used": used,
                    "free": usage.free,
                    "percent": pct,
                    "is_system": letter == os.environ.get("SystemDrive", "C:")[0].upper(),
                }
            )
    else:
        usage = shutil.disk_usage("/")
        drives.append(
            {
                "path": "/",
                "letter": "/",
                "label": "Root",
                "total": usage.total,
                "used": usage.used,
                "free": usage.free,
                "percent": round((usage.used / usage.total) * 100, 1) if usage.total else 0.0,
                "is_system": True,
            }
        )
    return drives


def reveal_in_explorer(target_path: str) -> tuple[bool, str]:
    """Open Windows Explorer and select the target file or folder."""
    p = Path(target_path)
    if not p.exists():
        return False, "Yol artık diskte bulunamıyor."
    try:
        if os.name == "nt":
            subprocess.Popen(["explorer", "/select,", str(p)])
        else:
            subprocess.Popen(["xdg-open", str(p if p.is_dir() else p.parent)])
        return True, "Klasör açıldı."
    except Exception as exc:
        return False, f"Explorer açılamadı: {exc}"


def send_to_recycle_bin(target_path: str) -> tuple[bool, str]:
    """Safely send a file or folder to the Windows Recycle Bin."""
    blocked, reason = is_protected_path(target_path)
    if blocked:
        return False, reason

    p = Path(target_path)
    if not p.exists():
        return False, "Dosya veya klasör bulunamadı."

    # Clear read-only flag on single file if needed so Recycle Bin can move it
    if p.is_file():
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass

    if os.name == "nt":
        op = SHFILEOPSTRUCTW()
        op.hwnd = None
        op.wFunc = FO_DELETE
        # Double null-terminated path required by SHFileOperationW
        op.pFrom = str(p.resolve()) + "\0\0"
        op.pTo = None
        op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
        op.fAnyOperationsAborted = False
        op.hNameMappings = None
        op.lpszProgressTitle = None

        res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if res != 0 or op.fAnyOperationsAborted:
            return False, f"Geri Dönüşüm Kutusu'na gönderilemedi (kod: {res}). Yönetici izni gerekebilir."
        return True, "Geri Dönüşüm Kutusu'na taşındı."

    return False, "Bu işlem yalnızca Windows'ta desteklenir."
