"""Windows セキュアデスクトップ（Winlogon: ロック画面・UAC・Windows Hello）追従モジュール。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import queue
import threading
from typing import Any, Callable, TypeVar

_T = TypeVar("_T")

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_UOI_NAME = 2
_DESKTOP_ALL_ACCESS = 0x000F01FF
_DESKTOP_FALLBACK_ACCESS = 0x00000100 | 0x00000001 | 0x00000080 | 0x00000002  # SWITCH|READ|WRITE|CREATE

_user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_user32.OpenInputDesktop.restype = wintypes.HANDLE
_user32.GetThreadDesktop.argtypes = [wintypes.DWORD]
_user32.GetThreadDesktop.restype = wintypes.HANDLE
_user32.SetThreadDesktop.argtypes = [wintypes.HANDLE]
_user32.SetThreadDesktop.restype = wintypes.BOOL
_user32.CloseDesktop.argtypes = [wintypes.HANDLE]
_user32.CloseDesktop.restype = wintypes.BOOL
_user32.GetUserObjectInformationW.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
]
_user32.GetUserObjectInformationW.restype = wintypes.BOOL
_kernel32.GetCurrentThreadId.argtypes = []
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD


def get_desktop_name(hdesk: int | None) -> str:
    """デスクトップハンドルから名前（例: Default / Winlogon）を取得する。"""
    if not hdesk:
        return ""
    buf = ctypes.create_unicode_buffer(256)
    needed = wintypes.DWORD(0)
    ok = _user32.GetUserObjectInformationW(
        hdesk, _UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(needed)
    )
    if not ok:
        return ""
    return buf.value


def get_current_thread_desktop_name() -> str:
    """現在スレッドが所属しているデスクトップ名を返す。"""
    cur_desk = _user32.GetThreadDesktop(_kernel32.GetCurrentThreadId())
    return get_desktop_name(cur_desk)


def get_input_desktop_name() -> str:
    """
    ユーザーに表示中のアクティブな入力デスクトップ名（Default / Winlogon 等）を返す。
    SetThreadDesktop は呼ばないため、ウィンドウや COM を持つスレッドからでも安全に確認できる。
    """
    inp_desk = _user32.OpenInputDesktop(0, False, _DESKTOP_ALL_ACCESS)
    if not inp_desk:
        inp_desk = _user32.OpenInputDesktop(0, False, _DESKTOP_FALLBACK_ACCESS)
    if not inp_desk:
        return ""
    try:
        return get_desktop_name(inp_desk)
    finally:
        _user32.CloseDesktop(inp_desk)


def ensure_thread_on_input_desktop() -> tuple[bool, str]:
    """
    現在のスレッドを、ユーザーに表示中のアクティブな入力デスクトップ（Default / Winlogon 等）へ追従させる。
    戻り値: (デスクトップを切り替えたか, 現在のスレッドデスクトップ名)
    """
    cur_name = get_current_thread_desktop_name()

    inp_desk = _user32.OpenInputDesktop(0, False, _DESKTOP_ALL_ACCESS)
    if not inp_desk:
        inp_desk = _user32.OpenInputDesktop(0, False, _DESKTOP_FALLBACK_ACCESS)
    if not inp_desk:
        return False, cur_name

    try:
        inp_name = get_desktop_name(inp_desk)
        if inp_name and inp_name.lower() == cur_name.lower():
            return False, cur_name

        if _user32.SetThreadDesktop(inp_desk):
            return True, inp_name or cur_name
        return False, cur_name
    finally:
        _user32.CloseDesktop(inp_desk)


def is_thread_attached_to_input_desktop() -> tuple[bool, str, str]:
    """
    現在スレッドがアクティブな入力デスクトップに追従できているかを返す。
    戻り値: (一致しているか, 現在スレッドのデスクトップ名, 入力デスクトップ名)
    """
    cur_name = get_current_thread_desktop_name()
    inp_name = get_input_desktop_name()
    if not inp_name:
        return True, cur_name, inp_name
    return cur_name.lower() == inp_name.lower(), cur_name, inp_name


class CleanDesktopWorker:
    """
    ウィンドウや COM(STA) を一切初期化しないクリーンな専用スレッド。
    SetThreadDesktop() が ERROR_BUSY で失敗するのを防ぎ、UAC・ロック画面（Winlogon）への
    追従キャプチャおよび SendInput 実行を確実に行うために使用する。
    """

    def __init__(self, name: str = "CleanDesktopWorker") -> None:
        self._name = name
        self._tasks: queue.Queue[
            tuple[Callable[..., Any], tuple[Any, ...], dict[str, Any], threading.Event, list[Any], list[BaseException | None]] | None
        ] = queue.Queue()
        self._lock = threading.Lock()
        self._closed = False
        self._thread: threading.Thread | None = None

    def _ensure_started(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, daemon=True, name=self._name)
        self._thread.start()

    def _loop(self) -> None:
        while True:
            item = self._tasks.get()
            if item is None:
                return
            func, args, kwargs, done, res_box, err_box = item
            try:
                ensure_thread_on_input_desktop()
                res_box[0] = func(*args, **kwargs)
            except BaseException as exc:
                err_box[0] = exc
            finally:
                done.set()

    def run(self, func: Callable[..., _T], *args: Any, timeout: float = 2.0, **kwargs: Any) -> _T:
        """クリーンな専用スレッドをアクティブ入力デスクトップに追従させてから func を実行する。"""
        with self._lock:
            if self._closed:
                raise RuntimeError("CleanDesktopWorker is already closed")
            self._ensure_started()
            done = threading.Event()
            res_box: list[Any] = [None]
            err_box: list[BaseException | None] = [None]
            self._tasks.put((func, args, kwargs, done, res_box, err_box))

        if not done.wait(timeout=timeout):
            raise TimeoutError(f"{self._name} timed out after {timeout}s")
        if err_box[0] is not None:
            raise err_box[0]
        return res_box[0]

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            t = self._thread
            self._thread = None
            if t is not None and t.is_alive():
                self._tasks.put(None)
        if t is not None and t.is_alive():
            t.join(timeout=1.0)


def send_sas() -> bool:
    """
    Windows 公式 SAS API (sas.dll!SendSAS) を使って Ctrl+Alt+Del を送信する。
    SYSTEM サービス権限で動作している場合にロック画面・サインイン画面の呼び出しに有効。
    """
    try:
        sas = ctypes.WinDLL("sas.dll")
        sas.SendSAS.argtypes = [wintypes.BOOL]
        sas.SendSAS.restype = None
        sas.SendSAS(False)  # False = サービス権限として実行
        return True
    except Exception:
        return False
