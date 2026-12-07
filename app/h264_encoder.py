"""PyAV (FFmpeg) による GPU ハードウェア優先 H.264 超低遅延・高画質エンコーダ。"""

from __future__ import annotations

from fractions import Fraction
import time
from typing import Any

import numpy as np

try:
    import av
except Exception:
    av = None  # type: ignore[assignment]


def _quality_to_qp(quality: int) -> int:
    """
    ユーザー設定の画質値 (30〜95) を H.264 の量子化パラメータ QP/CRF (18〜38) に変換する。
    画質と帯域・遅延のバランスを重視し、過剰なビットレートによる詰まりを防止する。
    （例: quality=95 -> QP 18、quality=85 -> QP 21、quality=78 -> QP 23、quality=60 -> QP 29）
    """
    q = max(30, min(95, int(quality)))
    qp = round(18 + (95 - q) * (20.0 / 65.0))
    return max(16, min(38, qp))


def _build_encoder_candidates(qp: int) -> list[tuple[str, dict[str, str]]]:
    """
    優先順位: NVIDIA NVENC -> AMD AMF -> Intel QSV -> CPU libx264
    すべて超低遅延・固定品質 (CQP / CRF) モードを使用し、低遅延と鮮明さを両立する。
    """
    qp_i = max(16, qp - 1)
    qp_p = min(38, qp + 1)
    return [
        (
            "h264_nvenc",
            {
                "preset": "p2",
                "tune": "ull",
                "profile": "high",
                "rc": "constqp",
                "qp": str(qp),
                "zerolatency": "1",
            },
        ),
        (
            "h264_amf",
            {
                "usage": "ultralowlatency",
                "quality": "speed",
                "profile": "high",
                "rc": "cqp",
                "qp_i": str(qp_i),
                "qp_p": str(qp_p),
                "header_insertion_mode": "idr",
            },
        ),
        (
            "h264_qsv",
            {
                "preset": "veryfast",
                "profile": "high",
                "global_quality": str(qp),
            },
        ),
        (
            "libx264",
            {
                "preset": "ultrafast",
                "tune": "zerolatency",
                "profile": "high",
                "crf": str(qp),
            },
        ),
    ]


class H264StreamEncoder:
    """
    WebCodecs VideoDecoder 向けに Annex-B 形式の H.264 パケットを低遅延・高画質生成するエンコーダ。
    解像度・画質(QP)変更時は自動で再初期化する。
    """

    def __init__(self) -> None:
        self._ctx: Any = None
        self._width: int = 0
        self._height: int = 0
        self._fps: int = 60
        self._qp: int = 22
        self._pts: int = 0
        self._force_key: bool = True
        self._last_open_ts: float = 0.0
        self.encoder_name: str = "none"

    @property
    def available(self) -> bool:
        return av is not None

    def close(self) -> None:
        self._ctx = None
        self._width = 0
        self._height = 0

    def request_keyframe(self) -> None:
        self._force_key = True

    def _open(self, width: int, height: int, fps: int, qp: int) -> bool:
        if av is None:
            return False

        # H.264 (yuv420p) は幅・高さともに偶数必須
        w = max(320, width - (width % 2))
        h = max(180, height - (height % 2))
        safe_fps = max(15, min(60, int(fps)))

        for name, opts in _build_encoder_candidates(qp):
            if name not in av.codecs_available:
                continue
            try:
                ctx = av.CodecContext.create(name, "w")
                ctx.width = w
                ctx.height = h
                ctx.pix_fmt = "yuv420p"
                # time_base と framerate を明示設定し、レート制御・タイムスタンプ破綻を防止
                ctx.time_base = Fraction(1, safe_fps)
                ctx.framerate = Fraction(safe_fps, 1)
                ctx.gop_size = max(30, safe_fps * 2)
                ctx.max_b_frames = 0
                ctx.options = dict(opts)
                ctx.open()
                self._ctx = ctx
                self._width = w
                self._height = h
                self._fps = safe_fps
                self._qp = qp
                self._pts = 0
                self._force_key = True
                self._last_open_ts = time.perf_counter()
                self.encoder_name = name
                return True
            except Exception:
                continue

        self._ctx = None
        self.encoder_name = "none"
        return False

    def encode_bgr(
        self,
        bgr: np.ndarray,
        fps: int = 60,
        quality: int = 92,
    ) -> tuple[bytes, bool, int, int] | None:
        """
        BGR numpy配列を1フレームH.264エンコードして (annexb_bytes, is_keyframe, width, height) を返す。
        """
        if av is None:
            return None

        src_h, src_w = bgr.shape[:2]
        w = max(320, src_w - (src_w % 2))
        h = max(180, src_h - (src_h % 2))
        qp = _quality_to_qp(quality)

        # 解像度が変わった場合は即時再オープン。
        # QP変更による再オープンは大幅な変化(5以上)かつ最低3秒のクールダウンを設け、再起動によるちらつきを防止する。
        qp_reopen = (
            abs(self._qp - qp) >= 5
            and (time.perf_counter() - self._last_open_ts) >= 3.0
        )
        need_reopen = (
            self._ctx is None
            or self._width != w
            or self._height != h
            or qp_reopen
        )
        if need_reopen:
            if not self._open(w, h, fps, qp):
                return None

        if src_w != w or src_h != h:
            bgr = bgr[:h, :w]

        try:
            vf = av.VideoFrame.from_ndarray(np.ascontiguousarray(bgr), format="bgr24")
            vf.pts = self._pts
            self._pts += 1
            if self._force_key:
                vf.pict_type = av.video.frame.PictureType.I
                self._force_key = False

            packets = self._ctx.encode(vf)
            # GPUハードウェアエンコーダ(AMF等)は初回1フレーム目のみパイプライン充填で空になる場合があるため再投入
            if not packets and self._pts == 1:
                vf2 = av.VideoFrame.from_ndarray(np.ascontiguousarray(bgr), format="bgr24")
                vf2.pts = self._pts
                self._pts += 1
                packets = self._ctx.encode(vf2)
            if not packets:
                return None

            chunks: list[bytes] = []
            is_key = False
            for pkt in packets:
                chunks.append(bytes(pkt))
                if pkt.is_keyframe:
                    is_key = True
            data = b"".join(chunks)
            if not data:
                return None
            return data, is_key, w, h
        except Exception:
            self.close()
            return None
