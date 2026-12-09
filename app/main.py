"""FastAPI バックエンドサーバー本体（映像・音声・入力WebSocket + PIN認証）。"""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
import struct
import sys
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.audio import audio_broadcaster, list_output_devices
from app.audio_routing import audio_isolation_manager
from app.config import config, get_local_ips
from app.display_privacy import display_privacy_manager
from app.input_control import handle_input_message, release_all_keys
from app.paths import get_screenshots_dir
from app.screen import StreamSettings, screen_capturer
from app.tls import get_ca_cert_der, get_ca_cert_info, get_ca_cert_pem
from app.virtual_drivers import virtual_display_auto_manager

# 音声遮断による既定デバイス切替時にループバック対象を自動追従させる
audio_isolation_manager.set_route_changed_callback(audio_broadcaster.set_device)

# PyInstaller実行時は展開先(_MEIPASS)、通常実行時はプロジェクトルートを参照
BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="LAN Screen Cast & Remote Control")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.middleware("http")
async def _no_cache_static_middleware(request: Request, call_next):
    """HTML/JS/CSS のブラウザキャッシュによる古いクライアント実行を防止する。"""
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response

# クライアント間で共有する現在選択中のモニター矩形情報（入力座標変換用）
_active_monitor_rect: dict[str, int] = {"left": 0, "top": 0, "width": 1920, "height": 1080}

# 現在接続中の映像クライアント数（GUI表示用＆音声遮断トリガー用）
active_client_count: int = 0
_client_count_lock = threading.Lock()

# 接続中WebSocket追跡レジストリ（認証解除時の即時強制切断用）
_active_ws_lock = threading.Lock()
_active_websockets: dict[WebSocket, tuple[asyncio.AbstractEventLoop, str]] = {}


def _register_ws(websocket: WebSocket, loop: asyncio.AbstractEventLoop, token: str | None) -> None:
    th = config.get_token_hash(token) or ""
    with _active_ws_lock:
        _active_websockets[websocket] = (loop, th)


def _unregister_ws(websocket: WebSocket) -> None:
    with _active_ws_lock:
        _active_websockets.pop(websocket, None)


def _disconnect_revoked_websockets(revoked_hashes: set[str] | None) -> None:
    """認証解除された端末のWebSocket（映像・音声・操作）を即座に4401で強制切断する。"""
    with _active_ws_lock:
        targets = [
            (ws, loop)
            for ws, (loop, th) in list(_active_websockets.items())
            if revoked_hashes is None or th in revoked_hashes
        ]

    async def _close_ws(ws: WebSocket) -> None:
        try:
            await ws.close(code=4401, reason="Revoked")
        except Exception:
            pass

    for ws, loop in targets:
        try:
            if not loop.is_closed():
                asyncio.run_coroutine_threadsafe(_close_ws(ws), loop)
        except Exception:
            pass


config.set_revoke_callback(_disconnect_revoked_websockets)


def _on_video_client_connected() -> None:
    """映像クライアント接続時にカウントを更新し、初回接続なら音声遮断・PC画面非表示・仮想ディスプレイ復帰を行う。"""
    global active_client_count
    with _client_count_lock:
        prev = active_client_count
        active_client_count += 1
    if prev == 0:
        if audio_isolation_manager.enabled:
            threading.Thread(target=audio_isolation_manager.engage_isolation, daemon=True, name="AudioIsolateOn").start()
        if display_privacy_manager.enabled:
            display_privacy_manager.on_client_connected()
        else:
            virtual_display_auto_manager.on_client_connected()


def _on_video_client_disconnected() -> None:
    """映像クライアント切断時にカウントを更新し、全切断なら音声復元・PC画面復元・仮想ディスプレイ自動OFFを行う。"""
    global active_client_count
    with _client_count_lock:
        active_client_count = max(0, active_client_count - 1)
        remaining = active_client_count
    if remaining == 0:
        if audio_isolation_manager.is_isolated:
            threading.Thread(target=audio_isolation_manager.release_isolation, daemon=True, name="AudioIsolateOff").start()
        if display_privacy_manager.is_hidden:
            display_privacy_manager.on_all_clients_disconnected(delay_sec=3.0)
        else:
            virtual_display_auto_manager.on_all_clients_disconnected(delay_sec=3.0)


