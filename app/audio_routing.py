"""キャスト中のPC本体音声遮断（Windows 既定再生デバイスの自動最適化＆ロール別安全復元）モジュール。"""

from __future__ import annotations

import atexit
import ctypes
from ctypes import POINTER, WINFUNCTYPE, c_float, c_int, c_long, c_ubyte, c_uint, c_ulong, c_ushort, c_void_p, c_wchar_p
from dataclasses import dataclass
import json
import os
from pathlib import Path
import threading
from typing import Any, Callable

import soundcard as sc

# Windows Core Audio EDataFlow / ERole 定数
EDATAFLOW_RENDER = 0
EROLE_CONSOLE = 0
EROLE_MULTIMEDIA = 1
EROLE_COMMUNICATIONS = 2
ALL_EROLES: tuple[int, ...] = (EROLE_CONSOLE, EROLE_MULTIMEDIA, EROLE_COMMUNICATIONS)

# COM 定数
CLSCTX_ALL = 0x17
COINIT_APARTMENTTHREADED = 0x2
S_OK = 0
S_FALSE = 1

# Windows Vista / 7 / 10 / 11 共通の PolicyConfig / Core Audio COM CLSID / IID
_CLSID_POLICY_CONFIG_CLIENT = "{870AF99C-171D-4F9E-AF0D-E63DF40C2BC9}"
_CLSID_MM_DEVICE_ENUMERATOR = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
_IID_MM_DEVICE_ENUMERATOR = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
_IID_AUDIO_ENDPOINT_VOLUME = "{5CDF2C82-841E-4546-9722-0CF74078229A}"
# (IID文字列, SetDefaultEndpoint の vtable インデックス)
_POLICY_CONFIG_IFACES: tuple[tuple[str, int], ...] = (
    ("{F8679F50-850A-41CF-9C72-430F290290C8}", 13),  # IPolicyConfig (Win7〜11)
    ("{568B9108-44BF-40B4-9006-86AFE5B5A620}", 12),  # IPolicyConfigVista (フォールバック)
)

# 仮想オーディオ再生デバイスの自動検出用キーワード（小文字部分一致）
_VIRTUAL_KEYWORDS: tuple[str, ...] = (
    "virtual audio driver by mtt",
    "virtual audio",
    "cable input",
    "cable in ",
    "vb-audio",
    "virtual cable",
    "steam streaming",
    "voicemeeter",
    "virtual speaker",
    "vbcable",
    "null audio",
    "dummy",
)

# 普段使いの物理スピーカー優先判定用キーワード
_PHYSICAL_PREFERRED_KEYWORDS: tuple[str, ...] = (
    "スピーカー",
    "speaker",
    "headphone",
    "ヘッドホン",
    "headset",
    "ヘッドセット",
    "realtek",
    "usb audio",
)

# VB-Cable 公式ダウンロードページ
VB_CABLE_DOWNLOAD_URL = "https://vb-audio.com/Cable/"


class _GUID(ctypes.Structure):
    """Windows GUID 構造体（comtypes 非依存で COM スレッドモード競合を回避）。"""

    _fields_ = [
        ("Data1", c_ulong),
        ("Data2", c_ushort),
        ("Data3", c_ushort),
        ("Data4", c_ubyte * 8),
    ]


def _guid_from_string(guid_str: str) -> _GUID:
    guid = _GUID()
    hr = ctypes.windll.ole32.CLSIDFromString(c_wchar_p(guid_str), ctypes.byref(guid))
    if hr != 0:
        raise OSError(f"CLSIDFromString failed: {hr:#x}")
    return guid


def _com_release(ptr: c_void_p) -> None:
    if ptr.value:
        try:
            vtbl = ctypes.cast(ptr, POINTER(POINTER(c_void_p))).contents
            WINFUNCTYPE(c_ulong, c_void_p)(vtbl[2])(ptr)
        except Exception:
            pass


