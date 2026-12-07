"""同梱の署名済み仮想ドライバ（バーチャルディスプレイ／バーチャルスピーカー）管理モジュール。

- Virtual Display Driver (VirtualDrivers/Virtual-Display-Driver, MIT License, SignPath署名済み)
- Virtual Audio Driver   (VirtualDrivers/Virtual-Audio-Driver, MIT License, SignPath署名済み)

Windows標準API (setupapi.dll / newdev.dll / cfgmgr32.dll / shell32.dll) のみを使用し、
外部ツール(devcon等)なしでワンクリック導入・ON/OFF切替・アンインストールを実現する。
"""

from __future__ import annotations

import ctypes
from ctypes import POINTER, Structure, byref, c_size_t, c_ubyte, c_uint16, c_uint32, c_void_p, c_wchar_p, sizeof
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from typing import Callable
import uuid


# リソースパス（PyInstaller展開先またはプロジェクトルート）
BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
DRIVERS_DIR = BASE_DIR / "drivers"

# Win32 / SetupAPI 定数
INVALID_HANDLE_VALUE = c_void_p(-1).value
DIGCF_ALLCLASSES = 0x00000004
DIGCF_PRESENT = 0x00000002
DICD_GENERATE_ID = 0x00000001
SPDRP_HARDWAREID = 0x00000001
DIF_REMOVE = 0x00000005
DIF_PROPERTYCHANGE = 0x00000012
DIF_REGISTERDEVICE = 0x00000019
DICS_ENABLE = 0x00000001
DICS_DISABLE = 0x00000002
DICS_FLAG_GLOBAL = 0x00000001
INSTALLFLAG_FORCE = 0x00000001
ERROR_INSUFFICIENT_BUFFER = 122
ERROR_NO_MORE_ITEMS = 259
ERROR_CANCELLED = 1223

# CfgMgr32 ステータス定数
DN_STARTED = 0x00000008
DN_HAS_PROBLEM = 0x00000400
CM_PROB_DISABLED = 22

# ShellExecuteEx 定数
SEE_MASK_NOCLOSEPROCESS = 0x00000040
SW_HIDE = 0
INFINITE = 0xFFFFFFFF


class _GUID(Structure):
    _fields_ = [
        ("Data1", c_uint32),
        ("Data2", c_uint16),
        ("Data3", c_uint16),
        ("Data4", c_ubyte * 8),
    ]


class _SP_DEVINFO_DATA(Structure):
    _fields_ = [
        ("cbSize", c_uint32),
        ("ClassGuid", _GUID),
        ("DevInst", c_uint32),
        ("Reserved", c_size_t),
    ]


class _SP_CLASSINSTALL_HEADER(Structure):
    _fields_ = [
        ("cbSize", c_uint32),
        ("InstallFunction", c_uint32),
    ]


class _SP_PROPCHANGE_PARAMS(Structure):
    _fields_ = [
        ("ClassInstallHeader", _SP_CLASSINSTALL_HEADER),
        ("StateChange", c_uint32),
        ("Scope", c_uint32),
        ("HwProfile", c_uint32),
    ]


class _SHELLEXECUTEINFOW(Structure):
    _fields_ = [
        ("cbSize", c_uint32),
        ("fMask", c_uint32),
        ("hwnd", c_void_p),
        ("lpVerb", c_wchar_p),
        ("lpFile", c_wchar_p),
        ("lpParameters", c_wchar_p),
        ("lpDirectory", c_wchar_p),
        ("nShow", ctypes.c_int),
        ("hInstApp", c_void_p),
        ("lpIDList", c_void_p),
        ("lpClass", c_wchar_p),
        ("hkeyClass", c_void_p),
        ("dwHotKey", c_uint32),
        ("hIconOrMonitor", c_void_p),
        ("hProcess", c_void_p),
    ]


@dataclass(frozen=True)
class DriverSpec:
    """同梱ドライバの定義情報。"""

    key: str               # "display" | "audio"
    label: str             # 表示名
    folder: str            # drivers/<folder>
    inf_name: str          # INFファイル名
    hardware_id: str       # Root列挙ハードウェアID
    match_ids: tuple[str, ...]  # デバイス検出用ハードウェアID（小文字比較）


