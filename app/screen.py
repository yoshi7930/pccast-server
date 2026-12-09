"""Windows向け超高速画面キャプチャ＆エンコードモジュール（DXGI優先 + mss自動フォールバック / JPEG & H.264両対応）。"""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import threading
import time
from dataclasses import dataclass
from typing import Any

# 最優先: bettercam / mss 読み込み前に Per-Monitor DPI Aware を適用し、
# Windows拡大率(125%/150%等)による720p縮小キャプチャを防ぐ
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

import cv2
import mss
import numpy as np

from app.desktop_switch import (
    CleanDesktopWorker,
    ensure_thread_on_input_desktop,
    get_current_thread_desktop_name,
    is_thread_attached_to_input_desktop,
)
from app.h264_encoder import H264StreamEncoder

try:
    import bettercam
except Exception:
    bettercam = None  # type: ignore[assignment]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _CURSORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hCursor", wintypes.HANDLE),
        ("ptScreenPos", _POINT),
    ]


class _ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


class _BITMAP(ctypes.Structure):
    _fields_ = [
        ("bmType", wintypes.LONG),
        ("bmWidth", wintypes.LONG),
        ("bmHeight", wintypes.LONG),
        ("bmWidthBytes", wintypes.LONG),
        ("bmPlanes", wintypes.WORD),
        ("bmBitsPixel", wintypes.WORD),
        ("bmBits", ctypes.c_void_p),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


_CURSOR_SHOWING = 0x00000001
_BI_RGB = 0
_DIB_RGB_COLORS = 0

_user32 = ctypes.windll.user32
_gdi32 = ctypes.windll.gdi32

# 64-bit Windows でのハンドル切り詰めを防ぐため argtypes / restype を明示設定
_user32.GetCursorInfo.argtypes = [ctypes.POINTER(_CURSORINFO)]
_user32.GetCursorInfo.restype = wintypes.BOOL
_user32.GetIconInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ICONINFO)]
_user32.GetIconInfo.restype = wintypes.BOOL
_user32.GetDC.argtypes = [wintypes.HWND]
_user32.GetDC.restype = wintypes.HDC
_user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
_user32.ReleaseDC.restype = ctypes.c_int

_gdi32.GetObjectW.argtypes = [wintypes.HGDIOBJ, ctypes.c_int, ctypes.c_void_p]
_gdi32.GetObjectW.restype = ctypes.c_int
_gdi32.GetDIBits.argtypes = [
    wintypes.HDC,
    wintypes.HBITMAP,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.c_void_p,
    ctypes.POINTER(_BITMAPINFO),
    wintypes.UINT,
]
_gdi32.GetDIBits.restype = ctypes.c_int
_gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_gdi32.DeleteObject.restype = wintypes.BOOL


def _read_bitmap_bgra(hdc: Any, hbm: Any, width: int, height: int) -> np.ndarray | None:
    """HBITMAP からトップダウン32bit BGRA配列 (height, width, 4) を抽出する。"""
    if not hbm or width <= 0 or height <= 0:
        return None
    bmi = _BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = width
    bmi.bmiHeader.biHeight = -height  # トップダウン指定
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = _BI_RGB

    buf = np.empty((height, width, 4), dtype=np.uint8)
    lines = _gdi32.GetDIBits(
        hdc,
        hbm,
        0,
        height,
        buf.ctypes.data_as(ctypes.c_void_p),
        ctypes.byref(bmi),
        _DIB_RGB_COLORS,
    )
    if lines == 0:
        return None
    return buf


