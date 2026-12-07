"""アプリ全体の設定・PIN認証および認証済み端末（SHA-256永続化・個別/一括解除）管理モジュール。"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.network import detect_network


def get_local_ips() -> list[str]:
    """物理LAN（Wi-Fi/有線LAN）を優先したローカルIPv4アドレス一覧を取得する。"""
    return detect_network().ips


def generate_pin(length: int = 6) -> str:
    """数字のみのランダムなPINコードを生成する。"""
    return "".join(str(secrets.randbelow(10)) for _ in range(length))


def _hash_token(token: str) -> str:
    """セッショントークンのSHA-256ハッシュ（16進文字列）を返す。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def parse_device_name(user_agent: str | None) -> str:
    """HTTP User-Agent から分かりやすい端末名（例: iPad (Safari)）を推定する。"""
    ua = (user_agent or "").strip()
    if not ua:
        return "不明な端末"
    low = ua.lower()

    # OS / デバイス判定
    if "ipad" in low:
        os_name = "iPad"
    elif "iphone" in low:
        os_name = "iPhone"
    elif "android" in low:
        os_name = "Android"
    elif "macintosh" in low or "mac os x" in low:
        # iPadOS のデスクトップモードは Macintosh + Safari を名乗ることが多い
        os_name = "Mac / iPad"
    elif "windows" in low:
        os_name = "Windows PC"
    elif "linux" in low:
        os_name = "Linux"
    else:
        os_name = "端末"

    # ブラウザ判定
    if "edg/" in low or "edgios" in low:
        browser = "Edge"
    elif "crios" in low or ("chrome" in low and "edg" not in low):
        browser = "Chrome"
    elif "fxios" in low or "firefox" in low:
        browser = "Firefox"
    elif "safari" in low:
        browser = "Safari"
    else:
        browser = "ブラウザ"

    return f"{os_name} ({browser})"


@dataclass
class TrustedDevice:
    """永続保存される認証済み端末レコード（生トークンは保持しない）。"""

    device_id: str
    token_hash: str
    device_name: str
    last_ip: str
    created_at: float
    last_used_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "token_hash": self.token_hash,
            "device_name": self.device_name,
            "last_ip": self.last_ip,
            "created_at": self.created_at,
            "last_used_at": self.last_used_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TrustedDevice | None:
        try:
            th = str(data.get("token_hash") or "").strip()
            if len(th) != 64:
                return None
            did = str(data.get("device_id") or th[:12]).strip()
            return cls(
                device_id=did,
                token_hash=th,
                device_name=str(data.get("device_name") or "不明な端末"),
                last_ip=str(data.get("last_ip") or ""),
                created_at=float(data.get("created_at") or time.time()),
                last_used_at=float(data.get("last_used_at") or time.time()),
            )
        except Exception:
            return None