DRIVER_SPECS: dict[str, DriverSpec] = {
    "display": DriverSpec(
        key="display",
        label="バーチャルディスプレイ",
        folder="virtual_display",
        inf_name="MttVDD.inf",
        hardware_id=r"Root\MttVDD",
        match_ids=(r"root\mttvdd", "mttvdd"),
    ),
    "audio": DriverSpec(
        key="audio",
        label="バーチャルスピーカー",
        folder="virtual_audio",
        inf_name="VirtualAudioDriver.inf",
        hardware_id=r"ROOT\VirtualAudioDriver",
        match_ids=(r"root\virtualaudiodriver", "virtualaudiodriver"),
    ),
}


@dataclass
class DriverStatus:
    """ドライバの導入・稼働ステータス。"""

    key: str
    label: str
    bundled: bool          # 同梱ファイルが存在するか
    installed: bool        # デバイスノードが存在するか
    enabled: bool          # 有効状態（無効化されていないか）
    problem_code: int = 0  # エラーコード（0なら正常）
    device_count: int = 0

    @property
    def summary_text(self) -> str:
        if not self.bundled:
            return "同梱ファイル不足"
        if not self.installed:
            return "未導入"
        if not self.enabled:
            return "導入済み（OFF）"
        if self.problem_code != 0:
            return f"要確認 (コード {self.problem_code})"
        return "導入済み（ON）"


@dataclass
class DriverActionResult:
    """ドライバ操作の実行結果。"""

    ok: bool
    message: str
    reboot_required: bool = False
    cancelled: bool = False
    problem_code: int = 0


def _load_win_apis():
    """Win32 API の引数・戻り値型を安全に設定して返す。"""
    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    newdev = ctypes.WinDLL("newdev", use_last_error=True)
    cfgmgr32 = ctypes.WinDLL("cfgmgr32", use_last_error=True)

    setupapi.SetupDiGetINFClassW.argtypes = [
        c_wchar_p,
        POINTER(_GUID),
        ctypes.c_wchar_p,
        c_uint32,
        POINTER(c_uint32),
    ]
    setupapi.SetupDiGetINFClassW.restype = ctypes.c_int

    setupapi.SetupDiCreateDeviceInfoList.argtypes = [POINTER(_GUID), c_void_p]
    setupapi.SetupDiCreateDeviceInfoList.restype = c_void_p

    setupapi.SetupDiCreateDeviceInfoW.argtypes = [
        c_void_p,
        c_wchar_p,
        POINTER(_GUID),
        c_wchar_p,
        c_void_p,
        c_uint32,
        POINTER(_SP_DEVINFO_DATA),
    ]
    setupapi.SetupDiCreateDeviceInfoW.restype = ctypes.c_int

    setupapi.SetupDiSetDeviceRegistryPropertyW.argtypes = [
        c_void_p,
        POINTER(_SP_DEVINFO_DATA),
        c_uint32,
        c_void_p,
        c_uint32,
    ]
    setupapi.SetupDiSetDeviceRegistryPropertyW.restype = ctypes.c_int

    setupapi.SetupDiCallClassInstaller.argtypes = [c_uint32, c_void_p, POINTER(_SP_DEVINFO_DATA)]
    setupapi.SetupDiCallClassInstaller.restype = ctypes.c_int

    setupapi.SetupDiGetClassDevsW.argtypes = [POINTER(_GUID), c_wchar_p, c_void_p, c_uint32]
    setupapi.SetupDiGetClassDevsW.restype = c_void_p

    setupapi.SetupDiEnumDeviceInfo.argtypes = [c_void_p, c_uint32, POINTER(_SP_DEVINFO_DATA)]
    setupapi.SetupDiEnumDeviceInfo.restype = ctypes.c_int

    setupapi.SetupDiGetDeviceRegistryPropertyW.argtypes = [
        c_void_p,
        POINTER(_SP_DEVINFO_DATA),
        c_uint32,
        POINTER(c_uint32),
        c_void_p,
        c_uint32,
        POINTER(c_uint32),
    ]
    setupapi.SetupDiGetDeviceRegistryPropertyW.restype = ctypes.c_int

    setupapi.SetupDiSetClassInstallParamsW.argtypes = [
        c_void_p,
        POINTER(_SP_DEVINFO_DATA),
        POINTER(_SP_CLASSINSTALL_HEADER),
        c_uint32,
    ]
    setupapi.SetupDiSetClassInstallParamsW.restype = ctypes.c_int

    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [c_void_p]
    setupapi.SetupDiDestroyDeviceInfoList.restype = ctypes.c_int

    newdev.UpdateDriverForPlugAndPlayDevicesW.argtypes = [
        c_void_p,
        c_wchar_p,
        c_wchar_p,
        c_uint32,
        POINTER(ctypes.c_int),
    ]
    newdev.UpdateDriverForPlugAndPlayDevicesW.restype = ctypes.c_int

    cfgmgr32.CM_Get_DevNode_Status.argtypes = [
        POINTER(c_uint32),
        POINTER(c_uint32),
        c_uint32,
        c_uint32,
    ]
    cfgmgr32.CM_Get_DevNode_Status.restype = c_uint32

    return setupapi, newdev, cfgmgr32