def _extract_cursor_image(hcursor: int) -> dict[str, Any] | None:
    """
    Windows の HCURSOR から実画像(RGBA PNG DataURL)とホットスポットを抽出する。
    Excelの列幅変更・太十字・細十字などのカスタムカーソルやモノクロ反転カーソルにも対応する。
    """
    if not hcursor:
        return None

    icon_info = _ICONINFO()
    if not _user32.GetIconInfo(wintypes.HANDLE(hcursor), ctypes.byref(icon_info)):
        return None

    hdc = None
    try:
        hdc = _user32.GetDC(None)
        if not hdc:
            return None

        hot_x = int(icon_info.xHotspot)
        hot_y = int(icon_info.yHotspot)

        if icon_info.hbmColor:
            # カラーカーソル（標準矢印・ハンド・リサイズ・アプリ独自カラーカーソル等）
            bm = _BITMAP()
            if _gdi32.GetObjectW(icon_info.hbmColor, ctypes.sizeof(_BITMAP), ctypes.byref(bm)) == 0:
                return None
            w = int(bm.bmWidth)
            h = int(bm.bmHeight)
            if w <= 0 or h <= 0 or w > 256 or h > 256:
                return None

            color_bgra = _read_bitmap_bgra(hdc, icon_info.hbmColor, w, h)
            if color_bgra is None:
                return None

            # アルファチャンネルが全て0の旧式カラーカーソルは AND マスクから透過を生成
            if not np.any(color_bgra[:, :, 3]):
                mask_bgra = _read_bitmap_bgra(hdc, icon_info.hbmMask, w, h) if icon_info.hbmMask else None
                if mask_bgra is not None:
                    and_opaque = mask_bgra[:, :, 0] < 128
                    # AND=1 かつ color!=0 の反転領域も可視化
                    xor_vis = (~and_opaque) & (np.any(color_bgra[:, :, :3] > 0, axis=2))
                    color_bgra[:, :, 3] = np.where(and_opaque | xor_vis, 255, 0).astype(np.uint8)
                else:
                    color_bgra[:, :, 3] = 255

            bgra_out = color_bgra
        else:
            # モノクロカーソル（Iビーム・Excelの列幅変更/行高さ変更/細十字等）
            if not icon_info.hbmMask:
                return None
            bm = _BITMAP()
            if _gdi32.GetObjectW(icon_info.hbmMask, ctypes.sizeof(_BITMAP), ctypes.byref(bm)) == 0:
                return None
            w = int(bm.bmWidth)
            full_h = int(bm.bmHeight)
            h = full_h // 2
            if w <= 0 or h <= 0 or w > 256 or h > 256:
                return None

            mask_full = _read_bitmap_bgra(hdc, icon_info.hbmMask, w, full_h)
            if mask_full is None:
                return None

            and_m = mask_full[:h, :, 0] > 127
            xor_m = mask_full[h : h * 2, :, 0] > 127

            bgra_out = np.zeros((h, w, 4), dtype=np.uint8)
            # AND=0, XOR=0 -> 黒
            black_px = (~and_m) & (~xor_m)
            # AND=0, XOR=1 -> 白
            white_px = (~and_m) & xor_m
            # AND=1, XOR=1 -> 反転ピクセル（白背景・黒背景どちらでも見えるよう黒本体＋白1px縁取り）
            invert_px = and_m & xor_m

            if np.any(invert_px):
                kernel = np.ones((3, 3), dtype=np.uint8)
                dilated = cv2.dilate(invert_px.astype(np.uint8), kernel, iterations=1) > 0
                halo_px = dilated & (~invert_px) & (~black_px) & (~white_px)
                bgra_out[halo_px] = (255, 255, 255, 235)

            bgra_out[white_px] = (255, 255, 255, 255)
            bgra_out[black_px | invert_px] = (0, 0, 0, 255)

        ok, encoded = cv2.imencode(".png", bgra_out)
        if not ok:
            return None

        b64 = base64.b64encode(encoded.tobytes()).decode("ascii")
        return {
            "w": w,
            "h": h,
            "hotX": max(0, min(w - 1, hot_x)),
            "hotY": max(0, min(h - 1, hot_y)),
            "dataUrl": f"data:image/png;base64,{b64}",
        }
    except Exception:
        return None
    finally:
        if hdc:
            _user32.ReleaseDC(None, hdc)
        if icon_info.hbmMask:
            _gdi32.DeleteObject(icon_info.hbmMask)
        if icon_info.hbmColor:
            _gdi32.DeleteObject(icon_info.hbmColor)


class _CursorTracker:
    """HCURSOR ごとにカーソルPNGをキャッシュし、形状変化時のみ抽出する軽量トラッカー。"""

    def __init__(self, max_cache: int = 128) -> None:
        self._lock = threading.Lock()
        self._cache: dict[int, dict[str, Any]] = {}
        self._max_cache = max_cache

    def get_cursor_state(self) -> tuple[int, int, bool, str | None, dict[str, Any] | None]:
        """(x, y, is_showing, cursor_id, cursor_image_dict) を返す。"""
        ci = _CURSORINFO()
        ci.cbSize = ctypes.sizeof(_CURSORINFO)
        if not _user32.GetCursorInfo(ctypes.byref(ci)):
            pt = _POINT()
            if _user32.GetCursorPos(ctypes.byref(pt)):
                return int(pt.x), int(pt.y), True, None, None
            return 0, 0, False, None, None

        x = int(ci.ptScreenPos.x)
        y = int(ci.ptScreenPos.y)
        showing = bool(ci.flags & _CURSOR_SHOWING)
        hcursor = int(ci.hCursor) if ci.hCursor else 0
        if not showing or not hcursor:
            return x, y, showing, None, None

        cursor_id = f"c_{hcursor:x}"
        with self._lock:
            cached = self._cache.get(hcursor)
        if cached is not None:
            return x, y, True, cursor_id, cached

        extracted = _extract_cursor_image(hcursor)
        if extracted is None:
            return x, y, True, None, None

        extracted_with_id = {"id": cursor_id, **extracted}
        with self._lock:
            if len(self._cache) >= self._max_cache:
                self._cache.clear()
            self._cache[hcursor] = extracted_with_id
        return x, y, True, cursor_id, extracted_with_id


_cursor_tracker = _CursorTracker()


def get_cursor_position() -> tuple[int, int]:
    """現在のWindowsマウスカーソル絶対座標を取得する。"""
    pt = _POINT()
    if _user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return 0, 0


@dataclass
class StreamSettings:
    """映像配信の設定値（ユーザー設定＋適応制御パラメータ）。"""

    monitor_index: int = 1  # mssのmonitors配列インデックス（1=プライマリ、0=全画面統合）
    fps: int = 60           # 目標フレームレート（10〜60）
    quality: int = 80       # 目標画質（30〜95）
    scale: float = 1.0      # 目標解像度倍率（0.35〜1.0、適応制御中も固定して画面ちらつきを防止）
    show_cursor: bool = True
    codec: str = "jpeg"     # "jpeg" | "h264"
    adaptive: bool = True   # 適応画質コントロール ON/OFF

    # 適応制御が動的に調整する実効値（1.0 = 設定通り、0.45〜1.0）
    adaptive_factor: float = 1.0


def _build_placeholder_jpeg() -> bytes:
    """キャプチャ一時失敗時に返すプレースホルダーJPEGを生成する。"""
    img = np.full((540, 960, 3), (32, 22, 18), dtype=np.uint8)
    cv2.rectangle(img, (40, 40), (920, 500), (130, 90, 70), 2)
    cv2.putText(
        img,
        "PC Screen Unavailable (Locked / UAC / Standby)",
        (70, 250),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.9,
        (245, 230, 220),
        2,
        cv2.LINE_AA,
    )
    cv2.putText(
        img,
        "Waiting for desktop session to resume...",
        (70, 300),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.7,
        (195, 160, 140),
        1,
        cv2.LINE_AA,
    )
    _, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 75])
    return buf.tobytes()


_PLACEHOLDER_JPEG: bytes | None = None


def get_placeholder_jpeg() -> bytes:
    global _PLACEHOLDER_JPEG
    if _PLACEHOLDER_JPEG is None:
        _PLACEHOLDER_JPEG = _build_placeholder_jpeg()
    return _PLACEHOLDER_JPEG


class FastCaptureSession:
    """
    1つの配信セッション用の高速キャプチャ＆エンコード器。
    - キャプチャ: DXGI Desktop Duplication (bettercam) 優先 -> mss (GDI) 自動フォールバック
    - エンコード: H.264 (NVENC/AMF/QSV/libx264) または OpenCV SIMD JPEG
    - 適応制御: adaptive_factor に応じて品質・解像度・ビットレートをリアルタイム調整
    """

    def __init__(self) -> None:
        self._sct = mss.MSS()
        self._cached_monitors: list[dict[str, Any]] = []
        self._cam: Any = None
        self._cam_monitor_idx: int = -1
        self._cam_expected_size: tuple[int, int] = (0, 0)
        self._last_monitors_refresh: float = 0.0
        self._dxgi_disabled_until: float = 0.0
        self._last_bgr: np.ndarray | None = None
        self._last_jpeg: bytes | None = None
        self._last_encode_key: tuple[int, float, int, bool] | None = None
        self._backend: str = "GDI"
        self._h264 = H264StreamEncoder()
        self._sent_cursor_ids: set[str] = set()
        # UAC・ロック画面(Winlogon)等で COM/ウィンドウを持たないクリーンなスレッドから GDI キャプチャを行うワーカー
        self._clean_worker: CleanDesktopWorker | None = None
        self._clean_sct: mss.MSS | None = None
        self._clean_desk_name: str = ""

    def _close_clean_sct(self) -> None:
        if self._clean_sct is not None:
            try:
                self._clean_sct.close()
            except Exception:
                pass
            self._clean_sct = None

    def close(self) -> None:
        self._h264.close()
        self._release_cam()
        if self._clean_worker is not None:
            try:
                self._clean_worker.run(self._close_clean_sct, timeout=1.0)
            except Exception:
                pass
            self._clean_worker.close()
            self._clean_worker = None
        try:
            self._sct.close()
        except Exception:
            pass

    def request_keyframe(self) -> None:
        self._h264.request_keyframe()

    def _release_cam(self) -> None:
        if self._cam is not None:
            try:
                self._cam.release()
            except Exception:
                pass
            self._cam = None
            self._cam_monitor_idx = -1
            self._cam_expected_size = (0, 0)
            self._last_bgr = None
            self._last_jpeg = None

    def _ensure_dxgi(self, monitor_index: int, expected_size: tuple[int, int]) -> bool:
        """対象モニター向けに DXGI キャプチャを初期化する（解像度・構成変化時は再初期化）。"""
        if bettercam is None or monitor_index <= 0:
            self._release_cam()
            return False
        if time.perf_counter() < self._dxgi_disabled_until:
            return False
        if (
            self._cam is not None
            and self._cam_monitor_idx == monitor_index
            and self._cam_expected_size == expected_size
        ):
            return True

        self._release_cam()
        try:
            cam = bettercam.create(output_idx=monitor_index - 1, output_color="BGR")
            if cam is None:
                self._dxgi_disabled_until = time.perf_counter() + 10.0
                return False
            self._cam = cam
            self._cam_monitor_idx = monitor_index
            self._cam_expected_size = expected_size
            self._last_bgr = None
            self._last_jpeg = None
            return True
        except Exception:
            self._dxgi_disabled_until = time.perf_counter() + 10.0
            self._release_cam()
            return False

    def _reset_sct(self) -> None:
        """ディスプレイ切替やUAC復帰後にGDIハンドル(srcdc/memdc)が失効した場合にmssを作り直す。"""
        try:
            self._sct.close()
        except Exception:
            pass
        try:
            self._sct = mss.MSS()
        except Exception:
            pass
        self._cached_monitors = []
        self._last_monitors_refresh = 0.0

    def _grab_on_clean_worker(
        self, monitor_index: int
    ) -> tuple[np.ndarray, dict[str, Any], int, tuple[int, int, bool, str | None, dict[str, Any] | None]]:
        """
        ウィンドウ・COM を持たないクリーン専用スレッド上でアクティブ入力デスクトップ（Winlogon 等）に
        追従し、GDI (mss) で画面とカーソル状態をキャプチャする。
        """
        if self._clean_worker is None:
            self._clean_worker = CleanDesktopWorker(name="SecureDesktopCapture")

        def _capture_task() -> tuple[
            np.ndarray, dict[str, Any], int, tuple[int, int, bool, str | None, dict[str, Any] | None]
        ]:
            cur_name = get_current_thread_desktop_name()
            if self._clean_sct is None or cur_name.lower() != self._clean_desk_name.lower():
                self._close_clean_sct()
                self._clean_sct = mss.MSS()
                self._clean_desk_name = cur_name

            try:
                self._clean_sct._monitors = None
                monitors = list(self._clean_sct.monitors)
            except Exception:
                self._close_clean_sct()
                self._clean_sct = mss.MSS()
                monitors = list(self._clean_sct.monitors)

            if not monitors:
                raise RuntimeError("No monitors available on input desktop")

            idx = monitor_index
            if idx < 0 or idx >= len(monitors):
                idx = 1 if len(monitors) > 1 else 0
            mon = monitors[idx]

            try:
                raw = self._clean_sct.grab(mon)
            except Exception:
                # デスクトップ切替直後の DC 失効時は即座に mss を作り直して1回リトライ
                self._close_clean_sct()
                self._clean_sct = mss.MSS()
                monitors = list(self._clean_sct.monitors)
                if idx < 0 or idx >= len(monitors):
                    idx = 1 if len(monitors) > 1 else 0
                mon = monitors[idx]
                raw = self._clean_sct.grab(mon)

            bgra = np.frombuffer(raw.bgra, dtype=np.uint8).reshape((raw.height, raw.width, 4))
            bgr = bgra[:, :, :3].copy()
            cursor_state = _cursor_tracker.get_cursor_state()
            return bgr, dict(mon), idx, cursor_state

        return self._clean_worker.run(_capture_task, timeout=1.5)

    def grab_frame(self, settings: StreamSettings) -> tuple[bytes, dict[str, Any], bool]:
        """最新フレームをキャプチャし、H.264 または JPEG バイナリとメタ情報を返す。"""
        # SYSTEM サービス稼働時は、ロック画面・UAC・Windows Hello のセキュアデスクトップ(Winlogon)へ自動追従する
        switched_desk, cur_desk_name = ensure_thread_on_input_desktop()
        attached, cur_desk_name, inp_desk_name = is_thread_attached_to_input_desktop()
        if switched_desk:
            self._release_cam()
            self._reset_sct()
        on_secure_desktop = (inp_desk_name.lower() == "winlogon") or (cur_desk_name.lower() == "winlogon")

        # セキュアデスクトップ(Winlogon)表示中、または呼び出し元スレッドが入力デスクトップへ追従できない場合は
        # ウィンドウ・COM を持たないクリーン専用スレッド経由で GDI キャプチャを実行する
        if on_secure_desktop or not attached:
            self._release_cam()
            try:
                bgr, mon, idx, cursor_state = self._grab_on_clean_worker(settings.monitor_index)
                mon_w = max(1, int(mon["width"]))
                mon_h = max(1, int(mon["height"]))
                self._backend = "GDI-SEC" if on_secure_desktop else "GDI"
                reused_frame = False
            except Exception:
                meta = {
                    "monitor": settings.monitor_index,
                    "left": 0,
                    "top": 0,
                    "width": 1920,
                    "height": 1080,
                    "cursorX": 0.5,
                    "cursorY": 0.5,
                    "cursorVisible": False,
                    "backend": "WAIT",
                    "codec": "jpeg",
                    "ts": time.time(),
                }
                return get_placeholder_jpeg(), meta, False
        else:
            # 仮想ディスプレイ切替や解像度変更に即座に追従するため、1秒ごとにモニター一覧を再取得
            now_mon = time.perf_counter()
            if not self._cached_monitors or (now_mon - self._last_monitors_refresh >= 1.0):
                try:
                    self._sct._monitors = None
                    fresh = list(self._sct.monitors)
                    if fresh:
                        self._cached_monitors = fresh
                except Exception:
                    self._reset_sct()
                self._last_monitors_refresh = now_mon

            monitors = self._cached_monitors
            if not monitors:
                try:
                    monitors = list(self._sct.monitors)
                except Exception:
                    monitors = []
            if not monitors:
                meta = {
                    "monitor": settings.monitor_index,
                    "left": 0,
                    "top": 0,
                    "width": 1920,
                    "height": 1080,
                    "cursorX": 0.5,
                    "cursorY": 0.5,
                    "cursorVisible": False,
                    "backend": "WAIT",
                    "codec": "jpeg",
                    "ts": time.time(),
                }
                return get_placeholder_jpeg(), meta, False

            idx = settings.monitor_index
            if idx < 0 or idx >= len(monitors):
                idx = 1 if len(monitors) > 1 else 0
            mon = monitors[idx]
            mon_w = max(1, int(mon["width"]))
            mon_h = max(1, int(mon["height"]))

            bgr = None
            reused_frame = False

            # 1. DXGI Desktop Duplication を試行
            if self._ensure_dxgi(idx, (mon_w, mon_h)):
                try:
                    frame = self._cam.grab()
                    if frame is not None:
                        fh, fw = frame.shape[:2]
                        if abs(fw - mon_w) > 4 or abs(fh - mon_h) > 4:
                            # 出力解像度が変更されたため DXGI セッションを破棄して GDI/再初期化へ移行
                            self._release_cam()
                        else:
                            bgr = frame
                            self._last_bgr = frame
                            self._backend = "DXGI"
                    elif self._last_bgr is not None:
                        fh, fw = self._last_bgr.shape[:2]
                        if abs(fw - mon_w) > 4 or abs(fh - mon_h) > 4:
                            self._release_cam()
                        else:
                            bgr = self._last_bgr
                            reused_frame = True
                            self._backend = "DXGI"
                except Exception:
                    self._release_cam()
                    self._dxgi_disabled_until = time.perf_counter() + 3.0

            # 2. mss (GDI) フォールバック
            if bgr is None:
                try:
                    raw = self._sct.grab(mon)
                    bgra = np.frombuffer(raw.bgra, dtype=np.uint8).reshape((raw.height, raw.width, 4))
                    bgr = bgra[:, :, :3]
                    self._backend = "GDI"
                except Exception:
                    # UAC・画面切替直後のDC失効を自動修復して次回フレームで即復帰できるようにする
                    self._reset_sct()
                    meta = {
                        "monitor": idx,
                        "left": int(mon["left"]),
                        "top": int(mon["top"]),
                        "width": mon_w,
                        "height": mon_h,
                        "cursorX": 0.5,
                        "cursorY": 0.5,
                        "cursorVisible": False,
                        "backend": "WAIT",
                        "codec": "jpeg",
                        "ts": time.time(),
                    }
                    return get_placeholder_jpeg(), meta, False

            cursor_state = _cursor_tracker.get_cursor_state()

        # カーソル位置および実カーソル形状（未送信の形状のみ画像PNGを同梱し、以降はIDのみ送信）
        cx, cy, cursor_showing, cursor_id, cursor_img = cursor_state
        norm_x = (cx - int(mon["left"])) / max(1, mon_w - 1)
        norm_y = (cy - int(mon["top"])) / max(1, mon_h - 1)
        cursor_visible = settings.show_cursor and cursor_showing and (0.0 <= norm_x <= 1.0) and (0.0 <= norm_y <= 1.0)
        cursor_meta: dict[str, Any] = {
            "cursorX": round(norm_x, 5),
            "cursorY": round(norm_y, 5),
            "cursorVisible": cursor_visible,
        }
        if cursor_visible and cursor_id:
            cursor_meta["cursorId"] = cursor_id
            if cursor_img is not None and cursor_id not in self._sent_cursor_ids:
                cursor_meta["cursorImage"] = cursor_img
                self._sent_cursor_ids.add(cursor_id)
                if len(self._sent_cursor_ids) > 128:
                    self._sent_cursor_ids.clear()
                    self._sent_cursor_ids.add(cursor_id)

        # 適応画質コントロール（解像度はユーザー設定のまま固定し、canvas再生成・デコーダ再起動によるちらつきを完全防止）
        factor = max(0.45, min(1.0, float(settings.adaptive_factor))) if settings.adaptive else 1.0
        eff_scale = max(0.35, min(1.0, float(settings.scale)))
        eff_quality = max(45, min(95, int(settings.quality * (0.55 + 0.45 * factor))))

        src_h, src_w = bgr.shape[:2]
        if eff_scale < 0.99:
            enc_w = max(320, int(src_w * eff_scale))
            enc_h = max(180, int(src_h * eff_scale))
            # H.264 互換のため偶数に揃える
            enc_w -= enc_w % 2
            enc_h -= enc_h % 2
            img = cv2.resize(bgr, (enc_w, enc_h), interpolation=cv2.INTER_AREA)
        else:
            enc_w = src_w - (src_w % 2)
            enc_h = src_h - (src_h % 2)
            img = bgr[:enc_h, :enc_w]

        # 3A. H.264 エンコードパス（CQP/CRF 固定高画質モードでモザイク・文字ボケを防止）
        if settings.codec == "h264" and self._h264.available:
            res = self._h264.encode_bgr(img, fps=settings.fps, quality=eff_quality)
            if res is not None:
                h264_bytes, is_key, out_w, out_h = res
                meta = {
                    "monitor": idx,
                    "left": int(mon["left"]),
                    "top": int(mon["top"]),
                    "width": mon_w,
                    "height": mon_h,
                    "encodedWidth": out_w,
                    "encodedHeight": out_h,
                    **cursor_meta,
                    "backend": self._backend,
                    "codec": "h264",
                    "encoder": self._h264.encoder_name,
                    "isKey": is_key,
                    "adaptivePct": int(round(factor * 100)),
                    "ts": time.time(),
                }
                return h264_bytes, meta, True

        # 3B. 高速 OpenCV JPEG エンコードパス
        # 通常・適応画質ON時は軽量な 4:2:0 を使用し、最高画質固定（適応OFF・品質90以上）のみ 4:4:4 を使用
        use_444 = (not settings.adaptive) and eff_quality >= 90 and hasattr(cv2, "IMWRITE_JPEG_SAMPLING_FACTOR")
        encode_key = (idx, round(eff_scale, 2), eff_quality, use_444)
        if reused_frame and self._last_jpeg is not None and self._last_encode_key == encode_key:
            jpeg_bytes = self._last_jpeg
        else:
            jpg_params = [int(cv2.IMWRITE_JPEG_QUALITY), eff_quality]
            if use_444:
                jpg_params.extend([int(cv2.IMWRITE_JPEG_SAMPLING_FACTOR), int(cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444)])
            ok, encoded = cv2.imencode(".jpg", img, jpg_params)
            if not ok:
                return get_placeholder_jpeg(), {"monitor": idx, "width": mon_w, "height": mon_h, "codec": "jpeg"}, False
            jpeg_bytes = encoded.tobytes()
            self._last_jpeg = jpeg_bytes
            self._last_encode_key = encode_key

        meta = {
            "monitor": idx,
            "left": int(mon["left"]),
            "top": int(mon["top"]),
            "width": mon_w,
            "height": mon_h,
            "encodedWidth": enc_w,
            "encodedHeight": enc_h,
            **cursor_meta,
            "backend": self._backend,
            "codec": "jpeg",
            "adaptivePct": int(round(factor * 100)),
            "ts": time.time(),
        }
        return jpeg_bytes, meta, True


class ScreenCapturer:
    """モニター一覧取得などのユーティリティを提供するクラス。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()

    def get_monitors(self) -> list[dict[str, Any]]:
        """利用可能なモニター一覧を返す。"""
        with mss.MSS() as sct:
            result: list[dict[str, Any]] = []
            for idx, mon in enumerate(sct.monitors):
                label = "すべての画面" if idx == 0 else f"ディスプレイ {idx}"
                if idx > 0 and mon.get("is_primary"):
                    label += " (メイン)"
                result.append(
                    {
                        "index": idx,
                        "label": label,
                        "left": int(mon["left"]),
                        "top": int(mon["top"]),
                        "width": int(mon["width"]),
                        "height": int(mon["height"]),
                    }
                )
            return result

    def create_session(self) -> FastCaptureSession:
        return FastCaptureSession()

    def capture_screenshot_png(self, monitor_index: int = 1) -> tuple[bytes, int, int, int]:
        """指定モニター（範囲外はプライマリ）の現在画面を無劣化PNGバイナリでキャプチャして返す。"""
        with self._lock:
            bgr: np.ndarray | None = None
            used_idx = monitor_index

            try:
                with mss.MSS() as sct:
                    monitors = list(sct.monitors)
                    if not monitors:
                        raise RuntimeError("利用可能なモニターが見つかりません。")
                    idx = monitor_index
                    if idx < 0 or idx >= len(monitors):
                        idx = 1 if len(monitors) > 1 else 0
                    mon = monitors[idx]
                    raw = sct.grab(mon)
                    bgra = np.frombuffer(raw.bgra, dtype=np.uint8).reshape((raw.height, raw.width, 4))
                    bgr = bgra[:, :, :3].copy()
                    used_idx = idx
            except Exception:
                # UAC・ロック画面等で通常スレッドからGDI取得できない場合はクリーン専用スレッドで再試行
                worker = CleanDesktopWorker(name="ScreenshotCapture")
                try:
                    def _clean_grab() -> tuple[np.ndarray, int]:
                        with mss.MSS() as sct:
                            monitors = list(sct.monitors)
                            if not monitors:
                                raise RuntimeError("利用可能なモニターが見つかりません。")
                            idx = monitor_index
                            if idx < 0 or idx >= len(monitors):
                                idx = 1 if len(monitors) > 1 else 0
                            raw = sct.grab(monitors[idx])
                            bgra = np.frombuffer(raw.bgra, dtype=np.uint8).reshape((raw.height, raw.width, 4))
                            return bgra[:, :, :3].copy(), idx

                    bgr, used_idx = worker.run(_clean_grab, timeout=2.0)
                finally:
                    worker.close()

            if bgr is None or bgr.size == 0:
                raise RuntimeError("画面キャプチャに失敗しました。")

            h, w = bgr.shape[:2]
            ok, encoded = cv2.imencode(".png", bgr)
            if not ok:
                raise RuntimeError("PNGエンコードに失敗しました。")
            return encoded.tobytes(), int(w), int(h), int(used_idx)


screen_capturer = ScreenCapturer()
