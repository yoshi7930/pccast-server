"""Windows ログイン時の自動起動（HKCU Run レジストリ・UAC不要）管理モジュール。"""

from __future__ import annotations

import sys
from pathlib import Path

_RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
_VALUE_NAME = "PCCastServer"


def build_startup_command() -> str:
    """現在の実行形態（EXE または Python）に応じたトレイ最小化自動起動コマンドを返す。"""
    if getattr(sys, "frozen", False):
        exe_path = Path(sys.executable).resolve()
        return f'"{exe_path}" --tray'
    python_exe = Path(sys.executable).resolve()
    pythonw = python_exe.with_name("pythonw.exe")
    launcher = pythonw if pythonw.exists() else python_exe
    script = Path(__file__).resolve().parent.parent / "run.py"
    return f'"{launcher}" "{script}" --tray'


def is_startup_enabled() -> bool:
    """Windows スタートアップに PCCastServer が登録されているかを返す。"""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, _VALUE_NAME)
            return bool(str(val).strip())
    except FileNotFoundError:
        return False
    except Exception:
        return False


def set_startup_enabled(enabled: bool) -> tuple[bool, str]:
    """Windows 起動時の自動起動（トレイ最小化）を登録・解除する（UAC不要）。"""
    if sys.platform != "win32":
        return False, "Windows 環境でのみ利用できます。"
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                cmd = build_startup_command()
                winreg.SetValueEx(key, _VALUE_NAME, 0, winreg.REG_SZ, cmd)
                return True, "Windows 起動時の自動起動（トレイ常駐）を登録しました"
            try:
                winreg.DeleteValue(key, _VALUE_NAME)
            except FileNotFoundError:
                pass
            return True, "Windows 起動時の自動起動を解除しました"
    except Exception as exc:
        return False, f"自動起動の設定に失敗しました: {exc}"
