"""アプリ稼働中のPCスリープ抑止（画面消灯は許可）を管理するモジュール。

Windows API `SetThreadExecutionState` を使用し、
ES_CONTINUOUS | ES_SYSTEM_REQUIRED のみを設定することで:
- PC本体（CPU・ネットワーク）のスリープ／モダンスタンバイを抑止し、
  キャスト先端末からいつでも接続できる状態を維持する
- ES_DISPLAY_REQUIRED は付与しないため、PCのモニターはWindowsの設定どおり
  自動で消灯（省電力）できる
"""

from __future__ import annotations

import atexit
import ctypes
import json
import os
import sys
import threading
from pathlib import Path

# Windows SetThreadExecutionState フラグ
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_AWAYMODE_REQUIRED = 0x00000040


class PowerKeepAliveManager:
    """アプリ起動中のPCスリープ抑止と設定永続化を管理するクラス。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._enabled: bool = True  # 既定ON（常時接続待機のため）
        self._active: bool = False
        self._load_config()
        atexit.register(self.deactivate)

    def _config_path(self) -> Path:
        from app.paths import get_shared_data_dir

        return get_shared_data_dir() / "power_keepalive.json"

    def _load_config(self) -> None:
        try:
            p = self._config_path()
            if p.exists():
                data = json.loads(p.read_text(encoding="utf-8"))
                self._enabled = bool(data.get("prevent_sleep", True))
        except Exception:
            self._enabled = True

    def _save_config(self) -> None:
        try:
            self._config_path().write_text(
                json.dumps({"prevent_sleep": self._enabled}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def active(self) -> bool:
        return self._active

    def set_enabled(self, enabled: bool) -> bool:
        """設定を変更して永続化し、現在の電源状態へ即時反映する。"""
        with self._lock:
            self._enabled = bool(enabled)
        self._save_config()
        if self._enabled:
            return self.activate()
        self.deactivate()
        return True

    def activate(self) -> bool:
        """スリープ抑止を有効化する（設定がOFFなら何もしない）。"""
        with self._lock:
            if not self._enabled:
                return False
            if sys.platform != "win32":
                self._active = True
                return True
            try:
                res = ctypes.windll.kernel32.SetThreadExecutionState(
                    ES_CONTINUOUS | ES_SYSTEM_REQUIRED
                )
                self._active = bool(res)
                return self._active
            except Exception:
                self._active = False
                return False

    def deactivate(self) -> None:
        """スリープ抑止を解除し、Windowsの通常電源管理へ戻す。"""
        with self._lock:
            if not self._active and sys.platform != "win32":
                return
            if sys.platform == "win32":
                try:
                    ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
                except Exception:
                    pass
            self._active = False


power_keepalive_manager = PowerKeepAliveManager()