def is_admin() -> bool:
    """現在のプロセスが管理者権限で実行されているか判定する。"""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def get_driver_dir(key: str) -> Path:
    spec = DRIVER_SPECS[key]
    return DRIVERS_DIR / spec.folder


def get_driver_inf_path(key: str) -> Path:
    spec = DRIVER_SPECS[key]
    return get_driver_dir(key) / spec.inf_name


def _get_hardware_ids(setupapi, dev_info, dev_data: _SP_DEVINFO_DATA) -> list[str]:
    """指定デバイスノードの Hardware ID 一覧を小文字で取得する。"""
    req_size = c_uint32(0)
    reg_type = c_uint32(0)
    setupapi.SetupDiGetDeviceRegistryPropertyW(
        dev_info, byref(dev_data), SPDRP_HARDWAREID, byref(reg_type), None, 0, byref(req_size)
    )
    if req_size.value == 0:
        return []
    buf = ctypes.create_string_buffer(req_size.value)
    ok = setupapi.SetupDiGetDeviceRegistryPropertyW(
        dev_info, byref(dev_data), SPDRP_HARDWAREID, byref(reg_type), buf, req_size.value, byref(req_size)
    )
    if not ok:
        return []
    raw_text = buf.raw.decode("utf-16le", errors="ignore")
    return [s.strip().lower() for s in raw_text.split("\x00") if s.strip()]


def _iter_matching_devices(setupapi, spec: DriverSpec):
    """対象 Hardware ID に一致するデバイスを列挙する（dev_info, dev_data）。"""
    dev_info = setupapi.SetupDiGetClassDevsW(None, None, None, DIGCF_ALLCLASSES)
    if not dev_info or dev_info == INVALID_HANDLE_VALUE:
        return
    try:
        idx = 0
        while True:
            dev_data = _SP_DEVINFO_DATA()
            dev_data.cbSize = sizeof(_SP_DEVINFO_DATA)
            if not setupapi.SetupDiEnumDeviceInfo(dev_info, idx, byref(dev_data)):
                break
            idx += 1
            hwids = _get_hardware_ids(setupapi, dev_info, dev_data)
            if any(h in spec.match_ids for h in hwids):
                yield dev_info, dev_data
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(dev_info)


def get_driver_status(key: str) -> DriverStatus:
    """対象ドライバの導入・稼働状態を高速に取得する（管理者権限不要）。"""
    spec = DRIVER_SPECS[key]
    inf_path = get_driver_inf_path(key)
    bundled = inf_path.exists()

    if sys.platform != "win32":
        return DriverStatus(key=key, label=spec.label, bundled=bundled, installed=False, enabled=False)

    try:
        setupapi, _newdev, cfgmgr32 = _load_win_apis()
    except Exception:
        return DriverStatus(key=key, label=spec.label, bundled=bundled, installed=False, enabled=False)

    device_count = 0
    any_enabled = False
    problem_code = 0

    for _dev_info, dev_data in _iter_matching_devices(setupapi, spec):
        device_count += 1
        status_flags = c_uint32(0)
        prob = c_uint32(0)
        cr = cfgmgr32.CM_Get_DevNode_Status(byref(status_flags), byref(prob), dev_data.DevInst, 0)
        if cr == 0:
            is_disabled = bool(status_flags.value & DN_HAS_PROBLEM) and prob.value == CM_PROB_DISABLED
            if not is_disabled:
                any_enabled = True
                if bool(status_flags.value & DN_HAS_PROBLEM) and prob.value != 0:
                    problem_code = int(prob.value)
        else:
            any_enabled = True

    return DriverStatus(
        key=key,
        label=spec.label,
        bundled=bundled,
        installed=device_count > 0,
        enabled=any_enabled,
        problem_code=problem_code,
        device_count=device_count,
    )


