"""Windows WASAPI ループバックによるPC音声キャプチャ＆配信モジュール。"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import numpy as np
import soundcard as sc

SAMPLE_RATE = 48000
CHANNELS = 2
# 1チャンク = 40ms (1920フレーム @ 48kHz) -> ジッター耐性とWebSocketオーバーヘッドの最適バランス
CHUNK_FRAMES = 1920
CLIENT_QUEUE_MAXSIZE = 24


def list_output_devices() -> list[dict[str, Any]]:
    """ループバック可能な出力スピーカー一覧を取得する。"""
    devices: list[dict[str, Any]] = []
    try:
        default_spk = sc.default_speaker()
        default_name = str(default_spk.name) if default_spk else ""
        for idx, spk in enumerate(sc.all_speakers()):
            devices.append(
                {
                    "index": idx,
                    "name": str(spk.name),
                    "isDefault": str(spk.name) == default_name,
                }
            )
    except Exception:
        pass
    return devices


class AudioBroadcaster:
    """
    PCのシステム出力音声をWASAPIループバックでキャプチャし、
    接続中の全音声WebSocketクライアントへ Int16 PCM バイナリを配信する。
    クライアントが1人もいない間は自動でキャプチャを停止しCPU負荷を抑える。
    """

    def __init__(self) -> None:
        self._clients: dict[asyncio.Queue[bytes], asyncio.AbstractEventLoop] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._generation: int = 0
        self._device_name: str | None = None  # None = デフォルトスピーカー
        # 音声配信の診断情報（無音・例外発生時の即時切り分け用）
        self._active_mic_name: str = ""
        self._chunks_sent: int = 0
        self._last_peak: int = 0
        self._last_error: str = ""

    def get_diagnostics(self) -> dict[str, Any]:
        """現在の音声キャプチャ・配信の診断状態を返す。"""
        with self._lock:
            return {
                "targetDevice": self._device_name or "default",
                "activeMic": self._active_mic_name,
                "clients": len(self._clients),
                "chunksSent": self._chunks_sent,
                "lastPeak": self._last_peak,
                "lastError": self._last_error,
                "threadAlive": bool(self._thread and self._thread.is_alive()),
            }

    @property
    def sample_rate(self) -> int:
        return SAMPLE_RATE

    @property
    def channels(self) -> int:
        return CHANNELS

    def set_device(self, device_name: str | None) -> None:
        """キャプチャ対象のスピーカー名を変更し、キャプチャスレッドを安全に再起動する。"""
        with self._lock:
            self._device_name = device_name or None
            has_clients = len(self._clients) > 0
        if has_clients:
            self._restart_capture()

    def subscribe(self, loop: asyncio.AbstractEventLoop) -> asyncio.Queue[bytes]:
        """音声ストリームの購読を開始し、受信用キューを返す。"""
        queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=CLIENT_QUEUE_MAXSIZE)
        with self._lock:
            self._clients[queue] = loop
            need_start = self._thread is None or not self._thread.is_alive()
            if need_start:
                self._start_capture_locked()
        return queue

    def unsubscribe(self, queue: asyncio.Queue[bytes]) -> None:
        """音声ストリームの購読を解除する。購読者が0になったら録音スレッドを停止する。"""
        with self._lock:
            self._clients.pop(queue, None)
            if len(self._clients) == 0:
                self._generation += 1
                self._stop_event.set()

    def _start_capture_locked(self) -> None:
        """ロック保持中に新しい世代のキャプチャスレッドを起動する。"""
        self._generation += 1
        gen = self._generation
        stop_ev = threading.Event()
        self._stop_event = stop_ev
        self._thread = threading.Thread(
            target=self._capture_loop,
            args=(gen, stop_ev),
            daemon=True,
            name=f"AudioLoopback-{gen}",
        )
        self._thread.start()

    def _restart_capture(self) -> None:
        """旧スレッドを世代番号で無効化しつつ安全に再起動する（二重送信を完全防止）。"""
        with self._lock:
            old_thread = self._thread
            self._stop_event.set()
            # 世代番号を先に進めて旧スレッドからの残存パケット送信を即遮断
            self._generation += 1

        if old_thread and old_thread.is_alive():
            old_thread.join(timeout=1.0)

        with self._lock:
            if len(self._clients) > 0:
                self._start_capture_locked()

    def _push_pcm(self, pcm_bytes: bytes, generation: int) -> None:
        with self._lock:
            if generation != self._generation:
                return
            targets = list(self._clients.items())
        for q, loop in targets:
            def _enqueue(queue: asyncio.Queue[bytes] = q, data: bytes = pcm_bytes) -> None:
                if queue.full():
                    # 1チャンクずつの間引きによる波形ブツ切れを防ぐため、最新数チャンクを残して一括追従
                    keep = 4
                    while queue.qsize() >= keep:
                        try:
                            queue.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                try:
                    queue.put_nowait(data)
                except asyncio.QueueFull:
                    pass

            if not loop.is_closed():
                loop.call_soon_threadsafe(_enqueue)

    def _resolve_microphone(self, target_name: str):
        """指定スピーカー名に最適なキャプチャ元マイク（VB-Cable時はペア出力も自動判別）を返す。"""
        mics = sc.all_microphones(include_loopback=True)
        # VB-Cable (CABLE Input / CABLE In 16ch) の場合は、ループバックより安定したペア録音デバイス CABLE Output を優先
        low = target_name.lower()
        if "vb-audio" in low and ("cable input" in low or "cable in" in low):
            cable_out = next(
                (m for m in mics if not m.isloopback and "cable output" in str(m.name).lower()),
                None,
            )
            if cable_out is not None:
                return cable_out
        # 完全一致するループバックデバイスを最優先
        exact = next((m for m in mics if m.isloopback and str(m.name) == target_name), None)
        if exact is not None:
            return exact
        return sc.get_microphone(id=target_name, include_loopback=True)

    def _capture_loop(self, generation: int, stop_event: threading.Event) -> None:
        """WASAPIループバック（または仮想ケーブル出力）からPCMデータを連続取得するワーカースレッド。"""
        while not stop_event.is_set():
            try:
                with self._lock:
                    if generation != self._generation:
                        return
                    target_name = self._device_name

                if not target_name:
                    default_spk = sc.default_speaker()
                    if default_spk is None:
                        stop_event.wait(0.5)
                        continue
                    target_name = str(default_spk.name)
                    target_id = str(default_spk.id)
                else:
                    matched_spk = next((s for s in sc.all_speakers() if str(s.name) == target_name), None)
                    target_id = str(matched_spk.id) if matched_spk else ""

                # 仮想ケーブル（CABLE Input等）がミュート・音量0のまま無音配信されるのを自動防止
                low_name = target_name.lower()
                if target_id and any(kw in low_name for kw in ("cable input", "cable in ", "vb-audio", "virtual cable", "virtual audio")):
                    try:
                        from app.audio_routing import _ensure_virtual_endpoint_unmuted

                        _ensure_virtual_endpoint_unmuted(target_id)
                    except Exception:
                        pass

                mic = self._resolve_microphone(target_name)
                with self._lock:
                    self._active_mic_name = f"{mic.name} ({'LB' if mic.isloopback else 'MIC'})"
                    self._last_error = ""
                with mic.recorder(samplerate=SAMPLE_RATE, channels=CHANNELS, blocksize=CHUNK_FRAMES) as rec:
                    while not stop_event.is_set():
                        data = rec.record(numframes=CHUNK_FRAMES)
                        if stop_event.is_set():
                            break
                        if data is None or data.size == 0:
                            continue
                        # チャンネル数が想定と異なる場合も安全に 2ch へ整形
                        if data.ndim == 1:
                            data = np.column_stack((data, data))
                        elif data.shape[1] == 1:
                            data = np.repeat(data, 2, axis=1)
                        elif data.shape[1] > CHANNELS:
                            data = data[:, :CHANNELS]
                        # float32 (-1.0..1.0) -> int16 PCM へ変換
                        clipped = np.clip(data, -1.0, 1.0)
                        pcm16 = (clipped * 32767.0).astype("<i2")
                        peak = int(np.max(np.abs(pcm16))) if pcm16.size else 0
                        with self._lock:
                            self._chunks_sent += 1
                            self._last_peak = peak
                        self._push_pcm(pcm16.tobytes(), generation)
            except Exception as e:
                with self._lock:
                    self._last_error = f"{type(e).__name__}: {e}"
                # 音声デバイス切替・抜去時は少し待って自動リトライ
                if not stop_event.is_set():
                    stop_event.wait(0.35)


audio_broadcaster = AudioBroadcaster()
