"""サービス（SYSTEM権限）と通常ユーザーGUI間で共有するデータディレクトリ管理モジュール。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import shutil
import threading
import uuid
from pathlib import Path
from typing import Any

_MIGRATE_LOCK = threading.Lock()
_MIGRATED = False


def _legacy_local_data_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    return base / "PCCastServer"


def _can_write_dir(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except Exception:
        return False


def _migrate_legacy_files_if_needed(dst_dir: Path) -> None:
    """旧保存先（%LOCALAPPDATA%\\PCCastServer）の設定・証明書等を非破壊で引き継ぐ。"""
    global _MIGRATED
    with _MIGRATE_LOCK:
        if _MIGRATED:
            return
        _MIGRATED = True

    src_dir = _legacy_local_data_dir()
    try:
        if not src_dir.exists() or src_dir.resolve() == dst_dir.resolve():
            return
    except Exception:
        return

    # 設定JSON・証明書・cloudflaredバイナリを未存在のもののみコピー
    for item in src_dir.iterdir():
        target = dst_dir / item.name
        try:
            if item.is_dir():
                if not target.exists():
                    shutil.copytree(item, target, dirs_exist_ok=True)
                else:
                    for sub in item.rglob("*"):
                        rel = sub.relative_to(item)
                        sub_dst = target / rel
                        if sub.is_dir():
                            sub_dst.mkdir(parents=True, exist_ok=True)
                        elif not sub_dst.exists():
                            sub_dst.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(sub, sub_dst)
            elif item.is_file() and not target.exists():
                shutil.copy2(item, target)
        except Exception:
            continue


def get_shared_data_dir() -> Path:
    """
    SYSTEM サービスと通常ユーザー GUI の双方から読み書き可能な共通データディレクトリを返す。
    既定は C:\\ProgramData\\PCCastServer。書き込み不可環境のみ %LOCALAPPDATA%\\PCCastServer へフォールバック。
    """
    prog_data = Path(os.environ.get("PROGRAMDATA") or r"C:\ProgramData") / "PCCastServer"
    if _can_write_dir(prog_data):
        _migrate_legacy_files_if_needed(prog_data)
        return prog_data

    fallback = _legacy_local_data_dir()
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_uuid(cls, value: str) -> "_GUID":
        u = uuid.UUID(value)
        return cls(
            u.time_low,
            u.time_mid,
            u.time_hi_version,
            (ctypes.c_ubyte * 8)(*u.bytes[8:]),
        )


def _get_known_folder_path(folder_guid: str, user_token: Any = None) -> Path | None:
    """Windows Known Folder API (SHGetKnownFolderPath) でユーザーフォルダを取得する。"""
    try:
        shell32 = ctypes.windll.shell32
        ole32 = ctypes.windll.ole32
        shell32.SHGetKnownFolderPath.argtypes = [
            ctypes.POINTER(_GUID),
            wintypes.DWORD,
            wintypes.HANDLE,
            ctypes.POINTER(ctypes.c_wchar_p),
        ]
        shell32.SHGetKnownFolderPath.restype = ctypes.c_long
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        ole32.CoTaskMemFree.restype = None

        guid = _GUID.from_uuid(folder_guid)
        p_path = ctypes.c_wchar_p()
        token_handle = wintypes.HANDLE(user_token) if user_token else wintypes.HANDLE(0)
        hr = shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, token_handle, ctypes.byref(p_path))
        if hr != 0 or not p_path.value:
            return None
        try:
            return Path(p_path.value)
        finally:
            ole32.CoTaskMemFree(p_path)
    except Exception:
        return None


def _get_active_user_token() -> int | None:
    """SYSTEMサービス稼働時にアクティブコンソールユーザーのトークンを取得する。"""
    try:
        kernel32 = ctypes.windll.kernel32
        wtsapi32 = ctypes.windll.wtsapi32
        kernel32.WTSGetActiveConsoleSessionId.argtypes = []
        kernel32.WTSGetActiveConsoleSessionId.restype = wintypes.DWORD
        wtsapi32.WTSQueryUserToken.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        wtsapi32.WTSQueryUserToken.restype = wintypes.BOOL

        session_id = kernel32.WTSGetActiveConsoleSessionId()
        if session_id == 0xFFFFFFFF:
            return None
        token = wintypes.HANDLE()
        if not wtsapi32.WTSQueryUserToken(session_id, ctypes.byref(token)):
            return None
        return int(token.value) if token.value else None
    except Exception:
        return None


def get_screenshots_dir() -> Path:
    """
    キャスト元PCのスクリーンショット保存先フォルダを返す。
    優先順:
      1. ユーザーの「ピクチャ\\Screenshots」（SYSTEMサービス時はアクティブログオンユーザーを参照）
      2. Path.home() / Pictures / Screenshots
      3. 共通データディレクトリ / screenshots
    """
    folder_screenshots = "{b7bede81-df94-4682-a7d8-57a52620b86f}"
    folder_pictures = "{33e28130-4e1e-4676-835a-98395c3bc3bb}"

    candidates: list[Path] = []

    # SYSTEM サービス実行時はアクティブコンソールユーザーのピクチャフォルダを優先解決
    home_lower = str(Path.home()).lower()
    is_system_profile = "systemprofile" in home_lower or os.environ.get("USERNAME", "").endswith("$")
    user_token = _get_active_user_token() if is_system_profile else None
    try:
        if user_token:
            p = _get_known_folder_path(folder_screenshots, user_token)
            if p:
                candidates.append(p)
            p_pic = _get_known_folder_path(folder_pictures, user_token)
            if p_pic:
                candidates.append(p_pic / "Screenshots")
        else:
            p = _get_known_folder_path(folder_screenshots)
            if p:
                candidates.append(p)
            p_pic = _get_known_folder_path(folder_pictures)
            if p_pic:
                candidates.append(p_pic / "Screenshots")
            candidates.append(Path.home() / "Pictures" / "Screenshots")
    finally:
        if user_token:
            try:
                ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(user_token))
            except Exception:
                pass

    for d in candidates:
        if _can_write_dir(d):
            return d

    fallback = get_shared_data_dir() / "screenshots"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback
