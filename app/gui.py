"""一般のWindowsソフトウェアとして直感的に操作できるデスクトップGUIモジュール（アニメーション付きスプラッシュ搭載）。"""

from __future__ import annotations

import ctypes
import datetime
import json
import math
import os
import ssl
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk
import urllib.request
import webbrowser

import qrcode
import uvicorn
from PIL import Image, ImageDraw, ImageTk

try:
    import pystray
except Exception:
    pystray = None  # type: ignore[assignment]

import app.main as app_main
from app.audio_routing import (
    AudioOutputDevice,
    VB_CABLE_DOWNLOAD_URL,
    audio_isolation_manager,
    list_playback_devices,
    pick_best_virtual_device,
)
from app.config import config, get_local_ips
from app.display_privacy import display_privacy_manager
from app.network import (
    NetworkInterface,
    NetworkSummary,
    add_firewall_allow_rule,
    build_vpn_diagnostics_text,
    detect_network,
    get_mdns_hostname,
)
from app.power_keepalive import power_keepalive_manager
from app.startup import is_startup_enabled, set_startup_enabled
from app.tls import (
    ensure_self_signed_cert,
    get_ca_cert_dir,
    get_ca_cert_info,
    install_ca_on_local_windows,
    is_ca_installed_on_local_windows,
)
from app.tunnel import CloudflareTunnelManager
from app.win_service import (
    get_service_status,
    is_service_running,
    read_runtime_state,
    run_elevated_service_action,
)
from app.virtual_drivers import (
    DriverActionResult,
    DriverStatus,
    get_all_driver_statuses,
    install_driver,
    set_driver_enabled,
    uninstall_driver,
    virtual_display_auto_manager,
)

# リソースパス（PyInstaller展開先またはプロジェクトルート）
BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
ASSETS_DIR = BASE_DIR / "assets"

# ダークテーマカラー定義
BG_MAIN = "#0f172a"
BG_CARD = "#1e293b"
BG_INPUT = "#0b1220"
BORDER = "#334155"
FG_TEXT = "#f8fafc"
FG_MUTED = "#94a3b8"
ACCENT = "#3b82f6"
ACCENT_HOVER = "#2563eb"
CYAN = "#22d3ee"
GREEN = "#22c55e"
RED = "#ef4444"
RED_HOVER = "#dc2626"


def _enable_windows_dark_titlebar(root: tk.Tk) -> None:
    """Windows 10/11 のタイトルバーをダークモードに設定する（非対応環境は無視）。"""
    try:
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        value = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value))
    except Exception:
        pass


def _is_pyinstaller_splash_alive() -> bool:
    """PyInstaller の起動ブートスプラッシュが現在表示中かを返す。"""
    try:
        import pyi_splash  # type: ignore[import-not-found]

        return bool(pyi_splash.is_alive())
    except Exception:
        return False


def _update_pyinstaller_splash(progress: float, message: str) -> None:
    """PyInstaller の起動ブートスプラッシュ上の1本化ロードバーとステータスを更新する。"""
    try:
        import pyi_splash  # type: ignore[import-not-found]

        if pyi_splash.is_alive():
            p = max(0.0, min(1.0, float(progress)))
            filled = int(round(p * 10))
            bar = "■" * filled + "□" * (10 - filled)
            pyi_splash.update_text(f"{bar} {int(round(p * 100)):3d}%  {message}")
    except Exception:
        pass


def _close_pyinstaller_splash() -> None:
    """PyInstaller の起動ブートスプラッシュが表示されていれば閉じる。"""
    try:
        import pyi_splash  # type: ignore[import-not-found]

        if pyi_splash.is_alive():
            pyi_splash.close()
    except Exception:
        pass


