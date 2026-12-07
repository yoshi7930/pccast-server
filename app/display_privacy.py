"""キャスト中のPC本体画面非表示（物理モニターOFF・仮想ディスプレイのみ出力＆自動復元）モジュール。

Windows 標準の Connecting and Configuring Displays (CCD) API
(QueryDisplayConfig / SetDisplayConfig / DisplayConfigGetDeviceInfo) を使用し、
管理者権限不要かつ安全に以下の動作を実現する:
- キャスト開始時: 現在の物理モニター構成を保存し、仮想ディスプレイ(MttVDD)のみをアクティブ化
  （PC本体の物理モニターは信号なし＝真っ暗になり、iPad等からのみ操作可能になる）
- キャスト終了時: 約3秒の猶予後に元の物理モニター構成へ自動復元し、仮想ディスプレイも自動OFF
"""

from __future__ import annotations

import atexit
import ctypes
from ctypes import Structure, Union, byref, c_int32, c_uint16, c_uint32, c_void_p, c_wchar, sizeof
import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import Callable

from app.virtual_drivers import (
    get_driver_status,
    set_driver_enabled,
    virtual_display_auto_manager,
)

# CCD API 定数
QDC_ALL_PATHS = 0x00000001
QDC_ONLY_ACTIVE_PATHS = 0x00000002

SDC_TOPOLOGY_INTERNAL = 0x00000001
SDC_TOPOLOGY_EXTEND = 0x00000004
SDC_USE_SUPPLIED_DISPLAY_CONFIG = 0x00000020
SDC_APPLY = 0x00000080
SDC_ALLOW_CHANGES = 0x00000400
SDC_SAVE_TO_DATABASE = 0x00000200

DISPLAYCONFIG_PATH_ACTIVE = 0x00000001
DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME = 2
DISPLAYCONFIG_DEVICE_INFO_GET_ADAPTER_NAME = 4
DISPLAYCONFIG_DEVICE_INFO_GET_DPI_SCALE = 0xFFFFFFFD  # -3 (Windows 10/11 DPIスケール取得)
DISPLAYCONFIG_DEVICE_INFO_SET_DPI_SCALE = 0xFFFFFFFC  # -4 (Windows 10/11 DPIスケール設定)
DISPLAYCONFIG_OUTPUT_TECHNOLOGY_INDIRECT_WIRED = 16  # IDD (Indirect Display Driver)

# Windows 標準の DPI 拡大率ステップ（%）
_DPI_SCALE_STEPS = (100, 125, 150, 175, 200, 225, 250, 300, 350, 400, 450, 500)
ALLOWED_VIRTUAL_DPI_SCALES = (100, 125, 150, 175, 200)
DEFAULT_VIRTUAL_DPI_SCALE = 150

# DisplaySettings API 定数
ENUM_CURRENT_SETTINGS = 0xFFFFFFFF
DM_PELSWIDTH = 0x00080000
DM_PELSHEIGHT = 0x00100000
DM_DISPLAYFREQUENCY = 0x00400000
CDS_UPDATEREGISTRY = 0x00000001
DISP_CHANGE_SUCCESSFUL = 0

# 仮想ディスプレイ判定用キーワード（小文字部分一致）
_VIRTUAL_DISPLAY_KEYWORDS = (
    "mttvdd",
    "virtual display",
    "iddsample",
    "idd_device",
    "vdd",
)


class _LUID(Structure):
    _fields_ = [("LowPart", c_uint32), ("HighPart", c_int32)]


class _RATIONAL(Structure):
    _fields_ = [("Numerator", c_uint32), ("Denominator", c_uint32)]


class _PATH_SOURCE_INFO(Structure):
    _fields_ = [
        ("adapterId", _LUID),
        ("id", c_uint32),
        ("modeInfoIdx", c_uint32),
        ("statusFlags", c_uint32),
    ]


class _PATH_TARGET_INFO(Structure):
    _fields_ = [
        ("adapterId", _LUID),
        ("id", c_uint32),
        ("modeInfoIdx", c_uint32),
        ("outputTechnology", c_uint32),
        ("rotation", c_uint32),
        ("scaling", c_uint32),
        ("refreshRate", _RATIONAL),
        ("scanLineOrdering", c_uint32),
        ("targetAvailable", c_int32),
        ("statusFlags", c_uint32),
    ]


class _PATH_INFO(Structure):
    _fields_ = [
        ("sourceInfo", _PATH_SOURCE_INFO),
        ("targetInfo", _PATH_TARGET_INFO),
        ("flags", c_uint32),
    ]


class _MODE_INFO_RAW(Structure):
    """DISPLAYCONFIG_MODE_INFO (64 bytes固定) を生バイトで正確に保持する。"""

    _fields_ = [
        ("infoType", c_uint32),
        ("id", c_uint32),
        ("adapterId", _LUID),
        ("rawData", ctypes.c_ubyte * 48),
    ]


class _DEVICE_INFO_HEADER(Structure):
    _fields_ = [
        ("type", c_uint32),
        ("size", c_uint32),
        ("adapterId", _LUID),
        ("id", c_uint32),
    ]


class _TARGET_DEVICE_NAME(Structure):
    _fields_ = [
        ("header", _DEVICE_INFO_HEADER),
        ("flags", c_uint32),
        ("outputTechnology", c_uint32),
        ("edidManufactureId", c_uint16),
        ("edidProductCodeId", c_uint16),
        ("connectorInstance", c_uint32),
        ("monitorFriendlyDeviceName", c_wchar * 64),
        ("monitorDevicePath", c_wchar * 128),
    ]


class _ADAPTER_NAME(Structure):
    _fields_ = [
        ("header", _DEVICE_INFO_HEADER),
        ("adapterDevicePath", c_wchar * 128),
    ]


class _SOURCE_DPI_SCALE_GET(Structure):
    _fields_ = [
        ("header", _DEVICE_INFO_HEADER),
        ("minScaleRel", c_int32),
        ("curScaleRel", c_int32),
        ("maxScaleRel", c_int32),
    ]


class _SOURCE_DPI_SCALE_SET(Structure):
    _fields_ = [
        ("header", _DEVICE_INFO_HEADER),
        ("scaleRel", c_int32),
    ]


class _DEVMODEW(Structure):
    """Win32 DEVMODEW 構造体（ディスプレイ解像度・リフレッシュレート設定用・220 bytes）。"""

    _fields_ = [
        ("dmDeviceName", c_wchar * 32),
        ("dmSpecVersion", c_uint16),
        ("dmDriverVersion", c_uint16),
        ("dmSize", c_uint16),
        ("dmDriverExtra", c_uint16),
        ("dmFields", c_uint32),
        ("dmPositionX", c_int32),
        ("dmPositionY", c_int32),
        ("dmDisplayOrientation", c_uint32),
        ("dmDisplayFixedOutput", c_uint32),
        ("dmColor", ctypes.c_int16),
        ("dmDuplex", ctypes.c_int16),
        ("dmYResolution", ctypes.c_int16),
        ("dmTTOption", ctypes.c_int16),
        ("dmCollate", ctypes.c_int16),
        ("dmFormName", c_wchar * 32),
        ("dmLogPixels", c_uint16),
        ("dmBitsPerPel", c_uint32),
        ("dmPelsWidth", c_uint32),
        ("dmPelsHeight", c_uint32),
        ("dmDisplayFlags", c_uint32),
        ("dmDisplayFrequency", c_uint32),
        ("dmICMMethod", c_uint32),
        ("dmICMIntent", c_uint32),
        ("dmMediaType", c_uint32),
        ("dmDitherType", c_uint32),
        ("dmReserved1", c_uint32),
        ("dmReserved2", c_uint32),
        ("dmPanningWidth", c_uint32),
        ("dmPanningHeight", c_uint32),
    ]


def _get_primary_resolution() -> tuple[int, int, int]:
    """現在のプライマリモニターの (幅, 高さ, リフレッシュレート) を取得する。"""
    if sys.platform != "win32":
        return 1920, 1080, 60
    try:
        u32 = ctypes.windll.user32
        dm = _DEVMODEW()
        dm.dmSize = sizeof(_DEVMODEW)
        if u32.EnumDisplaySettingsW(None, ENUM_CURRENT_SETTINGS, byref(dm)):
            w = int(dm.dmPelsWidth)
            h = int(dm.dmPelsHeight)
            hz = int(dm.dmDisplayFrequency) or 60
            if w >= 1280 and h >= 720:
                return w, h, hz
    except Exception:
        pass
    return 1920, 1080, 60


def _ensure_primary_resolution(target_w: int = 1920, target_h: int = 1080, target_hz: int = 60) -> tuple[bool, str]:
    """
    仮想ディスプレイ切替後に解像度が極小(800x600等)や4K等になっていた場合、
    元の物理モニター解像度（または1920x1080@60Hz）へ自動調整する。
    """
    if sys.platform != "win32":
        return False, ""
    try:
        u32 = ctypes.windll.user32
        cur = _DEVMODEW()
        cur.dmSize = sizeof(_DEVMODEW)
        if u32.EnumDisplaySettingsW(None, ENUM_CURRENT_SETTINGS, byref(cur)):
            if (
                int(cur.dmPelsWidth) == target_w
                and int(cur.dmPelsHeight) == target_h
                and int(cur.dmDisplayFrequency) >= 50
            ):
                return True, f"{target_w}x{target_h}@{cur.dmDisplayFrequency}Hz"

        # 利用可能なモードから (target_w, target_h) または 1920x1080 の最適モードを探す
        best_exact: _DEVMODEW | None = None
        best_fhd: _DEVMODEW | None = None
        idx = 0
        while idx < 1024:
            cand = _DEVMODEW()
            cand.dmSize = sizeof(_DEVMODEW)
            if not u32.EnumDisplaySettingsW(None, idx, byref(cand)):
                break
            idx += 1
            if cand.dmBitsPerPel < 32:
                continue
            w = int(cand.dmPelsWidth)
            h = int(cand.dmPelsHeight)
            hz = int(cand.dmDisplayFrequency)
            if w == target_w and h == target_h:
                if best_exact is None or abs(hz - target_hz) < abs(int(best_exact.dmDisplayFrequency) - target_hz):
                    best_exact = cand
            if w == 1920 and h == 1080:
                if best_fhd is None or abs(hz - 60) < abs(int(best_fhd.dmDisplayFrequency) - 60):
                    best_fhd = cand

        chosen = best_exact or best_fhd
        if chosen is None:
            return False, ""

        chosen.dmFields = DM_PELSWIDTH | DM_PELSHEIGHT | DM_DISPLAYFREQUENCY
        res = u32.ChangeDisplaySettingsExW(None, byref(chosen), None, CDS_UPDATEREGISTRY, None)
        if res != DISP_CHANGE_SUCCESSFUL:
            res = u32.ChangeDisplaySettingsExW(None, byref(chosen), None, 0, None)
        if res == DISP_CHANGE_SUCCESSFUL:
            return True, f"{chosen.dmPelsWidth}x{chosen.dmPelsHeight}@{chosen.dmDisplayFrequency}Hz"
    except Exception:
        pass
    return False, ""


def _get_user32():
    u32 = ctypes.windll.user32
    u32.GetDisplayConfigBufferSizes.argtypes = [c_uint32, ctypes.POINTER(c_uint32), ctypes.POINTER(c_uint32)]
    u32.GetDisplayConfigBufferSizes.restype = c_int32
    u32.QueryDisplayConfig.argtypes = [
        c_uint32,
        ctypes.POINTER(c_uint32),
        ctypes.POINTER(_PATH_INFO),
        ctypes.POINTER(c_uint32),
        ctypes.POINTER(_MODE_INFO_RAW),
        c_void_p,
    ]
    u32.QueryDisplayConfig.restype = c_int32
    u32.SetDisplayConfig.argtypes = [
        c_uint32,
        ctypes.POINTER(_PATH_INFO),
        c_uint32,
        ctypes.POINTER(_MODE_INFO_RAW),
        c_uint32,
    ]
    u32.SetDisplayConfig.restype = c_int32
    u32.DisplayConfigGetDeviceInfo.argtypes = [c_void_p]
    u32.DisplayConfigGetDeviceInfo.restype = c_int32
    u32.DisplayConfigSetDeviceInfo.argtypes = [c_void_p]
    u32.DisplayConfigSetDeviceInfo.restype = c_int32
    return u32


def _set_virtual_display_dpi_scale(target_dpi: int) -> tuple[bool, int]:
    """
    アクティブな仮想ディスプレイの Windows DPI 拡大率（%）を変更する。
    物理モニターの DPI 設定は変更しない。
    """
    if sys.platform != "win32":
        return False, target_dpi
    if target_dpi not in _DPI_SCALE_STEPS:
        target_dpi = DEFAULT_VIRTUAL_DPI_SCALE

    try:
        paths, _ = _query_display_config(QDC_ONLY_ACTIVE_PATHS)
        vdd_paths = [p for p in paths if _is_virtual_display_path(p)]
        if not vdd_paths:
            return False, target_dpi

        u32 = _get_user32()
        applied_dpi = target_dpi
        any_ok = False
        seen_sources: set[tuple[int, int, int]] = set()

        for p in vdd_paths:
            src_key = (p.sourceInfo.adapterId.LowPart, p.sourceInfo.adapterId.HighPart, p.sourceInfo.id)
            if src_key in seen_sources:
                continue
            seen_sources.add(src_key)

            g = _SOURCE_DPI_SCALE_GET()
            g.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_DPI_SCALE
            g.header.size = sizeof(_SOURCE_DPI_SCALE_GET)
            g.header.adapterId = p.sourceInfo.adapterId
            g.header.id = p.sourceInfo.id
            if u32.DisplayConfigGetDeviceInfo(byref(g)) != 0:
                continue

            # minScaleRel は「100%に対する推奨倍率の負オフセット」
            recommended_idx = max(0, -int(g.minScaleRel))
            max_idx = min(len(_DPI_SCALE_STEPS) - 1, recommended_idx + int(g.maxScaleRel))
            desired_idx = _DPI_SCALE_STEPS.index(target_dpi)
            clamped_idx = max(0, min(max_idx, desired_idx))
            rel_val = clamped_idx - recommended_idx

            if int(g.curScaleRel) == rel_val:
                applied_dpi = _DPI_SCALE_STEPS[clamped_idx]
                any_ok = True
                continue

            s = _SOURCE_DPI_SCALE_SET()
            s.header.type = DISPLAYCONFIG_DEVICE_INFO_SET_DPI_SCALE
            s.header.size = sizeof(_SOURCE_DPI_SCALE_SET)
            s.header.adapterId = p.sourceInfo.adapterId
            s.header.id = p.sourceInfo.id
            s.scaleRel = rel_val
            if u32.DisplayConfigSetDeviceInfo(byref(s)) == 0:
                applied_dpi = _DPI_SCALE_STEPS[clamped_idx]
                any_ok = True

        return any_ok, applied_dpi
    except Exception:
        return False, target_dpi


def _query_display_config(flags: int) -> tuple[list[_PATH_INFO], list[_MODE_INFO_RAW]]:
    """現在のディスプレイ構成（パス配列・モード配列）を取得する。"""
    if sys.platform != "win32":
        return [], []
    u32 = _get_user32()
    num_paths = c_uint32(0)
    num_modes = c_uint32(0)
    err = u32.GetDisplayConfigBufferSizes(flags, byref(num_paths), byref(num_modes))
    if err != 0 or num_paths.value == 0:
        return [], []

    paths = (_PATH_INFO * num_paths.value)()
    modes = (_MODE_INFO_RAW * max(1, num_modes.value))()
    err = u32.QueryDisplayConfig(flags, byref(num_paths), paths, byref(num_modes), modes, None)
    if err != 0:
        return [], []
    return list(paths[: num_paths.value]), list(modes[: num_modes.value])


def _get_target_and_adapter_names(path: _PATH_INFO) -> tuple[str, str, str]:
    """パスの (モニター名, モニターパス, アダプタパス) を取得する。"""
    u32 = _get_user32()
    tname = _TARGET_DEVICE_NAME()
    tname.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME
    tname.header.size = sizeof(_TARGET_DEVICE_NAME)
    tname.header.adapterId = path.targetInfo.adapterId
    tname.header.id = path.targetInfo.id
    friendly = ""
    mon_path = ""
    if u32.DisplayConfigGetDeviceInfo(byref(tname)) == 0:
        friendly = str(tname.monitorFriendlyDeviceName or "")
        mon_path = str(tname.monitorDevicePath or "")

    aname = _ADAPTER_NAME()
    aname.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_ADAPTER_NAME
    aname.header.size = sizeof(_ADAPTER_NAME)
    aname.header.adapterId = path.sourceInfo.adapterId
    aname.header.id = 0
    adapter_path = ""
    if u32.DisplayConfigGetDeviceInfo(byref(aname)) == 0:
        adapter_path = str(aname.adapterDevicePath or "")

    return friendly, mon_path, adapter_path


