"""VPNによるLAN遮断を迂回するための Cloudflare Quick Tunnel 管理モジュール。"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Callable

CLOUDFLARED_URL_WIN64 = (
    "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
)
_TRYCLOUDFLARE_RE = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")


def _bin_dir() -> Path:
    from app.paths import get_shared_data_dir

    d = get_shared_data_dir() / "bin"
    d.mkdir(parents=True, exist_ok=True)
    return d


def find_cloudflared_binary() -> Path | None:
    """利用可能な cloudflared 実行ファイルを探す。"""
    # 1. PATH 上
    found = shutil.which("cloudflared")
    if found:
        return Path(found)

    # 2. アプリ専用ローカルディレクトリ
    local_bin = _bin_dir() / "cloudflared.exe"
    if local_bin.exists() and local_bin.stat().st_size > 1_000_000:
        return local_bin

    # 3. 実行ファイルと同階層
    app_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    bundled = app_dir / "cloudflared.exe"
    if bundled.exists() and bundled.stat().st_size > 1_000_000:
        return bundled

    return None


def ensure_cloudflared_binary(
    on_status: Callable[[str], None] | None = None,
) -> Path:
    """cloudflared.exe が無ければ公式リリースから自動ダウンロードしてパスを返す。"""
    existing = find_cloudflared_binary()
    if existing is not None:
        return existing

    target = _bin_dir() / "cloudflared.exe"
    tmp_target = _bin_dir() / "cloudflared.exe.part"

    if on_status:
        on_status("VPN迂回ツール (cloudflared) を初回ダウンロード中...")

    req = urllib.request.Request(
        CLOUDFLARED_URL_WIN64,
        headers={"User-Agent": "PCCastServer/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp, open(tmp_target, "wb") as f:
            total = int(resp.headers.get("Content-Length") or 0)
            downloaded = 0
            last_report = 0.0
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                downloaded += len(chunk)
                now = time.monotonic()
                if on_status and total > 0 and (now - last_report > 0.3):
                    pct = int(downloaded * 100 / total)
                    on_status(f"VPN迂回ツールをダウンロード中... ({pct}%)")
                    last_report = now

        if tmp_target.stat().st_size < 1_000_000:
            raise RuntimeError("ダウンロードしたファイルが破損しています。")
        tmp_target.replace(target)
        return target
    except Exception:
        if tmp_target.exists():
            try:
                tmp_target.unlink()
            except OSError:
                pass
        raise


class CloudflareTunnelManager:
    """
    Cloudflare Quick Tunnel (trycloudflare.com) のライフサイクルを管理するクラス。
    VPN利用時でも TCP 443 (http2) 経由で確実に外部公開HTTPS URLを発行できる。
    """

    def __init__(self) -> None:
        self._proc: subprocess.Popen[str] | None = None
        self._reader_thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.public_url: str | None = None
        self.last_error: str | None = None
        self._stopping = False

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def start(
        self,
        port: int,
        use_https: bool,
        on_status: Callable[[str], None] | None = None,
        timeout: float = 35.0,
    ) -> str:
        """
        トンネルを起動し、発行された https://xxxx.trycloudflare.com URL を返す。
        ブロッキング処理のためバックグラウンドスレッドから呼び出すこと。
        """
        self.stop()
        self._stopping = False
        self.last_error = None
        self.public_url = None

        exe = ensure_cloudflared_binary(on_status=on_status)

        if on_status:
            on_status("VPN迂回トンネルを確立しています...")

        origin = f"{'https' if use_https else 'http'}://127.0.0.1:{port}"
        cmd = [
            str(exe),
            "tunnel",
            "--no-autoupdate",
            "--protocol",
            "http2",
            "--url",
            origin,
        ]
        if use_https:
            cmd.append("--no-tls-verify")

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
        )
        with self._lock:
            self._proc = proc

        url_ready = threading.Event()
        recent_logs: list[str] = []

        def _read_output() -> None:
            assert proc.stdout is not None
            try:
                for line in proc.stdout:
                    text = line.strip()
                    if text:
                        recent_logs.append(text)
                        if len(recent_logs) > 20:
                            recent_logs.pop(0)
                    match = _TRYCLOUDFLARE_RE.search(line)
                    if match and self.public_url is None:
                        self.public_url = match.group(0)
                        url_ready.set()
            except Exception:
                pass
            finally:
                url_ready.set()

        self._reader_thread = threading.Thread(target=_read_output, daemon=True, name="CloudflaredReader")
        self._reader_thread.start()

        deadline = time.monotonic() + timeout
        while not url_ready.is_set() and time.monotonic() < deadline:
            if self._stopping or proc.poll() is not None:
                break
            url_ready.wait(timeout=0.25)

        if self.public_url and proc.poll() is None:
            return self.public_url

        # 失敗時はプロセスを確実に掃除
        tail = "\n".join(recent_logs[-5:])
        self.stop()
        err = "VPN迂回URLの取得がタイムアウトしました。"
        if tail:
            err += f"\n\n詳細ログ:\n{tail}"
        self.last_error = err
        raise RuntimeError(err)

    def stop(self) -> None:
        """稼働中のトンネルプロセスを停止する。"""
        self._stopping = True
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
            except Exception:
                pass
        self.public_url = None
