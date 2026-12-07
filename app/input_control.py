"""Windows SendInput API による低遅延マウス・キーボード操作モジュール。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Any

from app.desktop_switch import (
    CleanDesktopWorker,
    ensure_thread_on_input_desktop,
    is_thread_attached_to_input_desktop,
    send_sas,
)

_input_clean_worker = CleanDesktopWorker(name="SecureDesktopInput")

user32 = ctypes.windll.user32
imm32 = ctypes.windll.imm32

# IME制御用 Win32 API の型定義（64bit環境でのハンドル切り捨て防止）
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wintypes.HWND
imm32.ImmGetDefaultIMEWnd.argtypes = [wintypes.HWND]
imm32.ImmGetDefaultIMEWnd.restype = wintypes.HWND
user32.SendMessageTimeoutW.argtypes = [
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_size_t),
]
user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t

WM_IME_CONTROL = 0x0283
IMC_SETOPENSTATUS = 0x0006
SMTO_ABORTIFHUNG = 0x0002
VK_IME_ON = 0x16
VK_IME_OFF = 0x1A

# SendInput 定数
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


def _send_inputs(inputs: list[INPUT]) -> None:
    if not inputs:
        return
    # セキュアデスクトップ（Windows Hello / UAC / ロック画面）表示中も入力が届くようスレッドを追従させる
    ensure_thread_on_input_desktop()
    attached, _cur_desk, inp_desk = is_thread_attached_to_input_desktop()
    arr = (INPUT * len(inputs))(*inputs)
    if (not attached) or inp_desk.lower() == "winlogon":
        try:
            _input_clean_worker.run(
                lambda: user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)),
                timeout=1.0,
            )
            return
        except Exception:
            pass
    user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def _to_absolute_coords(px: int, py: int) -> tuple[int, int]:
    """仮想デスクトップ上のピクセル座標をSendInput用 0..65535 座標に変換する。"""
    vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = max(1, user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    vh = max(1, user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    ax = int(round(((px - vx) * 65535) / max(1, vw - 1)))
    ay = int(round(((py - vy) * 65535) / max(1, vh - 1)))
    return max(0, min(65535, ax)), max(0, min(65535, ay))


def move_mouse_absolute(px: int, py: int) -> None:
    """指定ピクセル座標へマウスカーソルを移動する。"""
    ax, ay = _to_absolute_coords(px, py)
    inp = INPUT(
        type=INPUT_MOUSE,
        union=_INPUT_UNION(
            mi=MOUSEINPUT(
                dx=ax,
                dy=ay,
                mouseData=0,
                dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                time=0,
                dwExtraInfo=0,
            )
        ),
    )
    _send_inputs([inp])


def move_mouse_relative(dx: int, dy: int) -> None:
    """相対量でマウスカーソルを移動する（タッチパッド操作向け）。"""
    inp = INPUT(
        type=INPUT_MOUSE,
        union=_INPUT_UNION(
            mi=MOUSEINPUT(
                dx=int(dx),
                dy=int(dy),
                mouseData=0,
                dwFlags=MOUSEEVENTF_MOVE,
                time=0,
                dwExtraInfo=0,
            )
        ),
    )
    _send_inputs([inp])


def mouse_button(button: str, action: str) -> None:
    """マウスボタンの押下・解放・クリックを実行する。"""
    down_map = {
        "left": MOUSEEVENTF_LEFTDOWN,
        "right": MOUSEEVENTF_RIGHTDOWN,
        "middle": MOUSEEVENTF_MIDDLEDOWN,
    }
    up_map = {
        "left": MOUSEEVENTF_LEFTUP,
        "right": MOUSEEVENTF_RIGHTUP,
        "middle": MOUSEEVENTF_MIDDLEUP,
    }
    btn = button if button in down_map else "left"

    def _ev(flag: int) -> INPUT:
        return INPUT(
            type=INPUT_MOUSE,
            union=_INPUT_UNION(mi=MOUSEINPUT(0, 0, 0, flag, 0, 0)),
        )

    if action == "down":
        _send_inputs([_ev(down_map[btn])])
    elif action == "up":
        _send_inputs([_ev(up_map[btn])])
    elif action == "click":
        _send_inputs([_ev(down_map[btn]), _ev(up_map[btn])])
    elif action == "dblclick":
        _send_inputs([_ev(down_map[btn]), _ev(up_map[btn]), _ev(down_map[btn]), _ev(up_map[btn])])


def mouse_wheel(delta_y: int = 0, delta_x: int = 0) -> None:
    """マウスホイール（縦・横）スクロールを実行する。"""
    events: list[INPUT] = []
    if delta_y:
        events.append(
            INPUT(
                type=INPUT_MOUSE,
                union=_INPUT_UNION(
                    mi=MOUSEINPUT(0, 0, ctypes.c_ulong(delta_y & 0xFFFFFFFF).value, MOUSEEVENTF_WHEEL, 0, 0)
                ),
            )
        )
    if delta_x:
        events.append(
            INPUT(
                type=INPUT_MOUSE,
                union=_INPUT_UNION(
                    mi=MOUSEINPUT(0, 0, ctypes.c_ulong(delta_x & 0xFFFFFFFF).value, MOUSEEVENTF_HWHEEL, 0, 0)
                ),
            )
        )
    _send_inputs(events)


# ブラウザの KeyboardEvent.code / key 名 -> Windows 仮想キーコード (VK) マッピング
VK_MAP: dict[str, int] = {
    "Backspace": 0x08,
    "Tab": 0x09,
    "Enter": 0x0D,
    "Shift": 0x10,
    "ShiftLeft": 0xA0,
    "ShiftRight": 0xA1,
    "Control": 0x11,
    "ControlLeft": 0xA2,
    "ControlRight": 0xA3,
    "Alt": 0x12,
    "AltLeft": 0xA4,
    "AltRight": 0xA5,
    "Pause": 0x13,
    "CapsLock": 0x14,
    "Escape": 0x1B,
    "Space": 0x20,
    " ": 0x20,
    "PageUp": 0x21,
    "PageDown": 0x22,
    "End": 0x23,
    "Home": 0x24,
    "ArrowLeft": 0x25,
    "ArrowUp": 0x26,
    "ArrowRight": 0x27,
    "ArrowDown": 0x28,
    "PrintScreen": 0x2C,
    "Insert": 0x2D,
    "Delete": 0x2E,
    "Meta": 0x5B,
    "MetaLeft": 0x5B,
    "MetaRight": 0x5C,
    "ContextMenu": 0x5D,
    "VolumeMute": 0xAD,
    "VolumeDown": 0xAE,
    "VolumeUp": 0xAF,
    "MediaPlayPause": 0xB3,
    "Semicolon": 0xBA,
    "Equal": 0xBB,
    "Comma": 0xBC,
    "Minus": 0xBD,
    "Period": 0xBE,
    "Slash": 0xBF,
    "Backquote": 0xC0,
    "BracketLeft": 0xDB,
    "Backslash": 0xDC,
    "BracketRight": 0xDD,
    "Quote": 0xDE,
    # JISキーボード固有キー・IMEキー
    "IntlRo": 0xE2,         # ろ / \ / _ (VK_OEM_102)
    "IntlYen": 0xDC,        # ¥ / | (VK_OEM_5)
    "IntlBackslash": 0xE2,
    "Convert": 0x1C,        # 変換 (VK_CONVERT)
    "NonConvert": 0x1D,     # 無変換 (VK_NONCONVERT)
    "KanaMode": 0x15,       # カタカナ/ひらがな (VK_KANA)
    "Zenkaku": 0xF3,        # 半角/全角
    "Hankaku": 0xF4,        # 半角/全角
    "KanjiMode": 0x19,      # 漢字/IMEトグル (VK_KANJI)
    "Lang1": 0x16,          # Mac/iPad かなキー (VK_IME_ON)
    "Lang2": 0x1A,          # Mac/iPad 英数キー (VK_IME_OFF)
    "ImeOn": 0x16,          # 明示的 IME ON (VK_IME_ON)
    "ImeOff": 0x1A,         # 明示的 IME OFF (VK_IME_OFF)
    "Eisu": 0x1A,           # 英数キー (VK_IME_OFF)
    "NumLock": 0x90,
    "ScrollLock": 0x91,
    # テンキー
    "Numpad0": 0x60,
    "Numpad1": 0x61,
    "Numpad2": 0x62,
    "Numpad3": 0x63,
    "Numpad4": 0x64,
    "Numpad5": 0x65,
    "Numpad6": 0x66,
    "Numpad7": 0x67,
    "Numpad8": 0x68,
    "Numpad9": 0x69,
    "NumpadMultiply": 0x6A,
    "NumpadAdd": 0x6B,
    "NumpadSubtract": 0x6D,
    "NumpadDecimal": 0x6E,
    "NumpadDivide": 0x6F,
    "NumpadEnter": 0x0D,
}

# F1〜F12
for _i in range(1, 13):
    VK_MAP[f"F{_i}"] = 0x6F + _i

# KeyA〜KeyZ / a〜z / A〜Z
for _c in range(ord("A"), ord("Z") + 1):
    ch = chr(_c)
    VK_MAP[f"Key{ch}"] = _c
    VK_MAP[ch] = _c
    VK_MAP[ch.lower()] = _c

# Digit0〜Digit9 / 0〜9
for _d in range(10):
    VK_MAP[f"Digit{_d}"] = 0x30 + _d
    VK_MAP[str(_d)] = 0x30 + _d

EXTENDED_VKS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0x6F, 0x90, 0xA3, 0xA5}

# 現在押下中の仮想キーコードを追跡（フォーカス喪失・切断時の押しっぱなし防止用）
_pressed_vks: set[int] = set()
_MODIFIER_VKS = (0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5)


def _make_key_input(vk: int, is_up: bool = False, extended: bool = False, scan_override: int | None = None) -> INPUT:
    flags = KEYEVENTF_KEYUP if is_up else 0
    if extended or vk in EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    scan = scan_override if scan_override is not None else user32.MapVirtualKeyW(vk, 0)
    return INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUT_UNION(ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)),
    )


def release_all_keys() -> None:
    """押下中の全キーおよび修飾キーを強制解放する（押しっぱなし防止）。"""
    vks_to_release = set(_pressed_vks)
    _pressed_vks.clear()
    # 状態ズレ対策として主要修飾キーのうち押下状態のものを追加解放
    for mvk in _MODIFIER_VKS:
        if user32.GetAsyncKeyState(mvk) & 0x8000:
            vks_to_release.add(mvk)
    if not vks_to_release:
        return
    events = [_make_key_input(vk, is_up=True) for vk in vks_to_release]
    _send_inputs(events)


def set_ime_mode(enabled: bool) -> None:
    """キャスト元 Windows の IME 状態を明示的に ON（かな）または OFF（英数）へ切り替える。"""
    vk = VK_IME_ON if enabled else VK_IME_OFF
    # 1. Windows 10/11 標準の VK_IME_ON / VK_IME_OFF を送信（Microsoft IME / Google日本語入力対応・冪等）
    _send_inputs([
        _make_key_input(vk, is_up=False),
        _make_key_input(vk, is_up=True),
    ])
    # 2. アクティブウィンドウの既定 IME ウィンドウへ直接 OpenStatus を設定（旧IMEや一部アプリ向けの確実な補完）
    try:
        hwnd = user32.GetForegroundWindow()
        if hwnd:
            ime_hwnd = imm32.ImmGetDefaultIMEWnd(hwnd)
            if ime_hwnd:
                result = ctypes.c_size_t(0)
                user32.SendMessageTimeoutW(
                    ime_hwnd,
                    WM_IME_CONTROL,
                    IMC_SETOPENSTATUS,
                    1 if enabled else 0,
                    SMTO_ABORTIFHUNG,
                    80,
                    ctypes.byref(result),
                )
    except Exception:
        pass


def key_event(
    code: str | None,
    key: str | None,
    action: str,
    prefer_unicode: bool = False,
) -> None:
    """仮想キーコードによるキー押下・解放・タップを実行する。"""
    # 配列差がある環境（US→JIS等）で修飾なし記号をそのまま正確に入力するモード
    if prefer_unicode and key and len(key) == 1:
        if action in ("down", "press"):
            type_unicode_text(key)
        return

    # かな（IME ON） / 英数（IME OFF）の明示的切替（左右⌘単押し・Lang1/Lang2・専用ボタン）
    is_ime_on = code in ("ImeOn", "Lang1") or key in ("ImeOn", "Lang1")
    if is_ime_on:
        if action in ("down", "press"):
            set_ime_mode(True)
        return

    is_ime_off = code in ("ImeOff", "Lang2", "Eisu") or key in ("ImeOff", "Lang2", "Eisu")
    if is_ime_off:
        if action in ("down", "press"):
            set_ime_mode(False)
        return

    # 半角/全角（IMEトグル）はWindows JIS配列でスキャンコード 0x29 + VK 0xF3/0x19 を使うと確実に切り替わる
    is_ime_toggle = code in ("Zenkaku", "Hankaku", "KanjiMode") or key in ("Zenkaku", "Hankaku", "KanjiMode")
    if is_ime_toggle:
        if action in ("down", "press"):
            _send_inputs([
                _make_key_input(0xF3, is_up=False, scan_override=0x29),
                _make_key_input(0xF3, is_up=True, scan_override=0x29),
            ])
        return

    vk = None
    if code and code in VK_MAP:
        vk = VK_MAP[code]
    elif key and key in VK_MAP:
        vk = VK_MAP[key]

    if vk is None:
        # 1文字の印字可能文字ならUnicode入力にフォールバック
        if action in ("down", "press") and key and len(key) == 1:
            type_unicode_text(key)
        return

    is_ext = code == "NumpadEnter"
    if action == "down":
        _pressed_vks.add(vk)
        _send_inputs([_make_key_input(vk, is_up=False, extended=is_ext)])
    elif action == "up":
        _pressed_vks.discard(vk)
        _send_inputs([_make_key_input(vk, is_up=True, extended=is_ext)])
    elif action == "press":
        _send_inputs([_make_key_input(vk, is_up=False, extended=is_ext), _make_key_input(vk, is_up=True, extended=is_ext)])


def send_shortcut(keys: list[str]) -> None:
    """複数キーの同時押しショートカット（例: ['Control', 'KeyC']）を実行する。"""
    vks = [VK_MAP[k] for k in keys if k in VK_MAP]
    if not vks:
        return
    events = [_make_key_input(vk, is_up=False) for vk in vks]
    events.extend(_make_key_input(vk, is_up=True) for vk in reversed(vks))
    _send_inputs(events)


def type_unicode_text(text: str) -> None:
    """日本語を含む任意のUnicode文字列をWindowsに送信する。"""
    if not text:
        return
    events: list[INPUT] = []
    # UTF-16LEコードユニット列に変換（サロゲートペアにも対応）
    encoded = text.encode("utf-16-le")
    for i in range(0, len(encoded), 2):
        code_unit = int.from_bytes(encoded[i : i + 2], "little")
        if code_unit == 0x000A:  # 改行はEnterキーとして送信
            events.append(_make_key_input(0x0D, is_up=False))
            events.append(_make_key_input(0x0D, is_up=True))
            continue
        events.append(
            INPUT(
                type=INPUT_KEYBOARD,
                union=_INPUT_UNION(
                    ki=KEYBDINPUT(wVk=0, wScan=code_unit, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)
                ),
            )
        )
        events.append(
            INPUT(
                type=INPUT_KEYBOARD,
                union=_INPUT_UNION(
                    ki=KEYBDINPUT(
                        wVk=0,
                        wScan=code_unit,
                        dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
                        time=0,
                        dwExtraInfo=0,
                    )
                ),
            )
        )
    _send_inputs(events)


def handle_input_message(msg: dict[str, Any], monitor_rect: dict[str, int]) -> None:
    """WebSocket経由のJSON操作イベントを解釈してWindows操作を実行する。"""
    msg_type = msg.get("type")

    if msg_type == "mouse_move":
        # 正規化座標 (0.0〜1.0) を対象モニターの絶対座標へ変換（screen.py側と完全一致）
        nx = max(0.0, min(1.0, float(msg.get("x", 0.0))))
        ny = max(0.0, min(1.0, float(msg.get("y", 0.0))))
        px = int(round(monitor_rect["left"] + nx * max(1, monitor_rect["width"] - 1)))
        py = int(round(monitor_rect["top"] + ny * max(1, monitor_rect["height"] - 1)))
        move_mouse_absolute(px, py)

    elif msg_type == "mouse_rel":
        move_mouse_relative(int(msg.get("dx", 0)), int(msg.get("dy", 0)))

    elif msg_type == "mouse_button":
        if "x" in msg and "y" in msg:
            nx = max(0.0, min(1.0, float(msg["x"])))
            ny = max(0.0, min(1.0, float(msg["y"])))
            px = int(round(monitor_rect["left"] + nx * max(1, monitor_rect["width"] - 1)))
            py = int(round(monitor_rect["top"] + ny * max(1, monitor_rect["height"] - 1)))
            move_mouse_absolute(px, py)
        mouse_button(str(msg.get("button", "left")), str(msg.get("action", "click")))

    elif msg_type == "mouse_wheel":
        mouse_wheel(int(msg.get("dy", 0)), int(msg.get("dx", 0)))

    elif msg_type == "key":
        key_event(
            msg.get("code"),
            msg.get("key"),
            str(msg.get("action", "press")),
            prefer_unicode=bool(msg.get("preferUnicode", False)),
        )

    elif msg_type == "shortcut":
        keys = msg.get("keys")
        if isinstance(keys, list):
            str_keys = [str(k) for k in keys]
            low_set = {k.lower() for k in str_keys}
            # Ctrl+Alt+Delete は Windows 公式 SAS API (SendSAS) で送信
            if ("control" in low_set or "ctrl" in low_set) and "alt" in low_set and ("delete" in low_set or "del" in low_set):
                if not send_sas():
                    send_shortcut(str_keys)
            else:
                send_shortcut(str_keys)

    elif msg_type == "text":
        type_unicode_text(str(msg.get("text", "")))

    elif msg_type == "release_all_keys":
        release_all_keys()