def _extract_token(request: Request) -> str | None:
    """リクエストから認証トークンを抽出する。"""
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:].strip()
    return request.cookies.get("cast_token") or request.query_params.get("token")


def _require_auth(request: Request) -> None:
    if not config.is_valid_token(_extract_token(request)):
        raise HTTPException(status_code=401, detail="認証が必要です。")


class PinAuthRequest(BaseModel):
    pin: str


class InviteAuthRequest(BaseModel):
    invite: str


class AudioDeviceRequest(BaseModel):
    deviceName: str | None = None


class DisplayDpiRequest(BaseModel):
    scale: int


class ScreenshotRequest(BaseModel):
    monitor: int | None = None


@app.get("/")
async def index() -> FileResponse:
    """メインのブラウザアプリ画面を返す。"""
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/api/ca.cer")
async def download_ca_cer() -> Response:
    """ローカルルートCA証明書（DER形式・iPad/iPhone/Windows/Android向け）を配布する。"""
    data = get_ca_cert_der()
    return Response(
        content=data,
        media_type="application/x-x509-ca-cert",
        headers={
            "Content-Disposition": 'attachment; filename="PC-Cast-Local-CA.cer"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/ca.crt")
async def download_ca_crt() -> Response:
    """ローカルルートCA証明書（PEM形式・Linux/その他環境向け）を配布する。"""
    data = get_ca_cert_pem()
    return Response(
        content=data,
        media_type="application/x-pem-file",
        headers={
            "Content-Disposition": 'attachment; filename="PC-Cast-Local-CA.crt"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/cert", response_class=HTMLResponse)
async def cert_setup_page() -> HTMLResponse:
    """ブラウザのHTTPS警告を消すためのローカルルートCA導入ガイドページを返す。"""
    import html as _html

    info = get_ca_cert_info()
    ca_name = _html.escape(info["common_name"])
    ca_fp = _html.escape(info["fingerprint_sha256"])
    ca_exp = _html.escape(info["expires_at"])

    page_html = f"""<!DOCTYPE html>
<html lang="ja">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>HTTPS 警告を消す（証明書セットアップ） - PC キャスト操作</title>
  <link rel="icon" type="image/png" href="/static/icon.png" />
  <style>
    :root {{
      color-scheme: dark;
      --bg: #0f172a;
      --card: #1e293b;
      --border: #334155;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --accent: #3b82f6;
      --accent-hover: #2563eb;
      --ok: #10b981;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 20px 14px 40px;
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Yu Gothic UI", sans-serif;
      line-height: 1.6;
    }}
    .wrap {{
      max-width: 680px;
      margin: 0 auto;
    }}
    .card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 20px;
      margin-bottom: 16px;
    }}
    h1 {{
      margin: 0 0 8px;
      font-size: 1.25rem;
    }}
    h2 {{
      margin: 0 0 10px;
      font-size: 1.05rem;
      display: flex;
      align-items: center;
      gap: 8px;
    }}
    .badge {{
      display: inline-block;
      font-size: 0.72rem;
      padding: 2px 8px;
      border-radius: 999px;
      background: rgba(16, 185, 129, 0.2);
      color: #6ee7b7;
      border: 1px solid rgba(16, 185, 129, 0.4);
    }}
    p.desc {{
      margin: 0 0 14px;
      color: var(--muted);
      font-size: 0.92rem;
    }}
    .btn-row {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      margin: 14px 0 8px;
    }}
    .btn {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      padding: 12px 18px;
      border-radius: 10px;
      font-weight: 700;
      font-size: 0.95rem;
      text-decoration: none;
      cursor: pointer;
    }}
    .btn-primary {{
      background: var(--accent);
      color: #fff;
    }}
    .btn-primary:hover {{ background: var(--accent-hover); }}
    .btn-sub {{
      background: #334155;
      color: var(--text);
    }}
    .btn-sub:hover {{ background: #475569; }}
    ol {{
      margin: 8px 0 0;
      padding-left: 20px;
      font-size: 0.92rem;
    }}
    li {{ margin-bottom: 6px; }}
    .note {{
      margin-top: 10px;
      padding: 10px 12px;
      border-radius: 8px;
      background: rgba(59, 130, 246, 0.12);
      border: 1px solid rgba(59, 130, 246, 0.3);
      font-size: 0.85rem;
      color: #bfdbfe;
    }}
    .meta {{
      font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
      font-size: 0.78rem;
      color: var(--muted);
      word-break: break-all;
      background: #0f172a;
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 10px;
      margin-top: 10px;
    }}
    .highlight {{
      border-color: var(--ok);
      box-shadow: 0 0 0 1px rgba(16, 185, 129, 0.35);
    }}
    .back-link {{
      display: inline-block;
      margin-top: 4px;
      color: #93c5fd;
      text-decoration: none;
      font-size: 0.9rem;
    }}
    .back-link:hover {{ text-decoration: underline; }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="card">
      <h1>🔒 HTTPS の「危険なページ」警告を消す</h1>
      <p class="desc">
        この PC 専用のルート証明書（ローカル認証局）をお使いの端末に <strong>初回だけ</strong> インストールして信頼すると、
        以降は IP アドレスが変わってもブラウザの警告なしで安全に HTTPS 接続できます。
      </p>
      <div class="btn-row">
        <a class="btn btn-primary" href="/api/ca.cer">📥 証明書をダウンロード (.cer)</a>
        <a class="btn btn-sub" href="/api/ca.crt">PEM 形式 (.crt)</a>
        <a class="btn btn-sub" href="/">← キャスト画面に戻る</a>
      </div>
      <div class="meta">
        証明書名: {ca_name}<br />
        有効期限: {ca_exp} まで<br />
        SHA-256: {ca_fp}
      </div>
    </div>

    <div id="guide-list">
      <div class="card" data-os="ios">
        <h2>iPad / iPhone (Safari) <span class="badge os-tag" style="display:none;">お使いの端末</span></h2>
        <ol>
          <li><strong>Safari</strong> でこのページを開き、上の「<strong>証明書をダウンロード (.cer)</strong>」をタップします。</li>
          <li>「構成プロファイルをダウンロードしようとしています」と出たら「<strong>許可</strong>」→「閉じる」をタップします。</li>
          <li>端末の「<strong>設定</strong>」アプリを開き、「<strong>プロファイルがダウンロード済み</strong>」（または 一般 → VPNとデバイス管理）を開いて「<strong>{ca_name}</strong>」を「<strong>インストール</strong>」します。</li>
          <li>最後に「設定」→「一般」→「情報」→「<strong>証明書信頼設定</strong>」を開き、「<strong>{ca_name}</strong>」のスイッチを <strong>ON</strong> にします。</li>
        </ol>
        <div class="note">※ 手順 4 の「証明書信頼設定」を ON にし忘れると、Safari の警告は消えません。</div>
      </div>

      <div class="card" data-os="windows">
        <h2>Windows PC (Chrome / Edge) <span class="badge os-tag" style="display:none;">お使いの端末</span></h2>
        <ol>
          <li>上の「<strong>証明書をダウンロード (.cer)</strong>」をクリックして <code>PC-Cast-Local-CA.cer</code> を保存します。</li>
          <li>ダウンロードしたファイルをダブルクリックし、「<strong>証明書のインストール</strong>」を押します。</li>
          <li>「現在のユーザー」→「<strong>証明書をすべて次のストアに配置する</strong>」→「参照」から「<strong>信頼されたルート証明機関</strong>」を選んで完了します。</li>
          <li>セキュリティ警告が出たら「<strong>はい</strong>」を押し、ブラウザを一度すべて閉じて開き直します。</li>
        </ol>
        <div class="note">※ キャスト元と同じ Windows PC の場合は、PC 側アプリの「HTTPS警告を消す」ボタンからワンクリックで自動登録できます。</div>
      </div>

      <div class="card" data-os="android">
        <h2>Android (Chrome 等) <span class="badge os-tag" style="display:none;">お使いの端末</span></h2>
        <ol>
          <li>上の「<strong>証明書をダウンロード (.cer)</strong>」をタップして保存します。</li>
          <li>端末の「設定」→「セキュリティとプライバシー」（または「生体認証とセキュリティ」）→「その他のセキュリティ設定」→「<strong>証明書のインストール</strong>」→「<strong>CA 証明書</strong>」を選びます。</li>
          <li>警告画面で「インストールする」を選び、ダウンロードした <code>PC-Cast-Local-CA.cer</code> を選択します。</li>
          <li>ブラウザを再起動してキャスト画面を開きます。</li>
        </ol>
      </div>

      <div class="card" data-os="mac">
        <h2>Mac (Safari / Chrome) <span class="badge os-tag" style="display:none;">お使いの端末</span></h2>
        <ol>
          <li>上の「<strong>証明書をダウンロード (.cer)</strong>」をクリックして保存し、ダブルクリックして「キーチェーンアクセス」に追加します。</li>
          <li>「キーチェーンアクセス」で「<strong>{ca_name}</strong>」をダブルクリックして開きます。</li>
          <li>「信頼」を展開し、「この証明書を使用するとき」を「<strong>常に信頼</strong>」に変更して閉じます。</li>
          <li>ブラウザを再起動してキャスト画面を開きます。</li>
        </ol>
      </div>
    </div>

    <a class="back-link" href="/">← キャスト画面（PIN 入力）へ戻る</a>
  </div>
  <script>
    (function () {{
      var ua = navigator.userAgent || "";
      var os = "";
      if (/iPad|iPhone|iPod/i.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)) {{
        os = "ios";
      }} else if (/Android/i.test(ua)) {{
        os = "android";
      }} else if (/Windows/i.test(ua)) {{
        os = "windows";
      }} else if (/Macintosh|Mac OS X/i.test(ua)) {{
        os = "mac";
      }}
      if (!os) return;
      var list = document.getElementById("guide-list");
      var card = list && list.querySelector('[data-os="' + os + '"]');
      if (card) {{
        card.classList.add("highlight");
        var tag = card.querySelector(".os-tag");
        if (tag) tag.style.display = "inline-block";
        list.insertBefore(card, list.firstChild);
      }}
    }})();
  </script>
</body>
</html>
"""
    return HTMLResponse(content=page_html, headers={"Cache-Control": "no-store"})


@app.post("/api/auth")
async def authenticate(payload: PinAuthRequest, request: Request) -> JSONResponse:
    """PINコードを検証してセッショントークンを発行する。"""
    client_ip = request.client.host if request.client else "unknown"
    user_agent = request.headers.get("user-agent", "")
    ok, token, err = config.verify_pin(payload.pin, client_ip, user_agent=user_agent)
    if not ok or not token:
        raise HTTPException(status_code=401, detail=err or "認証に失敗しました。")

    res = JSONResponse({"ok": True, "token": token})
    res.set_cookie(
        key="cast_token",
        value=token,
        httponly=True,
        samesite="lax",
        max_age=int(config.token_ttl),
    )
    return res


@app.post("/api/auth/invite")
async def authenticate_invite(payload: InviteAuthRequest, request: Request) -> JSONResponse:
    """1回限り招待トークンを消費してPIN入力なしでセッショントークンを発行する。"""
    client_ip = request.client.host if request.client else "unknown"
    user_agent = request.headers.get("user-agent", "")
    ok, token, err = config.consume_invite_token(payload.invite, client_ip=client_ip, user_agent=user_agent)
    if not ok or not token:
        raise HTTPException(status_code=401, detail=err or "招待URLが無効です。")

    res = JSONResponse({"ok": True, "token": token})
    res.set_cookie(
        key="cast_token",
        value=token,
        httponly=True,
        samesite="lax",
        max_age=int(config.token_ttl),
    )
    return res


@app.post("/api/logout")
async def logout(request: Request) -> JSONResponse:
    """キャスト接続のみ終了する（認証済み端末と Cookie は維持する）。"""
    return JSONResponse({"ok": True})


@app.get("/api/auth/status")
async def auth_status(request: Request) -> dict[str, Any]:
    """現在の認証状態を返す。"""
    client_ip = request.client.host if request.client else None
    return {"authenticated": config.is_valid_token(_extract_token(request), client_ip=client_ip)}


@app.get("/api/info")
async def system_info(request: Request) -> dict[str, Any]:
    """モニター一覧・音声デバイス一覧・サーバー情報を返す。"""
    _require_auth(request)
    monitors = screen_capturer.get_monitors()
    return {
        "monitors": monitors,
        "audioDevices": list_output_devices(),
        "audio": {
            "sampleRate": audio_broadcaster.sample_rate,
            "channels": audio_broadcaster.channels,
        },
        "ips": get_local_ips(),
        "port": config.port,
        "virtualDisplayDpi": display_privacy_manager.virtual_dpi_scale,
    }


@app.post("/api/audio/device")
async def switch_audio_device(payload: AudioDeviceRequest, request: Request) -> dict[str, Any]:
    """音声ループバック対象デバイスを切り替える。"""
    _require_auth(request)
    audio_broadcaster.set_device(payload.deviceName)
    return {"ok": True}


# ローカル GUI 管理連携用シークレットキー（127.0.0.1 限定）
_local_admin_key: str | None = None


def set_local_admin_key(key: str | None) -> None:
    global _local_admin_key
    _local_admin_key = key


def _require_local_admin(request: Request) -> None:
    client_host = request.client.host if request.client else ""
    if client_host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(status_code=403, detail="ローカル接続のみ許可されています。")
    key = request.headers.get("X-Admin-Key", "")
    if not _local_admin_key or key != _local_admin_key:
        raise HTTPException(status_code=403, detail="管理キーが無効です。")


class LocalPinRequest(BaseModel):
    pin: str | None = None


class LocalRevokeRequest(BaseModel):
    deviceId: str | None = None
    all: bool = False


@app.post("/api/local/pin")
async def local_update_pin(payload: LocalPinRequest, request: Request) -> dict[str, Any]:
    """ローカル GUI からサービス稼働中ワーカーの PIN を変更/再生成する。"""
    _require_local_admin(request)
    if payload.pin and payload.pin.strip():
        new_pin = config.set_pin(payload.pin.strip())
    else:
        new_pin = config.regenerate_pin(6)
    return {"ok": True, "pin": new_pin}


@app.post("/api/local/invite")
async def local_create_invite(request: Request) -> dict[str, Any]:
    """ローカル GUI から 1 回限り招待トークンを発行する。"""
    _require_local_admin(request)
    inv, expires_at = config.create_invite_token(ttl_seconds=300.0)
    return {"ok": True, "invite": inv, "expiresAt": expires_at}


@app.get("/api/local/devices")
async def local_list_devices(request: Request) -> dict[str, Any]:
    """ローカル GUI から認証済み端末一覧を取得する。"""
    _require_local_admin(request)
    return {"ok": True, "devices": config.list_trusted_devices()}


@app.post("/api/local/devices/revoke")
async def local_revoke_devices(payload: LocalRevokeRequest, request: Request) -> dict[str, Any]:
    """ローカル GUI から認証済み端末を個別または一括解除し、接続中セッションを即時切断する。"""
    _require_local_admin(request)
    if payload.all:
        count = config.revoke_all_devices()
        return {"ok": True, "revoked": count}
    if payload.deviceId:
        ok = config.revoke_device_by_id(payload.deviceId)
        return {"ok": ok, "revoked": 1 if ok else 0}
    return {"ok": False, "revoked": 0}


@app.get("/api/audio/diag")
async def audio_diagnostics(request: Request) -> dict[str, Any]:
    """音声キャプチャ・配信のリアルタイム診断情報を返す。"""
    _require_auth(request)
    return audio_broadcaster.get_diagnostics()


@app.post("/api/display/dpi")
async def update_virtual_display_dpi(payload: DisplayDpiRequest, request: Request) -> dict[str, Any]:
    """仮想ディスプレイの文字サイズ（Windows DPI拡大率%）を変更する。"""
    _require_auth(request)
    applied_ok, applied_scale = await asyncio.to_thread(
        display_privacy_manager.set_virtual_dpi_scale, payload.scale, True
    )
    return {
        "ok": True,
        "applied": applied_ok,
        "scale": display_privacy_manager.virtual_dpi_scale,
        "appliedScale": applied_scale,
    }


def _capture_and_save_screenshot(monitor: int | None) -> dict[str, Any]:
    """キャスト元PCの画面を撮影し、PNGファイルとして保存する。"""
    mon_idx = 1 if monitor is None else int(monitor)
    png_bytes, width, height, used_idx = screen_capturer.capture_screenshot_png(mon_idx)
    out_dir = get_screenshots_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    out_path = out_dir / f"PCCast_{ts}.png"
    out_path.write_bytes(png_bytes)
    return {
        "ok": True,
        "filename": out_path.name,
        "path": str(out_path),
        "width": width,
        "height": height,
        "monitor": used_idx,
    }


@app.post("/api/screenshot")
async def take_screenshot(request: Request, payload: ScreenshotRequest | None = None) -> dict[str, Any]:
    """キャスト元PCのスクリーンショットを撮影してPC側フォルダに保存する。"""
    _require_auth(request)
    mon_idx = payload.monitor if payload is not None else None
    try:
        return await asyncio.to_thread(_capture_and_save_screenshot, mon_idx)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"スクリーンショットの保存に失敗しました: {exc}")


def _pack_video_frame(meta: dict[str, Any], jpeg_bytes: bytes) -> bytes:
    """
    [4バイト: メタJSON長 (big-endian uint32)] + [メタJSON(UTF-8)] + [JPEGバイナリ]
    の単一バイナリメッセージにパックする。
    """
    meta_bytes = json.dumps(meta, separators=(",", ":")).encode("utf-8")
    return struct.pack(">I", len(meta_bytes)) + meta_bytes + jpeg_bytes


@app.websocket("/ws/video")
async def ws_video(websocket: WebSocket) -> None:
    """
    並列パイプライン方式で映像フレームを低遅延バイナリWebSocket配信する。
    - 専用スレッドが常に最新フレームをキャプチャ＆JPEGエンコード（Double Buffer）
    - 送信コルーチンは最大2フレームのスライドウィンドウで先行送信し、30〜60fpsの高スループットと低遅延を両立
    """
    token = websocket.query_params.get("token") or websocket.cookies.get("cast_token")
    if not config.is_valid_token(token):
        await websocket.close(code=4401, reason="Unauthorized")
        return

    await websocket.accept()
    loop = asyncio.get_running_loop()
    _register_ws(websocket, loop, token)
    _on_video_client_connected()
    settings = StreamSettings()
    stop_event = threading.Event()
    ws_closed = asyncio.Event()

    # 最新エンコード済みパケットを保持する単一スロット
    # JPEG は古い未送信フレームを上書き破棄して低遅延優先、H.264 は参照フレーム欠落を防ぐため
    # 送信側がパケットを取り出すまで次フレームのエンコードを待機する
    frame_lock = threading.Lock()
    latest_packet: list[bytes | None] = [None]
    frame_ready = asyncio.Event()
    packet_consumed = threading.Event()
    packet_consumed.set()
    keyframe_requested = threading.Event()

    # スライドウィンドウ制御（JPEGは1フレーム厳守でバッファ滞留防止、H.264は最大2フレーム並列）＋適応画質RTT監視
    def _max_in_flight() -> int:
        return 2 if settings.codec == "h264" else 1

    in_flight = 0
    sent_times: list[float] = []
    rtt_ema_ms: float = 15.0
    last_adaptive_down_ts: float = 0.0
    last_adaptive_up_ts: float = 0.0
    can_send = asyncio.Event()
    can_send.set()

    def _producer_thread() -> None:
        # ワーカースレッド内で DXGI (bettercam / COM) を正常初期化するため MTA で CoInitializeEx を実行
        # （STA の CoInitialize() は隠しウィンドウを生成し、UAC 時の SetThreadDesktop が ERROR_BUSY で失敗するため避ける）
        com_initialized = False
        try:
            import comtypes

            comtypes.CoInitializeEx(getattr(comtypes, "COINIT_MULTITHREADED", 0x0))
            com_initialized = True
        except Exception:
            pass

        session = screen_capturer.create_session()
        try:
            while not stop_event.is_set():
                # H.264 は Pフレームを破棄すると映像が崩壊するため、送信側が取り出すまでエンコードを待つ
                if settings.codec == "h264" and not packet_consumed.is_set():
                    packet_consumed.wait(timeout=0.05)
                    continue

                t0 = time.perf_counter()
                if keyframe_requested.is_set():
                    keyframe_requested.clear()
                    session.request_keyframe()

                payload_bytes, meta, ok = session.grab_frame(settings)
                _active_monitor_rect["left"] = meta["left"]
                _active_monitor_rect["top"] = meta["top"]
                _active_monitor_rect["width"] = meta["width"]
                _active_monitor_rect["height"] = meta["height"]

                packet = _pack_video_frame(meta, payload_bytes)
                with frame_lock:
                    latest_packet[0] = packet
                    if meta.get("codec") == "h264":
                        packet_consumed.clear()
                if not loop.is_closed():
                    loop.call_soon_threadsafe(frame_ready.set)

                target_interval = (1.0 / max(5, settings.fps)) if ok else 0.5
                elapsed = time.perf_counter() - t0
                sleep_time = target_interval - elapsed
                if sleep_time > 0.001:
                    stop_event.wait(sleep_time)
        finally:
            session.close()
            if com_initialized:
                try:
                    import comtypes

                    comtypes.CoUninitialize()
                except Exception:
                    pass

    producer = threading.Thread(target=_producer_thread, daemon=True, name="VideoProducer")
    producer.start()

    def _update_adaptive_quality(rtt_ms: float) -> None:
        nonlocal rtt_ema_ms, last_adaptive_down_ts, last_adaptive_up_ts
        rtt_ema_ms = rtt_ema_ms * 0.80 + rtt_ms * 0.20
        if not settings.adaptive:
            settings.adaptive_factor = 1.0
            return
        # ヒステリシス＋クールダウンで小刻みな画質上下（ちらつき）を防止しつつ、
        # 詰まり時は段階的に画質を落として遅延蓄積を抑える
        now = time.perf_counter()
        if rtt_ema_ms > 75.0 and (now - last_adaptive_down_ts >= 0.6):
            settings.adaptive_factor = max(0.45, round(settings.adaptive_factor - 0.08, 2))
            last_adaptive_down_ts = now
        elif rtt_ema_ms < 35.0 and (now - last_adaptive_up_ts >= 2.0):
            settings.adaptive_factor = min(1.0, round(settings.adaptive_factor + 0.05, 2))
            last_adaptive_up_ts = now

    async def _recv_loop() -> None:
        nonlocal in_flight
        try:
            while True:
                raw = await websocket.receive_text()
                data = json.loads(raw)
                msg_type = data.get("type")
                if msg_type == "ack":
                    in_flight = max(0, in_flight - 1)
                    if sent_times:
                        rtt_ms = (time.perf_counter() - sent_times.pop(0)) * 1000.0
                        _update_adaptive_quality(rtt_ms)
                    if in_flight < _max_in_flight():
                        can_send.set()
                elif msg_type == "request_keyframe":
                    keyframe_requested.set()
                elif msg_type == "settings":
                    if "monitor" in data:
                        settings.monitor_index = int(data["monitor"])
                        keyframe_requested.set()
                    if "fps" in data:
                        settings.fps = max(5, min(60, int(data["fps"])))
                    if "quality" in data:
                        settings.quality = max(25, min(95, int(data["quality"])))
                    if "scale" in data:
                        settings.scale = max(0.35, min(1.0, float(data["scale"])))
                    if "showCursor" in data:
                        settings.show_cursor = bool(data["showCursor"])
                    if "codec" in data and data["codec"] in ("jpeg", "h264"):
                        settings.codec = str(data["codec"])
                        keyframe_requested.set()
                    if "adaptive" in data:
                        settings.adaptive = bool(data["adaptive"])
                        if not settings.adaptive:
                            settings.adaptive_factor = 1.0
        except (WebSocketDisconnect, Exception):
            ws_closed.set()
            can_send.set()
            frame_ready.set()

    recv_task = asyncio.create_task(_recv_loop())

    try:
        while not ws_closed.is_set():
            # 送信ウィンドウに空きが出るまで待機（ACK抜け対策で600msタイムアウト、100ms強制連射によるバッファ滞留を防止）
            if in_flight >= _max_in_flight():
                can_send.clear()
                try:
                    await asyncio.wait_for(can_send.wait(), timeout=0.60)
                except asyncio.TimeoutError:
                    in_flight = max(0, in_flight - 1)
                    if sent_times:
                        sent_times.pop(0)
                    _update_adaptive_quality(250.0)

            if ws_closed.is_set():
                break

            await frame_ready.wait()
            frame_ready.clear()
            if ws_closed.is_set():
                break

            with frame_lock:
                packet = latest_packet[0]
                latest_packet[0] = None
                packet_consumed.set()

            if packet is None:
                continue

            in_flight += 1
            t_send = time.perf_counter()
            sent_times.append(t_send)
            await websocket.send_bytes(packet)
            send_ms = (time.perf_counter() - t_send) * 1000.0
            if send_ms > 40.0:
                _update_adaptive_quality(send_ms)
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        _unregister_ws(websocket)
        _on_video_client_disconnected()
        stop_event.set()
        packet_consumed.set()
        ws_closed.set()
        recv_task.cancel()
        producer.join(timeout=1.5)


@app.websocket("/ws/audio")
async def ws_audio(websocket: WebSocket) -> None:
    """PC出力音声を 48kHz / 2ch / Int16 PCM バイナリで配信する。"""
    token = websocket.query_params.get("token") or websocket.cookies.get("cast_token")
    if not config.is_valid_token(token):
        await websocket.close(code=4401, reason="Unauthorized")
        return

    await websocket.accept()
    loop = asyncio.get_running_loop()
    _register_ws(websocket, loop, token)
    queue = audio_broadcaster.subscribe(loop)
    try:
        # 初期フォーマット情報をテキストで通知
        await websocket.send_text(
            json.dumps(
                {
                    "type": "audio_format",
                    "sampleRate": audio_broadcaster.sample_rate,
                    "channels": audio_broadcaster.channels,
                }
            )
        )
        while True:
            pcm_bytes = await queue.get()
            await websocket.send_bytes(pcm_bytes)
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        _unregister_ws(websocket)
        audio_broadcaster.unsubscribe(queue)


@app.websocket("/ws/input")
async def ws_input(websocket: WebSocket) -> None:
    """マウス・タッチ・キーボード操作イベントを受信して即座に実行する。"""
    token = websocket.query_params.get("token") or websocket.cookies.get("cast_token")
    if not config.is_valid_token(token):
        await websocket.close(code=4401, reason="Unauthorized")
        return

    await websocket.accept()
    loop = asyncio.get_running_loop()
    _register_ws(websocket, loop, token)
    try:
        while True:
            raw = await websocket.receive_text()
            msg = json.loads(raw)
            if msg.get("type") == "ping":
                await websocket.send_text(json.dumps({"type": "pong", "t": msg.get("t", 0)}))
                continue
            handle_input_message(msg, _active_monitor_rect)
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        _unregister_ws(websocket)
        # クライアント切断時に修飾キー等が押しっぱなしになるのを防止
        release_all_keys()