class AnimatedSplash:
    """
    波紋アニメーション＆光沢シマー付きロードバーを備えたスプラッシュ画面。
    バックグラウンド初期化の進捗に合わせて滑らかにアニメーションし、完了後にフェードアウトする。
    """

    WIDTH = 460
    HEIGHT = 280

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.configure(bg=BG_MAIN)
        self.win.attributes("-topmost", True)

        scr_w = self.win.winfo_screenwidth()
        scr_h = self.win.winfo_screenheight()
        x = max(0, (scr_w - self.WIDTH) // 2)
        y = max(0, (scr_h - self.HEIGHT) // 2)
        self.win.geometry(f"{self.WIDTH}x{self.HEIGHT}+{x}+{y}")

        self.canvas = tk.Canvas(
            self.win,
            width=self.WIDTH,
            height=self.HEIGHT,
            bg=BG_MAIN,
            highlightthickness=1,
            highlightbackground=BORDER,
        )
        self.canvas.pack(fill=tk.BOTH, expand=True)

        # アプリアイコン読み込み
        self._icon_photo: ImageTk.PhotoImage | None = None
        icon_path = ASSETS_DIR / "app_icon.png"
        if icon_path.exists():
            im = Image.open(icon_path).resize((86, 86), Image.Resampling.LANCZOS)
            self._icon_photo = ImageTk.PhotoImage(im)

        # アニメーション状態
        self.progress = 0.08
        self.target_progress = 0.25
        self.status_text = "モジュールを初期化しています..."
        self._tick = 0
        self._alpha = 1.0
        self._closing = False
        self._on_finished = None

        # 上部アクセントライン
        self.canvas.create_rectangle(0, 0, self.WIDTH, 4, fill=ACCENT, outline="")

        # 波紋パルス用オーバル（2重）
        self._cx, self._cy = self.WIDTH // 2, 86
        self._ring1 = self.canvas.create_oval(0, 0, 0, 0, outline="#1d4ed8", width=2)
        self._ring2 = self.canvas.create_oval(0, 0, 0, 0, outline="#0891b2", width=2)

        # 中央アイコン
        if self._icon_photo is not None:
            self._icon_item = self.canvas.create_image(self._cx, self._cy, image=self._icon_photo)
        else:
            self._icon_item = None

        # タイトル＆サブタイトル
        self.canvas.create_text(
            self.WIDTH // 2,
            152,
            text="PC キャスト操作",
            fill=FG_TEXT,
            font=("Yu Gothic UI", 16, "bold"),
        )
        self.canvas.create_text(
            self.WIDTH // 2,
            176,
            text="LAN Screen Cast & Remote Control",
            fill=FG_MUTED,
            font=("Segoe UI", 9),
        )

        # ロードバー背景
        self._bar_x1, self._bar_y1 = 56, 210
        self._bar_x2, self._bar_y2 = self.WIDTH - 56, 222
        self._bar_w = self._bar_x2 - self._bar_x1
        self.canvas.create_rectangle(
            self._bar_x1, self._bar_y1, self._bar_x2, self._bar_y2, fill=BG_CARD, outline=BORDER, width=1
        )
        # ロードバー本体 & 流れるハイライト
        self._bar_fill = self.canvas.create_rectangle(
            self._bar_x1, self._bar_y1, self._bar_x1, self._bar_y2, fill=ACCENT, outline=""
        )
        self._bar_shimmer = self.canvas.create_rectangle(
            self._bar_x1, self._bar_y1, self._bar_x1, self._bar_y2, fill=CYAN, outline=""
        )

        # 進捗テキスト & パーセント表示
        self._status_item = self.canvas.create_text(
            self._bar_x1,
            240,
            text=self.status_text,
            fill=FG_MUTED,
            font=("Yu Gothic UI", 8),
            anchor=tk.W,
        )
        self._pct_item = self.canvas.create_text(
            self._bar_x2,
            240,
            text="8%",
            fill="#93c5fd",
            font=("Consolas", 9, "bold"),
            anchor=tk.E,
        )

        self.win.update_idletasks()
        _close_pyinstaller_splash()
        self._animate()

    def set_progress(self, value: float, text: str) -> None:
        self.target_progress = max(self.target_progress, min(1.0, value))
        self.status_text = text

    def finish(self, callback) -> None:
        self.target_progress = 1.0
        self.status_text = "準備完了！"
        self._on_finished = callback

    def _animate(self) -> None:
        if not self.win.winfo_exists():
            return

        self._tick += 1

        # 進捗バーを滑らかにイージング補間
        diff = self.target_progress - self.progress
        if abs(diff) > 0.002:
            self.progress += diff * 0.14
        else:
            self.progress = self.target_progress

        # アイコンのわずかな浮遊アニメーション
        if self._icon_item is not None:
            dy = math.sin(self._tick * 0.10) * 3.0
            self.canvas.coords(self._icon_item, self._cx, self._cy + dy)

        # 波紋リングアニメーション
        for idx, ring in enumerate((self._ring1, self._ring2)):
            phase = ((self._tick * 1.4 + idx * 35) % 70) / 70.0
            rad = 42 + phase * 38
            # 広がるにつれて背景色に近づける擬似フェード
            color = "#38bdf8" if phase < 0.35 else ("#1d4ed8" if phase < 0.7 else "#172554")
            self.canvas.coords(ring, self._cx - rad, self._cy - rad, self._cx + rad, self._cy + rad)
            self.canvas.itemconfigure(ring, outline=color)

        # ロードバー描画
        cur_w = max(2, int(self._bar_w * self.progress))
        self.canvas.coords(
            self._bar_fill, self._bar_x1, self._bar_y1 + 1, self._bar_x1 + cur_w, self._bar_y2 - 1
        )

        # シマーハイライトがバー内を流れる演出
        if cur_w > 24:
            shimmer_w = min(46, cur_w // 2)
            pos = (self._tick * 7) % (cur_w + shimmer_w) - shimmer_w
            sx1 = self._bar_x1 + max(0, pos)
            sx2 = self._bar_x1 + min(cur_w, pos + shimmer_w)
            if sx2 > sx1:
                self.canvas.coords(self._bar_shimmer, sx1, self._bar_y1 + 1, sx2, self._bar_y2 - 1)
            else:
                self.canvas.coords(self._bar_shimmer, 0, 0, 0, 0)

        self.canvas.itemconfigure(self._status_item, text=self.status_text)
        self.canvas.itemconfigure(self._pct_item, text=f"{int(round(self.progress * 100))}%")

        # 100%到達後にフェードアウト開始
        if self._on_finished is not None and self.progress >= 0.995:
            self._closing = True

        if self._closing:
            self._alpha -= 0.12
            if self._alpha <= 0.0:
                cb = self._on_finished
                self.win.destroy()
                if cb:
                    cb()
                return
            try:
                self.win.attributes("-alpha", self._alpha)
            except Exception:
                pass

        self.win.after(18, self._animate)


class CastServerController:
    """バックグラウンドスレッドで Uvicorn サーバーを開始・停止するコントローラ。"""

    def __init__(self) -> None:
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self.last_error: str | None = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, host: str, port: int, use_https: bool = True, local_ips: list[str] | None = None) -> None:
        if self.is_running:
            return
        self.last_error = None
        config.host = host
        config.port = port
        config.use_https = use_https

        ssl_kwargs: dict[str, str] = {}
        if use_https:
            cert_file, key_file = ensure_self_signed_cert(local_ips or get_local_ips())
            ssl_kwargs = {"ssl_certfile": cert_file, "ssl_keyfile": key_file}

        # --noconsole ビルド時に sys.stdout が None でもクラッシュしないよう log_config=None を指定
        uv_config = uvicorn.Config(
            app_main.app,
            host=host,
            port=port,
            log_config=None,
            access_log=False,
            ws_ping_interval=20.0,
            ws_ping_timeout=20.0,
            **ssl_kwargs,
        )
        self._server = uvicorn.Server(uv_config)
        self._server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

        def _run() -> None:
            try:
                assert self._server is not None
                self._server.run()
            except Exception as exc:
                self.last_error = str(exc)

        self._thread = threading.Thread(target=_run, daemon=True, name="UvicornServer")
        self._thread.start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._server = None
        self._thread = None


class CastServerApp:
    """PC キャスト操作サーバーのデスクトップGUIアプリケーション。"""

    def __init__(self, start_minimized: bool = False) -> None:
        self._start_minimized = bool(start_minimized)
        self.controller = CastServerController()
        self.tunnel = CloudflareTunnelManager()
        self.network_summary: NetworkSummary | None = None
        self.interfaces: list[NetworkInterface] = []
        self._display_to_ip: dict[str, str] = {}
        self.ips: list[str] = ["127.0.0.1"]
        self._qr_photo: ImageTk.PhotoImage | None = None
        self._header_icon: ImageTk.PhotoImage | None = None
        self._win_icon: ImageTk.PhotoImage | None = None
        self._active_invite: str | None = None
        self._invite_expires_at: float = 0.0
        self._tunnel_busy: bool = False
        self._tunnel_was_running: bool = False
        self.audio_devices: list[AudioOutputDevice] = []
        self._audio_display_to_dev: dict[str, AudioOutputDevice] = {}
        self._recovered_audio_name: str | None = None
        self._audio_setup_busy: bool = False
        self.driver_statuses: dict[str, DriverStatus] = {}
        self._driver_busy: bool = False
        self._user_stopped_server: bool = False
        self._last_watchdog_restart: float = 0.0
        self._last_net_watch_ts: float = time.time()
        self._net_watch_busy: bool = False
        self._tray_icon = None
        self._tray_notified_once: bool = False
        self._tray_health_last_check: float = 0.0
        self._tray_health_checking: bool = False
        self._minimize_to_tray: bool = self._load_tray_pref()

        self.root = tk.Tk()
        # スプラッシュ完了までメインウィンドウは非表示
        self.root.withdraw()
        self.root.title("PC キャスト操作 サーバー")
        self.root.configure(bg=BG_MAIN)
        self.root.resizable(True, True)

        self._apply_window_icon()

        self._setup_styles()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        # 自動起動(--tray)時はスプラッシュを出さずにバックグラウンド初期化してトレイへ常駐
        if self._start_minimized and pystray is not None:
            _close_pyinstaller_splash()
            self.splash = None
            self.root.after(50, self._step_detect_network)
        elif _is_pyinstaller_splash_alive():
            # EXE実行時は PyInstaller のブートスプラッシュ1枚に統合し、2枚目のロード画面を出さない
            self.splash = None
            _update_pyinstaller_splash(0.40, "アプリ初期化中...")
            self.root.after(80, self._step_detect_network)
        else:
            # 開発環境（Python直接実行時）のみ Tkinter スプラッシュを使用
            self.splash = AnimatedSplash(self.root)
            self.root.after(160, self._step_detect_network)

    def _apply_window_icon(self) -> None:
        ico_path = ASSETS_DIR / "app_icon.ico"
        png_path = ASSETS_DIR / "app_icon.png"
        if ico_path.exists():
            try:
                self.root.iconbitmap(default=str(ico_path))
            except Exception:
                pass
        if png_path.exists():
            try:
                im = Image.open(png_path)
                self._win_icon = ImageTk.PhotoImage(im.resize((64, 64), Image.Resampling.LANCZOS))
                self.root.iconphoto(True, self._win_icon)
                self._header_icon = ImageTk.PhotoImage(im.resize((36, 36), Image.Resampling.LANCZOS))
            except Exception:
                pass

    def _step_detect_network(self) -> None:
        if self.splash is not None:
            self.splash.set_progress(0.45, "ネットワーク・VPN・音声デバイスを検出しています...")
        else:
            _update_pyinstaller_splash(0.55, "ネットワーク・音声検出中...")

        def _worker() -> None:
            recovered = audio_isolation_manager.recover_from_crash()
            summary = detect_network()
            devices = list_playback_devices()
            audio_isolation_manager.remember_physical_default(devices)
            driver_statuses = get_all_driver_statuses()
            self.root.after(0, lambda: self._step_build_and_start(summary, devices, recovered, driver_statuses))

        threading.Thread(target=_worker, daemon=True).start()

    def _step_build_and_start(
        self,
        summary: NetworkSummary,
        devices: list[AudioOutputDevice],
        recovered_audio: str | None = None,
        driver_statuses: dict[str, DriverStatus] | None = None,
    ) -> None:
        self._recovered_audio_name = recovered_audio
        self.driver_statuses = driver_statuses or {}
        self._apply_network_summary(summary)
        self._apply_audio_devices(devices)
        if self.splash is not None:
            self.splash.set_progress(0.75, "映像・音声配信エンジンを起動しています...")
        else:
            _update_pyinstaller_splash(0.80, "サーバー起動中...")
        self._build_ui()
        self._start_server()
        if self._recovered_audio_name:
            self._set_footer(f"前回異常終了時の音声設定を自動復元しました（{self._recovered_audio_name}）")
        if self._start_minimized and pystray is not None:
            self._start_tray_icon()
            self._poll_status()
        else:
            if self._minimize_to_tray and pystray is not None:
                self._start_tray_icon()
            self.root.after(320, self._step_ready)

    def _apply_audio_devices(self, devices: list[AudioOutputDevice]) -> None:
        self.audio_devices = list(devices)
        self._audio_display_to_dev = {}
        for dev in self.audio_devices:
            label = dev.display_text
            # 同名ラベル衝突回避
            if label in self._audio_display_to_dev:
                label = f"{label} [{dev.id[-6:]}]"
            self._audio_display_to_dev[label] = dev

    def _apply_network_summary(self, summary: NetworkSummary) -> None:
        self.network_summary = summary
        self.interfaces = list(summary.interfaces)
        self.ips = summary.ips
        self._display_to_ip = {iface.display_text: iface.ip for iface in self.interfaces}
        mdns_host = get_mdns_hostname()
        if mdns_host:
            self._display_to_ip[f"[固定名] {mdns_host}"] = mdns_host
        if not self._display_to_ip:
            self._display_to_ip = {"[ローカル] 127.0.0.1": "127.0.0.1"}

    def _tray_pref_path(self) -> Path:
        from app.paths import get_shared_data_dir

        return get_shared_data_dir() / "app_behavior.json"

    def _load_tray_pref(self) -> bool:
        try:
            p = self._tray_pref_path()
            if p.exists():
                data = json.loads(p.read_text(encoding="utf-8"))
                return bool(data.get("minimize_to_tray", True))
        except Exception:
            pass
        return True

    def _save_tray_pref(self, enabled: bool) -> None:
        try:
            self._tray_pref_path().write_text(
                json.dumps({"minimize_to_tray": bool(enabled)}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _step_ready(self) -> None:
        if self.splash is not None:
            self.splash.set_progress(0.95, "QRコードと画面を準備しています...")
            self.root.after(280, lambda: self.splash.finish(self._show_main_window))
        else:
            _update_pyinstaller_splash(1.0, "準備完了！")
            self.root.after(150, self._show_main_window)

    def _show_main_window(self) -> None:
        _close_pyinstaller_splash()
        try:
            self.root.attributes("-alpha", 0.0)
        except Exception:
            pass
        self.root.deiconify()
        _enable_windows_dark_titlebar(self.root)
        self._fade_in_main(0.0)
        self._poll_status()

    def _fade_in_main(self, alpha: float) -> None:
        alpha = min(1.0, alpha + 0.14)
        try:
            self.root.attributes("-alpha", alpha)
        except Exception:
            return
        if alpha < 1.0:
            self.root.after(16, lambda: self._fade_in_main(alpha))

    def _setup_styles(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(
            "Dark.TCombobox",
            fieldbackground=BG_INPUT,
            background=BG_CARD,
            foreground=FG_TEXT,
            bordercolor=BORDER,
            arrowcolor=FG_TEXT,
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("readonly", BG_INPUT)],
            foreground=[("readonly", FG_TEXT)],
            selectbackground=[("readonly", BG_INPUT)],
            selectforeground=[("readonly", FG_TEXT)],
        )

    def _make_button(
        self,
        parent: tk.Widget,
        text: str,
        command,
        bg: str = "#334155",
        hover_bg: str = "#475569",
        fg: str = FG_TEXT,
        font: tuple = ("Yu Gothic UI", 9, "bold"),
        padx: int = 12,
        pady: int = 6,
    ) -> tk.Button:
        btn = tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=hover_bg,
            activeforeground=fg,
            relief=tk.FLAT,
            bd=0,
            cursor="hand2",
            font=font,
            padx=padx,
            pady=pady,
        )
        btn.bind("<Enter>", lambda _e: btn.configure(bg=hover_bg))
        btn.bind("<Leave>", lambda _e: btn.configure(bg=bg))
        return btn

    def _build_ui(self) -> None:
        # ヘッダーバー
        header = tk.Frame(self.root, bg=BG_CARD, height=64)
        header.pack(fill=tk.X)
        header.pack_propagate(False)

        brand_row = tk.Frame(header, bg=BG_CARD)
        brand_row.pack(side=tk.LEFT, padx=18, pady=10)

        if self._header_icon is not None:
            tk.Label(brand_row, image=self._header_icon, bg=BG_CARD).pack(side=tk.LEFT, padx=(0, 10))

        title_box = tk.Frame(brand_row, bg=BG_CARD)
        title_box.pack(side=tk.LEFT)
        tk.Label(
            title_box,
            text="PC キャスト操作",
            bg=BG_CARD,
            fg=FG_TEXT,
            font=("Yu Gothic UI", 14, "bold"),
        ).pack(anchor=tk.W)
        tk.Label(
            title_box,
            text="同一Wi-Fi内のiPad・スマホ・PCブラウザから画面表示＆操作",
            bg=BG_CARD,
            fg=FG_MUTED,
            font=("Yu Gothic UI", 8),
        ).pack(anchor=tk.W)

        self.status_badge = tk.Label(
            header,
            text="● 起動中...",
            bg="#14532d",
            fg="#bbf7d0",
            font=("Yu Gothic UI", 9, "bold"),
            padx=12,
            pady=5,
        )
        self.status_badge.pack(side=tk.RIGHT, padx=(6, 18))

        self.vpn_badge = tk.Label(
            header,
            text="VPN検出中",
            bg="#78350f",
            fg="#fde68a",
            font=("Yu Gothic UI", 8, "bold"),
            padx=10,
            pady=5,
        )
        if self.network_summary and self.network_summary.vpn_active:
            self.vpn_badge.pack(side=tk.RIGHT, padx=(0, 4))

        # メイン2カラム領域
        body = tk.Frame(self.root, bg=BG_MAIN)
        body.pack(fill=tk.BOTH, expand=True, padx=18, pady=16)

        # 左カラム：QRコードカード
        left_card = tk.Frame(body, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1)
        left_card.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 14))

        tk.Label(
            left_card,
            text="iPad・スマホで読み取り",
            bg=BG_CARD,
            fg=FG_TEXT,
            font=("Yu Gothic UI", 10, "bold"),
        ).pack(pady=(14, 8), padx=16)

        self.qr_label = tk.Label(left_card, bg="#ffffff", bd=6, relief=tk.FLAT)
        self.qr_label.pack(padx=20, pady=(0, 10))

        self.qr_caption = tk.Label(
            left_card,
            text="カメラでQRを読み取るとブラウザが開きます\n（承認済み端末はそのまま接続可能）",
            bg=BG_CARD,
            fg=FG_MUTED,
            font=("Yu Gothic UI", 8),
            justify=tk.CENTER,
        )
        self.qr_caption.pack(pady=(0, 14))

        # 右カラム：接続情報・PIN・操作ボタン
        right = tk.Frame(body, bg=BG_MAIN)
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        url_card = tk.Frame(right, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1)
        url_card.pack(fill=tk.X, pady=(0, 10))

        url_header = tk.Frame(url_card, bg=BG_CARD)
        url_header.pack(fill=tk.X, padx=14, pady=(10, 4))
        tk.Label(
            url_header,
            text="接続 URL（物理LAN優先・ネットワーク選択）",
            bg=BG_CARD,
            fg=FG_MUTED,
            font=("Yu Gothic UI", 9),
        ).pack(side=tk.LEFT)
        self._make_button(
            url_header,
            "再スキャン",
            self._rescan_network,
            bg="#334155",
            hover_bg="#475569",
            font=("Yu Gothic UI", 8, "bold"),
            padx=8,
            pady=2,
        ).pack(side=tk.RIGHT)

        url_row = tk.Frame(url_card, bg=BG_CARD)
        url_row.pack(fill=tk.X, padx=14, pady=(0, 8))

        combo_values = list(self._display_to_ip.keys())
        self.ip_var = tk.StringVar(value=combo_values[0])
        self.ip_combo = ttk.Combobox(
            url_row,
            textvariable=self.ip_var,
            values=combo_values,
            state="readonly",
            style="Dark.TCombobox",
            width=22,
            font=("Consolas", 9),
        )
        self.ip_combo.pack(side=tk.LEFT, padx=(0, 8))
        self.ip_combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_url_and_qr())

        tk.Label(url_row, text="ポート:", bg=BG_CARD, fg=FG_MUTED, font=("Yu Gothic UI", 9)).pack(side=tk.LEFT)
        self.port_var = tk.StringVar(value=str(config.port))
        self.port_entry = tk.Entry(
            url_row,
            textvariable=self.port_var,
            width=6,
            bg=BG_INPUT,
            fg=FG_TEXT,
            insertbackground=FG_TEXT,
            relief=tk.FLAT,
            font=("Consolas", 10),
        )
        self.port_entry.pack(side=tk.LEFT, padx=(4, 8), ipady=3)

        self.https_var = tk.BooleanVar(value=config.use_https)
        self.https_chk = tk.Checkbutton(
            url_row,
            text="HTTPS (H.264高画質)",
            variable=self.https_var,
            command=self._on_https_toggle,
            bg=BG_CARD,
            fg="#86efac",
            selectcolor=BG_INPUT,
            activebackground=BG_CARD,
            activeforeground="#86efac",
            font=("Yu Gothic UI", 8, "bold"),
            cursor="hand2",
        )
        self.https_chk.pack(side=tk.LEFT)

        self.url_display = tk.Label(
            url_card,
            text="",
            bg=BG_INPUT,
            fg="#93c5fd",
            font=("Consolas", 11, "bold"),
            anchor=tk.W,
            padx=10,
            pady=6,
        )
        self.url_display.pack(fill=tk.X, padx=14, pady=(0, 8))

        url_btn_row = tk.Frame(url_card, bg=BG_CARD)
        url_btn_row.pack(fill=tk.X, padx=14, pady=(0, 8))
        self._make_button(
            url_btn_row,
            "新規端末の招待URL発行 (1回限り)",
            self._issue_one_time_url,
            bg="#059669",
            hover_bg="#047857",
        ).pack(side=tk.LEFT, padx=(0, 6))
        self._make_button(url_btn_row, "URLをコピー", self._copy_url, bg=ACCENT, hover_bg=ACCENT_HOVER).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        self._make_button(url_btn_row, "開く", self._open_browser).pack(side=tk.LEFT, padx=(0, 6))
        self._make_button(
            url_btn_row,
            "HTTPS警告を消す",
            self._open_cert_guide_dialog,
            bg="#0284c7",
            hover_bg="#0369a1",
        ).pack(side=tk.LEFT)

        vpn_row = tk.Frame(url_card, bg=BG_CARD)
        vpn_row.pack(fill=tk.X, padx=14, pady=(0, 12))
        self.tunnel_btn = self._make_button(
            vpn_row,
            "VPN迂回URLを有効化",
            self._toggle_tunnel,
            bg="#7c3aed",
            hover_bg="#6d28d9",
        )
        self.tunnel_btn.pack(side=tk.LEFT, padx=(0, 10))
        self.tunnel_status_label = tk.Label(
            vpn_row,
            text="キャスト元VPN＋キャスト先通常回線でも接続可能",
            bg=BG_CARD,
            fg=FG_MUTED,
            font=("Yu Gothic UI", 8),
            anchor=tk.W,
        )
        self.tunnel_status_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

        pin_card = tk.Frame(right, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1)
        pin_card.pack(fill=tk.X, pady=(0, 12))

        tk.Label(
            pin_card,
            text="認証 PIN コード（ブラウザ接続時に入力）",
            bg=BG_CARD,
            fg=FG_MUTED,
            font=("Yu Gothic UI", 9),
        ).pack(anchor=tk.W, padx=14, pady=(10, 4))

        pin_row = tk.Frame(pin_card, bg=BG_CARD)
        pin_row.pack(fill=tk.X, padx=14, pady=(0, 12))

        self.pin_label = tk.Label(
            pin_row,
            text=config.pin,
            bg=BG_INPUT,
            fg="#fde047",
            font=("Consolas", 20, "bold"),
            padx=14,
            pady=4,
        )
        self.pin_label.pack(side=tk.LEFT, padx=(0, 10))

        self._make_button(pin_row, "コピー", self._copy_pin).pack(side=tk.LEFT, padx=(0, 6))
        self._make_button(pin_row, "再生成", self._regen_pin).pack(side=tk.LEFT, padx=(0, 6))
        self._make_button(pin_row, "変更", self._custom_pin).pack(side=tk.LEFT, padx=(0, 6))
        self.trusted_btn = self._make_button(
            pin_row,
            f"認証済み端末 ({config.trusted_device_count()}台)",
            self._show_trusted_devices_dialog,
            bg="#0f766e",
            hover_bg="#0d9488",
            padx=10,
        )
        self.trusted_btn.pack(side=tk.RIGHT)

        # 音声遮断設定カード（キャスト中はPC本体の音を消してキャスト先のみ出力）
        audio_card = tk.Frame(right, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1)
        audio_card.pack(fill=tk.X, pady=(0, 12))

        audio_top = tk.Frame(audio_card, bg=BG_CARD)
        audio_top.pack(fill=tk.X, padx=14, pady=(8, 4))

        self.isolate_audio_var = tk.BooleanVar(value=audio_isolation_manager.enabled)
        self.isolate_audio_chk = tk.Checkbutton(
            audio_top,
            text="キャスト中はPC本体の音声を遮断（キャスト先のみ出力）",
            variable=self.isolate_audio_var,
            command=self._on_audio_isolate_toggle,
            bg=BG_CARD,
            fg="#fde68a",
            selectcolor=BG_INPUT,
            activebackground=BG_CARD,
            activeforeground="#fde68a",
            font=("Yu Gothic UI", 8, "bold"),
            cursor="hand2",
        )
        self.isolate_audio_chk.pack(side=tk.LEFT)

        self._make_button(
            audio_top,
            "導入ガイド",
            self._show_vbcable_guide,
            bg="#334155",
            hover_bg="#475569",
            font=("Yu Gothic UI", 8, "bold"),
            padx=8,
            pady=2,
        ).pack(side=tk.RIGHT)

        audio_row = tk.Frame(audio_card, bg=BG_CARD)
        audio_row.pack(fill=tk.X, padx=14, pady=(0, 8))

        tk.Label(audio_row, text="切替先:", bg=BG_CARD, fg=FG_MUTED, font=("Yu Gothic UI", 8)).pack(
            side=tk.LEFT, padx=(0, 6)
        )

        audio_labels = list(self._audio_display_to_dev.keys()) or ["(出力デバイスなし)"]
        initial_audio_label = self._pick_initial_audio_label(audio_labels)
        self.audio_target_var = tk.StringVar(value=initial_audio_label)
        self.audio_target_combo = ttk.Combobox(
            audio_row,
            textvariable=self.audio_target_var,
            values=audio_labels,
            state="readonly",
            style="Dark.TCombobox",
            width=26,
            font=("Yu Gothic UI", 8),
        )
        self.audio_target_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.audio_target_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_audio_target_changed())

        self._make_button(
            audio_row,
            "再検出",
            self._rescan_audio_devices,
            bg="#334155",
            hover_bg="#475569",
            font=("Yu Gothic UI", 8, "bold"),
            padx=8,
            pady=2,
        ).pack(side=tk.LEFT, padx=(0, 4))

        self.audio_restore_btn = self._make_button(
            audio_row,
            "元に戻す",
            self._restore_audio_now,
            bg="#475569",
            hover_bg="#64748b",
            font=("Yu Gothic UI", 8, "bold"),
            padx=8,
            pady=2,
        )
        self.audio_restore_btn.pack(side=tk.LEFT)

        self.audio_status_label = tk.Label(
            audio_card,
            text="",
            bg=BG_CARD,
            fg=FG_MUTED,
            font=("Yu Gothic UI", 8),
            anchor=tk.W,
        )
        self.audio_status_label.pack(fill=tk.X, padx=14, pady=(0, 8))

        # 初期選択をマネージャーへ反映
        self._sync_audio_manager_config()
        self._update_audio_status_ui()

        # 仮想ドライバ管理カード（バーチャルディスプレイ同梱・バーチャルスピーカーは公式DL案内）
        drv_card = tk.Frame(right, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1)
        drv_card.pack(fill=tk.X, pady=(0, 12))

        drv_header = tk.Frame(drv_card, bg=BG_CARD)
        drv_header.pack(fill=tk.X, padx=14, pady=(8, 4))
        tk.Label(
            drv_header,
            text="仮想ドライバ（モニターOFF用・音声遮断用）",
            bg=BG_CARD,
            fg=FG_MUTED,
            font=("Yu Gothic UI", 8, "bold"),
        ).pack(side=tk.LEFT)

        self.drv_refresh_btn = self._make_button(
            drv_header,
            "再確認",
            self._refresh_driver_statuses,
            bg="#334155",
            hover_bg="#475569",
            font=("Yu Gothic UI", 8, "bold"),
            padx=8,
            pady=2,
        )
        self.drv_refresh_btn.pack(side=tk.RIGHT)

        self._drv_widgets: dict[str, dict[str, tk.Widget]] = {}

        # 1. 仮想ディスプレイ行（アプリ同梱・ワンクリック導入対応）
        disp_row = tk.Frame(drv_card, bg=BG_CARD)
        disp_row.pack(fill=tk.X, padx=14, pady=(0, 6))

        tk.Label(
            disp_row,
            text="仮想ディスプレイ",
            bg=BG_CARD,
            fg=FG_TEXT,
            font=("Yu Gothic UI", 8, "bold"),
            width=14,
            anchor=tk.W,
        ).pack(side=tk.LEFT)

        disp_badge = tk.Label(
            disp_row,
            text="確認中...",
            bg=BG_INPUT,
            fg=FG_MUTED,
            font=("Yu Gothic UI", 8, "bold"),
            padx=8,
            pady=2,
        )
        disp_badge.pack(side=tk.LEFT, padx=(0, 8))

        disp_rm_btn = self._make_button(
            disp_row,
            "削除",
            lambda: self._confirm_uninstall_driver("display"),
            bg="#475569",
            hover_bg=RED_HOVER,
            font=("Yu Gothic UI", 8, "bold"),
            padx=8,
            pady=2,
        )
        disp_rm_btn.pack(side=tk.RIGHT)

        disp_toggle_btn = self._make_button(
            disp_row,
            "ON/OFF",
            lambda: self._toggle_driver_enabled("display"),
            bg="#334155",
            hover_bg="#475569",
            font=("Yu Gothic UI", 8, "bold"),
            padx=8,
            pady=2,
        )
        disp_toggle_btn.pack(side=tk.RIGHT, padx=(0, 4))

        disp_install_btn = self._make_button(
            disp_row,
            "導入",
            lambda: self._run_driver_action("install", "display"),
            bg=ACCENT,
            hover_bg=ACCENT_HOVER,
            font=("Yu Gothic UI", 8, "bold"),
            padx=10,
            pady=2,
        )
        disp_install_btn.pack(side=tk.RIGHT, padx=(0, 4))

        self._drv_widgets["display"] = {
            "badge": disp_badge,
            "install": disp_install_btn,
            "toggle": disp_toggle_btn,
            "remove": disp_rm_btn,
        }

        # 2. 仮想スピーカー行（ライセンス上同梱不可のため公式ダウンロードページを案内）
        aud_row = tk.Frame(drv_card, bg=BG_CARD)
        aud_row.pack(fill=tk.X, padx=14, pady=(0, 6))

        tk.Label(
            aud_row,
            text="仮想スピーカー",
            bg=BG_CARD,
            fg=FG_TEXT,
            font=("Yu Gothic UI", 8, "bold"),
            width=14,
            anchor=tk.W,
        ).pack(side=tk.LEFT)

        self.virtual_audio_badge = tk.Label(
            aud_row,
            text="確認中...",
            bg=BG_INPUT,
            fg=FG_MUTED,
            font=("Yu Gothic UI", 8, "bold"),
            padx=8,
            pady=2,
        )
        self.virtual_audio_badge.pack(side=tk.LEFT, padx=(0, 8))

        self.virtual_audio_dl_btn = self._make_button(
            aud_row,
            "ダウンロードページを開く",
            self._open_virtual_audio_download_dialog,
            bg="#0284c7",
            hover_bg="#0369a1",
            font=("Yu Gothic UI", 8, "bold"),
            padx=10,
            pady=2,
        )
        self.virtual_audio_dl_btn.pack(side=tk.RIGHT)

        hide_row = tk.Frame(drv_card, bg=BG_CARD)
        hide_row.pack(fill=tk.X, padx=14, pady=(2, 2))
        self.hide_screen_var = tk.BooleanVar(value=display_privacy_manager.enabled)
        self.hide_screen_chk = tk.Checkbutton(
            hide_row,
            text="キャスト中はPC本体の画面を隠す（物理モニターOFF・切断で自動復元）",
            variable=self.hide_screen_var,
            command=self._on_hide_screen_toggle,
            bg=BG_CARD,
            fg="#fde68a",
            selectcolor=BG_INPUT,
            activebackground=BG_CARD,
            activeforeground="#fde68a",
            font=("Yu Gothic UI", 8, "bold"),
            cursor="hand2",
        )
        self.hide_screen_chk.pack(side=tk.LEFT)
        self._make_button(
            hide_row,
            "画面を戻す",
            self._restore_host_screen_now,
            bg="#475569",
            hover_bg="#64748b",
            font=("Yu Gothic UI", 8, "bold"),
            padx=8,
            pady=2,
        ).pack(side=tk.RIGHT)
        display_privacy_manager.set_status_callback(self._on_display_privacy_status_changed)

        dpi_row = tk.Frame(drv_card, bg=BG_CARD)
        dpi_row.pack(fill=tk.X, padx=14, pady=(0, 3))
        tk.Label(
            dpi_row,
            text="仮想画面の文字サイズ（DPI拡大率）:",
            bg=BG_CARD,
            fg=FG_MUTED,
            font=("Yu Gothic UI", 8),
        ).pack(side=tk.LEFT)
        self._dpi_label_to_val = {
            "100% (標準)": 100,
            "125%": 125,
            "150% (iPad推奨)": 150,
            "175%": 175,
            "200% (特大)": 200,
        }
        self._dpi_val_to_label = {v: k for k, v in self._dpi_label_to_val.items()}
        cur_dpi_label = self._dpi_val_to_label.get(
            display_privacy_manager.virtual_dpi_scale, "150% (iPad推奨)"
        )
        self.virtual_dpi_var = tk.StringVar(value=cur_dpi_label)
        self.virtual_dpi_combo = ttk.Combobox(
            dpi_row,
            textvariable=self.virtual_dpi_var,
            values=list(self._dpi_label_to_val.keys()),
            state="readonly",
            width=16,
            font=("Yu Gothic UI", 8),
        )
        self.virtual_dpi_combo.pack(side=tk.LEFT, padx=(6, 0))
        self.virtual_dpi_combo.bind("<<ComboboxSelected>>", self._on_virtual_dpi_change)

        vdd_auto_row = tk.Frame(drv_card, bg=BG_CARD)
        vdd_auto_row.pack(fill=tk.X, padx=14, pady=(0, 6))
        self.vdd_auto_off_var = tk.BooleanVar(value=virtual_display_auto_manager.auto_off_on_disconnect)
        self.vdd_auto_off_chk = tk.Checkbutton(
            vdd_auto_row,
            text="キャスト切断時に仮想ディスプレイを自動でOFFにする（再接続で自動ON）",
            variable=self.vdd_auto_off_var,
            command=self._on_vdd_auto_off_toggle,
            bg=BG_CARD,
            fg="#bae6fd",
            selectcolor=BG_INPUT,
            activebackground=BG_CARD,
            activeforeground="#bae6fd",
            font=("Yu Gothic UI", 8),
            cursor="hand2",
        )
        self.vdd_auto_off_chk.pack(side=tk.LEFT)
        virtual_display_auto_manager.set_status_callback(self._on_vdd_auto_status_changed)

        self._update_driver_ui()

        # 常時接続待機オプション行（スリープ抑止・タスクトレイ常駐）
        keepalive_row = tk.Frame(right, bg=BG_MAIN)
        keepalive_row.pack(fill=tk.X, pady=(0, 8))

        self.prevent_sleep_var = tk.BooleanVar(value=power_keepalive_manager.enabled)
        tk.Checkbutton(
            keepalive_row,
            text="起動中はPCのスリープを防ぐ（画面消灯は許可）",
            variable=self.prevent_sleep_var,
            command=self._on_prevent_sleep_toggle,
            bg=BG_MAIN,
            fg="#86efac",
            selectcolor=BG_INPUT,
            activebackground=BG_MAIN,
            activeforeground="#86efac",
            font=("Yu Gothic UI", 8),
            cursor="hand2",
        ).pack(side=tk.LEFT, padx=(0, 12))

        self.minimize_tray_var = tk.BooleanVar(value=self._minimize_to_tray)
        tk.Checkbutton(
            keepalive_row,
            text="「×」でトレイ常駐",
            variable=self.minimize_tray_var,
            command=self._on_minimize_tray_toggle,
            bg=BG_MAIN,
            fg="#cbd5e1",
            selectcolor=BG_INPUT,
            activebackground=BG_MAIN,
            activeforeground="#cbd5e1",
            font=("Yu Gothic UI", 8),
            cursor="hand2",
        ).pack(side=tk.LEFT, padx=(0, 10))

        self.auto_startup_var = tk.BooleanVar(value=is_startup_enabled())
        tk.Checkbutton(
            keepalive_row,
            text="Windows起動時に自動起動",
            variable=self.auto_startup_var,
            command=self._on_auto_startup_toggle,
            bg=BG_MAIN,
            fg="#93c5fd",
            selectcolor=BG_INPUT,
            activebackground=BG_MAIN,
            activeforeground="#93c5fd",
            font=("Yu Gothic UI", 8),
            cursor="hand2",
        ).pack(side=tk.LEFT)

        # Windows サービス管理行（Windows Hello / UAC / ロック画面対応）
        svc_row = tk.Frame(right, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1)
        svc_row.pack(fill=tk.X, pady=(0, 8))

        self._service_busy = False
        self._service_mode = False
        self._service_clients = 0
        self._svc_progress_dlg: tk.Toplevel | None = None
        self._svc_progress_after_id: str | None = None
        self.service_status_label = tk.Label(
            svc_row,
            text="Windowsサービス: 確認中...",
            bg=BG_CARD,
            fg=FG_MUTED,
            font=("Yu Gothic UI", 8),
            anchor=tk.W,
            padx=10,
            pady=6,
        )
        self.service_status_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.service_action_btn = self._make_button(
            svc_row,
            "サービス登録 (Hello/UAC対応)",
            self._on_toggle_windows_service,
            bg="#0284c7",
            hover_bg="#0369a1",
            font=("Yu Gothic UI", 8, "bold"),
            padx=10,
            pady=4,
        )
        self.service_action_btn.pack(side=tk.RIGHT, padx=(4, 6), pady=4)

        self.service_update_btn = self._make_button(
            svc_row,
            "サービス更新",
            self._on_update_windows_service,
            bg="#059669",
            hover_bg="#047857",
            font=("Yu Gothic UI", 8, "bold"),
            padx=10,
            pady=4,
        )
        self._refresh_service_ui()

        ctrl_row = tk.Frame(right, bg=BG_MAIN)
        ctrl_row.pack(fill=tk.X)

        self.toggle_btn = self._make_button(
            ctrl_row,
            "サーバーを停止",
            self._toggle_server,
            bg=RED,
            hover_bg=RED_HOVER,
            font=("Yu Gothic UI", 10, "bold"),
            padx=18,
            pady=9,
        )
        self.toggle_btn.pack(side=tk.LEFT, padx=(0, 10))

        self._make_button(
            ctrl_row,
            "VPN / 接続診断",
            self._show_help,
            padx=12,
            pady=9,
        ).pack(side=tk.RIGHT)

        self.footer_var = tk.StringVar(value="準備完了")
        footer = tk.Label(
            self.root,
            textvariable=self.footer_var,
            bg="#090e1a",
            fg=FG_MUTED,
            font=("Yu Gothic UI", 8),
            anchor=tk.W,
            padx=16,
            pady=5,
        )
        footer.pack(fill=tk.X, side=tk.BOTTOM)

        self._refresh_url_and_qr()
        self._fit_window_geometry()

    def _fit_window_geometry(self) -> None:
        """高DPI環境でも文字やボタンが見切れないよう必要サイズを自動計算して中央配置する。"""
        self.root.update_idletasks()
        req_w = self.root.winfo_reqwidth() + 28
        req_h = self.root.winfo_reqheight() + 18
        scr_w = self.root.winfo_screenwidth()
        scr_h = self.root.winfo_screenheight()
        win_w = min(max(840, req_w), max(640, scr_w - 40))
        win_h = min(max(640, req_h), max(500, scr_h - 60))
        pos_x = max(0, (scr_w - win_w) // 2)
        pos_y = max(0, (scr_h - win_h) // 2)
        self.root.minsize(win_w, win_h)
        self.root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")

    def _selected_ip(self) -> str:
        selected = self.ip_var.get()
        return self._display_to_ip.get(selected, selected or "127.0.0.1")

    def _current_url(self) -> str:
        if self.tunnel.is_running and self.tunnel.public_url:
            base = self.tunnel.public_url
        else:
            ip = self._selected_ip()
            scheme = "https" if self.https_var.get() else "http"
            base = f"{scheme}://{ip}:{config.port}"
        if self._active_invite and config.is_invite_active(self._active_invite):
            return f"{base}/?invite={self._active_invite}"
        return base

    def _rescan_network(self) -> None:
        self._set_footer("ネットワークとVPN状態を再スキャンしています...")

        def _worker() -> None:
            summary = detect_network()
            self.root.after(0, lambda: self._on_network_rescanned(summary))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_network_rescanned(self, summary: NetworkSummary) -> None:
        old_ips = set(self.ips)
        prev_selected_ip = self._selected_ip()
        self._apply_network_summary(summary)

        combo_values = list(self._display_to_ip.keys())
        self.ip_combo.configure(values=combo_values)

        # 可能なら以前の選択を維持、ただしVPN IPが選ばれていて物理LANがあるなら物理LAN優先へ戻す
        matched_display = next((k for k, v in self._display_to_ip.items() if v == prev_selected_ip), None)
        if matched_display:
            self.ip_var.set(matched_display)
        else:
            self.ip_var.set(combo_values[0])

        # VPNバッジ更新
        if summary.vpn_active:
            if not self.vpn_badge.winfo_ismapped():
                self.vpn_badge.pack(side=tk.RIGHT, padx=(0, 4))
        else:
            if self.vpn_badge.winfo_ismapped():
                self.vpn_badge.pack_forget()

        # 新しいIPが増えた場合、HTTPSモードならTLS証明書SANを更新するため再起動
        new_ips = set(self.ips)
        if self.controller.is_running and config.use_https and new_ips != old_ips:
            self._stop_server(user_requested=False)
            self._start_server()
            self._set_footer("ネットワーク構成の変化を検出し、HTTPS証明書を更新して再起動しました")
        else:
            self._refresh_url_and_qr()
            vpn_note = f"（VPN検出: {', '.join(summary.vpn_names)}）" if summary.vpn_active else "（VPNなし）"
            self._set_footer(f"ネットワークを再スキャンしました {vpn_note}")

    def _toggle_tunnel(self) -> None:
        if self._tunnel_busy:
            return
        if self.tunnel.is_running:
            self._stop_tunnel()
            return

        if not self.controller.is_running:
            messagebox.showwarning("サーバー停止中", "先にサーバーを開始してからVPN迂回URLを有効化してください。", parent=self.root)
            return

        self._tunnel_busy = True
        self._update_tunnel_ui(starting=True)

        port = config.port
        use_https = config.use_https

        def _on_status(msg: str) -> None:
            self.root.after(0, lambda m=msg: self._on_tunnel_progress(m))

        def _worker() -> None:
            try:
                url = self.tunnel.start(port=port, use_https=use_https, on_status=_on_status)
                self.root.after(0, lambda: self._on_tunnel_started(url))
            except Exception as exc:
                err_msg = str(exc)
                self.root.after(0, lambda: self._on_tunnel_failed(err_msg))

        threading.Thread(target=_worker, daemon=True, name="TunnelStarter").start()

    def _on_tunnel_progress(self, msg: str) -> None:
        self.tunnel_status_label.configure(text=msg, fg="#c4b5fd")
        self._set_footer(msg)

    def _on_tunnel_started(self, url: str) -> None:
        self._tunnel_busy = False
        self._tunnel_was_running = True
        self._update_tunnel_ui()
        self._refresh_url_and_qr()
        self._set_footer(f"VPN迂回URLを有効化しました（通常回線から接続可能）: {url}")

    def _on_tunnel_failed(self, err_msg: str) -> None:
        self._tunnel_busy = False
        self._tunnel_was_running = False
        self._update_tunnel_ui()
        self._set_footer("VPN迂回URLの起動に失敗しました")
        messagebox.showerror("VPN迂回URLエラー", err_msg, parent=self.root)

    def _stop_tunnel(self, silent: bool = False) -> None:
        self.tunnel.stop()
        self._tunnel_busy = False
        self._tunnel_was_running = False
        self._update_tunnel_ui()
        self._refresh_url_and_qr()
        if not silent:
            self._set_footer("VPN迂回URLを停止し、LAN直接接続モードへ戻しました")

    def _update_tunnel_ui(self, starting: bool = False) -> None:
        if starting:
            self.tunnel_btn.configure(text="VPN迂回URLを準備中...", bg="#5b21b6", activebackground="#5b21b6")
            self.tunnel_btn.bind("<Enter>", lambda _e: self.tunnel_btn.configure(bg="#5b21b6"))
            self.tunnel_btn.bind("<Leave>", lambda _e: self.tunnel_btn.configure(bg="#5b21b6"))
            self.tunnel_status_label.configure(text="トンネルを確立しています...", fg="#c4b5fd")
        elif self.tunnel.is_running and self.tunnel.public_url:
            self.tunnel_btn.configure(text="VPN迂回URLを停止", bg="#b45309", activebackground="#92400e")
            self.tunnel_btn.bind("<Enter>", lambda _e: self.tunnel_btn.configure(bg="#92400e"))
            self.tunnel_btn.bind("<Leave>", lambda _e: self.tunnel_btn.configure(bg="#b45309"))
            self.tunnel_status_label.configure(text="● 迂回トンネル稼働中（通常回線・別Wi-Fiから接続OK）", fg="#c4b5fd")
        else:
            self.tunnel_btn.configure(text="VPN迂回URLを有効化", bg="#7c3aed", activebackground="#6d28d9")
            self.tunnel_btn.bind("<Enter>", lambda _e: self.tunnel_btn.configure(bg="#6d28d9"))
            self.tunnel_btn.bind("<Leave>", lambda _e: self.tunnel_btn.configure(bg="#7c3aed"))
            self.tunnel_status_label.configure(text="キャスト元VPN＋キャスト先通常回線でも接続可能", fg=FG_MUTED)

    def _call_service_api(self, method: str, path: str, payload: dict | None = None) -> dict | None:
        """稼働中の Windows サービスワーカーへローカル管理 API（127.0.0.1）リクエストを送る。"""
        rt = read_runtime_state()
        if not rt or not rt.get("admin_key"):
            return None
        scheme = "https" if rt.get("use_https", True) else "http"
        port = int(rt.get("port", config.port))
        url = f"{scheme}://127.0.0.1:{port}{path}"
        headers = {"X-Admin-Key": str(rt["admin_key"])}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        ctx = ssl._create_unverified_context() if scheme == "https" else None
        try:
            with urllib.request.urlopen(req, context=ctx, timeout=3.0) as res:
                return json.loads(res.read().decode("utf-8"))
        except Exception:
            return None

    def _refresh_service_ui(self) -> None:
        """Windows サービスの登録・稼働状態を UI に反映する。"""
        if not hasattr(self, "service_status_label"):
            return
        st = get_service_status()
        installed = bool(st.get("installed"))
        running = bool(st.get("running"))
        if running:
            self.service_status_label.configure(
                text="Windowsサービス: 稼働中（Windows Hello・UAC・ロック画面対応）",
                fg="#6ee7b7",
            )
            self.service_action_btn.configure(text="サービス解除", bg=RED, activebackground=RED_HOVER)
            self.service_action_btn.bind("<Enter>", lambda _e: self.service_action_btn.configure(bg=RED_HOVER))
            self.service_action_btn.bind("<Leave>", lambda _e: self.service_action_btn.configure(bg=RED))
            if hasattr(self, "service_update_btn"):
                self.service_update_btn.pack(side=tk.RIGHT, padx=(0, 4), pady=4)
        elif installed:
            self.service_status_label.configure(
                text="Windowsサービス: 登録済み（停止中）",
                fg="#fcd34d",
            )
            self.service_action_btn.configure(text="サービス解除", bg=RED, activebackground=RED_HOVER)
            self.service_action_btn.bind("<Enter>", lambda _e: self.service_action_btn.configure(bg=RED_HOVER))
            self.service_action_btn.bind("<Leave>", lambda _e: self.service_action_btn.configure(bg=RED))
            if hasattr(self, "service_update_btn"):
                self.service_update_btn.pack(side=tk.RIGHT, padx=(0, 4), pady=4)
        else:
            self.service_status_label.configure(
                text="Windowsサービス: 未登録（登録すると Hello/UAC/ロック画面も操作可）",
                fg=FG_MUTED,
            )
            self.service_action_btn.configure(text="サービス登録 (Hello/UAC対応)", bg="#0284c7", activebackground="#0369a1")
            self.service_action_btn.bind("<Enter>", lambda _e: self.service_action_btn.configure(bg="#0369a1"))
            self.service_action_btn.bind("<Leave>", lambda _e: self.service_action_btn.configure(bg="#0284c7"))
            if hasattr(self, "service_update_btn"):
                self.service_update_btn.pack_forget()

    def _sync_from_service_runtime(self) -> bool:
        """稼働中サービスのランタイム状態（PIN・ポート・接続数）を GUI 表示へ同期する。"""
        rt = read_runtime_state()
        if not rt:
            return False
        pin = str(rt.get("pin") or "")
        if pin and pin != config.pin:
            config.pin = pin
            if hasattr(self, "pin_label"):
                self.pin_label.configure(text=pin)
        port = int(rt.get("port") or config.port)
        if port != config.port:
            config.port = port
            if hasattr(self, "port_var"):
                self.port_var.set(str(port))
        use_https = bool(rt.get("use_https", True))
        if use_https != config.use_https:
            config.use_https = use_https
            if hasattr(self, "https_var"):
                self.https_var.set(use_https)
        self._service_clients = int(rt.get("clients") or 0)
        return True

    def _show_service_progress_dialog(self, title: str, heading: str, detail: str) -> None:
        """サービス登録・解除の実行中に完了まで分かりやすく進捗を表示するモーダルダイアログを開く。"""
        self._close_service_progress_dialog()

        dlg = tk.Toplevel(self.root)
        dlg.withdraw()
        dlg.title(title)
        dlg.configure(bg=BG_MAIN)
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.protocol("WM_DELETE_WINDOW", lambda: None)

        tk.Frame(dlg, bg=ACCENT, height=4).pack(fill=tk.X)

        body = tk.Frame(dlg, bg=BG_MAIN, padx=22, pady=16)
        body.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            body,
            text=heading,
            bg=BG_MAIN,
            fg=FG_TEXT,
            font=("Yu Gothic UI", 12, "bold"),
            anchor=tk.W,
        ).pack(fill=tk.X, pady=(0, 8))

        tk.Label(
            body,
            text=detail,
            bg=BG_MAIN,
            fg="#cbd5e1",
            font=("Yu Gothic UI", 9),
            justify=tk.LEFT,
            anchor=tk.W,
        ).pack(fill=tk.X, pady=(0, 14))

        bar_h = 10
        bar_canvas = tk.Canvas(
            body,
            width=460,
            height=bar_h,
            bg=BG_INPUT,
            highlightthickness=1,
            highlightbackground=BORDER,
        )
        bar_canvas.pack(fill=tk.X, pady=(0, 8))
        seg_w = 120
        bar_rect = bar_canvas.create_rectangle(0, 0, seg_w, bar_h, fill=CYAN, outline="")

        elapsed_var = tk.StringVar(value="処理中...（経過 0秒）")
        tk.Label(
            body,
            textvariable=elapsed_var,
            bg=BG_MAIN,
            fg=FG_MUTED,
            font=("Yu Gothic UI", 8),
            anchor=tk.E,
        ).pack(fill=tk.X)

        # 高DPI環境でも文字が見切れないよう、実際の必要サイズから自動で幅・高さを決定する
        dlg.update_idletasks()
        w = max(dlg.winfo_reqwidth() + 12, 520)
        h = max(dlg.winfo_reqheight() + 8, 210)
        self.root.update_idletasks()
        rx = self.root.winfo_rootx()
        ry = self.root.winfo_rooty()
        rw = max(self.root.winfo_width(), w)
        rh = max(self.root.winfo_height(), h)
        x = max(0, rx + (rw - w) // 2)
        y = max(0, ry + (rh - h) // 2)
        dlg.geometry(f"{w}x{h}+{x}+{y}")
        _enable_windows_dark_titlebar(dlg)
        dlg.deiconify()

        start_ts = time.perf_counter()
        pos = [0]
        direction = [1]

        def _tick() -> None:
            if self._svc_progress_dlg is None:
                return
            try:
                if not dlg.winfo_exists():
                    return
                cur_w = max(bar_canvas.winfo_width(), 460)
                cur_seg = min(seg_w, max(60, cur_w // 4))
                pos[0] += direction[0] * 10
                if pos[0] + cur_seg >= cur_w:
                    pos[0] = cur_w - cur_seg
                    direction[0] = -1
                elif pos[0] <= 0:
                    pos[0] = 0
                    direction[0] = 1
                bar_canvas.coords(bar_rect, pos[0], 0, pos[0] + cur_seg, bar_h)
                sec = int(time.perf_counter() - start_ts)
                elapsed_var.set(f"処理中...（経過 {sec}秒）")
                self._svc_progress_after_id = dlg.after(40, _tick)
            except Exception:
                pass

        self._svc_progress_dlg = dlg
        try:
            dlg.grab_set()
        except Exception:
            pass
        dlg.update_idletasks()
        self._svc_progress_after_id = dlg.after(40, _tick)

    def _close_service_progress_dialog(self) -> None:
        """サービス操作の進捗ダイアログを安全に閉じる。"""
        dlg = self._svc_progress_dlg
        after_id = self._svc_progress_after_id
        self._svc_progress_dlg = None
        self._svc_progress_after_id = None
        if dlg is not None:
            if after_id is not None:
                try:
                    dlg.after_cancel(after_id)
                except Exception:
                    pass
            try:
                dlg.grab_release()
            except Exception:
                pass
            try:
                dlg.destroy()
            except Exception:
                pass

    def _on_toggle_windows_service(self) -> None:
        if self._service_busy:
            return
        st = get_service_status()
        installed = bool(st.get("installed"))

        if not installed:
            if not messagebox.askyesno(
                "Windows サービスの登録",
                "本アプリを Windows サービス（SYSTEM権限）として登録・起動します。\n\n"
                "・Windows Hello の PIN 入力・UAC・ロック画面を iPad から操作できるようになります。\n"
                "・EXE は自動的に C:\\Program Files\\PCCastServer\\ へコピーされ、PC 起動時に自動常駐します。\n"
                "・初回のみ管理者権限の確認（UAC）が表示されます。\n\n"
                "登録を実行しますか？",
                parent=self.root,
            ):
                return
            # ポート衝突を防ぐためローカルサーバーを先に停止
            if self.controller.is_running:
                self._stop_server(user_requested=True)
            action = "install"
            busy_msg = "Windows サービスを登録・起動しています（UAC確認を許可してください）..."
            dlg_title = "Windows サービス登録中..."
            dlg_heading = "Windows サービスを登録・起動しています"
            dlg_detail = (
                "C:\\Program Files\\PCCastServer\\ への配置とサービス起動を行っています。\n"
                "管理者権限の確認画面（UAC）が表示された場合は「はい」を押してください。\n"
                "完了するまでこのままお待ちください。"
            )
        else:
            if not messagebox.askyesno(
                "Windows サービスの解除",
                "Windows サービスを停止・削除し、通常のポータブル動作に戻します。\nよろしいですか？",
                parent=self.root,
            ):
                return
            action = "uninstall"
            busy_msg = "Windows サービスを停止・削除しています（UAC確認を許可してください）..."
            dlg_title = "Windows サービス解除中..."
            dlg_heading = "Windows サービスを停止・解除しています"
            dlg_detail = (
                "バックグラウンドサービスの停止と登録解除を行っています。\n"
                "管理者権限の確認画面（UAC）が表示された場合は「はい」を押してください。\n"
                "完了するまでこのままお待ちください。"
            )

        self._service_busy = True
        self.service_action_btn.configure(state=tk.DISABLED)
        self._set_footer(busy_msg)
        self._show_service_progress_dialog(dlg_title, dlg_heading, dlg_detail)

        def _worker() -> None:
            ok, msg = run_elevated_service_action(action)
            self.root.after(0, lambda: self._on_service_action_done(action, ok, msg))

        threading.Thread(target=_worker, daemon=True, name="WinServiceAction").start()

    def _on_update_windows_service(self) -> None:
        """稼働中・登録済みの Windows サービスを解除せず直接最新版 EXE へ上書き更新する（UAC 1回のみ）。"""
        if self._service_busy:
            return
        if not messagebox.askyesno(
            "Windows サービスの更新",
            "登録済みの Windows サービスを、現在起動中の最新版アプリで上書き更新します。\n\n"
            "・更新中（約3〜5秒）だけ一時的に切断され、完了後に自動で再起動・再接続します。\n"
            "・管理者権限の確認（UAC）が 1 回だけ表示されます。\n\n"
            "サービスを更新しますか？",
            parent=self.root,
        ):
            return
        self._service_busy = True
        self.service_action_btn.configure(state=tk.DISABLED)
        if hasattr(self, "service_update_btn"):
            self.service_update_btn.configure(state=tk.DISABLED)
        self._set_footer("Windows サービスを最新版へ更新しています（UAC確認を許可してください）...")
        self._show_service_progress_dialog(
            "Windows サービス更新中...",
            "Windows サービスを最新版へ更新しています",
            "旧サービスの停止・最新 EXE の配置・再起動を行っています。\n"
            "管理者権限の確認画面（UAC）が表示された場合は「はい」を押してください。\n"
            "完了するまでこのままお待ちください。",
        )

        def _worker() -> None:
            ok, msg = run_elevated_service_action("install")
            self.root.after(0, lambda: self._on_service_action_done("install", ok, msg))

        threading.Thread(target=_worker, daemon=True, name="WinServiceUpdate").start()

    def _on_service_action_done(self, action: str, ok: bool, msg: str) -> None:
        self._close_service_progress_dialog()
        self._service_busy = False
        self.service_action_btn.configure(state=tk.NORMAL)
        if hasattr(self, "service_update_btn"):
            self.service_update_btn.configure(state=tk.NORMAL)
        self._refresh_service_ui()
        if ok:
            if action == "install":
                self._service_mode = True
                self._sync_from_service_runtime()
                self._refresh_url_and_qr()
                self._update_controls_ui()
                self._set_footer("Windows サービスが稼働しました（管理コンソールモード）")
                messagebox.showinfo("サービス登録完了", msg, parent=self.root)
            else:
                self._service_mode = False
                self._service_clients = 0
                self._start_server()
                self._set_footer("Windows サービスを解除し、通常モードで再起動しました")
                messagebox.showinfo("サービス解除完了", msg, parent=self.root)
        else:
            self._set_footer(f"サービス操作失敗: {msg}")
            messagebox.showwarning("サービス操作", msg, parent=self.root)
            if action == "install" and not is_service_running() and not self.controller.is_running:
                self._start_server()

    def _issue_one_time_url(self) -> None:
        if self._service_mode:
            res = self._call_service_api("POST", "/api/local/invite")
            if not res or not res.get("ok"):
                messagebox.showwarning("招待URL発行", "サービスから招待URLを発行できませんでした。", parent=self.root)
                return
            invite = str(res["invite"])
            expires_at = float(res.get("expiresAt") or (time.time() + 300.0))
        else:
            invite, expires_at = config.create_invite_token(ttl_seconds=300.0)
        self._active_invite = invite
        self._invite_expires_at = expires_at
        self._refresh_url_and_qr()
        url = self._current_url()
        self.root.clipboard_clear()
        self.root.clipboard_append(url)
        self._set_footer("新規端末の招待URL（1回限り・5分間有効）を発行してコピーしました！")

    def _on_https_toggle(self) -> None:
        config.use_https = bool(self.https_var.get())
        had_tunnel = self.tunnel.is_running
        if had_tunnel:
            self._stop_tunnel(silent=True)
        self._refresh_url_and_qr()
        if self.controller.is_running:
            self._stop_server()
            self._start_server()
            extra = "（VPN迂回URLは一度停止しました。必要なら再度有効化してください）" if had_tunnel else ""
            self._set_footer(
                ("HTTPS モード（H.264高画質対応）で再起動しました" if config.use_https else "HTTP モードで再起動しました")
                + extra
            )

    def _refresh_url_and_qr(self) -> None:
        url = self._current_url()
        is_invite = bool(self._active_invite and config.is_invite_active(self._active_invite))
        is_tunnel = bool(self.tunnel.is_running and self.tunnel.public_url)
        display_color = "#6ee7b7" if is_invite else ("#c4b5fd" if is_tunnel else "#93c5fd")
        self.url_display.configure(
            text=url if len(url) <= 50 else url[:47] + "...",
            fg=display_color,
        )
        if is_invite:
            remain = max(0, int(self._invite_expires_at - time.time()))
            mm, ss = divmod(remain, 60)
            prefix = "★ VPN迂回・新規端末招待QR" if is_tunnel else "★ 新規端末の招待QR（1回限り）"
            self.qr_caption.configure(
                text=f"{prefix}\n（残り {mm}:{ss:02d} / 初回登録で自動失効）",
                fg="#6ee7b7",
            )
        elif is_tunnel:
            self.qr_caption.configure(
                text="★ VPN迂回トンネルQR\n（通常回線のiPad・PCから接続可）",
                fg="#c4b5fd",
            )
        else:
            self.qr_caption.configure(
                text="カメラでQRを読み取るとブラウザが開きます\n（承認済み端末はそのまま接続可能）",
                fg=FG_MUTED,
            )
        try:
            qr = qrcode.QRCode(box_size=6, border=2)
            qr.add_data(url)
            qr.make(fit=True)
            img = qr.make_image(fill_color="#0f172a", back_color="#ffffff").convert("RGB")
            img = img.resize((190, 190))
            self._qr_photo = ImageTk.PhotoImage(img)
            self.qr_label.configure(image=self._qr_photo)
        except Exception:
            pass

    def _set_footer(self, msg: str) -> None:
        self.footer_var.set(msg)

    def _copy_url(self) -> None:
        url = self._current_url()
        self.root.clipboard_clear()
        self.root.clipboard_append(url)
        self._set_footer(f"URL をコピーしました: {url}")

    def _open_browser(self) -> None:
        scheme = "https" if self.https_var.get() else "http"
        webbrowser.open(f"{scheme}://localhost:{config.port}")

    def _open_cert_guide_dialog(self) -> None:
        """ブラウザの「危険なページ」警告を消すためのローカルルートCA導入ダイアログを表示する。"""
        info = get_ca_cert_info()
        ip = self._selected_ip()
        scheme = "https" if self.https_var.get() else "http"
        cert_url = f"{scheme}://{ip}:{config.port}/cert"

        dlg = tk.Toplevel(self.root)
        dlg.title("HTTPS 警告を消す（ローカル証明書セットアップ）")
        dlg.configure(bg=BG_MAIN)
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.grab_set()

        wrap = tk.Frame(dlg, bg=BG_MAIN)
        wrap.pack(fill=tk.BOTH, expand=True, padx=16, pady=14)

        tk.Label(
            wrap,
            text="🔒 ブラウザの「危険なページ」警告を消す（ローカルCA証明書）",
            bg=BG_MAIN,
            fg=FG_TEXT,
            font=("Yu Gothic UI", 11, "bold"),
            anchor=tk.W,
        ).pack(fill=tk.X, pady=(0, 6))

        tk.Label(
            wrap,
            text=(
                "本アプリは高速な H.264 配信のため HTTPS 接続を使用します。\n"
                "以下のローカルルート証明書を初回だけ端末に登録すると、以降は IP が変わっても警告なしで接続できます。"
            ),
            bg=BG_MAIN,
            fg=FG_MUTED,
            font=("Yu Gothic UI", 8),
            justify=tk.LEFT,
            anchor=tk.W,
        ).pack(fill=tk.X, pady=(0, 10))

        # --- セクション1: このPC（Windows）へのワンクリック登録 ---
        win_card = tk.Frame(wrap, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1)
        win_card.pack(fill=tk.X, pady=(0, 10))

        tk.Label(
            win_card,
            text="1. この PC のブラウザ（Chrome / Edge）の警告を消す",
            bg=BG_CARD,
            fg=FG_TEXT,
            font=("Yu Gothic UI", 9, "bold"),
            anchor=tk.W,
        ).pack(fill=tk.X, padx=12, pady=(10, 4))

        win_status_var = tk.StringVar(value="登録状態を確認中...")
        win_status_label = tk.Label(
            win_card,
            textvariable=win_status_var,
            bg=BG_CARD,
            fg=FG_MUTED,
            font=("Yu Gothic UI", 8),
            anchor=tk.W,
        )
        win_status_label.pack(fill=tk.X, padx=12, pady=(0, 6))

        win_btn_row = tk.Frame(win_card, bg=BG_CARD)
        win_btn_row.pack(fill=tk.X, padx=12, pady=(0, 10))

        def _refresh_win_status() -> None:
            def _check() -> None:
                installed = is_ca_installed_on_local_windows()

                def _apply() -> None:
                    if not dlg.winfo_exists():
                        return
                    if installed:
                        win_status_var.set("状態: ✅ この PC に登録済み（ブラウザ再起動後に警告が消えます）")
                        win_status_label.configure(fg="#86efac")
                    else:
                        win_status_var.set("状態: 未登録（下のボタンから管理者権限なしで登録できます）")
                        win_status_label.configure(fg="#fde047")

                self.root.after(0, _apply)

            threading.Thread(target=_check, daemon=True).start()

        def _install_local() -> None:
            install_btn.configure(state=tk.DISABLED, text="登録確認中...")

            def _worker() -> None:
                ok, msg = install_ca_on_local_windows()

                def _done() -> None:
                    if not dlg.winfo_exists():
                        return
                    install_btn.configure(state=tk.NORMAL, text="この PC に証明書を登録")
                    if ok:
                        messagebox.showinfo("証明書登録完了", msg, parent=dlg)
                        self._set_footer("この PC の信頼済みルート証明書に登録しました")
                    else:
                        messagebox.showwarning("証明書登録", msg, parent=dlg)
                    _refresh_win_status()

                self.root.after(0, _done)

            threading.Thread(target=_worker, daemon=True).start()

        def _open_cert_folder() -> None:
            try:
                os.startfile(str(get_ca_cert_dir()))
            except Exception as exc:
                messagebox.showerror("エラー", f"フォルダを開けませんでした: {exc}", parent=dlg)

        install_btn = self._make_button(
            win_btn_row,
            "この PC に証明書を登録",
            _install_local,
            bg="#059669",
            hover_bg="#047857",
        )
        install_btn.pack(side=tk.LEFT, padx=(0, 8))
        self._make_button(
            win_btn_row,
            "証明書フォルダを開く (.cer)",
            _open_cert_folder,
        ).pack(side=tk.LEFT)

        _refresh_win_status()

        # --- セクション2: iPad / スマホ / 他 PC 向け QR ＆ 手順 ---
        dev_card = tk.Frame(wrap, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1)
        dev_card.pack(fill=tk.X, pady=(0, 10))

        tk.Label(
            dev_card,
            text="2. iPad / iPhone / Android / 他 PC の警告を消す",
            bg=BG_CARD,
            fg=FG_TEXT,
            font=("Yu Gothic UI", 9, "bold"),
            anchor=tk.W,
        ).pack(fill=tk.X, padx=12, pady=(10, 6))

        dev_body = tk.Frame(dev_card, bg=BG_CARD)
        dev_body.pack(fill=tk.X, padx=12, pady=(0, 10))

        qr_holder = tk.Label(dev_body, bg="#ffffff")
        qr_holder.pack(side=tk.LEFT, padx=(0, 12), pady=2)
        try:
            qr = qrcode.QRCode(box_size=5, border=2)
            qr.add_data(cert_url)
            qr.make(fit=True)
            img = qr.make_image(fill_color="#0f172a", back_color="#ffffff").convert("RGB").resize((150, 150))
            dlg._cert_qr_photo = ImageTk.PhotoImage(img)  # type: ignore[attr-defined]
            qr_holder.configure(image=dlg._cert_qr_photo)  # type: ignore[attr-defined]
        except Exception:
            qr_holder.configure(text="QR生成不可", bg=BG_INPUT, fg=FG_MUTED, width=18, height=8)

        guide_col = tk.Frame(dev_body, bg=BG_CARD)
        guide_col.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        tk.Label(
            guide_col,
            text=f"証明書セットアップ URL:\n{cert_url}",
            bg=BG_INPUT,
            fg="#93c5fd",
            font=("Consolas", 8),
            justify=tk.LEFT,
            anchor=tk.W,
            padx=8,
            pady=5,
        ).pack(fill=tk.X, pady=(0, 6))

        tk.Label(
            guide_col,
            text=(
                "【iPad / iPhone (Safari)】\n"
                "① QR を開く（初回だけ「詳細を表示→閲覧」を押す）\n"
                "②「証明書をダウンロード」→「許可」\n"
                "③ 設定 → プロファイルをインストール\n"
                "④ 設定 → 一般 → 情報 → 証明書信頼設定 で ON\n\n"
                "【他 Windows / Android / Mac】\n"
                "上記 URL から .cer をダウンロードし、\n"
                "画面の案内どおり信頼済み CA に追加してください。"
            ),
            bg=BG_CARD,
            fg=FG_TEXT,
            font=("Yu Gothic UI", 8),
            justify=tk.LEFT,
            anchor=tk.W,
        ).pack(fill=tk.X)

        dev_btn_row = tk.Frame(dev_card, bg=BG_CARD)
        dev_btn_row.pack(fill=tk.X, padx=12, pady=(0, 10))

        def _copy_cert_url() -> None:
            self.root.clipboard_clear()
            self.root.clipboard_append(cert_url)
            self._set_footer(f"証明書セットアップ URL をコピーしました: {cert_url}")

        self._make_button(
            dev_btn_row,
            "証明書URLをコピー",
            _copy_cert_url,
            bg=ACCENT,
            hover_bg=ACCENT_HOVER,
        ).pack(side=tk.LEFT, padx=(0, 8))
        self._make_button(
            dev_btn_row,
            "ブラウザでガイドを開く",
            lambda: webbrowser.open(f"{scheme}://localhost:{config.port}/cert"),
        ).pack(side=tk.LEFT)

        tk.Label(
            wrap,
            text=f"CA名: {info['common_name']}  /  有効期限: {info['expires_at']} まで",
            bg=BG_MAIN,
            fg=FG_MUTED,
            font=("Consolas", 8),
            anchor=tk.W,
        ).pack(fill=tk.X, pady=(0, 8))

        self._make_button(wrap, "閉じる", dlg.destroy).pack(anchor=tk.E)

    def _copy_pin(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(config.pin)
        self._set_footer("PIN コードをコピーしました")

    def _regen_pin(self) -> None:
        if self._service_mode:
            res = self._call_service_api("POST", "/api/local/pin", {})
            if res and res.get("pin"):
                new_pin = str(res["pin"])
                config.pin = new_pin
                self.pin_label.configure(text=new_pin)
                self._set_footer("サービス側の PIN コードを再生成しました")
                return
        new_pin = config.regenerate_pin(6)
        self.pin_label.configure(text=new_pin)
        self._set_footer("新しい PIN コードを生成しました（既存接続は再認証が必要です）")

    def _custom_pin(self) -> None:
        entered = simpledialog.askstring(
            "PINコードの変更",
            "新しいPINコード（4〜12桁の数字など）を入力してください:",
            initialvalue=config.pin,
            parent=self.root,
        )
        if entered and entered.strip():
            if self._service_mode:
                res = self._call_service_api("POST", "/api/local/pin", {"pin": entered.strip()})
                if res and res.get("pin"):
                    new_pin = str(res["pin"])
                    config.pin = new_pin
                    self.pin_label.configure(text=new_pin)
                    self._set_footer("サービス側の PIN コードを変更しました")
                    return
            new_pin = config.set_pin(entered)
            self.pin_label.configure(text=new_pin)
            self._set_footer("PIN コードを変更しました")

    def _start_server(self) -> None:
        # Windows サービスが既に稼働中なら二重起動せず管理コンソールモードへ接続する
        if is_service_running():
            self._service_mode = True
            self._user_stopped_server = False
            self._sync_from_service_runtime()
            self.port_entry.configure(state=tk.DISABLED)
            self._refresh_service_ui()
            self._refresh_url_and_qr()
            self._set_footer(f"Windows サービス稼働中（コンソールモード）: {self._current_url()}")
            self._update_controls_ui()
            return

        self._service_mode = False
        try:
            port = int(self.port_var.get().strip())
            if not (1024 <= port <= 65535):
                raise ValueError
        except ValueError:
            messagebox.showerror("ポート番号エラー", "ポート番号は 1024〜65535 の整数で指定してください。")
            return

        self._user_stopped_server = False
        config.port = port
        config.use_https = bool(self.https_var.get())
        self.port_entry.configure(state=tk.DISABLED)
        self.controller.start(config.host, port, use_https=config.use_https, local_ips=self.ips)
        if power_keepalive_manager.enabled:
            power_keepalive_manager.activate()
        self._refresh_url_and_qr()
        self._set_footer(f"サーバーを起動しました ({self._current_url()})")
        self._update_controls_ui()

    def _stop_server(self, user_requested: bool = True) -> None:
        if user_requested:
            self._user_stopped_server = True
        if self._service_mode and is_service_running():
            ok, msg = run_elevated_service_action("stop")
            if ok:
                self._service_mode = False
                self._service_clients = 0
                self.port_entry.configure(state=tk.NORMAL)
                self._refresh_service_ui()
                self._set_footer("Windows サービスを停止しました")
                self._update_controls_ui()
            else:
                self._set_footer(f"サービス停止に失敗: {msg}")
            return
        power_keepalive_manager.deactivate()
        if audio_isolation_manager.is_isolated:
            audio_isolation_manager.release_isolation()
            self._update_audio_status_ui()
        if self.tunnel.is_running:
            self._stop_tunnel(silent=True)
        self.controller.stop()
        self.port_entry.configure(state=tk.NORMAL)
        self._set_footer("サーバーを停止しました")
        self._update_controls_ui()

    def _toggle_server(self) -> None:
        if self._service_mode and is_service_running():
            self._stop_server()
        elif self.controller.is_running:
            self._stop_server()
        else:
            st = get_service_status()
            if st.get("installed") and not st.get("running"):
                ok, msg = run_elevated_service_action("start")
                if ok:
                    self._start_server()
                    return
                self._set_footer(f"サービス開始に失敗: {msg}")
            self._start_server()

    def _update_controls_ui(self) -> None:
        if self._service_mode and is_service_running():
            clients = self._service_clients
            if clients > 0:
                self.status_badge.configure(text=f"● サービス稼働・キャスト中 ({clients}台)", bg="#1d4ed8", fg="#dbeafe")
            else:
                self.status_badge.configure(text="● サービス稼働中（Hello/UAC対応）", bg="#065f46", fg="#a7f3d0")
            self.toggle_btn.configure(text="サービスを停止", bg=RED, activebackground=RED_HOVER)
            self.toggle_btn.bind("<Enter>", lambda _e: self.toggle_btn.configure(bg=RED_HOVER))
            self.toggle_btn.bind("<Leave>", lambda _e: self.toggle_btn.configure(bg=RED))
        elif self.controller.is_running:
            clients = app_main.active_client_count
            if clients > 0:
                self.status_badge.configure(text=f"● キャスト中 ({clients}台接続)", bg="#1d4ed8", fg="#dbeafe")
            else:
                self.status_badge.configure(text="● 稼働中（接続待機）", bg="#14532d", fg="#bbf7d0")
            self.toggle_btn.configure(text="サーバーを停止", bg=RED, activebackground=RED_HOVER)
            self.toggle_btn.bind("<Enter>", lambda _e: self.toggle_btn.configure(bg=RED_HOVER))
            self.toggle_btn.bind("<Leave>", lambda _e: self.toggle_btn.configure(bg=RED))
        else:
            self.status_badge.configure(text="● 停止中", bg="#334155", fg="#cbd5e1")
            self.toggle_btn.configure(text="サーバーを開始", bg=GREEN, activebackground="#16a34a")
            self.toggle_btn.bind("<Enter>", lambda _e: self.toggle_btn.configure(bg="#16a34a"))
            self.toggle_btn.bind("<Leave>", lambda _e: self.toggle_btn.configure(bg=GREEN))

    def _poll_status(self) -> None:
        if self.controller.last_error:
            err = self.controller.last_error
            self.controller.last_error = None
            self.port_entry.configure(state=tk.NORMAL)
            messagebox.showerror("サーバー起動エラー", f"サーバーの起動に失敗しました。\n\n{err}")

        # 1回限りURLの残り時間表示・使用済み検知
        if self._active_invite:
            if config.is_invite_active(self._active_invite):
                remain = max(0, int(self._invite_expires_at - time.time()))
                mm, ss = divmod(remain, 60)
                is_tunnel = bool(self.tunnel.is_running and self.tunnel.public_url)
                prefix = "★ VPN迂回・新規端末招待QR" if is_tunnel else "★ 新規端末の招待QR（1回限り）"
                self.qr_caption.configure(
                    text=f"{prefix}\n（残り {mm}:{ss:02d} / 初回登録で自動失効）",
                    fg="#6ee7b7",
                )
            else:
                self._active_invite = None
                self._refresh_url_and_qr()
                self._set_footer("1回限りURLが使用または期限切れとなり自動失効しました")

        # 稼働中だったVPN迂回トンネルが予期せず終了した場合を検知して自動再起動を試行
        if self._tunnel_was_running and not self._tunnel_busy and not self.tunnel.is_running:
            self._tunnel_was_running = False
            self.tunnel.public_url = None
            self._update_tunnel_ui()
            self._refresh_url_and_qr()
            self._set_footer("VPN迂回トンネルが切断されました（必要なら再度有効化してください）")

        # タスクトレイアイコンの定期生存チェック（Explorer再起動・仮想ディスプレイ切替後の消失を自動復旧）
        self._maybe_check_tray_health()

        # サービスモード同期（稼働中サービスの PIN・接続数・停止検知を反映）
        if self._service_mode:
            if is_service_running():
                self._sync_from_service_runtime()
            else:
                self._service_mode = False
                self._service_clients = 0
                self._refresh_service_ui()
                self.port_entry.configure(state=tk.NORMAL)

        # サーバー死活監視（Watchdog）: 通常モードでユーザー手動停止でないのにサーバーが落ちていれば自動再起動
        now_ts = time.time()
        if (
            not self._service_mode
            and not self._user_stopped_server
            and not self.controller.is_running
            and (now_ts - self._last_watchdog_restart >= 5.0)
        ):
            self._last_watchdog_restart = now_ts
            self._set_footer("サーバーの停止を検知したため自動で再起動しています...")
            self._start_server()

        # 15秒ごとにネットワークIP変化を自動監視（Wi-Fi再接続・DHCP更新に自動追従）
        if (
            self.controller.is_running
            and not self._net_watch_busy
            and (now_ts - self._last_net_watch_ts >= 15.0)
        ):
            self._last_net_watch_ts = now_ts
            self._net_watch_busy = True

            def _watch_net() -> None:
                try:
                    summary = detect_network()
                    if set(summary.ips) != set(self.ips):
                        self.root.after(0, lambda s=summary: self._on_network_rescanned(s))
                except Exception:
                    pass
                finally:
                    self._net_watch_busy = False

            threading.Thread(target=_watch_net, daemon=True, name="NetWatch").start()

        # 認証済み端末ボタンの台数表示を更新
        if hasattr(self, "trusted_btn"):
            cnt = config.trusted_device_count()
            want_txt = f"認証済み端末 ({cnt}台)"
            if self.trusted_btn.cget("text") != want_txt:
                self.trusted_btn.configure(text=want_txt)

        self._update_controls_ui()
        self._update_audio_status_ui()
        self.root.after(700, self._poll_status)

    def _show_help(self) -> None:
        summary = self.network_summary or detect_network()
        report = build_vpn_diagnostics_text(
            summary=summary,
            port=config.port,
            tunnel_url=self.tunnel.public_url if self.tunnel.is_running else None,
        )

        dlg = tk.Toplevel(self.root)
        dlg.title("VPN / 接続診断 ＆ 接続ヒント")
        dlg.configure(bg=BG_MAIN)
        dlg.geometry("620x470")
        dlg.transient(self.root)
        dlg.grab_set()

        tk.Label(
            dlg,
            text="VPN / ネットワーク接続診断",
            bg=BG_MAIN,
            fg=FG_TEXT,
            font=("Yu Gothic UI", 12, "bold"),
            anchor=tk.W,
        ).pack(fill=tk.X, padx=16, pady=(14, 6))

        text_box = tk.Text(
            dlg,
            bg=BG_INPUT,
            fg=FG_TEXT,
            font=("Yu Gothic UI", 9),
            relief=tk.FLAT,
            wrap=tk.WORD,
            padx=12,
            pady=10,
        )
        text_box.pack(fill=tk.BOTH, expand=True, padx=16, pady=(0, 10))
        text_box.insert("1.0", report)
        text_box.configure(state=tk.DISABLED)

        btn_row = tk.Frame(dlg, bg=BG_MAIN)
        btn_row.pack(fill=tk.X, padx=16, pady=(0, 14))
        self._make_button(
            btn_row,
            f"ファイアウォール許可を追加 (ポート {config.port})",
            lambda: self._add_firewall_rule(dlg),
            bg="#059669",
            hover_bg="#047857",
            padx=12,
        ).pack(side=tk.LEFT)
        self._make_button(btn_row, "閉じる", dlg.destroy, bg=ACCENT, hover_bg=ACCENT_HOVER, padx=18).pack(side=tk.RIGHT)

    def _add_firewall_rule(self, parent_dlg: tk.Toplevel | None = None) -> None:
        ok, msg = add_firewall_allow_rule(config.port)
        self._set_footer(msg)
        if not ok:
            messagebox.showwarning("ファイアウォール設定", msg, parent=parent_dlg or self.root)

    def _show_trusted_devices_dialog(self) -> None:
        """認証済み端末一覧の確認・個別解除・一括解除ダイアログを表示する。"""
        dlg = tk.Toplevel(self.root)
        dlg.title("認証済み端末の管理（セキュリティ）")
        dlg.configure(bg=BG_MAIN)
        dlg.geometry("560x400")
        dlg.transient(self.root)
        dlg.grab_set()

        tk.Label(
            dlg,
            text="認証済み端末（アプリ再起動後もPINなしで再接続可能）",
            bg=BG_MAIN,
            fg=FG_TEXT,
            font=("Yu Gothic UI", 11, "bold"),
            anchor=tk.W,
        ).pack(fill=tk.X, padx=16, pady=(14, 4))

        tk.Label(
            dlg,
            text="不要な端末を「解除」すると即座に切断され、次回接続時にPIN入力が必要になります。",
            bg=BG_MAIN,
            fg=FG_MUTED,
            font=("Yu Gothic UI", 8),
            anchor=tk.W,
        ).pack(fill=tk.X, padx=16, pady=(0, 10))

        list_container = tk.Frame(dlg, bg=BG_INPUT, highlightbackground=BORDER, highlightthickness=1)
        list_container.pack(fill=tk.BOTH, expand=True, padx=16, pady=(0, 10))

        def _render_list() -> None:
            for w in list_container.winfo_children():
                w.destroy()
            if self._service_mode:
                res = self._call_service_api("GET", "/api/local/devices")
                devices = (res or {}).get("devices", []) if isinstance(res, dict) else config.list_trusted_devices()
            else:
                devices = config.list_trusted_devices()
            if not devices:
                tk.Label(
                    list_container,
                    text="現在、認証済みの端末はありません。\n（次回接続時にPINまたは1回限りURLで認証すると自動で登録されます）",
                    bg=BG_INPUT,
                    fg=FG_MUTED,
                    font=("Yu Gothic UI", 9),
                    justify=tk.CENTER,
                ).pack(expand=True, pady=40)
                return

            for dev in devices:
                row = tk.Frame(list_container, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1)
                row.pack(fill=tk.X, padx=8, pady=(8, 0))
                last_dt = datetime.datetime.fromtimestamp(dev["last_used_at"]).strftime("%m/%d %H:%M")
                info_txt = f"{dev['device_name']}   |   IP: {dev['last_ip'] or '不明'}   |   最終利用: {last_dt}"
                tk.Label(
                    row,
                    text=info_txt,
                    bg=BG_CARD,
                    fg=FG_TEXT,
                    font=("Yu Gothic UI", 9),
                    anchor=tk.W,
                    padx=10,
                    pady=8,
                ).pack(side=tk.LEFT, fill=tk.X, expand=True)

                did = dev["device_id"]

                def _revoke_one(target_id: str = did, name: str = dev["device_name"]) -> None:
                    if self._service_mode:
                        res = self._call_service_api("POST", "/api/local/devices/revoke", {"deviceId": target_id})
                        ok = bool(res and res.get("ok"))
                    else:
                        ok = config.revoke_device_by_id(target_id)
                    if ok:
                        self._set_footer(f"端末の認証を解除しました: {name}")
                        _render_list()

                self._make_button(
                    row,
                    "解除",
                    _revoke_one,
                    bg=RED,
                    hover_bg=RED_HOVER,
                    font=("Yu Gothic UI", 8, "bold"),
                    padx=10,
                    pady=4,
                ).pack(side=tk.RIGHT, padx=8, pady=6)

        def _revoke_all() -> None:
            if not self._service_mode and config.trusted_device_count() == 0:
                return
            if not messagebox.askyesno(
                "すべての認証を解除",
                "登録されているすべての端末の認証を解除し、接続中の端末も即座に切断します。\nよろしいですか？",
                parent=dlg,
            ):
                return
            if self._service_mode:
                res = self._call_service_api("POST", "/api/local/devices/revoke", {"all": True})
                cnt = int((res or {}).get("revoked") or 0)
            else:
                cnt = config.revoke_all_devices()
            self._set_footer(f"すべての認証済み端末（{cnt}台）を解除しました")
            _render_list()

        _render_list()

        btn_row = tk.Frame(dlg, bg=BG_MAIN)
        btn_row.pack(fill=tk.X, padx=16, pady=(0, 14))
        self._make_button(
            btn_row,
            "すべての端末を認証解除",
            _revoke_all,
            bg=RED,
            hover_bg=RED_HOVER,
            padx=14,
        ).pack(side=tk.LEFT)
        self._make_button(btn_row, "閉じる", dlg.destroy, bg=ACCENT, hover_bg=ACCENT_HOVER, padx=18).pack(side=tk.RIGHT)

    def _pick_initial_audio_label(self, labels: list[str]) -> str:
        best_virtual = pick_best_virtual_device(self.audio_devices)
        saved_id = audio_isolation_manager.target_device_id
        if saved_id:
            for lbl, dev in self._audio_display_to_dev.items():
                if dev.id == saved_id:
                    # 仮想ドライバがあるのに非仮想デバイスが保存されていた場合は最適仮想を優先
                    if best_virtual is not None and not dev.is_virtual:
                        break
                    return lbl
        # 最適仮想デバイス（標準2ch CABLE Input 最優先）があれば自動選択
        if best_virtual is not None:
            for lbl, dev in self._audio_display_to_dev.items():
                if dev.id == best_virtual.id:
                    return lbl
        return labels[0]

    def _sync_audio_manager_config(self) -> None:
        dev = self._audio_display_to_dev.get(self.audio_target_var.get())
        audio_isolation_manager.configure(
            enabled=bool(self.isolate_audio_var.get()),
            target_device_id=dev.id if dev else None,
            target_device_name=dev.name if dev else None,
        )

    def _on_audio_isolate_toggle(self) -> None:
        enabled = bool(self.isolate_audio_var.get())

        if enabled:
            if self._audio_setup_busy:
                return
            self._audio_setup_busy = True
            self.isolate_audio_chk.configure(state=tk.DISABLED)
            self._set_footer("仮想オーディオドライバを検出し、PCの音声設定を最適化しています...")

            is_casting = app_main.active_client_count > 0

            def _auto_setup_worker() -> None:
                result = audio_isolation_manager.optimize_audio_setup(is_casting=is_casting)
                self.root.after(0, lambda: self._on_audio_auto_setup_done(result))

            threading.Thread(target=_auto_setup_worker, daemon=True, name="AudioAutoSetup").start()
            return

        # チェック OFF 時：無効化を保存し、遮断中なら即座に元のスピーカー設定へ自動復元
        self._sync_audio_manager_config()
        if audio_isolation_manager.is_isolated:
            def _release() -> None:
                _ok, msg = audio_isolation_manager.release_isolation()
                self.root.after(0, lambda: (self._set_footer(msg), self._update_audio_status_ui()))

            threading.Thread(target=_release, daemon=True, name="AudioIsolateOff").start()
        else:
            self._set_footer("PC本体の音声遮断を無効にしました")
            self._update_audio_status_ui()

    def _on_audio_auto_setup_done(self, result: dict) -> None:
        self._audio_setup_busy = False
        self.isolate_audio_chk.configure(state=tk.NORMAL)

        devices: list[AudioOutputDevice] = result.get("devices") or []
        self._apply_audio_devices(devices)
        labels = list(self._audio_display_to_dev.keys()) or ["(出力デバイスなし)"]
        self.audio_target_combo.configure(values=labels)

        if not result.get("has_driver"):
            # 仮想ドライバ未導入：チェックを OFF に戻し、VB-Cable 公式ダウンロードページを案内
            self.isolate_audio_var.set(False)
            self.audio_target_var.set(labels[0])
            self._sync_audio_manager_config()
            self._update_audio_status_ui()
            self._set_footer("仮想オーディオドライバが未導入です")
            self._open_virtual_audio_download_dialog()
            return

        # 仮想ドライバ導入済み：自動選択された最適仮想デバイスを UI へ反映
        selected: AudioOutputDevice | None = result.get("selected_device")
        matched_lbl = next(
            (lbl for lbl, d in self._audio_display_to_dev.items() if selected and d.id == selected.id),
            labels[0],
        )
        self.audio_target_var.set(matched_lbl)
        self._update_audio_status_ui()
        self._set_footer(result.get("message") or "PCの音声設定を最適化しました")

    def _on_audio_target_changed(self) -> None:
        self._sync_audio_manager_config()
        dev = self._audio_display_to_dev.get(self.audio_target_var.get())
        if dev:
            self._set_footer(f"遮断時の切替先を「{dev.name}」に変更しました")
        self._update_audio_status_ui()

    def _rescan_audio_devices(self) -> None:
        self._set_footer("オーディオ出力デバイスを再検出しています...")

        def _worker() -> None:
            devices = list_playback_devices()
            self.root.after(0, lambda: self._on_audio_devices_rescanned(devices))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_audio_devices_rescanned(self, devices: list[AudioOutputDevice]) -> None:
        prev_dev = self._audio_display_to_dev.get(self.audio_target_var.get())
        prev_id = prev_dev.id if prev_dev else None
        self._apply_audio_devices(devices)
        labels = list(self._audio_display_to_dev.keys()) or ["(出力デバイスなし)"]
        self.audio_target_combo.configure(values=labels)

        # 仮想デバイスが新しく追加されていれば優先選択、そうでなければ以前の選択を維持
        virtual_label = next((lbl for lbl, d in self._audio_display_to_dev.items() if d.is_virtual), None)
        matched_prev = next((lbl for lbl, d in self._audio_display_to_dev.items() if d.id == prev_id), None)
        if virtual_label and (prev_dev is None or not prev_dev.is_virtual):
            self.audio_target_var.set(virtual_label)
        elif matched_prev:
            self.audio_target_var.set(matched_prev)
        else:
            self.audio_target_var.set(labels[0])

        self._sync_audio_manager_config()
        self._update_audio_status_ui()
        v_count = sum(1 for d in self.audio_devices if d.is_virtual)
        self._set_footer(f"出力デバイスを {len(self.audio_devices)} 件検出しました（仮想デバイス: {v_count} 件）")

    def _restore_audio_now(self) -> None:
        if not audio_isolation_manager.is_isolated:
            self._set_footer("現在PC本体の音声は遮断されていません")
            return

        def _worker() -> None:
            _ok, msg = audio_isolation_manager.release_isolation()
            self.root.after(0, lambda: (self._set_footer(msg), self._update_audio_status_ui()))

        threading.Thread(target=_worker, daemon=True).start()

    def _update_audio_status_ui(self) -> None:
        if not hasattr(self, "audio_status_label"):
            return
        if audio_isolation_manager.is_isolated:
            target = audio_isolation_manager.target_device_name or "仮想デバイス"
            self.audio_status_label.configure(
                text=f"● PC本体の音声を遮断中（切替先: {target} / 切断で自動復元）",
                fg="#86efac",
            )
        elif self.isolate_audio_var.get():
            target = audio_isolation_manager.target_device_name or "未選択"
            self.audio_status_label.configure(
                text=f"待機中：キャスト接続時に「{target}」へ自動切替します",
                fg="#fde68a",
            )
        else:
            has_virtual = any(d.is_virtual for d in self.audio_devices)
            if has_virtual:
                self.audio_status_label.configure(
                    text="仮想オーディオデバイス検出済み（チェックONでキャスト中のPC音を完全遮断）",
                    fg=FG_MUTED,
                )
            else:
                self.audio_status_label.configure(
                    text="仮想デバイス未検出：下の「ダウンロードページを開く」から VB-Cable を導入できます",
                    fg=FG_MUTED,
                )

    def _open_virtual_audio_download_dialog(self) -> None:
        """仮想スピーカー（VB-Cable）のダウンロードページ案内ダイアログを表示し、OKで公式ページを開く。"""
        open_download = messagebox.askyesno(
            "仮想スピーカー（VB-Cable）のダウンロード",
            "仮想スピーカー（VB-Cable）はライセンスの都合上、本アプリには同梱されていません。\n\n"
            "キャスト中に PC 本体のスピーカーから音を出さない（音声遮断）機能を使う場合は、\n"
            "VB-Audio 公式サイトから無料の「VB-Cable」をダウンロードしてインストールしてください。\n\n"
            f"公式ダウンロードページをブラウザで開きますか？\n({VB_CABLE_DOWNLOAD_URL})\n\n"
            "※インストール後は、右上の「再確認」を押してから音声遮断チェックを ON にしてください。",
            parent=self.root,
        )
        if open_download:
            webbrowser.open(VB_CABLE_DOWNLOAD_URL)
            self._set_footer("VB-Cable の公式ダウンロードページをブラウザで開きました")

    def _update_driver_ui(self) -> None:
        if not hasattr(self, "_drv_widgets"):
            return
        for key, widgets in self._drv_widgets.items():
            st = self.driver_statuses.get(key)
            badge: tk.Label = widgets["badge"]  # type: ignore[assignment]
            install_btn: tk.Button = widgets["install"]  # type: ignore[assignment]
            toggle_btn: tk.Button = widgets["toggle"]  # type: ignore[assignment]
            rm_btn: tk.Button = widgets["remove"]  # type: ignore[assignment]

            if st is None:
                badge.configure(text="確認中...", bg=BG_INPUT, fg=FG_MUTED)
            elif not st.bundled:
                badge.configure(text="同梱ファイルなし", bg="#7f1d1d", fg="#fecaca")
            elif not st.installed:
                badge.configure(text="未導入", bg=BG_INPUT, fg=FG_MUTED)
            elif not st.enabled:
                badge.configure(text="導入済み (OFF)", bg="#78350f", fg="#fde68a")
            elif st.problem_code != 0:
                badge.configure(text=f"要確認 (コード {st.problem_code})", bg="#7f1d1d", fg="#fecaca")
            else:
                badge.configure(text="導入済み (ON)", bg="#14532d", fg="#bbf7d0")

            busy = self._driver_busy
            if st is None or not st.bundled:
                install_btn.configure(state=tk.DISABLED)
                toggle_btn.configure(state=tk.DISABLED, text="ON/OFF")
                rm_btn.configure(state=tk.DISABLED)
            elif not st.installed:
                install_btn.configure(state=tk.DISABLED if busy else tk.NORMAL, text="導入")
                toggle_btn.configure(state=tk.DISABLED, text="OFFにする")
                rm_btn.configure(state=tk.DISABLED)
            else:
                install_btn.configure(state=tk.DISABLED if busy else tk.NORMAL, text="再適用")
                toggle_btn.configure(
                    state=tk.DISABLED if busy else tk.NORMAL,
                    text="OFFにする" if st.enabled else "ONにする",
                )
                rm_btn.configure(state=tk.DISABLED if busy else tk.NORMAL)

        # 仮想スピーカー（VB-Cable等）は現在の再生デバイス一覧から導入有無を判定
        if hasattr(self, "virtual_audio_badge"):
            best_v = pick_best_virtual_device(getattr(self, "audio_devices", None))
            if best_v is not None:
                self.virtual_audio_badge.configure(text="導入済み", bg="#14532d", fg="#bbf7d0")
            else:
                self.virtual_audio_badge.configure(text="未導入（別途DL）", bg=BG_INPUT, fg=FG_MUTED)

        if hasattr(self, "drv_refresh_btn"):
            self.drv_refresh_btn.configure(state=tk.DISABLED if self._driver_busy else tk.NORMAL)

    def _refresh_driver_statuses(self) -> None:
        if self._driver_busy:
            return
        self._set_footer("仮想ドライバ・オーディオデバイスの状態を確認しています...")

        def _worker() -> None:
            statuses = get_all_driver_statuses()
            devices = list_playback_devices()
            self.root.after(0, lambda: self._on_driver_statuses_refreshed(statuses, devices))

        threading.Thread(target=_worker, daemon=True, name="DriverStatusScan").start()

    def _on_driver_statuses_refreshed(
        self,
        statuses: dict[str, DriverStatus],
        devices: list[AudioOutputDevice] | None = None,
    ) -> None:
        self.driver_statuses = statuses
        if devices is not None:
            self._apply_audio_devices(devices)
            labels = list(self._audio_display_to_dev.keys()) or ["(出力デバイスなし)"]
            if hasattr(self, "audio_target_combo"):
                self.audio_target_combo.configure(values=labels)
            self._update_audio_status_ui()
        self._update_driver_ui()
        d_txt = statuses["display"].summary_text if "display" in statuses else "-"
        a_txt = "導入済み" if pick_best_virtual_device(getattr(self, "audio_devices", None)) else "未導入"
        self._set_footer(f"ドライバ状態を確認しました（仮想ディスプレイ: {d_txt} / 仮想スピーカー: {a_txt}）")

    def _toggle_driver_enabled(self, key: str) -> None:
        st = self.driver_statuses.get(key)
        if not st or not st.installed:
            return
        action = "disable" if st.enabled else "enable"
        self._run_driver_action(action, key)

    def _confirm_uninstall_driver(self, key: str) -> None:
        label = "バーチャルディスプレイ" if key == "display" else "バーチャルスピーカー"
        ok = messagebox.askyesno(
            f"{label}を削除",
            f"同梱の「{label}」をWindowsからアンインストールしますか？\n"
            "（管理者権限の許可ダイアログが表示されます）",
            parent=self.root,
        )
        if ok:
            self._run_driver_action("uninstall", key)

    def _run_driver_action(
        self,
        action: str,
        target: str,
        auto_enable_audio_isolate: bool = False,
    ) -> None:
        if self._driver_busy:
            return
        self._driver_busy = True
        self._update_driver_ui()

        action_labels = {
            "install": "導入",
            "uninstall": "削除",
            "enable": "有効化",
            "disable": "無効化",
        }
        target_labels = {
            "display": "バーチャルディスプレイ",
            "audio": "バーチャルスピーカー",
            "all": "バーチャルディスプレイ・スピーカー",
        }
        self._set_footer(
            f"{target_labels.get(target, target)}を{action_labels.get(action, action)}しています（UAC許可をお待ちください）..."
        )

        def _worker() -> None:
            if target in ("display", "all"):
                virtual_display_auto_manager.mark_manual_change()
            if action == "install":
                res = install_driver(target)
            elif action == "uninstall":
                res = uninstall_driver(target)
            elif action == "enable":
                res = set_driver_enabled(target, True)
            elif action == "disable":
                res = set_driver_enabled(target, False)
            else:
                res = DriverActionResult(ok=False, message=f"不明な操作: {action}")

            # Windowsが新規デバイスを認識するまで少し待ってから再スキャン
            if res.ok:
                time.sleep(0.8)
            statuses = get_all_driver_statuses()
            devices = list_playback_devices() if target in ("audio", "all") else None
            self.root.after(
                0,
                lambda: self._on_driver_action_done(
                    action, target, res, statuses, devices, auto_enable_audio_isolate
                ),
            )

        threading.Thread(target=_worker, daemon=True, name="DriverActionWorker").start()

    def _on_driver_action_done(
        self,
        action: str,
        target: str,
        res: DriverActionResult,
        statuses: dict[str, DriverStatus],
        devices: list[AudioOutputDevice] | None,
        auto_enable_audio_isolate: bool,
    ) -> None:
        self._driver_busy = False
        self.driver_statuses = statuses
        self._update_driver_ui()

        if devices is not None:
            self._on_audio_devices_rescanned(devices)

        if res.cancelled:
            self._set_footer(res.message)
            return

        if not res.ok:
            self._set_footer(res.message.splitlines()[0] if res.message else "ドライバ操作に失敗しました")
            if res.problem_code == 52 and target in ("audio", "all"):
                open_vb = messagebox.askyesno(
                    "仮想スピーカーの署名制限を検出",
                    f"{res.message}\n\n"
                    "今すぐ Microsoft WHQL 署名済みの「VB-Cable」公式ページをブラウザで開きますか？",
                    parent=self.root,
                )
                if open_vb:
                    webbrowser.open(VB_CABLE_DOWNLOAD_URL)
                return
            messagebox.showerror("ドライバ操作エラー", res.message, parent=self.root)
            return

        msg = res.message
        if res.reboot_required:
            msg += "\n\n※変更を完全に反映するため、PCの再起動が推奨されます。"

        self._set_footer(res.message.splitlines()[0] if res.message else "ドライバ操作が完了しました")

        if auto_enable_audio_isolate:
            self.isolate_audio_var.set(True)
            self._on_audio_isolate_toggle()
            return

        if action == "install":
            extra = ""
            if target in ("display", "all"):
                extra += "\n\n・仮想ディスプレイは Windows のディスプレイ設定や Win+P から表示構成を切り替えられます。"
            if target in ("audio", "all"):
                extra += "\n・仮想スピーカーは上の「キャスト中はPC本体の音声を遮断」をONにすると自動利用されます。"
            messagebox.showinfo("ドライバ導入完了", msg + extra, parent=self.root)

    def _show_vbcable_guide(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("仮想スピーカー・仮想ディスプレイ ガイド")
        dlg.configure(bg=BG_MAIN)
        dlg.geometry("600x430")
        dlg.transient(self.root)
        dlg.grab_set()

        tk.Label(
            dlg,
            text="PC本体の画面OFF・音声遮断のための同梱ドライバについて",
            bg=BG_MAIN,
            fg=FG_TEXT,
            font=("Yu Gothic UI", 11, "bold"),
            anchor=tk.W,
        ).pack(fill=tk.X, padx=16, pady=(14, 6))

        guide_text = (
            "このアプリには、以下の署名済みOSSドライバ（MIT License）が同梱されています。\n"
            "画面下の「同梱仮想ドライバ」からワンクリックで導入・ON/OFF切替・削除ができます。\n\n"
            "【1. 仮想スピーカー（PC本体音声の遮断用）】\n"
            "・Windowsの仕様上、物理スピーカーをミュートするとキャスト先も無音になります。\n"
            "・「導入」後、「キャスト中はPC本体の音声を遮断」にチェックを入れると、\n"
            "  キャスト中だけ自動的に仮想スピーカーへ切り替わり、iPad等からのみ音が鳴ります。\n"
            "・既存の VB-Cable をお使いの場合も、そのまま自動検出して利用できます。\n\n"
            "【2. 仮想ディスプレイ（モニターOFF用）】\n"
            "・物理モニターを消灯しても映像配信を続けられる仮想画面を1枚追加します。\n"
            "・「導入」後、Win+P で「セカンドスクリーンのみ」にするか物理モニターをOFFにし、\n"
            "  キャスト先のモニター切替で仮想ディスプレイを選択してください。\n"
            "・普段使わないときは「OFFにする」ボタンで簡単に無効化できます。"
        )

        text_box = tk.Text(
            dlg,
            bg=BG_INPUT,
            fg=FG_TEXT,
            font=("Yu Gothic UI", 9),
            relief=tk.FLAT,
            wrap=tk.WORD,
            padx=12,
            pady=10,
        )
        text_box.pack(fill=tk.BOTH, expand=True, padx=16, pady=(0, 10))
        text_box.insert("1.0", guide_text)
        text_box.configure(state=tk.DISABLED)

        btn_row = tk.Frame(dlg, bg=BG_MAIN)
        btn_row.pack(fill=tk.X, padx=16, pady=(0, 14))
        self._make_button(
            btn_row,
            "VB-Cable 公式サイトを開く（無料）",
            lambda: webbrowser.open(VB_CABLE_DOWNLOAD_URL),
            bg="#059669",
            hover_bg="#047857",
            padx=14,
        ).pack(side=tk.LEFT)
        self._make_button(btn_row, "閉じる", dlg.destroy, bg=ACCENT, hover_bg=ACCENT_HOVER, padx=18).pack(
            side=tk.RIGHT
        )

    def _on_hide_screen_toggle(self) -> None:
        enabled = bool(self.hide_screen_var.get())
        if enabled:
            st = self.driver_statuses.get("display")
            if st is None or not st.installed:
                self.hide_screen_var.set(False)
                display_privacy_manager.set_enabled(False)
                install_now = messagebox.askyesno(
                    "仮想ディスプレイの導入が必要です",
                    "キャスト中にPC本体の画面を隠すには、同梱の「仮想ディスプレイ」の導入が必要です。\n\n"
                    "今すぐ仮想ディスプレイを導入しますか？",
                    parent=self.root,
                )
                if install_now:
                    self._run_driver_action("install", "display")
                return
            display_privacy_manager.set_enabled(True)
            if app_main.active_client_count > 0:
                self._set_footer("PC本体の画面を仮想ディスプレイのみへ切り替えています...")
                display_privacy_manager.on_client_connected()
            else:
                self._set_footer("設定ON：次回キャスト接続時にPC本体の画面を自動で隠します")
        else:
            display_privacy_manager.set_enabled(False)
            if display_privacy_manager.is_hidden:
                self._restore_host_screen_now()
            else:
                self._set_footer("キャスト中のPC本体画面非表示をOFFにしました")

    def _restore_host_screen_now(self) -> None:
        def _worker() -> None:
            ok, msg = display_privacy_manager.restore_screen_sync()
            self.root.after(0, lambda: self._set_footer(msg))

        threading.Thread(target=_worker, daemon=True, name="RestoreScreenNow").start()

    def _on_display_privacy_status_changed(self, msg: str) -> None:
        def _apply() -> None:
            self._set_footer(msg)
            self._refresh_driver_statuses()
            if hasattr(self, "virtual_dpi_var") and hasattr(self, "_dpi_val_to_label"):
                lbl = self._dpi_val_to_label.get(display_privacy_manager.virtual_dpi_scale)
                if lbl and self.virtual_dpi_var.get() != lbl:
                    self.virtual_dpi_var.set(lbl)

        try:
            self.root.after(0, _apply)
        except Exception:
            pass

    def _on_virtual_dpi_change(self, _event=None) -> None:
        label = self.virtual_dpi_var.get()
        scale = self._dpi_label_to_val.get(label, 150)

        def _worker() -> None:
            applied_ok, applied = display_privacy_manager.set_virtual_dpi_scale(scale, apply_now=True)
            if not applied_ok:
                self.root.after(
                    0,
                    lambda: self._set_footer(
                        f"仮想画面の文字サイズを {scale}% に設定しました（次回仮想画面切替時に自動適用）"
                    ),
                )

        threading.Thread(target=_worker, daemon=True, name="SetVirtualDpi").start()

    def _on_vdd_auto_off_toggle(self) -> None:
        enabled = bool(self.vdd_auto_off_var.get())
        virtual_display_auto_manager.set_auto_off_on_disconnect(enabled)
        self._set_footer(
            "キャスト切断時の仮想ディスプレイ自動OFFを有効にしました"
            if enabled
            else "キャスト切断時の仮想ディスプレイ自動OFFを無効にしました"
        )

    def _on_vdd_auto_status_changed(self, msg: str) -> None:
        def _apply() -> None:
            self._set_footer(msg)
            self._refresh_driver_statuses()

        try:
            self.root.after(0, _apply)
        except Exception:
            pass

    def _on_prevent_sleep_toggle(self) -> None:
        enabled = bool(self.prevent_sleep_var.get())
        power_keepalive_manager.set_enabled(enabled)
        if enabled and self.controller.is_running:
            power_keepalive_manager.activate()
        self._set_footer(
            "スリープ抑止 ON（PC本体は起きたまま待機・画面消灯は許可）"
            if enabled
            else "スリープ抑止 OFF（Windowsの通常電源設定に従います）"
        )

    def _on_minimize_tray_toggle(self) -> None:
        enabled = bool(self.minimize_tray_var.get())
        self._minimize_to_tray = enabled
        self._save_tray_pref(enabled)
        if enabled and pystray is not None:
            self._start_tray_icon()
        elif not enabled:
            self._stop_tray_icon()
        self._set_footer(
            "「×」ボタンでタスクトレイに常駐して待機を続けます"
            if enabled
            else "「×」ボタンでアプリを終了します"
        )

    def _on_auto_startup_toggle(self) -> None:
        enabled = bool(self.auto_startup_var.get())
        ok, msg = set_startup_enabled(enabled)
        if not ok:
            self.auto_startup_var.set(not enabled)
            messagebox.showwarning("自動起動設定エラー", msg, parent=self.root)
        self._set_footer(msg)

    def _build_tray_image(self) -> Image.Image:
        png_path = ASSETS_DIR / "app_icon.png"
        if png_path.exists():
            try:
                return Image.open(png_path).convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
            except Exception:
                pass
        img = Image.new("RGBA", (64, 64), (15, 23, 42, 255))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle((6, 6, 58, 58), radius=12, fill=(59, 130, 246, 255))
        draw.rectangle((16, 18, 48, 42), fill=(248, 250, 252, 255))
        draw.rectangle((26, 44, 38, 48), fill=(248, 250, 252, 255))
        return img

    @staticmethod
    def _is_explorer_tray_ready() -> bool:
        """Windows のタスクバー（Shell_TrayWnd）が準備完了しているか確認する。"""
        if sys.platform != "win32":
            return True
        try:
            u32 = ctypes.windll.user32
            u32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
            u32.FindWindowW.restype = ctypes.c_void_p
            return bool(u32.FindWindowW("Shell_TrayWnd", None))
        except Exception:
            return True

    @staticmethod
    def _is_tray_icon_registered(icon: Any) -> bool:
        """Win32 Shell_NotifyIconW(NIM_MODIFY) でトレイアイコンが通知領域に実在するか確認する。"""
        if sys.platform != "win32" or icon is None:
            return True
        try:
            hwnd = getattr(icon, "_hwnd", None)
            if not hwnd:
                return False
            from pystray._util import win32 as _pt_win32  # type: ignore[import-not-found]

            nid = _pt_win32.NOTIFYICONDATAW(
                cbSize=ctypes.sizeof(_pt_win32.NOTIFYICONDATAW),
                hWnd=hwnd,
                hID=id(icon),
                uFlags=_pt_win32.NIF_TIP,
                szTip=icon.title or "PC キャスト操作",
            )
            return bool(_pt_win32.Shell_NotifyIcon(_pt_win32.NIM_MODIFY, nid))
        except Exception:
            return False

    def _ensure_tray_icon_registered(self, icon: Any) -> bool:
        """トレイアイコンが通知領域から消えている場合に NIM_ADD で再登録する。"""
        if icon is None or getattr(self, "_exiting", False):
            return False
        if self._is_tray_icon_registered(icon):
            return True
        try:
            if getattr(icon, "_hwnd", None):
                icon._show()
        except Exception:
            pass
        return self._is_tray_icon_registered(icon)

    def _maybe_check_tray_health(self) -> None:
        """5秒おきにトレイアイコンの生存と通知領域への表示状態を確認し、消えていれば自動復旧する。"""
        if pystray is None or getattr(self, "_exiting", False):
            return
        if not (self._minimize_to_tray or self._start_minimized):
            return
        now = time.monotonic()
        if now - self._tray_health_last_check < 5.0 or self._tray_health_checking:
            return
        self._tray_health_last_check = now

        icon = self._tray_icon
        if icon is None:
            self._start_tray_icon()
            return

        self._tray_health_checking = True

        def _worker() -> None:
            try:
                if self._tray_icon is icon and not getattr(self, "_exiting", False):
                    self._ensure_tray_icon_registered(icon)
            finally:
                self._tray_health_checking = False

        threading.Thread(target=_worker, daemon=True, name="TrayHealth").start()

    def _start_tray_icon(self, retry_count: int = 0) -> None:
        """タスクトレイアイコンを起動する（Explorer未準備・NIM_ADD失敗時は自動リトライ＆検証）。"""
        if pystray is None or getattr(self, "_exiting", False):
            return
        if self._tray_icon is not None:
            # 既存アイコンが通知領域から消えていれば再登録して表示を保証する
            existing = self._tray_icon
            try:
                existing.visible = True
            except Exception:
                pass
            threading.Thread(
                target=lambda: self._ensure_tray_icon_registered(existing),
                daemon=True,
                name="TrayEnsure",
            ).start()
            return

        try:
            menu = pystray.Menu(
                pystray.MenuItem("ウィンドウを開く", lambda _icon, _item: self.root.after(0, self._restore_from_tray), default=True),
                pystray.MenuItem("接続URLをコピー", lambda _icon, _item: self.root.after(0, self._copy_url)),
                pystray.MenuItem("PC画面を元に戻す", lambda _icon, _item: self.root.after(0, self._restore_host_screen_now)),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("アプリを完全に終了", lambda _icon, _item: self.root.after(0, self._exit_app)),
            )
            icon = pystray.Icon("PCCastServer", self._build_tray_image(), "PC キャスト操作（常時待機中）", menu)
            self._tray_icon = icon

            def _setup(ic: Any) -> None:
                # Windowsログイン直後などでShell_TrayWndが未準備なら最大10秒待機
                deadline = time.monotonic() + 10.0
                while (not self._is_explorer_tray_ready()) and (time.monotonic() < deadline):
                    if getattr(self, "_exiting", False) or self._tray_icon is not ic:
                        return
                    time.sleep(0.5)

                ic.visible = True
                # pystrayはShell_NotifyIcon(NIM_ADD)の失敗を無視するため、実在確認しつつ最大10回リトライ
                for _ in range(10):
                    if getattr(self, "_exiting", False) or self._tray_icon is not ic:
                        return
                    if self._ensure_tray_icon_registered(ic):
                        return
                    time.sleep(1.0)

            def _runner() -> None:
                failed = False
                try:
                    icon.run(setup=_setup)
                except Exception:
                    failed = True
                finally:
                    # 意図的な終了・停止でないのにスレッドが抜けた場合（ログイン直後のShell_TrayWnd未準備等）は自動リトライ
                    if self._tray_icon is icon:
                        self._tray_icon = None
                        if (not getattr(self, "_exiting", False)) and (self._minimize_to_tray or self._start_minimized):
                            if retry_count < 10:
                                delay_ms = 2000 if failed else 1500
                                try:
                                    self.root.after(delay_ms, lambda rc=retry_count + 1: self._start_tray_icon(rc))
                                except Exception:
                                    pass

            threading.Thread(target=_runner, daemon=True, name="TrayIcon").start()
        except Exception:
            self._tray_icon = None
            if (not getattr(self, "_exiting", False)) and retry_count < 10:
                try:
                    self.root.after(2000, lambda rc=retry_count + 1: self._start_tray_icon(rc))
                except Exception:
                    pass

    def _stop_tray_icon(self) -> None:
        icon = self._tray_icon
        self._tray_icon = None
        if icon is not None:
            try:
                icon.visible = False
                icon.stop()
            except Exception:
                pass

    def _restore_from_tray(self) -> None:
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
            _enable_windows_dark_titlebar(self.root)
        except Exception:
            pass
        # トレイ常駐がONならアイコンは常時維持する
        if self._minimize_to_tray and pystray is not None and self._tray_icon is None:
            self._start_tray_icon()

    def _on_close(self) -> None:
        # タスクトレイ常駐がONかつサーバー稼働中なら、終了せずトレイへ格納して接続待機を続ける
        if self._minimize_to_tray and pystray is not None and not self._user_stopped_server:
            self.root.withdraw()
            self._start_tray_icon()
            if not self._tray_notified_once and self._tray_icon is not None:
                self._tray_notified_once = True
                try:
                    self._tray_icon.notify(
                        "タスクトレイで接続待機を続けています。終了するにはトレイアイコンを右クリックしてください。",
                        "PC キャスト操作",
                    )
                except Exception:
                    pass
            return
        self._exit_app()

    def _exit_app(self) -> None:
        self._exiting = True
        self._user_stopped_server = True
        self._stop_tray_icon()
        if self._service_mode:
            # サービス稼働中はコンソールGUIのみ終了し、バックグラウンドのサービスはそのまま継続する
            self.tunnel.stop()
            self.root.destroy()
            return
        power_keepalive_manager.deactivate()
        display_privacy_manager.set_status_callback(None)
        display_privacy_manager.restore_screen_sync()
        virtual_display_auto_manager.set_status_callback(None)
        virtual_display_auto_manager.cancel_pending()
        audio_isolation_manager.release_isolation()
        self.tunnel.stop()
        if self.controller.is_running:
            self.controller.stop()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def launch_gui(start_minimized: bool = False) -> None:
    from app.single_instance import acquire_single_instance_lock, show_already_running_modal

    if not acquire_single_instance_lock():
        _close_pyinstaller_splash()
        show_already_running_modal()
        return

    app = CastServerApp(start_minimized=start_minimized)
    app.run()