@dataclass(frozen=True)
class AudioOutputDevice:
    """Windows の音声出力デバイス情報。"""

    id: str
    name: str
    is_default: bool
    is_virtual: bool

    @property
    def display_text(self) -> str:
        prefix = "[仮想] " if self.is_virtual else ""
        suffix = " (現在の既定)" if self.is_default else ""
        return f"{prefix}{self.name}{suffix}"


def _app_data_dir() -> Path:
    from app.paths import get_shared_data_dir

    return get_shared_data_dir()


def _is_virtual_device_name(name: str) -> bool:
    low = name.lower()
    return any(kw in low for kw in _VIRTUAL_KEYWORDS)


def _virtual_device_priority(name: str) -> int:
    """
    仮想オーディオデバイスの優先度スコアを返す（数値が小さいほど最優先）。
    標準 2ch の 'CABLE Input (VB-Audio Virtual Cable)' を 16ch 版より最優先する。
    """
    low = name.lower()
    if not _is_virtual_device_name(low):
        return 999
    # 16ch / 多チャンネル版は標準 2ch より優先度を下げる
    if "16ch" in low or "multichannel" in low or "cable in " in low:
        return 50
    if "cable input" in low:
        return 0
    if "vb-audio" in low or "virtual cable" in low or "vbcable" in low:
        return 10
    if "voicemeeter" in low:
        return 20
    if "steam streaming" in low:
        return 30
    return 40


def _physical_device_priority(dev: AudioOutputDevice) -> tuple[int, int, str]:
    """普段使いの物理スピーカー復帰先候補の優先度キーを返す。"""
    low = dev.name.lower()
    kw_rank = 0 if any(kw in low for kw in _PHYSICAL_PREFERRED_KEYWORDS) else 1
    return (0 if dev.is_default else 1, kw_rank, low)


def list_playback_devices() -> list[AudioOutputDevice]:
    """利用可能な Windows 再生デバイス一覧を取得する（最適な仮想デバイスを先頭に並べる）。"""
    devices: list[AudioOutputDevice] = []
    try:
        default_spk = sc.default_speaker()
        default_id = str(default_spk.id) if default_spk else ""
        for spk in sc.all_speakers():
            dev_id = str(spk.id)
            name = str(spk.name)
            devices.append(
                AudioOutputDevice(
                    id=dev_id,
                    name=name,
                    is_default=(dev_id == default_id),
                    is_virtual=_is_virtual_device_name(name),
                )
            )
    except Exception:
        pass
    # 最適な仮想デバイス（標準2ch CABLE Input 最優先）を先頭に並べる
    devices.sort(
        key=lambda d: (
            0 if d.is_virtual else 1,
            _virtual_device_priority(d.name),
            1 if d.is_default else 0,
            d.name.lower(),
        )
    )
    return devices


def pick_best_virtual_device(devices: list[AudioOutputDevice] | None = None) -> AudioOutputDevice | None:
    """利用可能な仮想オーディオ再生デバイスの中から最適な 1 台（標準2ch CABLE Input 優先）を返す。"""
    devs = devices if devices is not None else list_playback_devices()
    virtuals = [d for d in devs if d.is_virtual]
    if not virtuals:
        return None
    virtuals.sort(key=lambda d: (_virtual_device_priority(d.name), d.name.lower()))
    return virtuals[0]


def pick_best_physical_device(
    devices: list[AudioOutputDevice] | None = None,
    preferred_id: str | None = None,
) -> AudioOutputDevice | None:
    """物理スピーカーの中から最適な復帰先を返す（直前の物理スピーカーIDを最優先）。"""
    devs = devices if devices is not None else list_playback_devices()
    physicals = [d for d in devs if not d.is_virtual]
    if not physicals:
        return None
    if preferred_id:
        matched = next((d for d in physicals if d.id == preferred_id), None)
        if matched is not None:
            return matched
    physicals.sort(key=_physical_device_priority)
    return physicals[0]