def _is_virtual_display_path(path: _PATH_INFO) -> bool:
    """対象パスが同梱仮想ディスプレイ（MttVDD / IDD）かどうか判定する。"""
    friendly, mon_path, adapter_path = _get_target_and_adapter_names(path)
    combined = f"{friendly} {mon_path} {adapter_path}".lower()
    if any(kw in combined for kw in _VIRTUAL_DISPLAY_KEYWORDS):
        return True
    if path.targetInfo.outputTechnology == DISPLAYCONFIG_OUTPUT_TECHNOLOGY_INDIRECT_WIRED:
        return True
    return False


def describe_active_displays() -> list[dict[str, object]]:
    """現在アクティブなディスプレイ一覧（診断・テスト用）を返す。"""
    paths, _ = _query_display_config(QDC_ONLY_ACTIVE_PATHS)
    result: list[dict[str, object]] = []
    for p in paths:
        friendly, mon_path, adapter_path = _get_target_and_adapter_names(p)
        result.append(
            {
                "friendly": friendly,
                "monitorPath": mon_path,
                "adapterPath": adapter_path,
                "outputTechnology": int(p.targetInfo.outputTechnology),
                "isVirtual": _is_virtual_display_path(p),
            }
        )
    return result


def _apply_config(paths: list[_PATH_INFO], modes: list[_MODE_INFO_RAW]) -> bool:
    """指定したディスプレイ構成を Windows へ適用する。"""
    if not paths:
        return False
    u32 = _get_user32()
    p_arr = (_PATH_INFO * len(paths))(*paths)
    if modes:
        m_arr = (_MODE_INFO_RAW * len(modes))(*modes)
        m_ptr = m_arr
        m_cnt = len(modes)
    else:
        m_ptr = None
        m_cnt = 0

    flags = SDC_APPLY | SDC_USE_SUPPLIED_DISPLAY_CONFIG | SDC_ALLOW_CHANGES
    err = u32.SetDisplayConfig(len(paths), p_arr, m_cnt, m_ptr, flags)
    if err == 0:
        return True

    # モード情報付きで失敗した場合はパスのみ（modeInfoIdx無効化）で再試行
    for p in p_arr:
        p.sourceInfo.modeInfoIdx = 0xFFFFFFFF
        p.targetInfo.modeInfoIdx = 0xFFFFFFFF
    err2 = u32.SetDisplayConfig(len(paths), p_arr, 0, None, flags)
    return err2 == 0


def _switch_to_virtual_only() -> tuple[bool, str]:
    """物理モニターをすべて非表示にし、仮想ディスプレイのみをアクティブ化する。"""
    all_paths, _ = _query_display_config(QDC_ALL_PATHS)
    if not all_paths:
        return False, "ディスプレイ構成を取得できませんでした。"

    # 仮想ディスプレイの利用可能なパスを1つ選択
    vdd_path: _PATH_INFO | None = None
    for p in all_paths:
        if p.targetInfo.targetAvailable and _is_virtual_display_path(p):
            vdd_path = p
            break

    if vdd_path is None:
        return False, "有効な仮想ディスプレイが見つかりません（先に仮想ディスプレイを導入・ONにしてください）。"

    # 仮想ディスプレイのパスだけをアクティブにして適用（物理モニターはすべてOFFになる）
    solo = _PATH_INFO()
    ctypes.memmove(byref(solo), byref(vdd_path), sizeof(_PATH_INFO))
    solo.flags = DISPLAYCONFIG_PATH_ACTIVE
    solo.sourceInfo.modeInfoIdx = 0xFFFFFFFF
    solo.targetInfo.modeInfoIdx = 0xFFFFFFFF

    if _apply_config([solo], []):
        return True, "PC本体の画面を隠し、仮想ディスプレイのみ出力に切り替えました。"
    return False, "仮想ディスプレイのみへの切替に失敗しました。"


