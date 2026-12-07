"""キャスト操作サーバーのエントリーポイント（最優先でDPI設定を適用）。"""

from __future__ import annotations

import ctypes
import sys

def _close_boot_splash() -> None:
    try:
        import pyi_splash  # type: ignore[import-not-found]

        if pyi_splash.is_alive():
            pyi_splash.close()
    except Exception:
        pass


def _update_boot_splash(progress: float, message: str) -> None:
    """PyInstaller 起動画面の1本化ロードバーとステータスを更新する。"""
    try:
        import pyi_splash  # type: ignore[import-not-found]

        if pyi_splash.is_alive():
            p = max(0.0, min(1.0, float(progress)))
            filled = int(round(p * 10))
            bar = "■" * filled + "□" * (10 - filled)
            pyi_splash.update_text(f"{bar} {int(round(p * 100)):3d}%  {message}")
    except Exception:
        pass


# 管理者権限で呼び出されたドライバ操作サブコマンドは、重いモジュールやGUIを読み込む前に即座に実行して終了する
if "--driver-action" in sys.argv:
    _close_boot_splash()
    from app.virtual_drivers import run_elevated_cli

    sys.exit(run_elevated_cli(sys.argv[1:]))

# Windows サービス登録・解除サブコマンド（UAC 昇格実行用）
if "--service-action" in sys.argv:
    _close_boot_splash()
    from app.win_service import run_service_action_cli

    sys.exit(run_service_action_cli(sys.argv[1:]))

# Windows サービス本体（セッション 0 / SCM から起動）
if "--service" in sys.argv:
    _close_boot_splash()
    from app.win_service import run_windows_service

    run_windows_service()
    sys.exit(0)

# すべてのGUI・キャプチャライブラリより先にPer-Monitor DPI Awareを設定
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

# コンソールセッションで稼働する SYSTEM 権限キャストワーカー（サービスから起動）
if "--system-agent" in sys.argv:
    _close_boot_splash()
    from app.win_service import run_system_agent

    run_system_agent()
    sys.exit(0)

# 2重起動チェック（通常起動・タスクトレイ常駐・CLI すべて対象）
from app.single_instance import acquire_single_instance_lock, show_already_running_modal

if not acquire_single_instance_lock():
    _close_boot_splash()
    show_already_running_modal()
    sys.exit(0)

if "--tray" in sys.argv or "--cli" in sys.argv:
    _close_boot_splash()
else:
    _update_boot_splash(0.30, "モジュール読込中...")

import uvicorn

from app.config import config
from app.main import app
from app.network import detect_network
from app.tls import ensure_self_signed_cert


def run_cli() -> None:
    summary = detect_network()
    ips = summary.ips
    scheme = "https" if config.use_https else "http"
    ssl_kwargs = {}
    if config.use_https:
        cert, key = ensure_self_signed_cert(ips)
        ssl_kwargs = {"ssl_certfile": cert, "ssl_keyfile": key}

    print("=" * 60)
    print(f"  LAN Screen Cast & Remote Control Server ({scheme.upper()} CLI Mode)")
    print("=" * 60)
    print(f"  認証PINコード : {config.pin}")
    if summary.vpn_active:
        print(f"  [VPN検出]     : {', '.join(summary.vpn_names)}")
        print("                  ※物理LAN IPを優先表示しています")
    if summary.interfaces:
        for iface in summary.interfaces:
            print(f"    -> [{iface.label}] {scheme}://{iface.ip}:{config.port}")
    else:
        for ip in ips:
            print(f"    -> {scheme}://{ip}:{config.port}")
    print("=" * 60)
    uvicorn.run(
        app,
        host=config.host,
        port=config.port,
        log_level="warning",
        ws_ping_interval=20.0,
        ws_ping_timeout=20.0,
        **ssl_kwargs,
    )


def main() -> None:
    if "--cli" in sys.argv:
        run_cli()
    else:
        from app.gui import launch_gui

        launch_gui(start_minimized="--tray" in sys.argv)


if __name__ == "__main__":
    main()