def get_default_playback_device() -> AudioOutputDevice | None:
    """現在の Windows 既定再生デバイスを取得する。"""
    try:
        spk = sc.default_speaker()
        if spk is None:
            return None
        name = str(spk.name)
        return AudioOutputDevice(
            id=str(spk.id),
            name=name,
            is_default=True,
            is_virtual=_is_virtual_device_name(name),
        )
    except Exception:
        return None


def get_default_playback_device_ids_by_role() -> dict[int, str]:
    """
    Windows の 3 ロール（Console / Multimedia / Communications）それぞれの
    現在の既定再生デバイス ID を純粋 ctypes COM 実装で個別取得する。
    """
    result: dict[int, str] = {}
    ole32 = ctypes.windll.ole32
    ole32.CoTaskMemFree.argtypes = [c_void_p]
    ole32.CoTaskMemFree.restype = None

    co_initialized = False
    try:
        hr = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
        if hr in (S_OK, S_FALSE):
            co_initialized = True
    except Exception:
        pass

    enum_ptr = c_void_p()
    try:
        clsid = _guid_from_string(_CLSID_MM_DEVICE_ENUMERATOR)
        iid_enum = _guid_from_string(_IID_MM_DEVICE_ENUMERATOR)
        hr = ole32.CoCreateInstance(
            ctypes.byref(clsid), None, c_uint(CLSCTX_ALL), ctypes.byref(iid_enum), ctypes.byref(enum_ptr)
        )
        if hr != 0 or not enum_ptr.value:
            return result

        # IMMDeviceEnumerator::GetDefaultAudioEndpoint (vtable index 4)
        enum_vtbl = ctypes.cast(enum_ptr, POINTER(POINTER(c_void_p))).contents
        get_default_fn = WINFUNCTYPE(c_long, c_void_p, c_int, c_int, POINTER(c_void_p))(enum_vtbl[4])

        for role in ALL_EROLES:
            dev_ptr = c_void_p()
            try:
                if get_default_fn(enum_ptr, EDATAFLOW_RENDER, role, ctypes.byref(dev_ptr)) != 0 or not dev_ptr.value:
                    continue
                # IMMDevice::GetId (vtable index 5)
                dev_vtbl = ctypes.cast(dev_ptr, POINTER(POINTER(c_void_p))).contents
                get_id_fn = WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(dev_vtbl[5])
                id_ptr = c_void_p()
                if get_id_fn(dev_ptr, ctypes.byref(id_ptr)) == 0 and id_ptr.value:
                    try:
                        dev_id = ctypes.wstring_at(id_ptr.value)
                        if dev_id:
                            result[role] = dev_id
                    finally:
                        ole32.CoTaskMemFree(id_ptr)
            finally:
                _com_release(dev_ptr)
    except Exception:
        pass
    finally:
        _com_release(enum_ptr)
        if co_initialized:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass
    return result