@dataclass
class AppConfig:
    """サーバー設定と認証セッション（永続化・自動延長・即時解除対応）を保持するクラス。"""

    host: str = os.environ.get("CAST_HOST", "0.0.0.0")
    port: int = int(os.environ.get("CAST_PORT", "8765"))
    use_https: bool = os.environ.get("CAST_HTTPS", "1") != "0"
    pin: str = field(default_factory=lambda: os.environ.get("CAST_PIN") or generate_pin(6))
    # 認証済み端末（token_hash -> TrustedDevice）
    trusted_devices: dict[str, TrustedDevice] = field(default_factory=dict)
    # 1回限り招待トークン -> 有効期限（UNIX時刻）
    invite_tokens: dict[str, float] = field(default_factory=dict)
    # トークン無通信有効期限（秒）: 最終利用から30日間（利用ごとに自動延長）
    token_ttl: float = 30.0 * 86400.0
    # 失敗回数制限（簡易ブルートフォース対策）
    failed_attempts: dict[str, list[float]] = field(default_factory=dict)
    # 内部ロック・保存スロットリング・失効コールバック
    _lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False)
    _last_save_ts: float = field(default=0.0, init=False, repr=False)
    _revoke_callback: Callable[[set[str] | None], None] | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        self._load_trusted_devices()

    def _trusted_devices_path(self) -> Path:
        from app.paths import get_shared_data_dir

        return get_shared_data_dir() / "trusted_devices.json"

    def _load_trusted_devices(self) -> None:
        """永続保存済みの認証端末ハッシュ一覧を読み込む。"""
        with self._lock:
            p = self._trusted_devices_path()
            if not p.exists():
                return
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                items = raw.get("devices", []) if isinstance(raw, dict) else []
                now = time.time()
                loaded: dict[str, TrustedDevice] = {}
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    dev = TrustedDevice.from_dict(item)
                    if dev and (now - dev.last_used_at <= self.token_ttl):
                        loaded[dev.token_hash] = dev
                self.trusted_devices = loaded
            except Exception:
                self.trusted_devices = {}

    def _save_trusted_devices(self, force: bool = True) -> None:
        """認証済み端末ハッシュ一覧を安全に保存する（生トークンは保存しない）。"""
        now = time.time()
        if not force and (now - self._last_save_ts < 60.0):
            return
        try:
            payload = {
                "version": 1,
                "devices": [dev.to_dict() for dev in self.trusted_devices.values()],
            }
            p = self._trusted_devices_path()
            tmp = p.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(p)
            self._last_save_ts = now
        except Exception:
            pass

    def set_revoke_callback(self, cb: Callable[[set[str] | None], None] | None) -> None:
        """認証解除時に接続中WebSocketを即時切断するためのコールバックを登録する。"""
        self._revoke_callback = cb

    def _notify_revoked(self, revoked_hashes: set[str] | None) -> None:
        cb = self._revoke_callback
        if cb is not None:
            try:
                cb(revoked_hashes)
            except Exception:
                pass

    def get_token_hash(self, token: str | None) -> str | None:
        if not token:
            return None
        return _hash_token(token)

    def _register_new_token(self, client_ip: str = "", user_agent: str = "") -> str:
        """新しいセッショントークンを発行し、ハッシュのみを永続保存する。"""
        now = time.time()
        token = secrets.token_urlsafe(32)
        th = _hash_token(token)
        dev = TrustedDevice(
            device_id=th[:12],
            token_hash=th,
            device_name=parse_device_name(user_agent),
            last_ip=client_ip or "",
            created_at=now,
            last_used_at=now,
        )
        with self._lock:
            self.trusted_devices[th] = dev
            self._cleanup_expired_tokens(now)
            self._save_trusted_devices(force=True)
        return token

    def verify_pin(
        self,
        pin_input: str,
        client_ip: str,
        user_agent: str = "",
    ) -> tuple[bool, str | None, str | None]:
        """PINを検証し、成功時は永続化されるセッショントークンを発行する。"""
        now = time.time()
        with self._lock:
            # 直近60秒の失敗回数を確認（最大10回）
            attempts = [t for t in self.failed_attempts.get(client_ip, []) if now - t < 60.0]
            self.failed_attempts[client_ip] = attempts
            if len(attempts) >= 10:
                return False, None, "試行回数が多すぎます。1分ほど待ってから再試行してください。"

            if secrets.compare_digest(pin_input.strip(), self.pin):
                self.failed_attempts.pop(client_ip, None)
                token = self._register_new_token(client_ip=client_ip, user_agent=user_agent)
                return True, token, None

            attempts.append(now)
            self.failed_attempts[client_ip] = attempts
            return False, None, "PINコードが正しくありません。"

    def is_valid_token(self, token: str | None, client_ip: str | None = None) -> bool:
        """セッショントークンが有効か検証し、有効なら最終利用時刻を自動延長する。"""
        if not token:
            return False
        th = _hash_token(token)
        now = time.time()
        with self._lock:
            dev = self.trusted_devices.get(th)
            if dev is None:
                return False
            if now - dev.last_used_at > self.token_ttl:
                self.trusted_devices.pop(th, None)
                self._save_trusted_devices(force=True)
                return False
            # アクティブ利用により有効期限をスライディング自動延長
            dev.last_used_at = now
            if client_ip:
                dev.last_ip = client_ip
            self._save_trusted_devices(force=False)
            return True

    def list_trusted_devices(self) -> list[dict[str, Any]]:
        """GUI管理画面向けに認証済み端末一覧（最終利用が新しい順）を返す。"""
        now = time.time()
        with self._lock:
            self._cleanup_expired_tokens(now)
            devs = sorted(self.trusted_devices.values(), key=lambda d: d.last_used_at, reverse=True)
            return [d.to_dict() for d in devs]

    def trusted_device_count(self) -> int:
        with self._lock:
            self._cleanup_expired_tokens(time.time())
            return len(self.trusted_devices)

    def revoke_token(self, token: str | None) -> bool:
        """単一トークンを失効させ、永続ファイルから削除する。"""
        if not token:
            return False
        th = _hash_token(token)
        with self._lock:
            removed = self.trusted_devices.pop(th, None)
            if removed is not None:
                self._save_trusted_devices(force=True)
        if removed is not None:
            self._notify_revoked({th})
            return True
        return False

    def revoke_device_by_id(self, device_id: str) -> bool:
        """PC側GUIから指定した認証済み端末を個別解除する。"""
        target_hash: str | None = None
        with self._lock:
            for th, dev in list(self.trusted_devices.items()):
                if dev.device_id == device_id:
                    target_hash = th
                    self.trusted_devices.pop(th, None)
                    self._save_trusted_devices(force=True)
                    break
        if target_hash is not None:
            self._notify_revoked({target_hash})
            return True
        return False

    def revoke_all_devices(self) -> int:
        """すべての認証済み端末を一括解除し、接続中セッションも即時切断する。"""
        with self._lock:
            count = len(self.trusted_devices)
            self.trusted_devices.clear()
            self._save_trusted_devices(force=True)
        self._notify_revoked(None)
        return count

    def set_pin(self, new_pin: str, revoke_existing: bool = True) -> str:
        """PINを変更する（既定では既存の全認証済み端末もセキュリティのため即時解除）。"""
        cleaned = new_pin.strip()
        if cleaned:
            with self._lock:
                self.pin = cleaned
                self.failed_attempts.clear()
            if revoke_existing:
                self.revoke_all_devices()
        return self.pin

    def regenerate_pin(self, length: int = 6, revoke_existing: bool = True) -> str:
        """新しいランダムPINを生成する。"""
        return self.set_pin(generate_pin(length), revoke_existing=revoke_existing)

    def create_invite_token(self, ttl_seconds: float = 300.0) -> tuple[str, float]:
        """1回限り有効な招待トークンを発行し、(token, expires_at) を返す。"""
        now = time.time()
        with self._lock:
            self._cleanup_expired_invites(now)
            invite = secrets.token_urlsafe(18)
            expires_at = now + ttl_seconds
            self.invite_tokens[invite] = expires_at
            return invite, expires_at

    def consume_invite_token(
        self,
        invite: str,
        client_ip: str = "",
        user_agent: str = "",
    ) -> tuple[bool, str | None, str | None]:
        """1回限り招待トークンを検証・消費し、永続セッショントークンを発行する。"""
        now = time.time()
        with self._lock:
            self._cleanup_expired_invites(now)
            key = invite.strip()
            expires_at = self.invite_tokens.pop(key, None)
            if expires_at is None or expires_at < now:
                return False, None, "この1回限りURLは使用済みか有効期限切れです。新しいURLを発行するかPINを入力してください。"
        token = self._register_new_token(client_ip=client_ip, user_agent=user_agent)
        return True, token, None

    def is_invite_active(self, invite: str | None) -> bool:
        """招待トークンがまだ未使用かつ有効期限内かを返す。"""
        if not invite:
            return False
        now = time.time()
        with self._lock:
            self._cleanup_expired_invites(now)
            return invite in self.invite_tokens

    def _cleanup_expired_invites(self, now: float) -> None:
        expired = [inv for inv, exp in self.invite_tokens.items() if exp < now]
        for inv in expired:
            self.invite_tokens.pop(inv, None)

    def _cleanup_expired_tokens(self, now: float) -> None:
        expired = [th for th, dev in self.trusted_devices.items() if now - dev.last_used_at > self.token_ttl]
        if expired:
            for th in expired:
                self.trusted_devices.pop(th, None)
            self._save_trusted_devices(force=True)


config = AppConfig()