def get_all_driver_statuses() -> dict[str, DriverStatus]:
    return {k: get_driver_status(k) for k in ("display", "audio")}


def _stage_driver_to_ascii_path(key: str) -> Path:
    """
    日本語パス・OneDriveパス・PyInstaller一時フォルダ削除による失敗を防ぐため、
    ドライバ一式を ASCII のみの固定ローカル領域 (C:\\ProgramData\\PCCastServer\\drivers\\...) へコピーする。
    """
    spec = DRIVER_SPECS[key]
    src_dir = get_driver_dir(key)
    prog_data = Path(os.environ.get("ProgramData", r"C:\ProgramData"))
    dst_dir = prog_data / "PCCastServer" / "drivers" / spec.folder
    dst_dir.mkdir(parents=True, exist_ok=True)
    for item in src_dir.iterdir():
        if item.is_file():
            shutil.copy2(item, dst_dir / item.name)
    return dst_dir / spec.inf_name


def _ensure_vdd_settings_file() -> None:
    """Virtual Display Driver 用の設定XMLを C:\\VirtualDisplayDriver に配置・最適化する。"""
    src = get_driver_dir("display") / "vdd_settings.xml"
    if not src.exists():
        return
    dst_dir = Path(r"C:\VirtualDisplayDriver")
    dst = dst_dir / "vdd_settings.xml"
    try:
        dst_dir.mkdir(parents=True, exist_ok=True)
        should_copy = not dst.exists()
        if not should_copy:
            # 既定の古い設定（先頭が800x600@30Hz）の場合は1920x1080@60Hz優先版へ自動更新
            try:
                cur_text = dst.read_text(encoding="utf-8", errors="ignore")
                if "<width>800</width>" in cur_text and "<height>600</height>" in cur_text:
                    should_copy = True
            except Exception:
                pass
        if should_copy:
            shutil.copy2(src, dst)
    except Exception:
        pass


def _verify_installed_driver(key: str, spec: DriverSpec, reboot_required: bool) -> DriverActionResult:
    """インストール直後の実デバイス稼働状態（Code 52等の署名ブロック含む）を検証する。"""
    import time

    time.sleep(0.6)
    st = get_driver_status(key)
    if not st.installed:
        return DriverActionResult(
            ok=False,
            message=f"{spec.label}の登録が確認できませんでした。PC再起動後に再度お試しください。",
            reboot_required=reboot_required,
        )
    if st.problem_code == 52:
        if key == "audio":
            return DriverActionResult(
                ok=False,
                message=(
                    f"{spec.label}は導入されましたが、Windowsのカーネル署名制限（コード 52 / セキュアブート）により"
                    "読み込みがブロックされました。\n"
                    "この環境でテストモードを使わずに音声遮断を行う場合は、Microsoft WHQL 署名済みの「VB-Cable（無料）」をご利用ください。"
                ),
                reboot_required=reboot_required,
                problem_code=52,
            )
        return DriverActionResult(
            ok=False,
            message=f"{spec.label}のデジタル署名検証に失敗しました（コード 52）。",
            reboot_required=reboot_required,
            problem_code=52,
        )
    if st.problem_code != 0:
        return DriverActionResult(
            ok=False,
            message=f"{spec.label}は導入されましたが、デバイスエラー（コード {st.problem_code}）が発生しています。",
            reboot_required=reboot_required,
            problem_code=st.problem_code,
        )
    return DriverActionResult(
        ok=True,
        message=f"{spec.label}を導入し、正常稼働を確認しました。",
        reboot_required=reboot_required,
        problem_code=0,
    )


