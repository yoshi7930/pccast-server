"""Windows 名前付きミューテックスを用いた2重起動防止とモーダル通知。"""

from __future__ import annotations

import atexit
import ctypes
from ctypes import wintypes

MUTEX_NAME = "Local\\PCCastServer_SingleInstance_Mutex"
ERROR_ALREADY_EXISTS = 183

# MessageBoxW フラグ
MB_OK = 0x00000000
MB_ICONINFORMATION = 0x00000040
MB_SETFOREGROUND = 0x00010000
MB_TOPMOST = 0x00040000

_mutex_handle: int | None = None
_atexit_registered: bool = False


def acquire_single_instance_lock(mutex_name: str = MUTEX_NAME) -> bool:
    """
    単一インスタンス用ミューテックスを取得する。
    すでに別プロセス（通常表示中またはタスクトレイ常駐中）が起動している場合は False を返す。
    自プロセスですでに取得済みの場合は True を返す。
    """
    global _mutex_handle, _atexit_registered

    if _mutex_handle is not None:
        return True

    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.CreateMutexW(None, False, mutex_name)
        last_error = ctypes.get_last_error()

        if not handle:
            # 取得自体に失敗した場合は起動を阻害しない（フェイルオープン）
            return True

        if last_error == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False

        _mutex_handle = int(handle)
        if not _atexit_registered:
            atexit.register(release_single_instance_lock)
            _atexit_registered = True
        return True
    except Exception:
        return True


def release_single_instance_lock() -> None:
    """保持中のミューテックスハンドルを解放する。"""
    global _mutex_handle

    handle = _mutex_handle
    _mutex_handle = None
    if handle is not None:
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.CloseHandle(wintypes.HANDLE(handle))
        except Exception:
            pass


def show_already_running_modal() -> None:
    """すでにアプリ／常駐が起動している旨をモーダルダイアログで通知する。"""
    title = "PC キャスト操作"
    message = (
        "PC キャスト操作はすでに起動しています。\n\n"
        "画面が表示されていない場合は、画面右下のタスクトレイ（通知領域）に"
        "常駐しているアイコンをクリックして開いてください。"
    )
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.MessageBoxW.argtypes = [
            wintypes.HWND,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.UINT,
        ]
        user32.MessageBoxW.restype = ctypes.c_int
        user32.MessageBoxW(
            None,
            message,
            title,
            MB_OK | MB_ICONINFORMATION | MB_SETFOREGROUND | MB_TOPMOST,
        )
    except Exception:
        pass
