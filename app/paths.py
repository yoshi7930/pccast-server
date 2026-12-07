"""サービス（SYSTEM権限）と通常ユーザーGUI間で共有するデータディレクトリ管理モジュール。"""

from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path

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