def _restore_physical_fallback() -> bool:
    """保存構成が無い場合のフォールバック：物理モニターのみ（または内部ディスプレイ）へ復帰する。"""
    all_paths, _ = _query_display_config(QDC_ALL_PATHS)
    phys_paths: list[_PATH_INFO] = []
    seen_targets: set[tuple[int, int, int]] = set()
    for p in all_paths:
        if not p.targetInfo.targetAvailable or _is_virtual_display_path(p):
            continue
        key = (p.targetInfo.adapterId.LowPart, p.targetInfo.adapterId.HighPart, p.targetInfo.id)
        if key in seen_targets:
            continue
        seen_targets.add(key)
        copy_p = _PATH_INFO()
        ctypes.memmove(byref(copy_p), byref(p), sizeof(_PATH_INFO))
        copy_p.flags = DISPLAYCONFIG_PATH_ACTIVE
        copy_p.sourceInfo.modeInfoIdx = 0xFFFFFFFF
        copy_p.targetInfo.modeInfoIdx = 0xFFFFFFFF
        phys_paths.append(copy_p)

    if phys_paths and _apply_config(phys_paths, []):
        return True

    # 最終フォールバック: SDC_TOPOLOGY_INTERNAL
    try:
        u32 = _get_user32()
        return u32.SetDisplayConfig(0, None, 0, None, SDC_APPLY | SDC_TOPOLOGY_INTERNAL) == 0
    except Exception:
        return False


