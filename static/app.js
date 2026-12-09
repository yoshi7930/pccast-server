(() => {
  "use strict";

  // DOM要素
  const authScreen = document.getElementById("auth-screen");
  const authForm = document.getElementById("auth-form");
  const pinInput = document.getElementById("pin-input");
  const authError = document.getElementById("auth-error");

  const castScreen = document.getElementById("cast-screen");
  const stage = document.getElementById("stage");
  const canvas = document.getElementById("screen-canvas");
  const remoteCursorEl = document.getElementById("remote-cursor");
  const ctx =
    canvas.getContext("2d", { alpha: false, desynchronized: true }) ||
    canvas.getContext("2d", { alpha: false });
  if (ctx) {
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = "medium";
  }
  const statusOverlay = document.getElementById("status-overlay");
  const statusText = document.getElementById("status-text");
  const btnReconnectNow = document.getElementById("btn-reconnect-now");

  const toolbar = document.getElementById("toolbar");
  const btnShowBar = document.getElementById("btn-show-bar");
  const btnHideBar = document.getElementById("btn-hide-bar");
  const statBadge = document.getElementById("stat-badge");
  const btnAudio = document.getElementById("btn-audio");
  const btnMode = document.getElementById("btn-mode");
  const btnKeyboard = document.getElementById("btn-keyboard");
  const btnScreenshot = document.getElementById("btn-screenshot");
  const btnKeepAwake = document.getElementById("btn-keep-awake");
  const btnSettings = document.getElementById("btn-settings");
  const btnFullscreen = document.getElementById("btn-fullscreen");
  const btnLogout = document.getElementById("btn-logout");
  const btnAuthReconnect = document.getElementById("btn-auth-reconnect");

  const keyboardPanel = document.getElementById("keyboard-panel");
  const settingsPanel = document.getElementById("settings-panel");
  const textSendForm = document.getElementById("text-send-form");
  const textInput = document.getElementById("text-input");

  const selectMonitor = document.getElementById("select-monitor");
  const selectVirtualDpi = document.getElementById("select-virtual-dpi");
  const selectAudio = document.getElementById("select-audio");
  const selectFit = document.getElementById("select-fit");
  const selectCodec = document.getElementById("select-codec");
  const rangeFps = document.getElementById("range-fps");
  const rangeScale = document.getElementById("range-scale");
  const rangeQuality = document.getElementById("range-quality");
  const rangeSensitivity = document.getElementById("range-sensitivity");
  const chkAdaptive = document.getElementById("chk-adaptive");
  const chkCursor = document.getElementById("chk-cursor");
  const kbEnvInfo = document.getElementById("kb-env-info");
  const chkKbHostPriority = document.getElementById("chk-kb-host-priority");
  const chkKbCmdToCtrl = document.getElementById("chk-kb-cmd-to-ctrl");
  const chkKbCmdEikana = document.getElementById("chk-kb-cmd-eikana");
  const chkKbUnicodeSymbols = document.getElementById("chk-kb-unicode-symbols");
  const valFps = document.getElementById("val-fps");
  const valScale = document.getElementById("val-scale");
  const valQuality = document.getElementById("val-quality");
  const valSensitivity = document.getElementById("val-sensitivity");
  const toastEl = document.getElementById("toast");

  // ブラウザ機能判定
  const supportsWebCodecs = typeof window.VideoDecoder === "function" && typeof window.EncodedVideoChunk === "function";

  // ==================== 端末・ブラウザ・キーボード自動判別 ====================

  function detectClientEnvironment() {
    const ua = navigator.userAgent || "";
    const platform = navigator.platform || "";
    const maxTouch = navigator.maxTouchPoints || 0;

    // OS / 端末判別（iPadOS のデスクトップSafari UAにも対応）
    let os = "unknown";
    if (/iPad/i.test(ua) || (platform === "MacIntel" && maxTouch > 1)) {
      os = "ipad";
    } else if (/iPhone|iPod/i.test(ua)) {
      os = "ios";
    } else if (/Macintosh|Mac OS X/i.test(ua)) {
      os = "macos";
    } else if (/Windows/i.test(ua)) {
      os = "windows";
    } else if (/Android/i.test(ua)) {
      os = "android";
    } else if (/Linux/i.test(ua)) {
      os = "linux";
    }

    // ブラウザ判別（Edge / Chrome / Safari を優先識別）
    let browser = "other";
    if (/Edg|EdgA|EdgiOS/i.test(ua)) {
      browser = "edge";
    } else if (/Chrome|CriOS/i.test(ua)) {
      browser = "chrome";
    } else if (/Firefox|FxiOS/i.test(ua)) {
      browser = "firefox";
    } else if (/Safari/i.test(ua)) {
      browser = "safari";
    }

    const isApple = os === "macos" || os === "ipad" || os === "ios";
    const supportsKeyboardLock = Boolean(navigator.keyboard && typeof navigator.keyboard.lock === "function");
    const isJaLang = (navigator.language || "").toLowerCase().startsWith("ja");

    return {
      os,
      browser,
      isApple,
      supportsKeyboardLock,
      keyboardLayout: isJaLang && !isApple ? "jis" : "auto",
      keyboardLocked: false,
      userTouchedUnicode: false,
    };
  }

  const clientEnv = detectClientEnvironment();

  // キーボード優先制御設定（端末・ブラウザ・配列から自動で最適値を決定）
  const kbSettings = {
    hostPriority: true,
    mapCmdToCtrl: clientEnv.isApple,
    cmdEikana: clientEnv.isApple,
    unicodeSymbols: clientEnv.isApple || clientEnv.keyboardLayout === "us",
  };

  function formatEnvSummary() {
    const osLabelMap = {
      windows: "Windows",
      macos: "macOS",
      ipad: "iPad",
      ios: "iPhone",
      android: "Android",
      linux: "Linux",
      unknown: "その他端末",
    };
    const browserLabelMap = {
      edge: "Edge",
      chrome: "Chrome",
      safari: "Safari",
      firefox: "Firefox",
      other: "ブラウザ",
    };
    const layoutLabelMap = {
      jis: "JIS配列",
      us: "US配列",
      auto: "配列自動",
    };
    const osLabel = osLabelMap[clientEnv.os] || clientEnv.os;
    const browserLabel = browserLabelMap[clientEnv.browser] || clientEnv.browser;
    const layoutLabel = layoutLabelMap[clientEnv.keyboardLayout] || "配列自動";

    let modeNote = "";
    if (clientEnv.supportsKeyboardLock) {
      modeNote = clientEnv.keyboardLocked
        ? "Keyboard Lock有効（Win/Alt+Tab/Ctrl+Wもホスト優先）"
        : "全画面でKeyboard Lock自動有効（システムキーもホスト優先）";
    } else if (clientEnv.browser === "safari" || clientEnv.isApple) {
      modeNote = "Safari/Apple最適化（⌘→Ctrl自動変換・ブラウザ操作抑止）";
    } else {
      modeNote = "キャプチャ優先フック有効（キャスト元優先）";
    }
    return `${osLabel} · ${browserLabel} · ${layoutLabel} / ${modeNote}`;
  }

  function updateKbEnvUI() {
    if (kbEnvInfo) {
      kbEnvInfo.textContent = formatEnvSummary();
    }
    if (chkKbHostPriority) chkKbHostPriority.checked = kbSettings.hostPriority;
    if (chkKbCmdToCtrl) chkKbCmdToCtrl.checked = kbSettings.mapCmdToCtrl;
    if (chkKbCmdEikana) chkKbCmdEikana.checked = kbSettings.cmdEikana;
    if (chkKbUnicodeSymbols) chkKbUnicodeSymbols.checked = kbSettings.unicodeSymbols;
  }

  // Chrome / Edge の Keyboard Layout Map API で物理キーボード配列(JIS/US)を自動判別
  async function detectKeyboardLayoutAsync() {
    if (!navigator.keyboard || typeof navigator.keyboard.getLayoutMap !== "function") {
      updateKbEnvUI();
      return;
    }
    try {
      const layoutMap = await navigator.keyboard.getLayoutMap();
      const equalChar = layoutMap.get("Equal");
      const bracketLeftChar = layoutMap.get("BracketLeft");
      if (equalChar === "^" || bracketLeftChar === "@") {
        clientEnv.keyboardLayout = "jis";
      } else if (equalChar === "=" && bracketLeftChar === "[") {
        clientEnv.keyboardLayout = "us";
      }
      if (!clientEnv.userTouchedUnicode) {
        kbSettings.unicodeSymbols = clientEnv.isApple || clientEnv.keyboardLayout === "us";
      }
    } catch (_) {
      // 権限・クロスオリジン等で取得不可の場合はフォールバック判別を維持
    }
    updateKbEnvUI();
  }

  // Chrome / Edge 全画面時に Keyboard Lock API でシステム/ブラウザ予約キーもホスト優先にする
  async function syncKeyboardLock() {
    if (!clientEnv.supportsKeyboardLock) return;
    const isFullscreen = Boolean(document.fullscreenElement || document.webkitFullscreenElement);
    const shouldLock =
      kbSettings.hostPriority &&
      isFullscreen &&
      !castScreen.classList.contains("hidden");

    if (shouldLock) {
      if (clientEnv.keyboardLocked) return;
      try {
        // 引数なしで全予約キー（Escape / Tab / Meta / Alt / Ctrl+W / F11 等）をロック
        await navigator.keyboard.lock();
        clientEnv.keyboardLocked = true;
      } catch (_) {
        try {
          await navigator.keyboard.lock([
            "Escape",
            "Tab",
            "MetaLeft",
            "MetaRight",
            "AltLeft",
            "AltRight",
            "ControlLeft",
            "ControlRight",
            "KeyW",
            "KeyT",
            "KeyN",
            "KeyR",
            "F1",
            "F5",
            "F11",
          ]);
          clientEnv.keyboardLocked = true;
        } catch (__) {
          clientEnv.keyboardLocked = false;
        }
      }
      updateKbEnvUI();
    } else if (clientEnv.keyboardLocked) {
      try {
        navigator.keyboard.unlock();
      } catch (_) {}
      clientEnv.keyboardLocked = false;
      updateKbEnvUI();
    }
  }

  // キャンバスへフォーカスを戻し、UI要素にキー入力が吸われるのを防ぐ
  function focusCanvas() {
    if (castScreen.classList.contains("hidden")) return;
    const active = document.activeElement;
    if (active && active !== canvas && active !== document.body) {
      try {
        active.blur();
      } catch (_) {}
    }
    try {
      canvas.focus({ preventScroll: true });
    } catch (_) {
      try {
        canvas.focus();
      } catch (__) {}
    }
  }

  // アプリ状態
  let authToken = localStorage.getItem("cast_token") || "";
  let wsVideo = null;
  let wsInput = null;
  let wsAudio = null;
  let reconnectTimer = null;
  let pingTimer = null;

  // ストリーム設定（H.264時は低遅延1080p/60fps、HTTP等のJPEG時は詰まりを防ぐ軽量設定を初期値にする）
  const streamSettings = supportsWebCodecs
    ? {
        monitor: 1,
        fps: 60,
        scale: 1.0,
        quality: 80,
        showCursor: true,
        codec: "h264",
        adaptive: true,
      }
    : {
        monitor: 1,
        fps: 30,
        scale: 0.85,
        quality: 72,
        showCursor: true,
        codec: "jpeg",
        adaptive: true,
      };

  // 操作モード: "direct" | "touchpad"
  let controlMode = "direct";
  let touchpadSensitivity = 1.6;
  // 画面フィットモード: "contain" (比率維持で最大拡大) | "stretch" (黒帯なし全面)
  let fitMode = "contain";

  let cachedCanvasRect = null;

  function refreshCanvasRectCache() {
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width > 0 && rect.height > 0) {
      cachedCanvasRect = rect;
    }
  }

  function fitCanvasToStage() {
    const sw = stage.clientWidth || window.innerWidth;
    const sh = stage.clientHeight || window.innerHeight;
    if (sw <= 0 || sh <= 0) return;

    if (fitMode === "stretch") {
      canvas.style.width = `${sw}px`;
      canvas.style.height = `${sh}px`;
      refreshCanvasRectCache();
      updateRemoteCursorOverlay(lastMeta);
      return;
    }

    const cw = canvas.width || lastMeta.width || 16;
    const ch = canvas.height || lastMeta.height || 9;
    const scale = Math.min(sw / cw, sh / ch);
    canvas.style.width = `${Math.max(1, Math.floor(cw * scale))}px`;
    canvas.style.height = `${Math.max(1, Math.floor(ch * scale))}px`;
    refreshCanvasRectCache();
    updateRemoteCursorOverlay(lastMeta);
  }

  window.addEventListener("resize", fitCanvasToStage);
  window.addEventListener("orientationchange", () => setTimeout(fitCanvasToStage, 120));
  if (window.visualViewport) {
    window.visualViewport.addEventListener("resize", fitCanvasToStage);
  }
  if (typeof ResizeObserver !== "undefined") {
    const stageResizeObserver = new ResizeObserver(() => {
      fitCanvasToStage();
    });
    stageResizeObserver.observe(stage);
  }
  document.addEventListener("fullscreenchange", () => {
    setTimeout(fitCanvasToStage, 60);
    if (document.fullscreenElement) {
      toolbar.classList.add("hidden");
      keyboardPanel.classList.add("hidden");
      settingsPanel.classList.add("hidden");
      btnShowBar.classList.remove("hidden");
      focusCanvas();
    }
    syncKeyboardLock();
  });
  document.addEventListener("webkitfullscreenchange", () => {
    setTimeout(fitCanvasToStage, 60);
    syncKeyboardLock();
  });

  // 映像統計
  let frameCount = 0;
  let lastFpsTick = performance.now();
  let currentFps = 0;
  let currentPing = 0;
  let currentBackend = "";
  let currentCodecTag = "";
  let isDecoding = false;
  let pendingPacket = null;
  let lastMeta = { width: 1920, height: 1080, cursorX: 0.5, cursorY: 0.5, cursorVisible: false };

  // WebCodecs H.264 デコーダ状態
  let h264Decoder = null;
  let h264ConfiguredW = 0;
  let h264ConfiguredH = 0;
  let h264NeedKey = true;
  let h264Timestamp = 0;

  // 音声再生（全端末・全ブラウザ自動判別：WebKit系は同期アンロック+Bufferストリーミング、PC Chrome等はWorklet+無音時自動フォールバック）
  const isIOSWebKit = clientEnv.os === "ipad" || clientEnv.os === "ios";
  const isSafariWebKit = isIOSWebKit || (clientEnv.os === "macos" && clientEnv.browser === "safari");
  const isMobileBrowser = isIOSWebKit || clientEnv.os === "android";
  let audioEnabled = false;
  let userMutedAudio = false;
  let audioUnlockPending = false;
  let audioCtx = null;
  let audioGainNode = null;
  let audioWorkletNode = null;
  let audioStreamDest = null;
  let audioMediaEl = null;
  let usingMediaElementAudio = false;
  let usingAudioWorklet = false;
  let workletAlive = false;
  let workletWatchdog = null;
  let audioReconnectTimer = null;
  let audioDiagTimer = null;
  let audioSampleRate = 48000;
  let audioChannels = 2;
  let nextPlayTime = 0;
  let audioStartGen = 0;
  let audioRxChunks = 0;
  let audioRxPeak = 0;
  const scheduledAudioNodes = new Set();

  let toastTimeout = null;
  function showToast(msg, ms = 2200) {
    toastEl.textContent = msg;
    toastEl.classList.remove("hidden");
    clearTimeout(toastTimeout);
    toastTimeout = setTimeout(() => toastEl.classList.add("hidden"), ms);
  }

  function wsUrl(path) {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const q = authToken ? `?token=${encodeURIComponent(authToken)}` : "";
    return `${proto}//${location.host}${path}${q}`;
  }

  function authHeaders() {
    return authToken ? { Authorization: `Bearer ${authToken}` } : {};
  }

  // ==================== 認証 ====================

  async function checkInitialAuth() {
    // 1回限り招待URL (?invite=...) が付いている場合はPIN不要で自動ログイン
    const params = new URLSearchParams(location.search);
    const invite = params.get("invite");
    if (invite) {
      // URLバーから招待コードを消去（リロード時の再送信防止）
      history.replaceState({}, "", location.pathname);
      try {
        const res = await fetch("/api/auth/invite", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ invite }),
        });
        const data = await res.json();
        if (res.ok && data.token) {
          authToken = data.token;
          localStorage.setItem("cast_token", authToken);
          enterCastMode();
          showToast("1回限りURLで自動接続しました", 2600);
          return;
        }
        showAuthScreen();
        authError.textContent = data.detail || "1回限りURLが無効です。";
        return;
      } catch (_) {
        showAuthScreen();
        authError.textContent = "サーバーに接続できませんでした。";
        return;
      }
    }

    try {
      const res = await fetch("/api/auth/status", { headers: authHeaders() });
      const data = await res.json();
      if (data.authenticated) {
        enterCastMode();
        return;
      }
    } catch (_) {}
    showAuthScreen();
  }

  function showAuthScreen() {
    disconnectAll();
    castScreen.classList.add("hidden");
    authScreen.classList.remove("hidden");
    pinInput.value = "";
    if (btnAuthReconnect) {
      btnAuthReconnect.classList.toggle("hidden", !authToken);
    }
    setTimeout(() => pinInput.focus(), 50);
  }

  if (btnAuthReconnect) {
    btnAuthReconnect.addEventListener("click", async () => {
      authError.textContent = "";
      if (!userMutedAudio) {
        unlockAudioContextSync();
      }
      try {
        const res = await fetch("/api/auth/status", { headers: authHeaders() });
        const data = await res.json();
        if (data.authenticated) {
          enterCastMode();
          return;
        }
      } catch (_) {
        authError.textContent = "サーバーに接続できませんでした。";
        return;
      }
      authToken = "";
      localStorage.removeItem("cast_token");
      btnAuthReconnect.classList.add("hidden");
      authError.textContent = "認証が解除されています。PINコードを入力してください。";
    });
  }

  authForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    authError.textContent = "";
    const pin = pinInput.value.trim();
    if (!pin) return;

    // 重要: 「接続する」タップの同期イベント内でAudioContextをアンロックし、
    // iPad等でも接続直後から追加タップなしでPC音声を自動ONにできるようにする
    if (!userMutedAudio) {
      unlockAudioContextSync();
    }

    try {
      const res = await fetch("/api/auth", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pin }),
      });
      const data = await res.json();
      if (!res.ok) {
        authError.textContent = data.detail || "PINコードが正しくありません。";
        pinInput.select();
        return;
      }
      authToken = data.token || "";
      if (authToken) {
        localStorage.setItem("cast_token", authToken);
      }
      enterCastMode();
    } catch (_) {
      authError.textContent = "サーバーに接続できませんでした。";
    }
  });

  btnLogout.addEventListener("click", () => {
    // 認証済み端末とトークンは維持したまま接続のみ終了し、待機画面へ戻る
    settingsPanel.classList.add("hidden");
    showAuthScreen();
  });

  // ==================== 画面スリープ防止 (Wake Lock API + フォールバック動画) ====================

  let keepAwakeEnabled = localStorage.getItem("cast_keep_awake") !== "0";
  let wakeLockSentinel = null;
  let wakeFallbackVideo = null;
  let wakeFallbackStream = null;
  let wakeFallbackCanvas = null;
  let wakeFallbackTimer = null;
  let keepAwakeUnlockArmed = false;

  function isCastActive() {
    return !castScreen.classList.contains("hidden");
  }

  function stopWakeFallbackVideo() {
    if (wakeFallbackTimer) {
      clearInterval(wakeFallbackTimer);
      wakeFallbackTimer = null;
    }
    if (wakeFallbackVideo) {
      try {
        wakeFallbackVideo.pause();
        wakeFallbackVideo.srcObject = null;
      } catch (_) {}
      if (wakeFallbackVideo.parentNode) {
        wakeFallbackVideo.parentNode.removeChild(wakeFallbackVideo);
      }
      wakeFallbackVideo = null;
    }
    if (wakeFallbackStream) {
      try {
        wakeFallbackStream.getTracks().forEach((t) => t.stop());
      } catch (_) {}
      wakeFallbackStream = null;
    }
    wakeFallbackCanvas = null;
  }

  async function startWakeFallbackVideo() {
    if (wakeFallbackVideo && !wakeFallbackVideo.paused) return true;
    try {
      const dummyCanvas = document.createElement("canvas");
      dummyCanvas.width = 2;
      dummyCanvas.height = 2;
      const dctx = dummyCanvas.getContext("2d");
      if (!dctx || typeof dummyCanvas.captureStream !== "function") {
        return false;
      }
      let tick = 0;
      const drawDot = () => {
        tick = (tick + 1) % 2;
        dctx.fillStyle = tick ? "#000000" : "#010101";
        dctx.fillRect(0, 0, 2, 2);
      };
      drawDot();

      const stream = dummyCanvas.captureStream(1);
      const video = document.createElement("video");
      video.muted = true;
      video.playsInline = true;
      video.setAttribute("playsinline", "");
      video.setAttribute("webkit-playsinline", "");
      video.loop = true;
      video.srcObject = stream;
      // 画面表示の邪魔にならないよう1px透明で配置（display:noneだとSafariが再生停止する場合があるため避ける）
      Object.assign(video.style, {
        position: "fixed",
        width: "1px",
        height: "1px",
        opacity: "0.001",
        pointerEvents: "none",
        left: "0",
        bottom: "0",
        zIndex: "-1",
      });
      document.body.appendChild(video);

      await video.play();
      wakeFallbackCanvas = dummyCanvas;
      wakeFallbackStream = stream;
      wakeFallbackVideo = video;
      // 定期的に1px更新して映像ストリームのアクティブ状態を維持
      wakeFallbackTimer = setInterval(drawDot, 10000);
      return true;
    } catch (_) {
      stopWakeFallbackVideo();
      return false;
    }
  }

  function disarmKeepAwakeUnlock() {
    if (!keepAwakeUnlockArmed) return;
    keepAwakeUnlockArmed = false;
    window.removeEventListener("pointerdown", onKeepAwakeUserGesture, true);
    window.removeEventListener("touchstart", onKeepAwakeUserGesture, true);
    window.removeEventListener("keydown", onKeepAwakeUserGesture, true);
  }

  function onKeepAwakeUserGesture() {
    disarmKeepAwakeUnlock();
    if (keepAwakeEnabled && isCastActive() && document.visibilityState === "visible") {
      requestKeepAwake();
    }
  }

  function armKeepAwakeUnlock() {
    if (keepAwakeUnlockArmed) return;
    keepAwakeUnlockArmed = true;
    window.addEventListener("pointerdown", onKeepAwakeUserGesture, true);
    window.addEventListener("touchstart", onKeepAwakeUserGesture, true);
    window.addEventListener("keydown", onKeepAwakeUserGesture, true);
  }

  async function requestKeepAwake() {
    if (!keepAwakeEnabled || !isCastActive() || document.visibilityState !== "visible") {
      return;
    }

    // 1. 標準の Screen Wake Lock API を優先（iPadOS 16.4+ Safari / Chrome / Edge の HTTPS 環境）
    if ("wakeLock" in navigator && navigator.wakeLock && typeof navigator.wakeLock.request === "function") {
      try {
        if (!wakeLockSentinel || wakeLockSentinel.released) {
          const sentinel = await navigator.wakeLock.request("screen");
          wakeLockSentinel = sentinel;
          sentinel.addEventListener("release", () => {
            if (wakeLockSentinel === sentinel) {
              wakeLockSentinel = null;
            }
          });
        }
        // Wake Lock 取得成功時はフォールバック動画を停止
        stopWakeFallbackVideo();
        disarmKeepAwakeUnlock();
        return;
      } catch (_) {
        // 自動ロック制限・ジェスチャー未発生・非HTTPS等の場合はフォールバックへ
      }
    }

    // 2. フォールバック：極小の無音インライン動画再生
    const ok = await startWakeFallbackVideo();
    if (ok) {
      disarmKeepAwakeUnlock();
    } else {
      // 自動再生ポリシー等で拒否された場合は初回タップ・キー操作で再試行
      armKeepAwakeUnlock();
    }
  }

  async function releaseKeepAwake() {
    disarmKeepAwakeUnlock();
    stopWakeFallbackVideo();
    if (wakeLockSentinel) {
      const sentinel = wakeLockSentinel;
      wakeLockSentinel = null;
      try {
        await sentinel.release();
      } catch (_) {}
    }
  }

  function updateKeepAwakeUI() {
    if (!btnKeepAwake) return;
    btnKeepAwake.classList.toggle("active", keepAwakeEnabled);
    const icon = btnKeepAwake.querySelector(".icon");
    const label = btnKeepAwake.querySelector(".label");
    if (icon) icon.textContent = keepAwakeEnabled ? "☀️" : "🌙";
    if (label) label.textContent = keepAwakeEnabled ? "点灯ON" : "点灯OFF";
  }

  function syncKeepAwake() {
    updateKeepAwakeUI();
    if (keepAwakeEnabled && isCastActive()) {
      requestKeepAwake();
    } else {
      releaseKeepAwake();
    }
  }

  // 別アプリ・別タブから戻ってきたときに Wake Lock を自動再取得する
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && keepAwakeEnabled && isCastActive()) {
      requestKeepAwake();
    }
  });

  // ==================== キャスト接続 ====================

  async function enterCastMode() {
    authScreen.classList.add("hidden");
    castScreen.classList.remove("hidden");
    requestAnimationFrame(() => {
      fitCanvasToStage();
      restoreMenuBtnPosition();
      positionToolbarAtMenuBtn();
    });
    focusCanvas();
    syncKeepAwake();
    await loadSystemInfo();
    connectVideo();
    connectInput();
    detectKeyboardLayoutAsync();
    // ユーザー明示ミュートでなければ音声を自動開始（iPad等は初回画面タップで自動アンロック）
    if (!userMutedAudio) {
      armAutoAudioUnlock();
      tryAutoStartAudio();
    }
  }

  async function loadSystemInfo() {
    try {
      const res = await fetch("/api/info", { headers: authHeaders() });
      if (res.status === 401) {
        showAuthScreen();
        return;
      }
      const info = await res.json();

      selectMonitor.innerHTML = "";
      (info.monitors || []).forEach((m) => {
        const opt = document.createElement("option");
        opt.value = String(m.index);
        opt.textContent = `${m.label} (${m.width}x${m.height})`;
        selectMonitor.appendChild(opt);
      });
      if (info.monitors && info.monitors.length > 1) {
        streamSettings.monitor = 1;
        selectMonitor.value = "1";
      } else {
        streamSettings.monitor = 0;
        selectMonitor.value = "0";
      }

      selectAudio.innerHTML = "";
      const defOpt = document.createElement("option");
      defOpt.value = "";
      defOpt.textContent = "既定のスピーカー（自動）";
      selectAudio.appendChild(defOpt);
      (info.audioDevices || []).forEach((d) => {
        const opt = document.createElement("option");
        opt.value = d.name;
        opt.textContent = d.isDefault ? `${d.name} (既定)` : d.name;
        selectAudio.appendChild(opt);
      });
      if (selectVirtualDpi && info.virtualDisplayDpi) {
        selectVirtualDpi.value = String(info.virtualDisplayDpi);
      }
    } catch (_) {
      showToast("システム情報の取得に失敗しました");
    }
  }

  function closeH264Decoder() {
    if (h264Decoder) {
      try {
        h264Decoder.close();
      } catch (_) {}
      h264Decoder = null;
    }
    h264ConfiguredW = 0;
    h264ConfiguredH = 0;
    h264NeedKey = true;
  }

  function disconnectAll() {
    clearTimeout(reconnectTimer);
    clearInterval(pingTimer);
    releaseKeepAwake();
    closeH264Decoder();
    if (clientEnv.keyboardLocked && clientEnv.supportsKeyboardLock) {
      try {
        navigator.keyboard.unlock();
      } catch (_) {}
      clientEnv.keyboardLocked = false;
      updateKbEnvUI();
    }
    if (wsVideo) {
      wsVideo.onclose = null;
      wsVideo.close();
      wsVideo = null;
    }
    if (remoteCursorEl) {
      remoteCursorEl.classList.add("hidden");
    }
    remoteCursorCache.clear();
    currentRemoteCursorId = "";
    if (wsInput) {
      wsInput.onclose = null;
      wsInput.close();
      wsInput = null;
    }
    stopAudio();
  }

  // ==================== 映像ストリーム (H.264 WebCodecs + JPEG フォールバック) ====================

  function setStatusOverlay(visible, text = "") {
    statusText.textContent = text;
    statusOverlay.classList.toggle("hidden", !visible);
  }

  function sendStreamSettings() {
    if (wsVideo && wsVideo.readyState === WebSocket.OPEN) {
      wsVideo.send(JSON.stringify({ type: "settings", ...streamSettings }));
    }
  }

  function ensureH264Decoder(width, height) {
    if (!supportsWebCodecs) return false;
    if (h264Decoder && h264Decoder.state === "configured" && h264ConfiguredW === width && h264ConfiguredH === height) {
      return true;
    }
    closeH264Decoder();
    try {
      h264Decoder = new VideoDecoder({
        output: (videoFrame) => {
          if (canvas.width !== videoFrame.displayWidth || canvas.height !== videoFrame.displayHeight) {
            canvas.width = videoFrame.displayWidth;
            canvas.height = videoFrame.displayHeight;
            fitCanvasToStage();
          }
          ctx.drawImage(videoFrame, 0, 0);
          videoFrame.close();
          recordRenderedFrame();
        },
        error: () => {
          // デコード失敗時はJPEGへ自動フォールバックして画面停止を防ぐ
          closeH264Decoder();
          streamSettings.codec = "jpeg";
          sendStreamSettings();
          showToast("H.264デコード不可のためJPEGモードへ切り替えました");
        },
      });
      h264Decoder.configure({
        codec: "avc1.64002A", // H.264 High Profile Level 4.2 (1080p 60fps 高画質対応)
        optimizeForLatency: true,
        hardwareAcceleration: "prefer-hardware",
      });
      h264ConfiguredW = width;
      h264ConfiguredH = height;
      h264NeedKey = true;
      return true;
    } catch (_) {
      closeH264Decoder();
      return false;
    }
  }

  function recordRenderedFrame() {
    frameCount++;
    const now = performance.now();
    if (now - lastFpsTick >= 1000) {
      currentFps = Math.round((frameCount * 1000) / (now - lastFpsTick));
      frameCount = 0;
      lastFpsTick = now;
      updateStatBadge();
    }
  }

  function connectVideo() {
    if (wsVideo) {
      wsVideo.onclose = null;
      wsVideo.close();
    }
    closeH264Decoder();
    setStatusOverlay(true, "映像ストリームに接続中...");

    const ws = new WebSocket(wsUrl("/ws/video"));
    ws.binaryType = "arraybuffer";
    wsVideo = ws;

    ws.onopen = () => {
      reconnectAttempts = 0;
      setStatusOverlay(false);
      if (btnReconnectNow) btnReconnectNow.classList.add("hidden");
      sendStreamSettings();
    };

    const packetQueue = [];

    ws.onmessage = (event) => {
      if (!(event.data instanceof ArrayBuffer)) return;
      // H.264 パケットは参照フレーム欠落による画質崩壊を防ぐため絶対に上書き破棄しない
      if (isDecoding) {
        if (streamSettings.codec === "jpeg" && packetQueue.length >= 1) {
          packetQueue.length = 0;
          if (ws.readyState === WebSocket.OPEN) {
            ws.send('{"type":"ack"}');
          }
        }
        packetQueue.push(event.data);
        return;
      }
      processVideoPacket(ws, event.data);
    };

    async function processVideoPacket(socket, buf) {
      isDecoding = true;
      let current = buf;
      try {
        while (current) {
          const view = new DataView(current);
          const metaLen = view.getUint32(0, false);
          const metaText = new TextDecoder().decode(new Uint8Array(current, 4, metaLen));
          const meta = JSON.parse(metaText);
          lastMeta = meta;
          if (meta.backend) currentBackend = meta.backend;
          updateRemoteCursorOverlay(meta);

          const payload = new Uint8Array(current, 4 + metaLen);

          if (meta.codec === "h264" && supportsWebCodecs) {
            const encShort = (meta.encoder || "h264").replace("h264_", "");
            currentCodecTag = `H264(${encShort})`;
            if (ensureH264Decoder(meta.encodedWidth || meta.width, meta.encodedHeight || meta.height)) {
              // デコードキューが極端に滞留した場合は次のキーフレームまで安全にスキップして遅延をリセット
              if (h264Decoder.decodeQueueSize >= 8 && !meta.isKey) {
                h264NeedKey = true;
              }
              if (h264NeedKey && !meta.isKey) {
                if (socket.readyState === WebSocket.OPEN) {
                  socket.send('{"type":"request_keyframe"}');
                }
              } else {
                h264NeedKey = false;
                h264Timestamp += Math.round(1_000_000 / Math.max(15, streamSettings.fps));
                const chunk = new EncodedVideoChunk({
                  type: meta.isKey ? "key" : "delta",
                  timestamp: h264Timestamp,
                  data: payload,
                });
                h264Decoder.decode(chunk);
              }
            }
          } else {
            currentCodecTag = streamSettings.adaptive ? "JPEG·Auto" : "JPEG";
            const jpegBlob = new Blob([payload], { type: "image/jpeg" });
            await renderJpegFrame(jpegBlob, meta);
          }

          if (socket.readyState === WebSocket.OPEN) {
            socket.send('{"type":"ack"}');
          }

          current = packetQueue.length > 0 ? packetQueue.shift() : null;
        }
      } catch (_) {
        if (socket.readyState === WebSocket.OPEN) {
          socket.send('{"type":"ack"}');
        }
      } finally {
        isDecoding = false;
      }
    }

    ws.onclose = (ev) => {
      if (ev.code === 4401) {
        authToken = "";
        localStorage.removeItem("cast_token");
        showAuthScreen();
        authError.textContent = "認証が解除されたか期限切れです。PINコードを再入力してください。";
        return;
      }
      reconnectAttempts = Math.min(reconnectAttempts + 1, 10);
      const delayMs = reconnectAttempts <= 1 ? 1500 : reconnectAttempts === 2 ? 2500 : 4000;
      setStatusOverlay(true, "再接続しています...");
      if (btnReconnectNow) btnReconnectNow.classList.remove("hidden");
      clearTimeout(reconnectTimer);
      reconnectTimer = setTimeout(() => {
        if (!castScreen.classList.contains("hidden")) {
          connectVideo();
          if (!wsInput || wsInput.readyState !== WebSocket.OPEN) connectInput();
        }
      }, delayMs);
    };
  }

  let reconnectAttempts = 0;

  function triggerImmediateReconnect() {
    if (castScreen.classList.contains("hidden")) return;
    clearTimeout(reconnectTimer);
    if (!wsVideo || wsVideo.readyState === WebSocket.CLOSED || wsVideo.readyState === WebSocket.CLOSING) {
      connectVideo();
    }
    if (!wsInput || wsInput.readyState === WebSocket.CLOSED || wsInput.readyState === WebSocket.CLOSING) {
      connectInput();
    }
    if (!userMutedAudio && (!audioEnabled || !wsAudio || wsAudio.readyState === WebSocket.CLOSED)) {
      startAudio({ fromAuto: true });
    }
  }

  btnReconnectNow?.addEventListener("click", () => {
    reconnectAttempts = 0;
    triggerImmediateReconnect();
  });

  // iPadのスリープ解除・タブ復帰・Wi-Fi復帰時に自動で即再接続する
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      setTimeout(triggerImmediateReconnect, 250);
    }
  });
  window.addEventListener("online", () => {
    setTimeout(triggerImmediateReconnect, 300);
  });
  window.addEventListener("pageshow", (ev) => {
    if (ev.persisted) {
      setTimeout(triggerImmediateReconnect, 250);
    }
  });

  async function renderJpegFrame(blob, meta) {
    if ("createImageBitmap" in window) {
      const bitmap = await createImageBitmap(blob);
      if (canvas.width !== bitmap.width || canvas.height !== bitmap.height) {
        canvas.width = bitmap.width;
        canvas.height = bitmap.height;
        fitCanvasToStage();
      }
      ctx.drawImage(bitmap, 0, 0);
      bitmap.close();
    } else {
      const url = URL.createObjectURL(blob);
      await new Promise((resolve) => {
        const img = new Image();
        img.onload = () => {
          if (canvas.width !== img.width || canvas.height !== img.height) {
            canvas.width = img.width;
            canvas.height = img.height;
            fitCanvasToStage();
          }
          ctx.drawImage(img, 0, 0);
          URL.revokeObjectURL(url);
          resolve();
        };
        img.onerror = () => {
          URL.revokeObjectURL(url);
          resolve();
        };
        img.src = url;
      });
    }

    recordRenderedFrame();
  }

  // ==================== 実カーソルオーバーレイ（ホットスポット＆カスタム形状対応） ====================

  const FALLBACK_CURSOR_INFO = {
    id: "__fallback__",
    w: 24,
    h: 24,
    hotX: 2,
    hotY: 2,
    dataUrl:
      "data:image/svg+xml;charset=utf-8," +
      encodeURIComponent(
        '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24">' +
          '<path d="M2 2 L2 20 L7 16 L11 23 L14 21.5 L10 14.5 L16 14.5 Z" fill="#ffffff" stroke="#000000" stroke-width="1.6" stroke-linejoin="round"/>' +
          "</svg>"
      ),
  };
  const remoteCursorCache = new Map();
  let currentRemoteCursorId = "";
  let currentRemoteCursorInfo = FALLBACK_CURSOR_INFO;

  // ローカル先行描画用カーソル状態（マウス移動時の体感タイムラグをゼロにする）
  const localCursorState = {
    x: 0.5,
    y: 0.5,
    updatedAt: 0,
  };

  function renderCursorAtNormalized(nx, ny, cursorInfo = currentRemoteCursorInfo) {
    if (!remoteCursorEl || !streamSettings.showCursor) return;
    const cw = canvas.clientWidth;
    const ch = canvas.clientHeight;
    if (cw <= 0 || ch <= 0) {
      remoteCursorEl.classList.add("hidden");
      return;
    }

    const info = cursorInfo || FALLBACK_CURSOR_INFO;
    if (currentRemoteCursorId !== info.id) {
      remoteCursorEl.src = info.dataUrl;
      currentRemoteCursorId = info.id;
    }
    currentRemoteCursorInfo = info;

    const monW = Math.max(1, Number(lastMeta?.width) || canvas.width || 1920);
    const monH = Math.max(1, Number(lastMeta?.height) || canvas.height || 1080);
    const scaleX = cw / monW;
    const scaleY = ch / monH;
    const uniformScale = Math.max(0.55, Math.min(2.0, Math.min(scaleX, scaleY)));
    const dispW = Math.max(14, info.w * uniformScale);
    const dispH = Math.max(14, info.h * uniformScale);
    const hotOffsetX = (info.hotX / Math.max(1, info.w)) * dispW;
    const hotOffsetY = (info.hotY / Math.max(1, info.h)) * dispH;

    const clampedX = Math.max(0, Math.min(1, nx));
    const clampedY = Math.max(0, Math.min(1, ny));
    const screenX = canvas.offsetLeft + clampedX * cw;
    const screenY = canvas.offsetTop + clampedY * ch;

    remoteCursorEl.style.width = `${dispW.toFixed(1)}px`;
    remoteCursorEl.style.height = `${dispH.toFixed(1)}px`;
    remoteCursorEl.style.transform = `translate3d(${(screenX - hotOffsetX).toFixed(1)}px, ${(screenY - hotOffsetY).toFixed(1)}px, 0)`;
    remoteCursorEl.classList.remove("hidden");
  }

  function predictLocalCursorAbs(nx, ny) {
    localCursorState.x = Math.max(0, Math.min(1, nx));
    localCursorState.y = Math.max(0, Math.min(1, ny));
    localCursorState.updatedAt = performance.now();
    renderCursorAtNormalized(localCursorState.x, localCursorState.y);
  }

  function predictLocalCursorRel(dx, dy) {
    const monW = Math.max(1, Number(lastMeta?.width) || canvas.width || 1920);
    const monH = Math.max(1, Number(lastMeta?.height) || canvas.height || 1080);
    const now = performance.now();
    // 一定時間操作がなかった場合はサーバー最新座標を起点にする
    if (now - localCursorState.updatedAt > 250 && lastMeta && typeof lastMeta.cursorX === "number") {
      localCursorState.x = lastMeta.cursorX;
      localCursorState.y = lastMeta.cursorY;
    }
    localCursorState.x = Math.max(0, Math.min(1, localCursorState.x + dx / monW));
    localCursorState.y = Math.max(0, Math.min(1, localCursorState.y + dy / monH));
    localCursorState.updatedAt = now;
    renderCursorAtNormalized(localCursorState.x, localCursorState.y);
  }

  function updateRemoteCursorOverlay(meta) {
    if (!remoteCursorEl) return;
    if (!meta || !meta.cursorVisible || !streamSettings.showCursor) {
      remoteCursorEl.classList.add("hidden");
      return;
    }

    // 新しいカーソル形状画像が届いた場合はキャッシュに登録
    if (meta.cursorImage && meta.cursorImage.id && meta.cursorImage.dataUrl) {
      if (remoteCursorCache.size >= 128) {
        remoteCursorCache.clear();
      }
      remoteCursorCache.set(meta.cursorImage.id, meta.cursorImage);
    }

    const cursorInfo =
      (meta.cursorId && remoteCursorCache.get(meta.cursorId)) ||
      (meta.cursorImage && meta.cursorImage.dataUrl ? meta.cursorImage : FALLBACK_CURSOR_INFO);

    // 直近140ms以内にローカル操作があった場合は、古いサーバー座標への巻き戻りを防ぎつつ
    // カーソル形状変化（Iビーム・リサイズ等）のみ即時反映する
    const isLocallyPredicting = performance.now() - localCursorState.updatedAt < 140;
    const drawX = isLocallyPredicting ? localCursorState.x : meta.cursorX;
    const drawY = isLocallyPredicting ? localCursorState.y : meta.cursorY;
    if (!isLocallyPredicting) {
      localCursorState.x = meta.cursorX;
      localCursorState.y = meta.cursorY;
    }
    renderCursorAtNormalized(drawX, drawY, cursorInfo);
  }

  function updateStatBadge() {
    const parts = [`${currentFps} fps`, `${currentPing} ms`];
    if (lastMeta && lastMeta.width && lastMeta.height) {
      parts.push(`${lastMeta.width}x${lastMeta.height}`);
    }
    if (currentBackend) parts.push(currentBackend);
    if (currentCodecTag) parts.push(currentCodecTag);
    if (audioEnabled) {
      if (!audioCtx || audioCtx.state !== "running") {
        parts.push("🔊ロック");
      } else if (audioRxChunks === 0) {
        parts.push("🔊待機");
      }
    }
    statBadge.textContent = parts.join(" · ");
  }

  // ==================== 音声ストリーム (端末・ブラウザ自動判別＋WebKit同期アンロック) ====================

  function updateAudioButton() {
    btnAudio.classList.toggle("audio-on", audioEnabled);
    btnAudio.querySelector(".icon").textContent = audioEnabled ? "🔊" : "🔇";
    btnAudio.querySelector(".label").textContent = audioEnabled ? "音声ON" : "音声OFF";
  }

  function teardownMediaElementAudio() {
    usingMediaElementAudio = false;
    if (audioMediaEl) {
      try {
        audioMediaEl.pause();
        audioMediaEl.srcObject = null;
      } catch (_) {}
      if (audioMediaEl.parentNode) {
        audioMediaEl.parentNode.removeChild(audioMediaEl);
      }
      audioMediaEl = null;
    }
    if (audioStreamDest) {
      try {
        audioStreamDest.disconnect();
      } catch (_) {}
      audioStreamDest = null;
    }
  }

  function routeGainToDestination(ctx) {
    if (!audioGainNode || !ctx) return;
    try {
      audioGainNode.disconnect();
    } catch (_) {}
    try {
      audioGainNode.connect(ctx.destination);
    } catch (_) {}
  }

  function unlockAudioContextSync(forceRecreateIfLocked = false) {
    // iOS 17+ / iPadOS 17+ の消音モード（サイレントスイッチ）でも再生できるよう playback に設定
    try {
      if (navigator.audioSession && "type" in navigator.audioSession) {
        navigator.audioSession.type = "playback";
      }
    } catch (_) {}

    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return null;

    // ユーザージェスチャー外で作られてロックされた AudioContext は、
    // iPad/Safari では後から resume() しても無音のままになる場合があるため同期ジェスチャー内で作り直す
    if (forceRecreateIfLocked && audioCtx && audioCtx.state !== "running") {
      clearScheduledAudioNodes();
      teardownMediaElementAudio();
      try {
        if (audioWorkletNode) audioWorkletNode.disconnect();
      } catch (_) {}
      audioWorkletNode = null;
      usingAudioWorklet = false;
      workletAlive = false;
      try {
        if (audioGainNode) audioGainNode.disconnect();
      } catch (_) {}
      audioGainNode = null;
      try {
        audioCtx.close().catch(() => {});
      } catch (_) {}
      audioCtx = null;
    }

    if (!audioCtx) {
      // WebKit系（iPad/iPhone全ブラウザ・macOS Safari）は端末ネイティブレートに任せる
      if (isSafariWebKit) {
        audioCtx = new AudioCtx();
      } else {
        try {
          audioCtx = new AudioCtx({ sampleRate: 48000, latencyHint: "interactive" });
        } catch (_) {
          audioCtx = new AudioCtx();
        }
      }
    }

    if (!audioGainNode) {
      audioGainNode = audioCtx.createGain();
      audioGainNode.gain.value = 1.0;
    }

    // iPad Chrome (WKWebView) / Safari 向け:
    // MediaStreamAudioDestinationNode + <audio playsinline> をユーザージェスチャーの同期コールスタック内で再生し、
    // iOSのメディア再生セッション（Playbackカテゴリ）を確実に起動させる
    if (isSafariWebKit && typeof audioCtx.createMediaStreamDestination === "function") {
      try {
        if (!audioStreamDest) {
          audioStreamDest = audioCtx.createMediaStreamDestination();
        }
        try {
          audioGainNode.disconnect();
        } catch (_) {}
        audioGainNode.connect(audioStreamDest);

        if (!audioMediaEl) {
          const el = document.createElement("audio");
          el.playsInline = true;
          el.setAttribute("playsinline", "");
          el.setAttribute("webkit-playsinline", "");
          el.autoplay = true;
          el.muted = false;
          el.volume = 1.0;
          el.srcObject = audioStreamDest.stream;
          Object.assign(el.style, {
            position: "fixed",
            width: "1px",
            height: "1px",
            opacity: "0",
            pointerEvents: "none",
          });
          document.body.appendChild(el);
          audioMediaEl = el;
        }

        const p = audioMediaEl.play();
        usingMediaElementAudio = true;
        if (p && typeof p.catch === "function") {
          p.catch(() => {
            // <audio> 再生が拒否された場合は直結の WebAudio 出力へ自動フォールバック
            teardownMediaElementAudio();
            routeGainToDestination(audioCtx);
          });
        }
      } catch (_) {
        teardownMediaElementAudio();
        routeGainToDestination(audioCtx);
      }
    } else {
      routeGainToDestination(audioCtx);
    }

    // ユーザージェスチャーの同期コールスタック内で無音1サンプルを再生してブラウザの音声ロックを確実に解除
    try {
      if (audioCtx.state === "suspended" || audioCtx.state === "interrupted") {
        audioCtx.resume().catch(() => {});
      }
      const silentBuf = audioCtx.createBuffer(1, 1, audioCtx.sampleRate);
      const silentSrc = audioCtx.createBufferSource();
      silentSrc.buffer = silentBuf;
      silentSrc.connect(audioGainNode);
      silentSrc.start(0);
    } catch (_) {}

    return audioCtx;
  }

  function armAutoAudioUnlock() {
    if (audioUnlockPending) return;
    audioUnlockPending = true;
    const onFirstGesture = (event) => {
      // 音声ボタン自体のタップ時は click ハンドラと二重発火しないようスキップ
      if (event && event.target && btnAudio && btnAudio.contains(event.target)) {
        return;
      }
      audioUnlockPending = false;
      window.removeEventListener("pointerdown", onFirstGesture, true);
      window.removeEventListener("touchstart", onFirstGesture, true);
      window.removeEventListener("keydown", onFirstGesture, true);
      if (userMutedAudio) return;
      if (audioEnabled && audioCtx && audioCtx.state === "running") {
        return;
      }
      if (!castScreen.classList.contains("hidden")) {
        startAudio({ fromAuto: false, forceRecreateIfLocked: true });
      }
    };
    window.addEventListener("pointerdown", onFirstGesture, { capture: true, passive: true });
    window.addEventListener("touchstart", onFirstGesture, { capture: true, passive: true });
    window.addEventListener("keydown", onFirstGesture, { capture: true, passive: true });
  }

  function tryAutoStartAudio() {
    // まず自動開始を試行（PIN「接続する」押下時にアンロック済みならiPadでも即音声ONになる）。
    // 自動再生制限でブロックされた場合のみ初回タップで自動アンロックへフォールバックする。
    startAudio({ fromAuto: true });
  }

  async function startAudio(opts = {}) {
    const fromAuto = Boolean(opts && opts.fromAuto);
    const forceRecreateIfLocked = Boolean(opts && opts.forceRecreateIfLocked);
    const myGen = ++audioStartGen;
    clearTimeout(audioReconnectTimer);
    clearTimeout(workletWatchdog);
    clearTimeout(audioDiagTimer);
    audioRxChunks = 0;
    audioRxPeak = 0;
    try {
      // 重要: await より前に同期的に AudioContext を生成・アンロックする（Safari / iPad Chrome 必須）
      const ctx = unlockAudioContextSync(forceRecreateIfLocked);
      if (!ctx) {
        if (!fromAuto) showToast("このブラウザは音声再生に対応していません");
        return;
      }

      // iPad/Safari 等でジェスチャー外の ctx.resume() が永久ハングするのを防ぐためタイムアウト付きで待機
      if (ctx.state === "suspended" || ctx.state === "interrupted") {
        try {
          await Promise.race([
            ctx.resume(),
            new Promise((resolve) => setTimeout(resolve, 300)),
          ]);
        } catch (_) {}
      }

      // 待機中に別の startAudio() / stopAudio() が実行された場合は古い実行を破棄して競合を防ぐ
      if (myGen !== audioStartGen) {
        return;
      }

      // 自動開始時にブラウザの自動再生制限でロックされたままなら、初回タップ待ちへ移行
      if (fromAuto && ctx.state !== "running") {
        armAutoAudioUnlock();
        showToast("画面を1回タップするとPC音声が自動でONになります", 3000);
        return;
      }

      // 端末・ブラウザ・サンプルレートを自動判別して最適な再生方式を選択
      // WebKit系（iPad/iPhone/macOS Safari）および 48kHz 以外の環境では AudioBufferSourceNode を自動選択
      usingAudioWorklet = false;
      const canUseWorklet =
        !isSafariWebKit &&
        window.isSecureContext &&
        Boolean(ctx.audioWorklet) &&
        Math.abs((ctx.sampleRate || 48000) - 48000) < 10;

      if (canUseWorklet && !audioWorkletNode) {
        try {
          workletAlive = false;
          await ctx.audioWorklet.addModule("/static/audio-worklet.js?v=20261128a");
          if (myGen !== audioStartGen) return;
          audioWorkletNode = new AudioWorkletNode(ctx, "pcm-ring-processor", {
            outputChannelCount: [2],
          });
          audioWorkletNode.port.onmessage = (ev) => {
            if (ev.data && ev.data.type === "alive") {
              workletAlive = true;
            }
          };
          audioWorkletNode.connect(ctx.destination);
          usingAudioWorklet = true;
        } catch (_) {
          audioWorkletNode = null;
          usingAudioWorklet = false;
        }
      } else if (canUseWorklet && audioWorkletNode) {
        usingAudioWorklet = true;
        try {
          audioWorkletNode.port.postMessage({ type: "reset" });
        } catch (_) {}
      }

      // 互換再生（iPad/Safari等）用のマスターゲインを確保
      if (!audioGainNode) {
        audioGainNode = ctx.createGain();
        audioGainNode.gain.value = 1.0;
        audioGainNode.connect(ctx.destination);
      }

      // 万が一 AudioWorklet がオーディオスレッドで応答しない環境なら 1.2 秒後に自動で互換再生へフォールバック
      if (usingAudioWorklet && !workletAlive) {
        workletWatchdog = setTimeout(() => {
          if (audioEnabled && usingAudioWorklet && !workletAlive) {
            usingAudioWorklet = false;
            try {
              if (audioWorkletNode) audioWorkletNode.disconnect();
            } catch (_) {}
            audioWorkletNode = null;
          }
        }, 1200);
      }

      clearScheduledAudioNodes();
      const initLead = isSafariWebKit || isMobileBrowser ? 0.085 : 0.065;
      nextPlayTime = ctx.currentTime + initLead;

      if (wsAudio) {
        try {
          wsAudio.onclose = null;
          wsAudio.close();
        } catch (_) {}
        wsAudio = null;
      }

      const ws = new WebSocket(wsUrl("/ws/audio"));
      ws.binaryType = "arraybuffer";
      wsAudio = ws;

      ws.onmessage = (event) => {
        if (typeof event.data === "string") {
          try {
            const info = JSON.parse(event.data);
            if (info.type === "audio_format") {
              audioSampleRate = info.sampleRate || 48000;
              audioChannels = info.channels || 2;
            }
          } catch (_) {}
          return;
        }
        if (!audioCtx || !audioEnabled) return;
        audioRxChunks++;
        if (audioRxChunks % 15 === 1 && event.data instanceof ArrayBuffer) {
          const s = new Int16Array(event.data);
          let pk = 0;
          for (let i = 0; i < s.length; i += 16) {
            const v = s[i] < 0 ? -s[i] : s[i];
            if (v > pk) pk = v;
          }
          audioRxPeak = pk;
        }
        if (audioCtx.state === "suspended" || audioCtx.state === "interrupted") {
          audioCtx.resume().catch(() => {});
        }
        if (usingMediaElementAudio && audioMediaEl && audioMediaEl.paused) {
          audioMediaEl.play().catch(() => {});
        }

        if (usingAudioWorklet && audioWorkletNode) {
          // ゼロコピー転送でオーディオスレッドのリングバッファへ直接投入
          audioWorkletNode.port.postMessage(event.data, [event.data]);
        } else {
          playPcmFallback(event.data);
        }
      };

      ws.onclose = () => {
        if (audioEnabled && !userMutedAudio && !castScreen.classList.contains("hidden")) {
          // 通信瞬断時は自動再接続
          audioReconnectTimer = setTimeout(() => {
            if (!userMutedAudio && !castScreen.classList.contains("hidden")) {
              startAudio({ fromAuto: true });
            }
          }, 1500);
        } else if (audioEnabled) {
          audioEnabled = false;
          updateAudioButton();
        }
      };

      audioEnabled = true;
      updateAudioButton();
      const modeText = usingAudioWorklet
        ? "PC音声ON（低遅延 AudioWorklet）"
        : usingMediaElementAudio
          ? "PC音声ON（iPadメディア再生モード）"
          : isSafariWebKit
            ? "PC音声ON（iPad/Safari 最適モード）"
            : "PC音声ON（互換ストリーミング）";
      showToast(modeText);

      // 2秒後に受信・再生状態を自動診断し、無音やPC側エラーがあれば原因を画面通知する
      audioDiagTimer = setTimeout(async () => {
        if (!audioEnabled || myGen !== audioStartGen) return;
        const ctxState = audioCtx ? audioCtx.state : "none";
        if (audioRxChunks === 0 || ctxState !== "running") {
          let pcInfo = "";
          try {
            const r = await fetch("/api/audio/diag", { headers: authHeaders() });
            if (r.ok) {
              const d = await r.json();
              if (d.lastError) {
                pcInfo = ` / PCエラー: ${d.lastError}`;
              } else {
                pcInfo = ` / PC送信:${d.chunksSent} (${d.activeMic || d.targetDevice}, peak:${d.lastPeak})`;
              }
            }
          } catch (_) {}
          showToast(`音声診断: ctx=${ctxState}, 受信=${audioRxChunks}${pcInfo}`, 5500);
        }
      }, 2000);
    } catch (_) {
      if (!fromAuto) {
        showToast("音声の開始に失敗しました");
      }
      stopAudio();
    }
  }

  function clearScheduledAudioNodes() {
    for (const node of scheduledAudioNodes) {
      try {
        node.onended = null;
        node.stop();
        node.disconnect();
      } catch (_) {}
    }
    scheduledAudioNodes.clear();
  }

  function playPcmFallback(arrayBuffer) {
    const int16 = new Int16Array(arrayBuffer);
    const chCount = Math.max(1, audioChannels || 2);
    const frameLength = Math.floor(int16.length / chCount);
    if (frameLength <= 0) return;

    const sampleRate = audioSampleRate || 48000;
    const now = audioCtx.currentTime;
    // WebKit / モバイルは通信揺らぎを吸収できる余裕を持たせる
    const targetLead = isSafariWebKit || isMobileBrowser ? 0.085 : 0.065;
    const maxLead = isSafariWebKit || isMobileBrowser ? 0.28 : 0.22;

    let needFadeIn = false;
    if (nextPlayTime < now + 0.004) {
      // アンダーラン（過去時刻への予約を防ぎ、安全な先頭から復帰）
      nextPlayTime = now + targetLead;
      needFadeIn = true;
    } else if (nextPlayTime - now > maxLead) {
      // 遅延が上限を超えた場合は、予約済みの古いノードを確実に停止して二重再生を防止
      clearScheduledAudioNodes();
      nextPlayTime = now + targetLead;
      needFadeIn = true;
    }

    const audioBuffer = audioCtx.createBuffer(chCount, frameLength, sampleRate);
    const fadeLen = needFadeIn ? Math.min(48, frameLength) : 0;
    for (let ch = 0; ch < chCount; ch++) {
      const channelData = audioBuffer.getChannelData(ch);
      for (let i = 0; i < frameLength; i++) {
        let sample = int16[i * chCount + ch] / 32768.0;
        if (fadeLen > 0 && i < fadeLen) {
          sample *= i / fadeLen;
        }
        channelData[i] = sample;
      }
    }

    // 再生キュー残量に応じて ±0.6% の微小速度補正でクロックドリフトを滑らかに吸収
    const lead = nextPlayTime - now;
    let rate = 1.0;
    if (lead > targetLead + 0.055) {
      rate = 1.006;
    } else if (lead < targetLead - 0.032) {
      rate = 0.994;
    }

    const src = audioCtx.createBufferSource();
    src.buffer = audioBuffer;
    if (rate !== 1.0) {
      src.playbackRate.value = rate;
    }
    src.connect(audioGainNode || audioCtx.destination);
    scheduledAudioNodes.add(src);
    src.onended = () => {
      scheduledAudioNodes.delete(src);
      try {
        src.disconnect();
      } catch (_) {}
    };
    src.start(nextPlayTime);
    nextPlayTime += audioBuffer.duration / rate;
  }

  function stopAudio() {
    audioStartGen++;
    clearTimeout(audioReconnectTimer);
    clearTimeout(workletWatchdog);
    clearTimeout(audioDiagTimer);
    audioRxChunks = 0;
    audioRxPeak = 0;
    audioEnabled = false;
    clearScheduledAudioNodes();
    if (audioMediaEl) {
      try {
        audioMediaEl.pause();
      } catch (_) {}
    }
    if (audioWorkletNode) {
      try {
        audioWorkletNode.port.postMessage({ type: "reset" });
      } catch (_) {}
    }
    if (wsAudio) {
      wsAudio.onclose = null;
      wsAudio.close();
      wsAudio = null;
    }
    updateAudioButton();
  }

  // タブ復帰・スリープ復帰時に中断された AudioContext / 音声ストリームを自動復旧
  function resumeAudioOnForeground() {
    if (document.hidden || userMutedAudio || castScreen.classList.contains("hidden")) return;
    if (audioEnabled && audioCtx && (audioCtx.state === "suspended" || audioCtx.state === "interrupted")) {
      audioCtx.resume().catch(() => {
        armAutoAudioUnlock();
      });
    }
    if (audioEnabled && (!wsAudio || wsAudio.readyState === WebSocket.CLOSED)) {
      startAudio({ fromAuto: true });
    }
  }
  document.addEventListener("visibilitychange", resumeAudioOnForeground);
  window.addEventListener("focus", resumeAudioOnForeground);

  btnAudio.addEventListener("click", () => {
    if (audioEnabled) {
      userMutedAudio = true;
      stopAudio();
      showToast("PC音声をOFFにしました");
    } else {
      userMutedAudio = false;
      startAudio({ fromAuto: false, forceRecreateIfLocked: true });
    }
    focusCanvas();
  });

  // ==================== 入力WebSocket ＋ requestAnimationFrame バッチ送信 ====================

  const INPUT_MIN_INTERVAL_MS = 8; // 120Hz相当の先頭即時送信スロットリング
  const inputBatch = {
    pendingAbs: null,   // { x, y }
    pendingRelDx: 0,
    pendingRelDy: 0,
    pendingWheelDx: 0,
    pendingWheelDy: 0,
    timerId: 0,
    lastSentAt: 0,
  };

  function flushInputBatch() {
    if (inputBatch.timerId) {
      clearTimeout(inputBatch.timerId);
      inputBatch.timerId = 0;
    }
    if (!wsInput || wsInput.readyState !== WebSocket.OPEN) {
      inputBatch.pendingAbs = null;
      inputBatch.pendingRelDx = 0;
      inputBatch.pendingRelDy = 0;
      inputBatch.pendingWheelDx = 0;
      inputBatch.pendingWheelDy = 0;
      return;
    }
    let sent = false;
    if (inputBatch.pendingAbs) {
      const rx = Math.round(inputBatch.pendingAbs.x * 100000) / 100000;
      const ry = Math.round(inputBatch.pendingAbs.y * 100000) / 100000;
      wsInput.send(JSON.stringify({ type: "mouse_move", x: rx, y: ry }));
      inputBatch.pendingAbs = null;
      sent = true;
    }
    if (inputBatch.pendingRelDx !== 0 || inputBatch.pendingRelDy !== 0) {
      wsInput.send(
        JSON.stringify({
          type: "mouse_rel",
          dx: Math.round(inputBatch.pendingRelDx),
          dy: Math.round(inputBatch.pendingRelDy),
        })
      );
      inputBatch.pendingRelDx = 0;
      inputBatch.pendingRelDy = 0;
      sent = true;
    }
    if (inputBatch.pendingWheelDx !== 0 || inputBatch.pendingWheelDy !== 0) {
      wsInput.send(
        JSON.stringify({
          type: "mouse_wheel",
          dx: Math.round(inputBatch.pendingWheelDx),
          dy: Math.round(inputBatch.pendingWheelDy),
        })
      );
      inputBatch.pendingWheelDx = 0;
      inputBatch.pendingWheelDy = 0;
      sent = true;
    }
    if (sent) {
      inputBatch.lastSentAt = performance.now();
    }
  }

  function scheduleInputFlush() {
    const elapsed = performance.now() - inputBatch.lastSentAt;
    if (elapsed >= INPUT_MIN_INTERVAL_MS) {
      // フレーム待ちせず即座に送信してPC側カーソル反応の遅延を極小化
      flushInputBatch();
      return;
    }
    if (!inputBatch.timerId) {
      inputBatch.timerId = setTimeout(flushInputBatch, Math.max(1, Math.ceil(INPUT_MIN_INTERVAL_MS - elapsed)));
    }
  }

  function queueMouseMove(x, y) {
    predictLocalCursorAbs(x, y);
    inputBatch.pendingAbs = { x, y };
    scheduleInputFlush();
  }

  function queueMouseRel(dx, dy) {
    predictLocalCursorRel(dx, dy);
    inputBatch.pendingRelDx += dx;
    inputBatch.pendingRelDy += dy;
    scheduleInputFlush();
  }

  function queueMouseWheel(dy, dx = 0) {
    flushPendingCmdTap();
    inputBatch.pendingWheelDy += dy;
    inputBatch.pendingWheelDx += dx;
    scheduleInputFlush();
  }

  function sendInput(payload) {
    // ⌘+クリック / ⌘+ホイール時は保留中の⌘押下を先に送信し、ショートカットを維持
    if (payload && (payload.type === "mouse_button" || payload.type === "mouse_wheel")) {
      flushPendingCmdTap();
    }
    // クリックやキー押下の直前に未送信の移動バッチを即フラッシュして位置ズレを防止
    if (inputBatch.timerId || inputBatch.pendingAbs || inputBatch.pendingRelDx !== 0 || inputBatch.pendingRelDy !== 0) {
      flushInputBatch();
    }
    if (wsInput && wsInput.readyState === WebSocket.OPEN) {
      wsInput.send(JSON.stringify(payload));
    }
  }

  function connectInput() {
    if (wsInput) {
      wsInput.onclose = null;
      wsInput.close();
    }
    const ws = new WebSocket(wsUrl("/ws/input"));
    wsInput = ws;

    ws.onopen = () => {
      clearInterval(pingTimer);
      pingTimer = setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: "ping", t: performance.now() }));
        }
      }, 2000);
    };

    ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data);
        if (msg.type === "pong" && typeof msg.t === "number") {
          currentPing = Math.max(1, Math.round(performance.now() - msg.t));
          updateStatBadge();
        }
      } catch (_) {}
    };
  }

  function clientToNormalized(clientX, clientY) {
    let rect = cachedCanvasRect;
    if (!rect || rect.width <= 0 || rect.height <= 0) {
      rect = canvas.getBoundingClientRect();
      if (rect.width > 0 && rect.height > 0) {
        cachedCanvasRect = rect;
      }
    }
    if (!rect || rect.width <= 0 || rect.height <= 0) return null;
    const x = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    const y = Math.max(0, Math.min(1, (clientY - rect.top) / rect.height));
    return { x, y };
  }

  // ==================== マウス操作（PC・iPad外付けマウス・右クリック完全対応） ====================

  let lastRightPointerDownAt = 0;
  const pressedMouseButtons = new Set();

  function releaseAllRemoteMouseButtons() {
    if (pressedMouseButtons.size === 0) return;
    pressedMouseButtons.forEach((btn) => {
      sendInput({ type: "mouse_button", button: btn, action: "up" });
    });
    pressedMouseButtons.clear();
  }

  // キャスト画面表示中は、入力フォーム以外でのキャスト先ブラウザ右クリックメニューを完全に抑止し、
  // Mac/iPadトラックパッドの2本指タップ等（pointerdown(button=2)無しでcontextmenu発火）もホスト右クリックへ転送する
  window.addEventListener(
    "contextmenu",
    (e) => {
      if (castScreen.classList.contains("hidden")) return;
      const target = e.target;
      if (target && ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)) return;

      e.preventDefault();
      e.stopPropagation();

      if (target === canvas || target === stage) {
        const now = performance.now();
        // Macの Ctrl+左クリック（Windowsの複数選択用途）では右クリックを追加送信しない
        const isMacCtrlLeftClick = clientEnv.isApple && e.ctrlKey;
        // 直前に pointerdown(button=2) が来ていない場合（トラックパッド2本指タップ等）はここで右クリック送信
        if (!isMacCtrlLeftClick && now - lastRightPointerDownAt > 250) {
          const pos = clientToNormalized(e.clientX, e.clientY);
          if (pos) {
            focusCanvas();
            sendInput({ type: "mouse_button", button: "right", action: "click", x: pos.x, y: pos.y });
          }
        }
      }
    },
    { capture: true }
  );

  canvas.addEventListener("auxclick", (e) => {
    e.preventDefault();
    e.stopPropagation();
  });

  canvas.addEventListener("mousedown", (e) => {
    if (e.button === 1 || e.button === 2) {
      e.preventDefault();
    }
  });

  canvas.addEventListener("pointermove", (e) => {
    if (e.pointerType === "touch") return;
    const pos = clientToNormalized(e.clientX, e.clientY);
    if (pos) queueMouseMove(pos.x, pos.y);
  });

  canvas.addEventListener("pointerdown", (e) => {
    if (e.pointerType === "touch") return;
    e.preventDefault();
    focusCanvas();
    try {
      canvas.setPointerCapture(e.pointerId);
    } catch (_) {}
    const pos = clientToNormalized(e.clientX, e.clientY);
    if (!pos) return;
    const btn = e.button === 2 ? "right" : e.button === 1 ? "middle" : "left";
    if (btn === "right") {
      lastRightPointerDownAt = performance.now();
    }
    pressedMouseButtons.add(btn);
    // 未送信の古い移動座標を破棄し、押下時の正確な座標へ移動してからボタン押下を送る
    inputBatch.pendingAbs = null;
    sendInput({ type: "mouse_button", button: btn, action: "down", x: pos.x, y: pos.y });
  });

  canvas.addEventListener("pointerup", (e) => {
    if (e.pointerType === "touch") return;
    e.preventDefault();
    try {
      if (canvas.hasPointerCapture && canvas.hasPointerCapture(e.pointerId)) {
        canvas.releasePointerCapture(e.pointerId);
      }
    } catch (_) {}
    const pos = clientToNormalized(e.clientX, e.clientY);
    if (!pos) return;
    const btn = e.button === 2 ? "right" : e.button === 1 ? "middle" : "left";
    pressedMouseButtons.delete(btn);
    inputBatch.pendingAbs = null;
    sendInput({ type: "mouse_button", button: btn, action: "up", x: pos.x, y: pos.y });
  });

  canvas.addEventListener("pointercancel", releaseAllRemoteMouseButtons);
  canvas.addEventListener("lostpointercapture", releaseAllRemoteMouseButtons);

  canvas.addEventListener(
    "wheel",
    (e) => {
      e.preventDefault();
      const dy = Math.round(-Math.sign(e.deltaY) * Math.min(360, Math.max(60, Math.abs(e.deltaY) * 1.2)));
      const dx = Math.round(Math.sign(e.deltaX) * Math.min(360, Math.max(0, Math.abs(e.deltaX) * 1.2)));
      queueMouseWheel(dy, dx);
    },
    { passive: false }
  );

  // ==================== iPad / タッチ操作ハンドラ ====================

  let touchState = {
    activeCount: 0,
    startX: 0,
    startY: 0,
    lastX: 0,
    lastY: 0,
    moved: false,
    startTime: 0,
    longPressTimer: null,
    rightClickedByLongPress: false,
    isDraggingLeft: false,
    twoFingerStartY: 0,
    twoFingerMoved: false,
    lastTapTime: 0,
    doubleTapDrag: false,
  };

  function clearLongPress() {
    if (touchState.longPressTimer) {
      clearTimeout(touchState.longPressTimer);
      touchState.longPressTimer = null;
    }
  }

  stage.addEventListener(
    "touchstart",
    (e) => {
      if (e.target !== canvas && e.target !== stage) return;
      e.preventDefault();
      focusCanvas();
      clearLongPress();

      const touches = e.touches;
      touchState.activeCount = touches.length;

      if (touches.length === 1) {
        const t = touches[0];
        touchState.startX = t.clientX;
        touchState.startY = t.clientY;
        touchState.lastX = t.clientX;
        touchState.lastY = t.clientY;
        touchState.moved = false;
        touchState.startTime = performance.now();
        touchState.rightClickedByLongPress = false;
        touchState.isDraggingLeft = false;

        if (controlMode === "direct") {
          const pos = clientToNormalized(t.clientX, t.clientY);
          // タッチ直後に即時ホバー移動を送り、Excel列境界などのカーソル形状変化を即座に反映
          if (pos) sendInput({ type: "mouse_move", x: pos.x, y: pos.y });
          touchState.longPressTimer = setTimeout(() => {
            if (!touchState.moved && touchState.activeCount === 1) {
              touchState.rightClickedByLongPress = true;
              const p = clientToNormalized(touchState.lastX, touchState.lastY);
              if (p) {
                sendInput({ type: "mouse_button", button: "right", action: "click", x: p.x, y: p.y });
                showToast("右クリック", 800);
              }
            }
          }, 450);
        } else {
          const now = performance.now();
          if (now - touchState.lastTapTime < 340) {
            touchState.doubleTapDrag = true;
            sendInput({ type: "mouse_button", button: "left", action: "down" });
          } else {
            touchState.doubleTapDrag = false;
          }
        }
      } else if (touches.length === 2) {
        clearLongPress();
        if (touchState.isDraggingLeft) {
          sendInput({ type: "mouse_button", button: "left", action: "up" });
          touchState.isDraggingLeft = false;
        }
        touchState.twoFingerStartY = (touches[0].clientY + touches[1].clientY) / 2;
        touchState.twoFingerMoved = false;
      }
    },
    { passive: false }
  );

  stage.addEventListener(
    "touchmove",
    (e) => {
      if (e.target !== canvas && e.target !== stage) return;
      e.preventDefault();
      const touches = e.touches;

      if (touches.length === 1) {
        const t = touches[0];
        const dx = t.clientX - touchState.lastX;
        const dy = t.clientY - touchState.lastY;
        const totalDist = Math.hypot(t.clientX - touchState.startX, t.clientY - touchState.startY);

        if (totalDist > 5) {
          touchState.moved = true;
          clearLongPress();
        }

        if (controlMode === "direct") {
          const pos = clientToNormalized(t.clientX, t.clientY);
          if (pos) {
            if (touchState.moved && !touchState.isDraggingLeft && !touchState.rightClickedByLongPress) {
              const startPos = clientToNormalized(touchState.startX, touchState.startY);
              if (startPos) {
                sendInput({ type: "mouse_button", button: "left", action: "down", x: startPos.x, y: startPos.y });
                touchState.isDraggingLeft = true;
              }
            }
            queueMouseMove(pos.x, pos.y);
          }
        } else {
          const rdx = dx * touchpadSensitivity;
          const rdy = dy * touchpadSensitivity;
          if (rdx !== 0 || rdy !== 0) {
            queueMouseRel(rdx, rdy);
          }
        }

        touchState.lastX = t.clientX;
        touchState.lastY = t.clientY;
      } else if (touches.length === 2) {
        const midY = (touches[0].clientY + touches[1].clientY) / 2;
        const deltaY = midY - touchState.twoFingerStartY;
        if (Math.abs(deltaY) >= 10) {
          touchState.twoFingerMoved = true;
          queueMouseWheel(deltaY * 4.5, 0);
          touchState.twoFingerStartY = midY;
        }
      }
    },
    { passive: false }
  );

  stage.addEventListener(
    "touchend",
    (e) => {
      if (e.target !== canvas && e.target !== stage) return;
      e.preventDefault();
      clearLongPress();

      if (touchState.activeCount === 2 && e.touches.length === 0) {
        if (!touchState.twoFingerMoved) {
          sendInput({ type: "mouse_button", button: "right", action: "click" });
          showToast("右クリック", 800);
        }
        touchState.activeCount = 0;
        return;
      }

      if (touchState.activeCount === 1 && e.touches.length === 0) {
        if (controlMode === "direct") {
          const pos = clientToNormalized(touchState.lastX, touchState.lastY);
          if (touchState.isDraggingLeft) {
            if (pos) sendInput({ type: "mouse_button", button: "left", action: "up", x: pos.x, y: pos.y });
            touchState.isDraggingLeft = false;
          } else if (!touchState.moved && !touchState.rightClickedByLongPress && pos) {
            sendInput({ type: "mouse_button", button: "left", action: "click", x: pos.x, y: pos.y });
          }
        } else {
          if (touchState.doubleTapDrag) {
            sendInput({ type: "mouse_button", button: "left", action: "up" });
            touchState.doubleTapDrag = false;
          } else if (!touchState.moved && performance.now() - touchState.startTime < 260) {
            sendInput({ type: "mouse_button", button: "left", action: "click" });
            touchState.lastTapTime = performance.now();
          }
        }
      }

      touchState.activeCount = e.touches.length;
    },
    { passive: false }
  );

  stage.addEventListener("touchcancel", () => {
    clearLongPress();
    if (touchState.isDraggingLeft || touchState.doubleTapDrag) {
      sendInput({ type: "mouse_button", button: "left", action: "up" });
      touchState.isDraggingLeft = false;
      touchState.doubleTapDrag = false;
    }
    touchState.activeCount = 0;
  });

  // ==================== 物理キーボード転送（自動判別・キャスト元優先） ====================

  const pressedRemoteCodes = new Set();
  const CMD_EIKANA_MAX_MS = 700;
  let pendingCmdTap = null;
  const JIS_INDICATOR_CODES = new Set(["IntlYen", "IntlRo", "Convert", "NonConvert", "KanaMode"]);
  const NON_REPEAT_CODES = new Set([
    "ShiftLeft",
    "ShiftRight",
    "ControlLeft",
    "ControlRight",
    "AltLeft",
    "AltRight",
    "MetaLeft",
    "MetaRight",
    "Zenkaku",
    "Hankaku",
    "KanjiMode",
    "Lang1",
    "Lang2",
    "ImeOn",
    "ImeOff",
    "CapsLock",
  ]);

  function getCmdSide(e) {
    const code = e.code || "";
    const key = e.key || "";
    if (code === "MetaLeft" || (key === "Meta" && e.location === 1)) return "left";
    if (code === "MetaRight" || (key === "Meta" && e.location === 2)) return "right";
    return null;
  }

  function flushPendingCmdTap() {
    if (!pendingCmdTap || pendingCmdTap.flushed) return;
    pendingCmdTap.flushed = true;
    const trackKey = pendingCmdTap.mappedCode || pendingCmdTap.mappedKey;
    if (trackKey) pressedRemoteCodes.add(trackKey);
    sendInput({
      type: "key",
      code: pendingCmdTap.mappedCode,
      key: pendingCmdTap.mappedKey,
      action: "down",
      preferUnicode: false,
    });
  }

  // ローカルUIのフォーム（PIN欄・テキスト送信欄・表示中の設定パネル内フォーム）に入力中か判定
  function isTypingInLocalUI() {
    if (castScreen.classList.contains("hidden")) return true;
    const active = document.activeElement;
    if (!active) return false;
    const tag = active.tagName;
    if (!["INPUT", "TEXTAREA", "SELECT"].includes(tag)) return false;

    // 実際に表示中のキーボードパネルまたは設定パネル内の入力要素だけローカル扱い
    const inVisibleKeyboardPanel = !keyboardPanel.classList.contains("hidden") && keyboardPanel.contains(active);
    const inVisibleSettingsPanel = !settingsPanel.classList.contains("hidden") && settingsPanel.contains(active);
    if (inVisibleKeyboardPanel || inVisibleSettingsPanel) {
      return true;
    }

    // 非表示パネル等にフォーカスが取り残されている場合は強制解除してホスト優先に戻す
    focusCanvas();
    return false;
  }

  function releaseAllRemoteKeys() {
    pendingCmdTap = null;
    if (pressedRemoteCodes.size === 0) return;
    pressedRemoteCodes.clear();
    sendInput({ type: "release_all_keys" });
  }

  // 端末・ブラウザ・配列に応じたキーマッピング（キャスト元 Windows PC 優先）
  function mapKeyboardEventForHost(e) {
    let code = e.code || "";
    let key = e.key || "";

    // JIS固有キーを検知したら自動的にJIS配列へ更新
    if (JIS_INDICATOR_CODES.has(code) && clientEnv.keyboardLayout !== "jis") {
      clientEnv.keyboardLayout = "jis";
      if (!clientEnv.userTouchedUnicode) {
        kbSettings.unicodeSymbols = clientEnv.isApple;
      }
      updateKbEnvUI();
    }

    // かな / 英数キー（Lang1 / Lang2 / Eisu）を明示的な IME ON / OFF として送信
    if (code === "Lang1" || key === "Lang1" || code === "ImeOn" || key === "ImeOn") {
      return { code: "ImeOn", key: "ImeOn", preferUnicode: false };
    }
    if (code === "Lang2" || key === "Lang2" || key === "Eisu" || code === "ImeOff" || key === "ImeOff") {
      return { code: "ImeOff", key: "ImeOff", preferUnicode: false };
    }

    // JIS配列の半角/全角キー（Backquote / Zenkaku / Hankaku / KanjiMode）を確実にIMEトグルとして送信
    if (
      key === "Zenkaku" ||
      key === "Hankaku" ||
      key === "KanjiMode" ||
      (code === "Backquote" && clientEnv.keyboardLayout === "jis" && !e.shiftKey && !e.ctrlKey && !e.altKey && !e.metaKey)
    ) {
      return { code: "Zenkaku", key: "Zenkaku", preferUnicode: false };
    }

    // Mac / iPad の Command(Meta) を Windows の Ctrl として送信
    if (kbSettings.mapCmdToCtrl && (code === "MetaLeft" || code === "MetaRight" || key === "Meta")) {
      code = code === "MetaRight" ? "ControlRight" : "ControlLeft";
      key = "Control";
    }

    // 修飾キー（Ctrl/Alt/Meta）押下なしの記号文字は、配列ズレが起きやすい環境ではUnicode文字入力を使用
    const hasShortcutModifier = e.ctrlKey || e.altKey || e.metaKey;
    const isPrintableSymbol =
      !hasShortcutModifier &&
      !e.isComposing &&
      key.length === 1 &&
      key !== " " &&
      !/^[a-zA-Z0-9]$/.test(key);
    const preferUnicode = Boolean(kbSettings.unicodeSymbols && isPrintableSymbol);

    return { code, key, preferUnicode };
  }

  function handleRemoteKeyEvent(e, action) {
    if (!kbSettings.hostPriority) return;
    if (isTypingInLocalUI()) return;

    // キャスト先（ブラウザ・ツールバー・スクロール・ショートカット）の動作を最優先で抑止
    e.preventDefault();
    e.stopPropagation();
    if (typeof e.stopImmediatePropagation === "function") {
      e.stopImmediatePropagation();
    }

    const mapped = mapKeyboardEventForHost(e);

    // 修飾キーや半角/全角キーの長押し連打（e.repeat）をスキップし、IME誤切替や無駄な通信を防止
    if (action === "down" && e.repeat && NON_REPEAT_CODES.has(mapped.code)) {
      return;
    }

    // キャスト先IMEが割り込んだ場合（Process/229）でも、物理キーcodeがあればホストPC側へそのまま転送
    if ((e.isComposing || e.key === "Process" || e.keyCode === 229) && !mapped.code) {
      return;
    }

    // 左右⌘単押し＝英数/かな（他キー・マウス操作併用時は⌘+C等のショートカットをそのまま維持）
    if (kbSettings.cmdEikana) {
      const cmdSide = getCmdSide(e);
      if (action === "down") {
        if (cmdSide) {
          if (pendingCmdTap && pendingCmdTap.side === cmdSide) {
            return;
          }
          if (!pendingCmdTap && !e.ctrlKey && !e.altKey && !e.shiftKey) {
            pendingCmdTap = {
              side: cmdSide,
              mappedCode: mapped.code,
              mappedKey: mapped.key,
              downTime: performance.now(),
              flushed: false,
            };
            return;
          }
          flushPendingCmdTap();
        } else if (pendingCmdTap) {
          flushPendingCmdTap();
        }
      } else if (action === "up" && pendingCmdTap) {
        if (cmdSide === pendingCmdTap.side || (e.key === "Meta" && !cmdSide)) {
          const tap = pendingCmdTap;
          pendingCmdTap = null;
          if (tap.flushed) {
            const tapTrackKey = tap.mappedCode || tap.mappedKey;
            if (tapTrackKey) pressedRemoteCodes.delete(tapTrackKey);
            sendInput({
              type: "key",
              code: tap.mappedCode,
              key: tap.mappedKey,
              action: "up",
              preferUnicode: false,
            });
          } else if (performance.now() - tap.downTime <= CMD_EIKANA_MAX_MS) {
            const imeCode = tap.side === "left" ? "ImeOff" : "ImeOn";
            sendInput({
              type: "key",
              code: imeCode,
              key: imeCode,
              action: "press",
              preferUnicode: false,
            });
          }
          return;
        }
      }
    }

    const trackKey = mapped.code || mapped.key;
    if (action === "down") {
      if (trackKey) pressedRemoteCodes.add(trackKey);
    } else if (action === "up") {
      if (trackKey) pressedRemoteCodes.delete(trackKey);
    }

    sendInput({
      type: "key",
      code: mapped.code,
      key: mapped.key,
      action,
      preferUnicode: mapped.preferUnicode,
    });
  }

  // キャプチャフェーズ（true）でフックし、ブラウザやUI要素より先にキャスト元へ転送する
  window.addEventListener("keydown", (e) => handleRemoteKeyEvent(e, "down"), { capture: true });
  window.addEventListener("keyup", (e) => handleRemoteKeyEvent(e, "up"), { capture: true });
  window.addEventListener(
    "keypress",
    (e) => {
      if (!kbSettings.hostPriority) return;
      if (isTypingInLocalUI()) return;
      e.preventDefault();
      e.stopPropagation();
    },
    { capture: true }
  );

  // ウィンドウからフォーカスが外れた／タブ切替時に、ホストPC側の修飾キー・マウスボタン押しっぱなしを確実に解放
  window.addEventListener("blur", () => {
    releaseAllRemoteKeys();
    releaseAllRemoteMouseButtons();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      releaseAllRemoteKeys();
      releaseAllRemoteMouseButtons();
    }
  });

  // キャスト接続中（非全画面時）に誤って Ctrl+W / F5 等でタブが閉じるのを防止
  window.addEventListener("beforeunload", (e) => {
    if (!castScreen.classList.contains("hidden") && kbSettings.hostPriority) {
      e.preventDefault();
      e.returnValue = "";
    }
  });

  // ==================== ツールバー・パネルUI ====================

  btnMode.addEventListener("click", () => {
    controlMode = controlMode === "direct" ? "touchpad" : "direct";
    btnMode.querySelector(".icon").textContent = controlMode === "direct" ? "👆" : "🖱️";
    btnMode.querySelector(".label").textContent = controlMode === "direct" ? "ダイレクト" : "タッチパッド";
    showToast(
      controlMode === "direct"
        ? "ダイレクトタッチモード（タップ位置を直接クリック）"
        : "タッチパッドモード（1本指でカーソル移動・2本指タップで右クリック）"
    );
    focusCanvas();
  });

  let screenshotInFlight = false;
  btnScreenshot?.addEventListener("click", async () => {
    if (screenshotInFlight) return;
    screenshotInFlight = true;
    btnScreenshot.disabled = true;

    // 撮影時にメニューバー・メニューボタン・パネル・トーストが映り込まないよう一時非表示にする
    const wasToolbarHidden = toolbar.classList.contains("hidden");
    const wasShowBarHidden = btnShowBar.classList.contains("hidden");
    const wasKeyboardHidden = keyboardPanel.classList.contains("hidden");
    const wasSettingsHidden = settingsPanel.classList.contains("hidden");
    toolbar.classList.add("hidden");
    btnShowBar.classList.add("hidden");
    keyboardPanel.classList.add("hidden");
    settingsPanel.classList.add("hidden");
    toastEl.classList.add("hidden");

    let toastMsg = "";
    let toastDuration = 3000;
    try {
      // ブラウザの描画反映を待ってから撮影リクエストを送信
      await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));

      const res = await fetch("/api/screenshot", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...authHeaders() },
        body: JSON.stringify({ monitor: streamSettings.monitor }),
      });
      if (res.status === 401) {
        showAuthScreen();
        return;
      }
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.ok) {
        toastMsg = `PCにスクショを保存しました: ${data.filename || ""}`;
        toastDuration = 3200;
      } else {
        toastMsg = data.detail || "スクリーンショットの保存に失敗しました";
      }
    } catch (_) {
      toastMsg = "スクリーンショットの保存に失敗しました";
    } finally {
      if (!wasToolbarHidden) {
        toolbar.classList.remove("hidden");
        positionToolbarAtMenuBtn();
      }
      if (!wasShowBarHidden) {
        btnShowBar.classList.remove("hidden");
      }
      if (!wasKeyboardHidden) {
        keyboardPanel.classList.remove("hidden");
      }
      if (!wasSettingsHidden) {
        settingsPanel.classList.remove("hidden");
      }
      if (toastMsg) {
        showToast(toastMsg, toastDuration);
      }
      screenshotInFlight = false;
      btnScreenshot.disabled = false;
      focusCanvas();
    }
  });

  btnKeyboard.addEventListener("click", () => {
    settingsPanel.classList.add("hidden");
    keyboardPanel.classList.toggle("hidden");
    btnKeyboard.classList.toggle("active", !keyboardPanel.classList.contains("hidden"));
    btnSettings.classList.remove("active");
    if (!keyboardPanel.classList.contains("hidden")) {
      textInput.focus();
    } else {
      focusCanvas();
    }
  });

  btnSettings.addEventListener("click", () => {
    keyboardPanel.classList.add("hidden");
    settingsPanel.classList.toggle("hidden");
    btnSettings.classList.toggle("active", !settingsPanel.classList.contains("hidden"));
    btnKeyboard.classList.remove("active");
    if (settingsPanel.classList.contains("hidden")) {
      focusCanvas();
    }
  });

  document.querySelectorAll(".panel-close").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = document.getElementById(btn.dataset.close);
      if (target) target.classList.add("hidden");
      btnKeyboard.classList.remove("active");
      btnSettings.classList.remove("active");
      focusCanvas();
    });
  });

  // フローティングメニューボタン（☰）のドラッグ移動＆位置保存、およびツールバー座標連動
  const MENU_BTN_POS_KEY = "cast_menu_btn_pos";
  let menuBtnSuppressClick = false;

  function getSafeAreaInsets() {
    const style = getComputedStyle(document.documentElement);
    return {
      top: parseFloat(style.getPropertyValue("--sat")) || 0,
      bottom: parseFloat(style.getPropertyValue("--sab")) || 0,
      left: parseFloat(style.getPropertyValue("--sal")) || 0,
      right: parseFloat(style.getPropertyValue("--sar")) || 0,
    };
  }

  function applyMenuBtnPosition(x, y, persist = false) {
    if (!btnShowBar) return;
    const safe = getSafeAreaInsets();
    const minX = Math.max(8, safe.left + 8);
    const minY = Math.max(8, safe.top + 8);
    const vw = window.innerWidth || document.documentElement.clientWidth || 1024;
    const vh = window.innerHeight || document.documentElement.clientHeight || 768;
    const bw = btnShowBar.offsetWidth || 44;
    const bh = btnShowBar.offsetHeight || 44;
    const maxX = Math.max(minX, vw - bw - Math.max(8, safe.right + 8));
    const maxY = Math.max(minY, vh - bh - Math.max(8, safe.bottom + 8));
    const clampedX = Math.max(minX, Math.min(maxX, x));
    const clampedY = Math.max(minY, Math.min(maxY, y));
    btnShowBar.style.left = `${Math.round(clampedX)}px`;
    btnShowBar.style.top = `${Math.round(clampedY)}px`;
    btnShowBar.style.right = "auto";
    btnShowBar.style.bottom = "auto";
    if (persist) {
      const rx = clampedX / Math.max(1, vw - bw);
      const ry = clampedY / Math.max(1, vh - bh);
      try {
        localStorage.setItem(MENU_BTN_POS_KEY, JSON.stringify({ rx, ry }));
      } catch (_) {}
    }
  }

  function getMenuBtnAnchorRect() {
    const safe = getSafeAreaInsets();
    const vw = window.innerWidth || document.documentElement.clientWidth || 1024;
    const vh = window.innerHeight || document.documentElement.clientHeight || 768;
    if (btnShowBar && !btnShowBar.classList.contains("hidden")) {
      const r = btnShowBar.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) {
        return { left: r.left, top: r.top, width: r.width, height: r.height };
      }
    }
    const bw = (btnShowBar && btnShowBar.offsetWidth) || 44;
    const bh = (btnShowBar && btnShowBar.offsetHeight) || 44;
    try {
      const raw = localStorage.getItem(MENU_BTN_POS_KEY);
      if (raw) {
        const saved = JSON.parse(raw);
        if (typeof saved?.rx === "number" && typeof saved?.ry === "number") {
          return {
            left: saved.rx * Math.max(1, vw - bw),
            top: saved.ry * Math.max(1, vh - bh),
            width: bw,
            height: bh,
          };
        }
      }
    } catch (_) {}
    // 未移動時のデフォルト位置（右上・PWAセーフエリア考慮）
    return {
      left: vw - bw - Math.max(12, safe.right),
      top: Math.max(20, safe.top + 8),
      width: bw,
      height: bh,
    };
  }

  function positionToolbarAtMenuBtn(anchorRect = null) {
    if (!toolbar || toolbar.classList.contains("hidden")) return;
    const safe = getSafeAreaInsets();
    const vw = window.innerWidth || document.documentElement.clientWidth || 1024;
    const vh = window.innerHeight || document.documentElement.clientHeight || 768;
    const anchor = anchorRect || getMenuBtnAnchorRect();
    const tw = toolbar.offsetWidth || Math.min(vw - 16, 600);
    const th = toolbar.offsetHeight || 44;

    const minX = Math.max(8, safe.left + 8);
    const maxX = Math.max(minX, vw - tw - Math.max(8, safe.right + 8));
    const minY = Math.max(8, safe.top + 8);
    const maxY = Math.max(minY, vh - th - Math.max(8, safe.bottom + 8));

    // メニューボタンの座標にそのまま表示しつつ、画面外にはみ出さないようクランプ（整数px丸めで文字ボケ防止）
    const targetX = anchor.left;
    const targetY = anchor.top + (anchor.height - th) / 2;
    const clampedX = Math.max(minX, Math.min(maxX, targetX));
    const clampedY = Math.max(minY, Math.min(maxY, targetY));

    toolbar.style.left = `${Math.round(clampedX)}px`;
    toolbar.style.top = `${Math.round(clampedY)}px`;
    toolbar.style.right = "auto";
    toolbar.style.bottom = "auto";
    toolbar.style.transform = "none";
  }

  function restoreMenuBtnPosition() {
    if (!btnShowBar) return;
    try {
      const raw = localStorage.getItem(MENU_BTN_POS_KEY);
      if (!raw) return;
      const saved = JSON.parse(raw);
      if (typeof saved?.rx !== "number" || typeof saved?.ry !== "number") return;
      const vw = window.innerWidth || document.documentElement.clientWidth || 1024;
      const vh = window.innerHeight || document.documentElement.clientHeight || 768;
      const bw = btnShowBar.offsetWidth || 44;
      const bh = btnShowBar.offsetHeight || 44;
      applyMenuBtnPosition(saved.rx * Math.max(1, vw - bw), saved.ry * Math.max(1, vh - bh), false);
    } catch (_) {}
  }

  (function setupDraggableMenuButton() {
    if (!btnShowBar) return;
    let dragging = false;
    let moved = false;
    let activePointerId = null;
    let startClientX = 0;
    let startClientY = 0;
    let startLeft = 0;
    let startTop = 0;

    btnShowBar.addEventListener("pointerdown", (e) => {
      if (e.button !== undefined && e.button !== 0 && e.pointerType === "mouse") return;
      e.stopPropagation();
      const rect = btnShowBar.getBoundingClientRect();
      dragging = true;
      moved = false;
      activePointerId = e.pointerId;
      startClientX = e.clientX;
      startClientY = e.clientY;
      startLeft = rect.left;
      startTop = rect.top;
      try {
        btnShowBar.setPointerCapture(e.pointerId);
      } catch (_) {}
    });

    btnShowBar.addEventListener("pointermove", (e) => {
      if (!dragging || e.pointerId !== activePointerId) return;
      e.stopPropagation();
      const dx = e.clientX - startClientX;
      const dy = e.clientY - startClientY;
      if (!moved && Math.hypot(dx, dy) >= 6) {
        moved = true;
        btnShowBar.classList.add("dragging");
      }
      if (moved) {
        applyMenuBtnPosition(startLeft + dx, startTop + dy, false);
      }
    });

    function finishDrag(e) {
      if (!dragging || e.pointerId !== activePointerId) return;
      e.stopPropagation();
      dragging = false;
      activePointerId = null;
      btnShowBar.classList.remove("dragging");
      try {
        if (btnShowBar.hasPointerCapture(e.pointerId)) {
          btnShowBar.releasePointerCapture(e.pointerId);
        }
      } catch (_) {}
      if (moved) {
        const rect = btnShowBar.getBoundingClientRect();
        applyMenuBtnPosition(rect.left, rect.top, true);
        menuBtnSuppressClick = true;
        setTimeout(() => {
          menuBtnSuppressClick = false;
        }, 250);
      }
    }

    btnShowBar.addEventListener("pointerup", finishDrag);
    btnShowBar.addEventListener("pointercancel", finishDrag);
    const onViewportResize = () => {
      restoreMenuBtnPosition();
      positionToolbarAtMenuBtn();
    };
    window.addEventListener("resize", onViewportResize);
    window.addEventListener("orientationchange", () => setTimeout(onViewportResize, 120));
    restoreMenuBtnPosition();
  })();

  btnHideBar.addEventListener("click", () => {
    toolbar.classList.add("hidden");
    keyboardPanel.classList.add("hidden");
    settingsPanel.classList.add("hidden");
    btnShowBar.classList.remove("hidden");
    restoreMenuBtnPosition();
    focusCanvas();
  });

  btnShowBar.addEventListener("click", () => {
    if (menuBtnSuppressClick) return;
    const anchorRect = getMenuBtnAnchorRect();
    toolbar.classList.remove("hidden");
    btnShowBar.classList.add("hidden");
    positionToolbarAtMenuBtn(anchorRect);
    focusCanvas();
  });

  btnFullscreen.addEventListener("click", () => {
    const fsEl = document.fullscreenElement || document.webkitFullscreenElement;
    if (!fsEl) {
      const req = document.documentElement.requestFullscreen || document.documentElement.webkitRequestFullscreen;
      if (req) {
        Promise.resolve(req.call(document.documentElement))
          .then(() => {
            focusCanvas();
            syncKeyboardLock();
            if (clientEnv.supportsKeyboardLock) {
              showToast("全画面＆Keyboard Lock有効：Win/Alt+Tab等もホストPC優先", 2800);
            }
          })
          .catch(() => {
            showToast("iPad Safariは共有メニューの「ホーム画面に追加」で完全全画面表示できます", 3200);
          });
      } else {
        showToast("iPad Safariは共有メニューの「ホーム画面に追加」で完全全画面表示できます", 3200);
      }
    } else {
      const exit = document.exitFullscreen || document.webkitExitFullscreen;
      exit?.call(document);
    }
    focusCanvas();
  });

  textSendForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const txt = textInput.value;
    if (!txt) return;
    sendInput({ type: "text", text: txt });
    textInput.value = "";
  });

  document.querySelectorAll(".key-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.dataset.shortcut) {
        const keys = btn.dataset.shortcut.split(",");
        sendInput({ type: "shortcut", keys });
      } else if (btn.dataset.key) {
        sendInput({ type: "key", code: btn.dataset.key, key: btn.dataset.key, action: "press" });
      }
    });
  });

  const PRESETS = {
    video: { fps: 60, scale: 1.0, quality: 88, adaptive: false },
    game: { fps: 60, scale: 1.0, quality: 78, adaptive: true },
    lite: { fps: 30, scale: 0.75, quality: 68, adaptive: true },
  };

  function syncSettingsUI() {
    rangeFps.value = String(streamSettings.fps);
    valFps.textContent = String(streamSettings.fps);
    rangeScale.value = String(Math.round(streamSettings.scale * 100));
    valScale.textContent = String(Math.round(streamSettings.scale * 100));
    rangeQuality.value = String(streamSettings.quality);
    valQuality.textContent = String(streamSettings.quality);
    chkAdaptive.checked = streamSettings.adaptive;
    chkCursor.checked = streamSettings.showCursor;
    updateKeepAwakeUI();
    canvas.classList.toggle("show-local-cursor", !streamSettings.showCursor);
  }

  document.querySelectorAll(".preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = PRESETS[btn.dataset.preset];
      if (!p) return;
      document.querySelectorAll(".preset-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      Object.assign(streamSettings, p);
      syncSettingsUI();
      sendStreamSettings();
      showToast(`プリセットを変更しました (${p.fps}fps)`);
    });
  });

  selectMonitor.addEventListener("change", () => {
    streamSettings.monitor = Number(selectMonitor.value);
    sendStreamSettings();
  });

  selectVirtualDpi?.addEventListener("change", async () => {
    const scale = Number(selectVirtualDpi.value);
    try {
      const res = await fetch("/api/display/dpi", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...authHeaders() },
        body: JSON.stringify({ scale }),
      });
      const data = await res.json();
      if (res.ok && data.ok) {
        if (data.applied) {
          showToast(`仮想画面の文字サイズを ${data.appliedScale}% に変更しました`);
        } else {
          showToast(`文字サイズ ${data.scale}% を保存しました（次回仮想画面切替時に適用）`);
        }
      } else {
        showToast("文字サイズの変更に失敗しました");
      }
    } catch (_) {
      showToast("文字サイズの変更に失敗しました");
    }
  });

  selectFit.addEventListener("change", () => {
    fitMode = selectFit.value;
    fitCanvasToStage();
    showToast(fitMode === "stretch" ? "全画面に引き伸ばし（黒帯なし）" : "画面いっぱいに拡大（比率維持）");
  });

  selectCodec.addEventListener("change", () => {
    const val = selectCodec.value;
    if (val === "h264" && !supportsWebCodecs) {
      showToast("このブラウザ/HTTP接続ではWebCodecs非対応のためJPEGを使用します", 3000);
      selectCodec.value = "jpeg";
      streamSettings.codec = "jpeg";
    } else if (val === "auto") {
      streamSettings.codec = supportsWebCodecs ? "h264" : "jpeg";
    } else {
      streamSettings.codec = val;
    }
    closeH264Decoder();
    sendStreamSettings();
  });

  selectAudio.addEventListener("change", async () => {
    try {
      await fetch("/api/audio/device", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...authHeaders() },
        body: JSON.stringify({ deviceName: selectAudio.value || null }),
      });
      showToast("音声デバイスを切り替えました");
    } catch (_) {
      showToast("音声デバイスの切替に失敗しました");
    }
  });

  rangeFps.addEventListener("input", () => {
    streamSettings.fps = Number(rangeFps.value);
    valFps.textContent = rangeFps.value;
    sendStreamSettings();
  });

  rangeScale.addEventListener("input", () => {
    streamSettings.scale = Number(rangeScale.value) / 100;
    valScale.textContent = rangeScale.value;
    sendStreamSettings();
  });

  rangeQuality.addEventListener("input", () => {
    streamSettings.quality = Number(rangeQuality.value);
    valQuality.textContent = rangeQuality.value;
    sendStreamSettings();
  });

  rangeSensitivity.addEventListener("input", () => {
    touchpadSensitivity = Number(rangeSensitivity.value);
    valSensitivity.textContent = rangeSensitivity.value;
  });

  chkAdaptive.addEventListener("change", () => {
    streamSettings.adaptive = chkAdaptive.checked;
    sendStreamSettings();
    showToast(streamSettings.adaptive ? "適応画質コントロール ON" : "適応画質コントロール OFF");
  });

  chkCursor.addEventListener("change", () => {
    streamSettings.showCursor = chkCursor.checked;
    canvas.classList.toggle("show-local-cursor", !streamSettings.showCursor);
    updateRemoteCursorOverlay(lastMeta);
    sendStreamSettings();
  });

  btnKeepAwake?.addEventListener("click", () => {
    keepAwakeEnabled = !keepAwakeEnabled;
    localStorage.setItem("cast_keep_awake", keepAwakeEnabled ? "1" : "0");
    syncKeepAwake();
    showToast(keepAwakeEnabled ? "画面スリープ防止 ON（常時点灯）" : "画面スリープ防止 OFF");
  });

  chkKbHostPriority?.addEventListener("change", () => {
    kbSettings.hostPriority = chkKbHostPriority.checked;
    syncKeyboardLock();
    showToast(kbSettings.hostPriority ? "キーボード：キャスト元（ホストPC）優先 ON" : "キーボード転送 OFF");
  });

  chkKbCmdToCtrl?.addEventListener("change", () => {
    kbSettings.mapCmdToCtrl = chkKbCmdToCtrl.checked;
    showToast(kbSettings.mapCmdToCtrl ? "Command(⌘) → Ctrl 自動変換 ON" : "Command(⌘) → Win そのまま送信");
  });

  chkKbCmdEikana?.addEventListener("change", () => {
    kbSettings.cmdEikana = chkKbCmdEikana.checked;
    if (!kbSettings.cmdEikana) {
      pendingCmdTap = null;
    }
    showToast(kbSettings.cmdEikana ? "左⌘単押し＝英数 / 右⌘単押し＝かな ON" : "左右⌘単押し英かな切替 OFF");
  });

  chkKbUnicodeSymbols?.addEventListener("change", () => {
    clientEnv.userTouchedUnicode = true;
    kbSettings.unicodeSymbols = chkKbUnicodeSymbols.checked;
    showToast(kbSettings.unicodeSymbols ? "記号キー配列ズレ自動補正 ON" : "記号キー物理配列そのまま送信");
  });

  // 初期化
  syncSettingsUI();
  updateKbEnvUI();
  detectKeyboardLayoutAsync();
  checkInitialAuth();
})();
