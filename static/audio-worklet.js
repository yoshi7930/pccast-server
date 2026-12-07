/**
 * 専用オーディオスレッドで動作する高安定・低遅延 PCM ジッターバッファ再生プロセッサ。
 * - Wi-Fi / VPN 揺らぎを吸収する十分なバッファ余裕（目標 約70ms / 上限 約250ms）
 * - 微小リサンプリング（±0.5%）によるクロックドリフトの無音ギャップなし自動吸収
 * - アンダーラン／復帰時の短時間フェードによるクリックノイズ（プチプチ音）抑止
 */
class PcmRingProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    // 48kHz ステレオで最大 1.0 秒分のリングバッファ
    this.capacity = 48000;
    this.left = new Float32Array(this.capacity);
    this.right = new Float32Array(this.capacity);
    this.readPos = 0.0; // 線形補間用の浮動小数リード位置
    this.writeIdx = 0;
    this.available = 0.0;

    // ジッター耐性パラメータ（48kHz基準）
    this.targetSamples = 3360;   // 約 70ms（40msチャンク + キャプチャ/通信揺らぎ吸収）
    this.lowThreshold = 1600;    // 約 33ms 未満でわずかに減速して枯渇予防
    this.highThreshold = 6240;   // 約 130ms 超でわずかに加速して遅延蓄積を解消
    this.maxSamples = 12000;     // 約 250ms 超で目標バッファ長へ安全キャッチアップ

    this.primed = false;
    this.reportedAlive = false;
    this.lastL = 0.0;
    this.lastR = 0.0;
    this.fadeInRemaining = 0;
    this.fadeInTotal = 64; // 約 1.3ms のショートフェードイン

    this.port.onmessage = (event) => {
      const msg = event.data;
      if (msg && typeof msg === "object" && !(msg instanceof ArrayBuffer) && msg.type === "reset") {
        this.readPos = 0.0;
        this.writeIdx = 0;
        this.available = 0.0;
        this.primed = false;
        this.lastL = 0.0;
        this.lastR = 0.0;
        this.fadeInRemaining = 0;
        return;
      }

      const int16 = new Int16Array(msg);
      const frames = int16.length >> 1;
      if (frames <= 0) return;

      for (let i = 0; i < frames; i++) {
        this.left[this.writeIdx] = int16[i * 2] / 32768.0;
        this.right[this.writeIdx] = int16[i * 2 + 1] / 32768.0;
        this.writeIdx = (this.writeIdx + 1) % this.capacity;
      }
      this.available += frames;

      // バッファが物理容量を超えた場合は古いデータを破棄
      if (this.available > this.capacity - 256) {
        const overflow = this.available - this.targetSamples;
        this.readPos = (this.readPos + overflow) % this.capacity;
        this.available = this.targetSamples;
        this.fadeInRemaining = this.fadeInTotal;
      } else if (this.available > this.maxSamples) {
        // 遅延が上限（250ms）を超えたら最新へ安全キャッチアップ
        const drop = this.available - this.targetSamples;
        this.readPos = (this.readPos + drop) % this.capacity;
        this.available -= drop;
        this.fadeInRemaining = this.fadeInTotal;
      }

      if (!this.primed && this.available >= this.targetSamples) {
        this.primed = true;
        this.fadeInRemaining = this.fadeInTotal;
      }
    };
  }

  process(_inputs, outputs) {
    if (!this.reportedAlive) {
      this.reportedAlive = true;
      try {
        this.port.postMessage({ type: "alive" });
      } catch (_) {}
    }

    const out = outputs[0];
    if (!out || out.length === 0) return true;
    const outL = out[0];
    const outR = out.length > 1 ? out[1] : null;
    const len = outL.length;

    // バッファ不足（アンダーラン）時は直前サンプルから滑らかにフェードアウトしてブツ音を防止
    if (!this.primed || this.available < len + 2) {
      if (Math.abs(this.lastL) > 1e-5 || Math.abs(this.lastR) > 1e-5) {
        const inv = 1.0 / len;
        for (let i = 0; i < len; i++) {
          const g = 1.0 - (i + 1) * inv;
          outL[i] = this.lastL * g;
          if (outR) outR[i] = this.lastR * g;
        }
        this.lastL = 0.0;
        this.lastR = 0.0;
      } else {
        outL.fill(0);
        if (outR) outR.fill(0);
      }
      this.primed = false;
      return true;
    }

    // バッファ残量に応じて ±0.5% の微小速度補正（聴感上無変化でクロックドリフトを吸収）
    let step = 1.0;
    if (this.available > this.highThreshold) {
      step = 1.005;
    } else if (this.available < this.lowThreshold) {
      step = 0.995;
    }

    let pos = this.readPos;
    const cap = this.capacity;
    for (let i = 0; i < len; i++) {
      const idx0 = Math.floor(pos) % cap;
      const idx1 = (idx0 + 1) % cap;
      const frac = pos - Math.floor(pos);

      let sL = this.left[idx0] + (this.left[idx1] - this.left[idx0]) * frac;
      let sR = this.right[idx0] + (this.right[idx1] - this.right[idx0]) * frac;

      if (this.fadeInRemaining > 0) {
        const g = 1.0 - this.fadeInRemaining / this.fadeInTotal;
        sL *= g;
        sR *= g;
        this.fadeInRemaining--;
      }

      outL[i] = sL;
      if (outR) outR[i] = sR;
      this.lastL = sL;
      this.lastR = sR;

      pos += step;
      if (pos >= cap) pos -= cap;
    }

    this.readPos = pos;
    this.available = Math.max(0.0, this.available - step * len);
    return true;
  }
}

registerProcessor("pcm-ring-processor", PcmRingProcessor);