def _apply_role_endpoints(role_to_device_id: dict[int, str]) -> bool:
    """ロール別マップに従って Windows の既定再生デバイスを切り替える（純粋 ctypes COM 実装）。"""
    valid_items = [(role, dev_id) for role, dev_id in role_to_device_id.items() if dev_id]
    if not valid_items:
        return False

    ole32 = ctypes.windll.ole32
    co_initialized = False
    try:
        hr = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
        if hr in (S_OK, S_FALSE):
            co_initialized = True
        # RPC_E_CHANGED_MODE の場合は既に別スレッドモードで初期化済みのためそのまま続行
    except Exception:
        pass

    obj_ptr = c_void_p()
    vtable_index = -1
    try:
        clsid = _guid_from_string(_CLSID_POLICY_CONFIG_CLIENT)
        for iid_str, idx in _POLICY_CONFIG_IFACES:
            iid = _guid_from_string(iid_str)
            ptr = c_void_p()
            hr = ole32.CoCreateInstance(
                ctypes.byref(clsid),
                None,
                c_uint(CLSCTX_ALL),
                ctypes.byref(iid),
                ctypes.byref(ptr),
            )
            if hr == 0 and ptr.value:
                obj_ptr = ptr
                vtable_index = idx
                break

        if not obj_ptr.value or vtable_index < 0:
            return False

        # COM オブジェクトの先頭ポインタから vtable 配列を取得して SetDefaultEndpoint を直接呼び出す
        vtable_ptr = ctypes.cast(obj_ptr, POINTER(POINTER(c_void_p))).contents
        set_default_fn = WINFUNCTYPE(c_long, c_void_p, c_wchar_p, c_int)(vtable_ptr[vtable_index])

        any_ok = False
        for role, dev_id in valid_items:
            hr = set_default_fn(obj_ptr, dev_id, int(role))
            if hr == 0:
                any_ok = True
        return any_ok
    except Exception:
        return False
    finally:
        _com_release(obj_ptr)
        if co_initialized:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass


def set_default_playback_device(device_id: str) -> bool:
    """Windows の既定再生デバイス（全 3 ロール）を指定エンドポイント ID へ切り替える。"""
    if not device_id:
        return False
    return _apply_role_endpoints({role: device_id for role in ALL_EROLES})


def restore_playback_devices_by_role(role_to_device_id: dict[int, str]) -> bool:
    """Windows の各ロールの既定再生デバイスをロール別マップ通りに復元する。"""
    return _apply_role_endpoints(role_to_device_id)


def _ensure_virtual_endpoint_unmuted(device_id: str) -> None:
    """
    仮想オーディオデバイスが誤ってミュートまたは音量0になっていた場合に自動復帰する。
    ※物理スピーカーには絶対に呼ばない（仮想デバイス専用）。
    """
    if not device_id:
        return
    ole32 = ctypes.windll.ole32
    co_initialized = False
    try:
        hr = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
        if hr in (S_OK, S_FALSE):
            co_initialized = True
    except Exception:
        pass

    enum_ptr = c_void_p()
    dev_ptr = c_void_p()
    vol_ptr = c_void_p()
    try:
        clsid = _guid_from_string(_CLSID_MM_DEVICE_ENUMERATOR)
        iid_enum = _guid_from_string(_IID_MM_DEVICE_ENUMERATOR)
        hr = ole32.CoCreateInstance(
            ctypes.byref(clsid), None, c_uint(CLSCTX_ALL), ctypes.byref(iid_enum), ctypes.byref(enum_ptr)
        )
        if hr != 0 or not enum_ptr.value:
            return

        # IMMDeviceEnumerator::GetDevice (vtable index 5)
        enum_vtbl = ctypes.cast(enum_ptr, POINTER(POINTER(c_void_p))).contents
        get_device_fn = WINFUNCTYPE(c_long, c_void_p, c_wchar_p, POINTER(c_void_p))(enum_vtbl[5])
        if get_device_fn(enum_ptr, device_id, ctypes.byref(dev_ptr)) != 0 or not dev_ptr.value:
            return

        # IMMDevice::Activate (vtable index 3)
        iid_vol = _guid_from_string(_IID_AUDIO_ENDPOINT_VOLUME)
        dev_vtbl = ctypes.cast(dev_ptr, POINTER(POINTER(c_void_p))).contents
        activate_fn = WINFUNCTYPE(
            c_long, c_void_p, POINTER(_GUID), c_uint, c_void_p, POINTER(c_void_p)
        )(dev_vtbl[3])
        if activate_fn(dev_ptr, ctypes.byref(iid_vol), c_uint(CLSCTX_ALL), None, ctypes.byref(vol_ptr)) != 0 or not vol_ptr.value:
            return

        # IAudioEndpointVolume: GetMasterVolumeLevelScalar(9), SetMasterVolumeLevelScalar(7), SetMute(14), GetMute(15)
        vol_vtbl = ctypes.cast(vol_ptr, POINTER(POINTER(c_void_p))).contents
        get_mute_fn = WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(vol_vtbl[15])
        set_mute_fn = WINFUNCTYPE(c_long, c_void_p, c_int, c_void_p)(vol_vtbl[14])
        get_vol_fn = WINFUNCTYPE(c_long, c_void_p, POINTER(c_float))(vol_vtbl[9])
        set_vol_fn = WINFUNCTYPE(c_long, c_void_p, c_float, c_void_p)(vol_vtbl[7])

        muted = c_int(0)
        if get_mute_fn(vol_ptr, ctypes.byref(muted)) == 0 and muted.value != 0:
            set_mute_fn(vol_ptr, 0, None)

        level = c_float(1.0)
        if get_vol_fn(vol_ptr, ctypes.byref(level)) == 0 and level.value < 0.05:
            set_vol_fn(vol_ptr, c_float(1.0), None)
    except Exception:
        pass
    finally:
        _com_release(vol_ptr)
        _com_release(dev_ptr)
        _com_release(enum_ptr)
        if co_initialized:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass


class AudioIsolationManager:
    """
    キャスト中のPC本体音声遮断（既定再生デバイスの自動最適化＆ロール別安全復元）を管理するクラス。
    - チェックボックス ON 時に仮想ドライバ有無を自動判別し、導入済みなら最適デバイスへ自動設定
    - キャスト接続開始時に 3 ロールの元デバイスを個別記憶したうえで仮想デバイスへ自動切替
    - 全クライアント切断・チェックOFF・サーバー停止・アプリ終了時に元のスピーカー設定へ完全自動復元
    - 異常終了時も次回起動時に復元できるようロール別復元情報をディスクへ永続化
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._enabled: bool = False
        self._target_device_id: str | None = None
        self._target_device_name: str | None = None
        self._isolated: bool = False
        self._original_device_id: str | None = None
        self._original_device_name: str | None = None
        self._original_role_ids: dict[int, str] = {}
        self._last_physical_device_id: str | None = None
        self._last_physical_device_name: str | None = None
        self._on_route_changed: Callable[[str | None], None] | None = None
        self._restore_file = _app_data_dir() / "audio_restore.json"
        self._settings_file = _app_data_dir() / "audio_settings.json"

        self._load_settings()
        atexit.register(self.release_isolation)

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def is_isolated(self) -> bool:
        with self._lock:
            return self._isolated

    @property
    def target_device_id(self) -> str | None:
        with self._lock:
            return self._target_device_id

    @property
    def target_device_name(self) -> str | None:
        with self._lock:
            return self._target_device_name

    @property
    def original_device_name(self) -> str | None:
        with self._lock:
            return self._original_device_name

    def set_route_changed_callback(self, callback: Callable[[str | None], None] | None) -> None:
        """デバイス切替・復元時に音声キャプチャへ通知するコールバックを登録する。"""
        with self._lock:
            self._on_route_changed = callback

    def configure(self, enabled: bool, target_device_id: str | None, target_device_name: str | None = None) -> None:
        """音声遮断機能の有効/無効と切替先デバイスを更新して保存する。"""
        with self._lock:
            self._enabled = bool(enabled)
            self._target_device_id = target_device_id or None
            self._target_device_name = target_device_name or None
        self._save_settings()

    def remember_physical_default(self, devices: list[AudioOutputDevice] | None = None) -> None:
        """現在の既定再生デバイスが物理スピーカーであれば、復帰先候補として記憶する。"""
        devs = devices if devices is not None else list_playback_devices()
        default_phys = next((d for d in devs if d.is_default and not d.is_virtual), None)
        if default_phys is None:
            return
        changed = False
        with self._lock:
            if self._last_physical_device_id != default_phys.id:
                self._last_physical_device_id = default_phys.id
                self._last_physical_device_name = default_phys.name
                changed = True
        if changed:
            self._save_settings()

    def optimize_audio_setup(self, is_casting: bool = False) -> dict[str, Any]:
        """
        チェックボックス ON 時の完全自動最適化を実行する。
        - 仮想ドライバ未導入: has_driver=False を返す（UI側で確認ダイアログ→ダウンロードページ表示）
        - 仮想ドライバ導入済み:
          1. 最適な仮想デバイス（標準2ch CABLE Input 最優先）を自動選択・保存
          2. 仮想デバイスのミュート解除＆音量確保
          3. キャスト中なら即座にPC音声遮断を実行
          4. キャスト未接続で既定が仮想デバイスのままなら、普段使いの物理スピーカーへ自動復帰
        """
        devices = list_playback_devices()
        self.remember_physical_default(devices)

        best_virtual = pick_best_virtual_device(devices)
        if best_virtual is None:
            return {
                "has_driver": False,
                "devices": devices,
                "selected_device": None,
                "restored_physical": None,
                "isolated_now": False,
                "message": "仮想オーディオドライバ（VB-Cable）がインストールされていません",
            }

        # 最適仮想デバイスを自動設定＆無音防止（ミュート解除・音量確保）
        self.configure(enabled=True, target_device_id=best_virtual.id, target_device_name=best_virtual.name)
        _ensure_virtual_endpoint_unmuted(best_virtual.id)

        if is_casting:
            ok, msg = self.engage_isolation()
            return {
                "has_driver": True,
                "devices": list_playback_devices(),
                "selected_device": best_virtual,
                "restored_physical": None,
                "isolated_now": ok,
                "message": msg,
            }

        # キャスト未接続なのに Windows の既定が仮想デバイスのまま（VB-Cable 導入直後など）なら物理スピーカーへ自動復帰
        restored_phys_name: str | None = None
        current_default = get_default_playback_device()
        if current_default and current_default.is_virtual:
            with self._lock:
                pref_id = self._last_physical_device_id
            phys = pick_best_physical_device(devices, preferred_id=pref_id)
            if phys is not None and set_default_playback_device(phys.id):
                restored_phys_name = phys.name
                with self._lock:
                    self._last_physical_device_id = phys.id
                    self._last_physical_device_name = phys.name
                self._save_settings()
                devices = list_playback_devices()

        if restored_phys_name:
            msg = (
                f"スピーカー設定を自動調整しました（通常時: {restored_phys_name} / "
                f"キャスト中: {best_virtual.name} へ自動切替・切断後に自動復元）"
            )
        else:
            msg = f"音声設定を最適化しました（キャスト中: {best_virtual.name} へ自動切替・切断後に元のスピーカーへ自動復元）"

        return {
            "has_driver": True,
            "devices": devices,
            "selected_device": best_virtual,
            "restored_physical": restored_phys_name,
            "isolated_now": False,
            "message": msg,
        }

    def recover_from_crash(self) -> str | None:
        """
        前回アプリが異常終了して切替状態が残っていた場合、元のスピーカー設定（全ロール）へ自動復元する。
        復元した場合は復元先デバイス名を返す。
        """
        if not self._restore_file.exists():
            return None
        try:
            data = json.loads(self._restore_file.read_text(encoding="utf-8"))
            orig_id = data.get("original_device_id")
            orig_name = data.get("original_device_name") or "元のスピーカー"
            raw_roles = data.get("original_role_ids") or {}
            devices = {d.id: d for d in list_playback_devices()}

            # ロール別復元マップがあれば優先して個別復元
            role_map: dict[int, str] = {}
            if isinstance(raw_roles, dict):
                for k, v in raw_roles.items():
                    try:
                        role_int = int(k)
                    except (TypeError, ValueError):
                        continue
                    if isinstance(v, str) and v in devices:
                        role_map[role_int] = v

            if role_map:
                restore_playback_devices_by_role(role_map)
                self._delete_restore_file()
                return orig_name

            if orig_id and orig_id in devices:
                set_default_playback_device(orig_id)
                self._delete_restore_file()
                return orig_name
        except Exception:
            pass
        self._delete_restore_file()
        return None

    def engage_isolation(self) -> tuple[bool, str]:
        """
        PC本体の音声遮断を開始する（3ロールの元スピーカーを個別記憶し、既定デバイスを切替先へ変更）。
        戻り値: (切り替えたか, 状態メッセージ)
        """
        callback: Callable[[str | None], None] | None = None
        target_name: str | None = None

        with self._lock:
            if not self._enabled:
                return False, "音声遮断は無効です"
            if self._isolated:
                return True, f"遮断中 ({self._target_device_name or '仮想デバイス'})"
            target_id = self._target_device_id
            target_name = self._target_device_name
            last_phys_id = self._last_physical_device_id
            last_phys_name = self._last_physical_device_name
            callback = self._on_route_changed

        # 切替先デバイスが現在も存在するか確認（未指定または消失時は最適仮想デバイスを自動再選択）
        devices = list_playback_devices()
        target_dev = next((d for d in devices if d.id == target_id), None) if target_id else None
        if target_dev is None:
            target_dev = pick_best_virtual_device(devices)
            if target_dev is None:
                return False, "切替先の仮想オーディオデバイスが見つかりません"
            self.configure(enabled=True, target_device_id=target_dev.id, target_device_name=target_dev.name)

        # 切替前の 3 ロールの元デバイス ID を個別に取得
        current_default = get_default_playback_device()
        role_ids = get_default_playback_device_ids_by_role()
        dev_by_id = {d.id: d for d in devices}

        # 現在の既定が物理スピーカーなら直前の物理スピーカーとして記憶
        if current_default and not current_default.is_virtual:
            self.remember_physical_default(devices)
            last_phys_id = current_default.id
            last_phys_name = current_default.name

        # 復元先の決定：もし切替前から仮想デバイスが既定になっていた場合は、物理スピーカーを復元先として補完
        fallback_phys = pick_best_physical_device(devices, preferred_id=last_phys_id)
        if current_default and not current_default.is_virtual:
            orig_id: str | None = current_default.id
            orig_name: str | None = current_default.name
        elif fallback_phys is not None:
            orig_id = fallback_phys.id
            orig_name = fallback_phys.name
        else:
            orig_id = current_default.id if current_default else last_phys_id
            orig_name = current_default.name if current_default else last_phys_name

        # 各ロールの復元先を整備（ロール取得に失敗した箇所や仮想のままのロールは orig_id で補完）
        restore_role_ids: dict[int, str] = {}
        for role in ALL_EROLES:
            rid = role_ids.get(role)
            if rid and rid != target_dev.id and (rid in dev_by_id) and not dev_by_id[rid].is_virtual:
                restore_role_ids[role] = rid
            elif orig_id:
                restore_role_ids[role] = orig_id

        # 復元用に元のロール別デバイス情報をディスクに永続化してから切替
        if orig_id or restore_role_ids:
            self._write_restore_file(orig_id or "", orig_name or "", restore_role_ids)

        if current_default and current_default.id == target_dev.id:
            # 既に切替先が既定になっている場合も、切断時に物理スピーカーへ戻せるよう遮断状態を記録
            if target_dev.is_virtual:
                _ensure_virtual_endpoint_unmuted(target_dev.id)
            with self._lock:
                self._isolated = True
                self._original_device_id = orig_id
                self._original_device_name = orig_name
                self._original_role_ids = dict(restore_role_ids)
                self._target_device_name = target_dev.name
            if callback:
                callback(target_dev.name)
            return True, f"PC本体の音声を遮断中（切替先: {target_dev.name}）"

        ok = set_default_playback_device(target_dev.id)
        if not ok:
            self._delete_restore_file()
            return False, "Windows の既定再生デバイスの切替に失敗しました"

        # 仮想デバイスの場合のみ、ミュート・音量0による無音を自動防止
        if target_dev.is_virtual:
            _ensure_virtual_endpoint_unmuted(target_dev.id)

        with self._lock:
            self._isolated = True
            self._original_device_id = orig_id
            self._original_device_name = orig_name
            self._original_role_ids = dict(restore_role_ids)
            self._target_device_name = target_dev.name

        if callback:
            callback(target_dev.name)

        return True, f"PC本体の音声を遮断しました（切替先: {target_dev.name}）"

    def release_isolation(self) -> tuple[bool, str]:
        """
        PC本体の音声遮断を解除し、記憶した 3 ロールそれぞれの元のスピーカー設定へ完全復元する。
        戻り値: (復元したか, 状態メッセージ)
        """
        with self._lock:
            if not self._isolated:
                return False, "遮断は実行されていません"
            orig_id = self._original_device_id
            orig_name = self._original_device_name or "元のスピーカー"
            orig_role_ids = dict(self._original_role_ids)
            last_phys_id = self._last_physical_device_id
            callback = self._on_route_changed
            self._isolated = False
            self._original_device_id = None
            self._original_device_name = None
            self._original_role_ids = {}

        devices = list_playback_devices()
        dev_by_id = {d.id: d for d in devices}

        # 存在するデバイスのみロール別マップへ採用し、消失していたらフォールバック
        valid_role_map: dict[int, str] = {}
        fallback_dev = (
            dev_by_id.get(orig_id)
            if (orig_id and orig_id in dev_by_id)
            else pick_best_physical_device(devices, preferred_id=last_phys_id)
        )
        for role in ALL_EROLES:
            rid = orig_role_ids.get(role)
            if rid and rid in dev_by_id:
                valid_role_map[role] = rid
            elif fallback_dev is not None:
                valid_role_map[role] = fallback_dev.id

        restored = False
        if valid_role_map:
            restored = restore_playback_devices_by_role(valid_role_map)
        elif orig_id:
            restored = set_default_playback_device(orig_id)

        self._delete_restore_file()

        if callback:
            callback(None)

        if restored:
            return True, f"元のスピーカー設定へ自動復元しました（{orig_name}）"
        return False, "元のスピーカーへの復元に失敗しました（手動で切り替えてください）"

    def _write_restore_file(
        self,
        device_id: str,
        device_name: str,
        role_ids: dict[int, str] | None = None,
    ) -> None:
        try:
            payload: dict[str, Any] = {
                "original_device_id": device_id,
                "original_device_name": device_name,
            }
            if role_ids:
                payload["original_role_ids"] = {str(k): v for k, v in role_ids.items() if v}
            self._restore_file.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _delete_restore_file(self) -> None:
        try:
            if self._restore_file.exists():
                self._restore_file.unlink()
        except Exception:
            pass

    def _load_settings(self) -> None:
        try:
            if self._settings_file.exists():
                data = json.loads(self._settings_file.read_text(encoding="utf-8"))
                self._enabled = bool(data.get("enabled", False))
                self._target_device_id = data.get("target_device_id") or None
                self._target_device_name = data.get("target_device_name") or None
                self._last_physical_device_id = data.get("last_physical_device_id") or None
                self._last_physical_device_name = data.get("last_physical_device_name") or None
        except Exception:
            pass

    def _save_settings(self) -> None:
        try:
            with self._lock:
                payload = {
                    "enabled": self._enabled,
                    "target_device_id": self._target_device_id,
                    "target_device_name": self._target_device_name,
                    "last_physical_device_id": self._last_physical_device_id,
                    "last_physical_device_name": self._last_physical_device_name,
                }
            self._settings_file.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass


audio_isolation_manager = AudioIsolationManager()