def _set_device_enabled_direct(key: str, enable: bool) -> DriverActionResult:
    """管理者権限下で対象デバイスの有効化／無効化を実行する。"""
    if key == "display" and enable:
        _ensure_vdd_settings_file()
    spec = DRIVER_SPECS[key]
    setupapi, _newdev, _cfgmgr32 = _load_win_apis()
    changed = 0
    last_err = 0

    for dev_info, dev_data in _iter_matching_devices(setupapi, spec):
        params = _SP_PROPCHANGE_PARAMS()
        params.ClassInstallHeader.cbSize = sizeof(_SP_CLASSINSTALL_HEADER)
        params.ClassInstallHeader.InstallFunction = DIF_PROPERTYCHANGE
        params.StateChange = DICS_ENABLE if enable else DICS_DISABLE
        params.Scope = DICS_FLAG_GLOBAL
        params.HwProfile = 0

        ok = setupapi.SetupDiSetClassInstallParamsW(
            dev_info, byref(dev_data), byref(params.ClassInstallHeader), sizeof(_SP_PROPCHANGE_PARAMS)
        )
        if ok:
            ok = setupapi.SetupDiCallClassInstaller(DIF_PROPERTYCHANGE, dev_info, byref(dev_data))
        if ok:
            changed += 1
        else:
            last_err = ctypes.get_last_error()

    if changed == 0:
        if last_err:
            return DriverActionResult(
                ok=False,
                message=f"{spec.label}の切替に失敗しました（Win32エラー: {last_err}）。",
            )
        return DriverActionResult(ok=False, message=f"{spec.label}がまだ導入されていません。")

    state_word = "有効（ON）" if enable else "無効（OFF）"
    return DriverActionResult(ok=True, message=f"{spec.label}を{state_word}にしました。")


def _install_driver_direct(key: str) -> DriverActionResult:
    """管理者権限下で同梱の署名済みドライバをインストールする。"""
    spec = DRIVER_SPECS[key]
    inf_path = get_driver_inf_path(key)
    if not inf_path.exists():
        return DriverActionResult(ok=False, message=f"{spec.label}の同梱ファイルが見つかりません: {inf_path}")

    # Virtual Audio Driver の公式署名 INF は Windows 11 (Build 22000+) 専用
    if key == "audio" and sys.platform == "win32":
        try:
            win_build = sys.getwindowsversion().build
            if win_build < 22000:
                return DriverActionResult(
                    ok=False,
                    message=(
                        f"同梱の{spec.label}は Windows 11（Build 22000以降）専用です（現在: Build {win_build}）。\n"
                        "Windows 10 環境では Microsoft WHQL 署名済みの「VB-Cable（無料）」をご利用ください。"
                    ),
                    problem_code=52,
                )
        except Exception:
            pass

    if key == "display":
        _ensure_vdd_settings_file()

    # 日本語パス・OneDrive・PyInstaller一時領域を回避するため、ASCII固定パスへステージング
    try:
        staged_inf = _stage_driver_to_ascii_path(key)
    except Exception:
        staged_inf = inf_path

    setupapi, newdev, _cfgmgr32 = _load_win_apis()
    inf_str = str(staged_inf.resolve())

    # 既存デバイスがある場合は有効化＆ドライバ更新のみ実行して重複作成を防ぐ
    current = get_driver_status(key)
    if current.installed:
        if not current.enabled:
            _set_device_enabled_direct(key, True)
        reboot = ctypes.c_int(0)
        ok = newdev.UpdateDriverForPlugAndPlayDevicesW(
            None, spec.hardware_id, inf_str, INSTALLFLAG_FORCE, byref(reboot)
        )
        if ok:
            return _verify_installed_driver(key, spec, bool(reboot.value))
        after = get_driver_status(key)
        if after.installed and after.enabled and after.problem_code == 0:
            return DriverActionResult(ok=True, message=f"{spec.label}は既に正常に稼働しています。")

    # 1. INFからクラスGUIDとクラス名を取得
    class_guid = _GUID()
    class_name_buf = ctypes.create_unicode_buffer(64)
    req_size = c_uint32(0)
    if not setupapi.SetupDiGetINFClassW(inf_str, byref(class_guid), class_name_buf, 64, byref(req_size)):
        err = ctypes.get_last_error()
        return DriverActionResult(ok=False, message=f"{spec.label}のINF読み込みに失敗しました（エラー: {err}）。")

    # 2. Root列挙デバイスノードを作成
    dev_info = setupapi.SetupDiCreateDeviceInfoList(byref(class_guid), None)
    if not dev_info or dev_info == INVALID_HANDLE_VALUE:
        err = ctypes.get_last_error()
        return DriverActionResult(ok=False, message=f"デバイスリストの作成に失敗しました（エラー: {err}）。")

    created_node = False
    dev_data = _SP_DEVINFO_DATA()
    dev_data.cbSize = sizeof(_SP_DEVINFO_DATA)
    try:
        if not setupapi.SetupDiCreateDeviceInfoW(
            dev_info,
            class_name_buf.value,
            byref(class_guid),
            None,
            None,
            DICD_GENERATE_ID,
            byref(dev_data),
        ):
            err = ctypes.get_last_error()
            return DriverActionResult(ok=False, message=f"仮想デバイスの作成に失敗しました（エラー: {err}）。")

        # REG_MULTI_SZ 形式でハードウェアIDを書き込む（終端NULL 2つ）
        hwid_bytes = (spec.hardware_id + "\x00\x00").encode("utf-16le")
        if not setupapi.SetupDiSetDeviceRegistryPropertyW(
            dev_info, byref(dev_data), SPDRP_HARDWAREID, hwid_bytes, len(hwid_bytes)
        ):
            err = ctypes.get_last_error()
            return DriverActionResult(ok=False, message=f"ハードウェアIDの設定に失敗しました（エラー: {err}）。")

        if not setupapi.SetupDiCallClassInstaller(DIF_REGISTERDEVICE, dev_info, byref(dev_data)):
            err = ctypes.get_last_error()
            return DriverActionResult(ok=False, message=f"仮想デバイスの登録に失敗しました（エラー: {err}）。")
        created_node = True

        # 3. 署名済みINFを適用してドライバを導入
        reboot = ctypes.c_int(0)
        ok = newdev.UpdateDriverForPlugAndPlayDevicesW(
            None, spec.hardware_id, inf_str, INSTALLFLAG_FORCE, byref(reboot)
        )
        if not ok:
            err = ctypes.get_last_error()
            # 失敗時は作成直後のノードを掃除
            setupapi.SetupDiCallClassInstaller(DIF_REMOVE, dev_info, byref(dev_data))
            return DriverActionResult(
                ok=False,
                message=f"{spec.label}のドライバ適用に失敗しました（Win32エラー: {err}）。",
            )

        # 4. 導入直後の実稼働ステータス（Code 52 等の署名ブロック有無）を検証
        return _verify_installed_driver(key, spec, bool(reboot.value))
    except Exception as exc:
        if created_node:
            try:
                setupapi.SetupDiCallClassInstaller(DIF_REMOVE, dev_info, byref(dev_data))
            except Exception:
                pass
        return DriverActionResult(ok=False, message=f"{spec.label}の導入中にエラーが発生しました: {exc}")
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(dev_info)