class DisplayPrivacyManager:
    """キャスト中のPC本体画面非表示（物理モニターOFF）と切断時の自動復元を管理するクラス。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._enabled: bool = False
        self._virtual_dpi_scale: int = DEFAULT_VIRTUAL_DPI_SCALE
        self._is_hidden: bool = False
        self._busy: bool = False
        self._saved_paths: list[_PATH_INFO] = []
        self._saved_modes: list[_MODE_INFO_RAW] = []
        self._restore_timer: threading.Timer | None = None
        self._status_callback: Callable[[str], None] | None = None
        self._load_config()
        atexit.register(self.restore_screen_sync)

    def _config_path(self) -> Path:
        from app.paths import get_shared_data_dir

        return get_shared_data_dir() / "display_privacy.json"

    def _load_config(self) -> None:
        try:
            p = self._config_path()
            if p.exists():
                data = json.loads(p.read_text(encoding="utf-8"))
                self._enabled = bool(data.get("hide_host_screen", False))
                raw_dpi = int(data.get("virtual_dpi_scale", DEFAULT_VIRTUAL_DPI_SCALE))
                self._virtual_dpi_scale = (
                    raw_dpi if raw_dpi in ALLOWED_VIRTUAL_DPI_SCALES else DEFAULT_VIRTUAL_DPI_SCALE
                )
        except Exception:
            self._enabled = False
            self._virtual_dpi_scale = DEFAULT_VIRTUAL_DPI_SCALE

    def _save_config(self) -> None:
        try:
            self._config_path().write_text(
                json.dumps(
                    {
                        "hide_host_screen": self._enabled,
                        "virtual_dpi_scale": self._virtual_dpi_scale,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception:
            pass

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def virtual_dpi_scale(self) -> int:
        return self._virtual_dpi_scale

    @property
    def is_hidden(self) -> bool:
        return self._is_hidden

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._enabled = bool(enabled)
        self._save_config()

    def set_virtual_dpi_scale(self, scale: int, apply_now: bool = True) -> tuple[bool, int]:
        """仮想ディスプレイの文字サイズ（DPI拡大率%）を設定し、仮想画面アクティブ中なら即時適用する。"""
        val = int(scale) if int(scale) in ALLOWED_VIRTUAL_DPI_SCALES else DEFAULT_VIRTUAL_DPI_SCALE
        with self._lock:
            self._virtual_dpi_scale = val
        self._save_config()
        if apply_now:
            ok, applied = _set_virtual_display_dpi_scale(val)
            if ok:
                self._notify(f"仮想ディスプレイの文字サイズを {applied}% に変更しました。")
            return ok, applied
        return False, val

    def set_status_callback(self, cb: Callable[[str], None] | None) -> None:
        self._status_callback = cb

    def _notify(self, msg: str) -> None:
        cb = self._status_callback
        if cb is not None:
            try:
                cb(msg)
            except Exception:
                pass

    def _cancel_timer_locked(self) -> None:
        if self._restore_timer is not None:
            try:
                self._restore_timer.cancel()
            except Exception:
                pass
            self._restore_timer = None

    def on_client_connected(self) -> None:
        """キャスト接続時：画面非表示設定がONなら物理モニターを隠し、仮想ディスプレイのみにする。"""
        with self._lock:
            self._cancel_timer_locked()
            if not self._enabled or self._is_hidden or self._busy:
                return
            self._busy = True

        def _worker() -> None:
            try:
                # 仮想ディスプレイが導入済みだがOFFの場合は自動でONにして待機
                st = get_driver_status("display")
                if not st.installed:
                    self._notify("PC画面を隠すには、先に「仮想ディスプレイ」を導入してください。")
                    return
                if not st.enabled:
                    res = set_driver_enabled("display", True)
                    if not res.ok:
                        self._notify(f"仮想ディスプレイを有効化できませんでした: {res.message}")
                        return
                    # Windowsが仮想モニターを認識するまで少し待つ
                    time.sleep(1.2)

                # 切替前の物理モニター解像度と構成を保存（仮想ディスプレイが拡張されていた場合も除外し、
                # 切断時に必ず「PC 画面のみ（物理モニターのみ）」へ戻せるようにする）
                orig_w, orig_h, orig_hz = _get_primary_resolution()
                cur_paths, cur_modes = _query_display_config(QDC_ONLY_ACTIVE_PATHS)
                phys_only_paths = [p for p in cur_paths if not _is_virtual_display_path(p)]
                if phys_only_paths:
                    with self._lock:
                        self._saved_paths = phys_only_paths
                        self._saved_modes = cur_modes

                ok, msg = _switch_to_virtual_only()
                if ok:
                    with self._lock:
                        self._is_hidden = True
                    # 仮想ディスプレイが800x600等の極小解像度にならないよう元の解像度へ自動調整
                    time.sleep(0.35)
                    res_ok, applied_res = _ensure_primary_resolution(orig_w, orig_h, orig_hz)
                    # iPad 等で文字が見やすいよう仮想ディスプレイの DPI 拡大率を自動適用
                    time.sleep(0.15)
                    dpi_ok, applied_dpi = _set_virtual_display_dpi_scale(self._virtual_dpi_scale)
                    if res_ok and applied_res:
                        dpi_note = f" / 文字サイズ{applied_dpi}%" if dpi_ok else ""
                        msg = f"PC本体の画面を隠し、仮想ディスプレイ（{applied_res}{dpi_note}）へ切り替えました。"
                    elif dpi_ok:
                        msg = f"PC本体の画面を隠し、仮想ディスプレイ（文字サイズ{applied_dpi}%）へ切り替えました。"
                    # 仮想ディスプレイ側へ自動復帰済みの旨を同期
                    virtual_display_auto_manager.mark_manual_change()
                self._notify(msg)
            finally:
                with self._lock:
                    self._busy = False

        threading.Thread(target=_worker, daemon=True, name="DisplayHideOn").start()

    def on_all_clients_disconnected(self, delay_sec: float = 3.0) -> None:
        """全キャスト切断時：猶予後にPC本体の物理モニターを自動復元し、必要なら仮想ディスプレイもOFFにする。"""
        with self._lock:
            self._cancel_timer_locked()
            if not self._is_hidden:
                return
            timer = threading.Timer(delay_sec, self._execute_restore_async)
            timer.daemon = True
            self._restore_timer = timer
            timer.start()

    def _execute_restore_async(self) -> None:
        ok, msg = self.restore_screen_sync()
        if ok:
            self._notify(msg)
            # 注: restore_screen_sync() で物理モニターのみへ完全復元済みのため、
            # デバイス無効化（次回接続時にUACダイアログが出て画面キャプチャが止まる原因）は行わない。

    def restore_screen_sync(self) -> tuple[bool, str]:
        """PC本体の物理モニターを表示すると同時に、仮想ディスプレイを除外して「PC 画面のみ」へ復元する。"""
        with self._lock:
            self._cancel_timer_locked()
            if not self._is_hidden and not self._saved_paths:
                return False, "現在PC本体の画面は隠されていません。"
            # 念のため仮想ディスプレイのパスを確実に除外し、物理モニターのみにする
            saved_paths = [p for p in self._saved_paths if not _is_virtual_display_path(p)]
            saved_modes = list(self._saved_modes)
            self._is_hidden = False

        restored = False
        if saved_paths:
            restored = _apply_config(saved_paths, saved_modes)
        if not restored:
            restored = _restore_physical_fallback()

        if restored:
            return True, "PC本体の画面を表示し、「PC 画面のみ」に復元しました。"
        return False, "PC本体の画面復元に失敗しました（Win+P から戻せます）。"


display_privacy_manager = DisplayPrivacyManager()