def _delete_driver_store_packages(inf_filename: str) -> None:
    """pnputil を用いてドライバストアから対象 INF パッケージを削除する。"""
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            ["pnputil", "/enum-drivers"],
            capture_output=True,
            timeout=15,
            creationflags=creation_flags,
        )
        raw = proc.stdout or b""
        text = raw.decode("utf-8", errors="ignore")
        if inf_filename.lower() not in text.lower():
            text = raw.decode("cp932", errors="ignore")
    except Exception:
        return

    target_lower = inf_filename.lower()
    # ブロック単位（空行区切り）で Published Name (oemXX.inf) と Original Name を紐付ける
    blocks = re.split(r"\r?\n\s*\r?\n", text)
    for block in blocks:
        if target_lower not in block.lower():
            continue
        m = re.search(r"\b(oem\d+\.inf)\b", block, flags=re.IGNORECASE)
        if not m:
            continue
        oem_name = m.group(1)
        try:
            subprocess.run(
                ["pnputil", "/delete-driver", oem_name, "/uninstall", "/force"],
                capture_output=True,
                timeout=20,
                creationflags=creation_flags,
            )
        except Exception:
            pass


def _uninstall_driver_direct(key: str) -> DriverActionResult:
    """管理者権限下で対象ドライバのデバイスノードとドライバパッケージを削除する。"""
    spec = DRIVER_SPECS[key]
    setupapi, _newdev, _cfgmgr32 = _load_win_apis()
    removed = 0
    for dev_info, dev_data in _iter_matching_devices(setupapi, spec):
        if setupapi.SetupDiCallClassInstaller(DIF_REMOVE, dev_info, byref(dev_data)):
            removed += 1

    _delete_driver_store_packages(spec.inf_name)
    if removed > 0:
        return DriverActionResult(ok=True, message=f"{spec.label}を削除しました。")
    return DriverActionResult(ok=True, message=f"{spec.label}は既に未導入の状態です。")


def _execute_direct(action: str, target: str) -> DriverActionResult:
    """管理者権限下でドライバ操作（install / uninstall / enable / disable）を実行する。"""
    keys = ["display", "audio"] if target == "all" else [target]
    messages: list[str] = []
    all_ok = True
    reboot_required = False
    problem_code = 0

    for key in keys:
        if key not in DRIVER_SPECS:
            all_ok = False
            messages.append(f"不明なドライバ指定です: {key}")
            continue
        if action == "install":
            res = _install_driver_direct(key)
        elif action == "uninstall":
            res = _uninstall_driver_direct(key)
        elif action == "enable":
            res = _set_device_enabled_direct(key, True)
        elif action == "disable":
            res = _set_device_enabled_direct(key, False)
        else:
            res = DriverActionResult(ok=False, message=f"不明な操作です: {action}")
        messages.append(res.message)
        if not res.ok:
            all_ok = False
        if res.reboot_required:
            reboot_required = True
        if res.problem_code != 0 and problem_code == 0:
            problem_code = res.problem_code

    return DriverActionResult(
        ok=all_ok,
        message="\n".join(messages),
        reboot_required=reboot_required,
        problem_code=problem_code,
    )


def _run_elevated_action(action: str, target: str) -> DriverActionResult:
    """必要に応じて UAC 昇格を行い、ドライバ操作を安全に実行する。"""
    if is_admin():
        return _execute_direct(action, target)

    result_path = Path(tempfile.gettempdir()) / f"pccast_drv_{uuid.uuid4().hex}.json"
    is_frozen = getattr(sys, "frozen", False)
    if is_frozen:
        exe_path = sys.executable
        args_list = ["--driver-action", action, "--driver", target, "--result-file", str(result_path)]
    else:
        exe_path = sys.executable
        run_py = Path(__file__).resolve().parent.parent / "run.py"
        args_list = [str(run_py), "--driver-action", action, "--driver", target, "--result-file", str(result_path)]

    params = subprocess.list2cmdline(args_list)

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [POINTER(_SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = ctypes.c_int

    sei = _SHELLEXECUTEINFOW()
    sei.cbSize = sizeof(_SHELLEXECUTEINFOW)
    sei.fMask = SEE_MASK_NOCLOSEPROCESS
    sei.hwnd = None
    sei.lpVerb = "runas"
    sei.lpFile = exe_path
    sei.lpParameters = params
    sei.lpDirectory = str(Path(exe_path).parent)
    sei.nShow = SW_HIDE

    if not shell32.ShellExecuteExW(byref(sei)):
        err = ctypes.get_last_error()
        if err == ERROR_CANCELLED:
            return DriverActionResult(ok=False, message="管理者権限の許可がキャンセルされました。", cancelled=True)
        return DriverActionResult(ok=False, message=f"管理者権限での起動に失敗しました（エラー: {err}）。")

    try:
        if sei.hProcess:
            kernel32.WaitForSingleObject(sei.hProcess, 120_000)
            kernel32.CloseHandle(sei.hProcess)
    except Exception:
        pass

    if not result_path.exists():
        return DriverActionResult(ok=False, message="ドライバ操作の結果を取得できませんでした。")

    try:
        data = json.loads(result_path.read_text(encoding="utf-8"))
        return DriverActionResult(
            ok=bool(data.get("ok", False)),
            message=str(data.get("message", "")),
            reboot_required=bool(data.get("reboot_required", False)),
            problem_code=int(data.get("problem_code", 0)),
        )
    except Exception as exc:
        return DriverActionResult(ok=False, message=f"結果ファイルの読み込みに失敗しました: {exc}")
    finally:
        try:
            result_path.unlink(missing_ok=True)
        except Exception:
            pass


def install_driver(target: str) -> DriverActionResult:
    """ドライバを導入する（target: 'display' | 'audio' | 'all'）。"""
    return _run_elevated_action("install", target)


def uninstall_driver(target: str) -> DriverActionResult:
    """ドライバを削除する（target: 'display' | 'audio' | 'all'）。"""
    return _run_elevated_action("uninstall", target)


def set_driver_enabled(target: str, enabled: bool) -> DriverActionResult:
    """ドライバを有効化／無効化する（target: 'display' | 'audio'）。"""
    return _run_elevated_action("enable" if enabled else "disable", target)


def run_elevated_cli(argv: list[str]) -> int:
    """run.py から --driver-action 経由で呼ばれる管理者実行エントリーポイント。"""
    action = ""
    target = "all"
    result_file = ""

    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--driver-action" and i + 1 < len(argv):
            action = argv[i + 1]
            i += 2
        elif tok == "--driver" and i + 1 < len(argv):
            target = argv[i + 1]
            i += 2
        elif tok == "--result-file" and i + 1 < len(argv):
            result_file = argv[i + 1]
            i += 2
        else:
            i += 1

    res = _execute_direct(action, target)
    if result_file:
        try:
            Path(result_file).write_text(
                json.dumps(
                    {
                        "ok": res.ok,
                        "message": res.message,
                        "reboot_required": res.reboot_required,
                        "problem_code": res.problem_code,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except Exception:
            pass
    return 0 if res.ok else 1


class VirtualDisplayAutoManager:
    """キャスト切断時の仮想ディスプレイ自動OFF（および再接続時の自動復帰）を管理するクラス。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._auto_off_on_disconnect: bool = True
        self._auto_disabled_by_app: bool = False
        self._off_timer: threading.Timer | None = None
        self._busy: bool = False
        self._status_callback: Callable[[str], None] | None = None
        self._load_config()

    def _config_path(self) -> Path:
        from app.paths import get_shared_data_dir

        return get_shared_data_dir() / "virtual_display_auto.json"

    def _load_config(self) -> None:
        try:
            p = self._config_path()
            if p.exists():
                data = json.loads(p.read_text(encoding="utf-8"))
                self._auto_off_on_disconnect = bool(data.get("auto_off_on_disconnect", True))
        except Exception:
            self._auto_off_on_disconnect = True

    def _save_config(self) -> None:
        try:
            self._config_path().write_text(
                json.dumps({"auto_off_on_disconnect": self._auto_off_on_disconnect}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    @property
    def auto_off_on_disconnect(self) -> bool:
        return self._auto_off_on_disconnect

    def set_auto_off_on_disconnect(self, enabled: bool) -> None:
        with self._lock:
            self._auto_off_on_disconnect = bool(enabled)
            if not self._auto_off_on_disconnect:
                self._cancel_timer_locked()
        self._save_config()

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
        if self._off_timer is not None:
            try:
                self._off_timer.cancel()
            except Exception:
                pass
            self._off_timer = None

    def mark_manual_change(self) -> None:
        """ユーザーが手動で仮想ディスプレイを操作したときに自動状態をリセットする。"""
        with self._lock:
            self._cancel_timer_locked()
            self._auto_disabled_by_app = False

    def on_client_connected(self) -> None:
        """キャスト接続時：保留中の自動OFFをキャンセルし、前回自動OFF済みなら自動でONに戻す。"""
        should_reenable = False
        with self._lock:
            self._cancel_timer_locked()
            if self._auto_off_on_disconnect and self._auto_disabled_by_app and not self._busy:
                self._busy = True
                should_reenable = True

        if not should_reenable:
            return

        def _worker() -> None:
            try:
                st = get_driver_status("display")
                if st.installed and not st.enabled:
                    res = set_driver_enabled("display", True)
                    if res.ok:
                        with self._lock:
                            self._auto_disabled_by_app = False
                        self._notify("キャスト接続に伴い仮想ディスプレイを自動でONに戻しました。")
            finally:
                with self._lock:
                    self._busy = False

        threading.Thread(target=_worker, daemon=True, name="VddAutoOn").start()

    def on_all_clients_disconnected(self, delay_sec: float = 3.0) -> None:
        """全キャスト切断時：一瞬の再接続を避けるため数秒待機してから仮想ディスプレイを自動OFFする。"""
        with self._lock:
            self._cancel_timer_locked()
            if not self._auto_off_on_disconnect:
                return
            timer = threading.Timer(delay_sec, self._execute_auto_off)
            timer.daemon = True
            self._off_timer = timer
            timer.start()

    def _execute_auto_off(self) -> None:
        with self._lock:
            self._off_timer = None
            if not self._auto_off_on_disconnect or self._busy:
                return
            self._busy = True

        try:
            st = get_driver_status("display")
            if not st.installed or not st.enabled:
                return
            res = set_driver_enabled("display", False)
            if res.ok:
                with self._lock:
                    self._auto_disabled_by_app = True
                self._notify("キャスト終了に伴い仮想ディスプレイを自動でOFFにしました。")
            else:
                self._notify(f"仮想ディスプレイの自動OFFをスキップしました: {res.message}")
        finally:
            with self._lock:
                self._busy = False

    def cancel_pending(self) -> None:
        with self._lock:
            self._cancel_timer_locked()


virtual_display_auto_manager = VirtualDisplayAutoManager()
