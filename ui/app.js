(() => {
  "use strict";

  // ==================== Constants ====================
  const THEME_KEY = "iphone-agent-studio.theme";
  const BACKEND_KEY = "iphone-agent-studio.backend";
  const LONG_PRESS_MS = 450;
  const DRAG_THRESHOLD_PX = 12;
  const IMAGE_EXT_RE = /\.(jpe?g|png|heic|heif|webp|gif|bmp)$/i;
  const AVATAR_COLORS = [
    "#3b82f6", "#6366f1", "#8b5cf6", "#ec4899", "#f43f5e",
    "#f97316", "#eab308", "#10b981", "#14b8a6", "#06b6d4",
  ];
  const DSL_PRESETS = {
    home: "home",
    settings: "open 设置\nsleep 250\ntree",
    scroll: "scroll down 0.5\nsleep 250\nscroll down 0.5",
  };
  const QUICK_ACTIONS = [
    { label: "付款码", icon: "支", tone: "blue", kind: "go", spec: "付款码" },
    { label: "微信扫一扫", icon: "微", tone: "emerald", kind: "go", spec: "微信扫一扫" },
    { label: "支付宝扫码", icon: "扫", tone: "blue", kind: "go", spec: "支付宝扫一扫" },
    { label: "乘车码", icon: "乘", tone: "emerald", kind: "go", spec: "乘车码" },
    { label: "账单", icon: "账", tone: "amber", kind: "go", spec: "账单" },
    { label: "截屏", icon: "截", tone: "violet", kind: "screenshot" },
    { label: "快捷指令", icon: "⚡", tone: "amber", kind: "open", app: "快捷指令" },
    { label: "释放手机", icon: "■", tone: "rose", kind: "stop" },
  ];

  // ==================== State ====================
  const state = {
    theme: localStorage.getItem(THEME_KEY) || "dark",
    backend: localStorage.getItem(BACKEND_KEY) || "auto",
    activeBackend: "none",
    connected: false,
    fast: null,
    transport: "-",
    deviceInfoStale: false,
    screenW: 420,
    screenH: 912,
    basePortraitW: 420,
    basePortraitH: 912,
    isLandscape: false,
    fps: 0,
    keepAwake: true,
    streamPlaying: true,
    streamMode: "mjpeg", // mjpeg | poll
    mjpegErrorCount: 0,

    // Discovery data
    apps: [],
    deeplinks: [],
    skills: [],

    // Overlay & Inspector
    overlayMode: "none", // none | ocr | tree
    inspectorMode: "ocr", // ocr | tree
    ocrFast: false,
    ocrItems: [],
    ocrMs: null,
    treeElements: [],
    treeMs: null,
    treeApp: null,
    activeOverlayIdx: -1,

    // Recorder
    recording: { active: false, session: null, count: 0, events: [] },
    paramMaps: [{ value: "", param: "" }],
    deleteConfirmName: null,
    skillResults: {},

    // Files
    currentPath: "/DCIM",
    files: [],

    // Local Agent (RTX 5090 SGLang)
    agent: {
      running: false,
      state: "idle",
      mode: "general",
      vision: "auto",
      sessionId: "",
      sessionMode: "",
      sessions: [],
      deleteConfirmId: null,
      configHydrated: false,
      lastTestOk: null,
      lastTestRttMs: null,
      pollTimer: null,
      pollIntervalMs: 5000,
    },

    // Logs
    logs: [],

    // Cmd+K
    cmdkOpen: false,
    cmdkItems: [],
    cmdkIndex: 0,

    // Pointer tracking
    pointer: null,
    lastWheelTs: 0,
  };

  // ==================== DOM Refs ====================
  const $ = (id) => document.getElementById(id);
  const elMap = {
    statusPill: $("statusPill"),
    statusText: $("statusText"),
    backendSelector: $("backendSelector"),
    cmdkTrigger: $("cmdkTrigger"),
    metricRtt: $("metricRtt"),
    metricOcr: $("metricOcr"),
    metricFps: $("metricFps"),
    btnStartWda: $("btnStartWda"),
    btnStopWda: $("btnStopWda"),
    btnTheme: $("btnTheme"),
    iconThemeSun: $("iconThemeSun"),
    iconThemeMoon: $("iconThemeMoon"),

    devName: $("devName"),
    devTransport: $("devTransport"),
    devModel: $("devModel"),
    devIos: $("devIos"),
    devBatteryPct: $("devBatteryPct"),
    devBatteryFill: $("devBatteryFill"),
    batteryBolt: $("batteryBolt"),
    devScreenDim: $("devScreenDim"),
    btnKeepAwake: $("btnKeepAwake"),
    keepAwakeLabel: $("keepAwakeLabel"),
    btnRefreshDevice: $("btnRefreshDevice"),
    btnBench: $("btnBench"),
    benchSummary: $("benchSummary"),

    quickGrid: $("quickGrid"),
    appCount: $("appCount"),
    btnRefreshApps: $("btnRefreshApps"),
    appSearch: $("appSearch"),
    appsList: $("appsList"),

    overlayModeSeg: $("overlayModeSeg"),
    btnOcrSpeed: $("btnOcrSpeed"),
    ocrSpeedLabel: $("ocrSpeedLabel"),
    btnRefreshOverlay: $("btnRefreshOverlay"),
    coordReadout: $("coordReadout"),
    btnToggleStream: $("btnToggleStream"),
    streamDot: $("streamDot"),
    streamLabel: $("streamLabel"),
    railStreamPause: $("railStreamPause"),
    railStreamPlay: $("railStreamPlay"),

    phoneFrame: $("phoneFrame"),
    phoneScreen: $("phoneScreen"),
    screenImg: $("screenImg"),
    overlaySvg: $("overlaySvg"),
    rippleLayer: $("rippleLayer"),
    screenEmpty: $("screenEmpty"),
    screenEmptyTitle: $("screenEmptyTitle"),
    btnEmptyStart: $("btnEmptyStart"),
    btnEmptyMirror: $("btnEmptyMirror"),
    overlayTooltip: $("overlayTooltip"),

    recorderCard: $("recorderCard"),
    recTitle: $("recTitle"),
    recCount: $("recCount"),
    btnRecToggle: $("btnRecToggle"),
    btnRecCompileToggle: $("btnRecCompileToggle"),
    recChips: $("recChips"),
    compileForm: $("compileForm"),
    compileName: $("compileName"),
    compileExpect: $("compileExpect"),
    compileDesc: $("compileDesc"),
    paramMapList: $("paramMapList"),
    btnAddParamMap: $("btnAddParamMap"),
    btnCancelCompile: $("btnCancelCompile"),

    skillSearch: $("skillSearch"),
    btnRefreshSkills: $("btnRefreshSkills"),
    skillsList: $("skillsList"),

    inspectorModeSeg: $("inspectorModeSeg"),
    btnInspectorCapture: $("btnInspectorCapture"),
    ocrFastToggleWrap: $("ocrFastToggleWrap"),
    chkOcrFast: $("chkOcrFast"),
    inspectorMeta: $("inspectorMeta"),
    inspectorAppPill: $("inspectorAppPill"),
    inspectorFilter: $("inspectorFilter"),
    inspectorList: $("inspectorList"),

    dslPresets: $("dslPresets"),
    dslEditor: $("dslEditor"),
    btnRunDsl: $("btnRunDsl"),
    btnClearDsl: $("btnClearDsl"),
    dslTotalMs: $("dslTotalMs"),
    dslWaterfall: $("dslWaterfall"),

    btnRefreshFiles: $("btnRefreshFiles"),
    fileBreadcrumbs: $("fileBreadcrumbs"),
    filesList: $("filesList"),

    agentConnPill: $("agentConnPill"),
    agentConnText: $("agentConnText"),
    agentBaseUrl: $("agentBaseUrl"),
    agentApiKeyLabel: $("agentApiKeyLabel"),
    agentApiKey: $("agentApiKey"),
    agentModel: $("agentModel"),
    agentModelList: $("agentModelList"),
    agentVisionSeg: $("agentVisionSeg"),
    agentThinking: $("agentThinking"),
    btnAgentTest: $("btnAgentTest"),
    agentConnMeta: $("agentConnMeta"),
    agentCtxBadge: $("agentCtxBadge"),
    agentSessionSelect: $("agentSessionSelect"),
    btnAgentNewSession: $("btnAgentNewSession"),
    btnAgentCompact: $("btnAgentCompact"),
    btnAgentDeleteSession: $("btnAgentDeleteSession"),
    agentModeSeg: $("agentModeSeg"),
    agentPresets: $("agentPresets"),
    agentGoal: $("agentGoal"),
    agentMaxSteps: $("agentMaxSteps"),
    btnAgentStart: $("btnAgentStart"),
    btnAgentStop: $("btnAgentStop"),
    agentStateBadge: $("agentStateBadge"),
    agentKpiPerceive: $("agentKpiPerceive"),
    agentKpiLlm: $("agentKpiLlm"),
    agentKpiAct: $("agentKpiAct"),
    agentKpiTps: $("agentKpiTps"),
    agentKpiStep: $("agentKpiStep"),
    agentErrorBanner: $("agentErrorBanner"),
    agentTimeline: $("agentTimeline"),

    logDrawer: $("logDrawer"),
    logDrawerToggle: $("logDrawerToggle"),
    logCount: $("logCount"),
    logLatest: $("logLatest"),
    btnClearLog: $("btnClearLog"),
    logBody: $("logBody"),

    cmdkModal: $("cmdkModal"),
    cmdkInput: $("cmdkInput"),
    cmdkList: $("cmdkList"),

    previewModal: $("previewModal"),
    previewTitle: $("previewTitle"),
    previewMeta: $("previewMeta"),
    previewDownload: $("previewDownload"),
    btnClosePreview: $("btnClosePreview"),
    previewImg: $("previewImg"),

    toastStack: $("toastStack"),
  };

  // ==================== Helpers (XSS-safe DOM) ====================
  function h(tag, props, children) {
    const node = document.createElement(tag);
    if (props) {
      for (const [k, v] of Object.entries(props)) {
        if (v === undefined || v === null || v === false) continue;
        if (k === "class") node.className = v;
        else if (k === "text") node.textContent = String(v);
        else if (k === "style" && typeof v === "object") Object.assign(node.style, v);
        else if (k.startsWith("data-")) node.setAttribute(k, String(v));
        else if (k === "value" || k === "checked" || k === "disabled" || k === "placeholder" || k === "required" || k === "href" || k === "download" || k === "title" || k === "type") {
          node[k] = v;
        } else {
          node.setAttribute(k, String(v));
        }
      }
    }
    if (children) {
      const list = Array.isArray(children) ? children : [children];
      for (const c of list) {
        if (c === null || c === undefined || c === false) continue;
        node.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
      }
    }
    return node;
  }

  function svgEl(tag, attrs) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        node.setAttribute(k, String(v));
      }
    }
    return node;
  }

  function clearNode(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function formatBytes(bytes) {
    const n = Number(bytes);
    if (!Number.isFinite(n) || n < 0) return "";
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
    return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
  }

  function formatTime(d) {
    return d.toTimeString().slice(0, 8);
  }

  function colorForString(str) {
    let hash = 0;
    for (let i = 0; i < str.length; i++) hash = (hash * 31 + str.charCodeAt(i)) | 0;
    return AVATAR_COLORS[Math.abs(hash) % AVATAR_COLORS.length];
  }

  function toast(message, kind = "info") {
    const item = h("div", { class: `toast ${kind}`, text: message });
    elMap.toastStack.appendChild(item);
    setTimeout(() => {
      item.style.opacity = "0";
      item.style.transition = "opacity 200ms ease";
      setTimeout(() => item.remove(), 220);
    }, kind === "err" ? 4200 : 2600);
  }

  function addLog(action, detail, ok, deviceMs, e2eMs) {
    const now = new Date();
    const entry = {
      time: formatTime(now),
      action,
      detail: detail || "",
      ok: Boolean(ok),
      deviceMs: Number.isFinite(Number(deviceMs)) ? Number(deviceMs) : null,
      e2eMs: Number.isFinite(Number(e2eMs)) ? Number(e2eMs) : null,
    };
    state.logs.unshift(entry);
    if (state.logs.length > 200) state.logs.pop();

    if (entry.e2eMs !== null) {
      elMap.metricRtt.textContent = `${Math.round(entry.deviceMs ?? entry.e2eMs)}ms`;
    }
    elMap.logCount.textContent = String(state.logs.length);
    const msText = entry.e2eMs !== null ? `${Math.round(entry.e2eMs)}ms` : "";
    elMap.logLatest.textContent = `${entry.ok ? "OK" : "ERR"} · ${action} ${entry.detail} ${msText}`.trim();

    renderLogs();
  }

  function renderLogs() {
    clearNode(elMap.logBody);
    if (state.logs.length === 0) {
      elMap.logBody.appendChild(h("div", { class: "empty-hint", text: "暂无执行记录" }));
      return;
    }
    for (const row of state.logs) {
      const msLabel = row.deviceMs !== null && row.e2eMs !== null
        ? `${Math.round(row.deviceMs)}ms / ${Math.round(row.e2eMs)}ms`
        : row.e2eMs !== null
          ? `${Math.round(row.e2eMs)}ms`
          : "";
      elMap.logBody.appendChild(h("div", { class: "log-row" }, [
        h("span", { class: "log-time tabular", text: row.time }),
        h("span", { class: `log-badge ${row.ok ? "ok" : "err"}`, text: row.ok ? "OK" : "ERR" }),
        h("span", { class: "log-action", text: row.action }),
        h("span", { class: "log-detail", text: row.detail, title: row.detail }),
        h("span", { class: "log-ms tabular", text: msLabel }),
      ]));
    }
  }

  // ==================== API Layer ====================
  async function apiGet(url) {
    const res = await fetch(url, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.json();
  }

  async function apiAct(action, payload = {}, opts = {}) {
    const body = { action, ...payload };
    if (opts.includeBackend !== false && body.backend === undefined && state.backend !== "auto") {
      body.backend = state.backend;
    }
    if ((action === "tap" || action === "swipe") && state.isLandscape && body.coord_space === undefined) {
      body.coord_space = "landscape";
    }
    const t0 = performance.now();
    let data;
    try {
      const res = await fetch("/api/act", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      data = await res.json();
    } catch (err) {
      const e2e = performance.now() - t0;
      if (!opts.silent) addLog(action, String(err), false, null, e2e);
      throw err;
    }
    const e2e = performance.now() - t0;
    const devMs = data.ms ?? data.total_ms ?? data.elapsed_ms ?? data.capture_ms ?? null;
    if (!opts.silent) {
      const detail = summarizeAct(action, payload, data);
      addLog(action, detail, Boolean(data.ok), devMs, e2e);
    }
    return data;
  }

  function summarizeAct(action, payload, data) {
    if (!data.ok && data.error) return data.error;
    if (action === "tap") return `(${Math.round(payload.x)}, ${Math.round(payload.y)})${payload.hold_ms ? ` ${payload.hold_ms}ms` : ""}`;
    if (action === "tap_text" || action === "ocr_tap") return `"${payload.text}"`;
    if (action === "open") return payload.app || "";
    if (action === "go" || action === "do") return payload.spec || payload.text || "";
    if (action === "type") return "输入 " + String(payload.text || "").length + " 个字符";
    if (action === "key") return payload.button || "";
    if (action === "scroll") return `${payload.direction} ${payload.amount}`;
    if (action === "swipe") return payload.points ? `${payload.points.length}pts` : `${payload.x1},${payload.y1}→${payload.x2},${payload.y2}`;
    if (action === "skill_run") return `${payload.name} (${data.completed_steps?.length ?? 0}步)`;
    if (action === "ocr") return `${data.count ?? 0} 项`;
    if (action === "tree") return `${data.count ?? 0} 节点`;
    if (action === "files") return `${payload.path || "/DCIM"} (${(data.entries || []).length})`;
    return "";
  }

  // ==================== Theme & Backend ====================
  function applyTheme(theme) {
    state.theme = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", state.theme);
    localStorage.setItem(THEME_KEY, state.theme);
    elMap.iconThemeSun.classList.toggle("hidden", state.theme !== "dark");
    elMap.iconThemeMoon.classList.toggle("hidden", state.theme !== "light");
  }

  function applyBackend(backend) {
    state.backend = ["auto", "wda", "mirror"].includes(backend) ? backend : "auto";
    localStorage.setItem(BACKEND_KEY, state.backend);
    for (const btn of elMap.backendSelector.querySelectorAll(".seg-btn")) {
      btn.classList.toggle("active", btn.dataset.backend === state.backend);
    }
    syncStreamSource();
  }

  function setScreenSize(w, hVal) {
    const nw = Number(w);
    const nh = Number(hVal);
    if (!Number.isFinite(nw) || !Number.isFinite(nh) || nw <= 0 || nh <= 0) return;
    state.basePortraitW = Math.min(nw, nh);
    state.basePortraitH = Math.max(nw, nh);
    applyScreenOrientation(state.isLandscape);
  }

  function applyScreenOrientation(landscape) {
    const nextLand = Boolean(landscape);
    const targetW = nextLand ? state.basePortraitH : state.basePortraitW;
    const targetH = nextLand ? state.basePortraitW : state.basePortraitH;
    const changed = nextLand !== state.isLandscape || targetW !== state.screenW || targetH !== state.screenH;
    state.isLandscape = nextLand;
    state.screenW = targetW;
    state.screenH = targetH;
    if (!changed) return;

    elMap.phoneFrame.classList.toggle("is-landscape", nextLand);
    const assembly = elMap.phoneFrame.parentElement;
    if (assembly) assembly.classList.toggle("is-landscape", nextLand);
    elMap.overlaySvg.setAttribute("viewBox", `0 0 ${targetW} ${targetH}`);
    elMap.phoneFrame.style.aspectRatio = `${targetW} / ${targetH}`;
    elMap.devScreenDim.textContent = `${targetW}×${targetH}${nextLand ? " 横" : ""}`;
    if (state.overlayMode !== "none") renderOverlaySvg();
  }

  function syncStreamOrientation() {
    const nw = elMap.screenImg.naturalWidth;
    const nh = elMap.screenImg.naturalHeight;
    if (nw > 0 && nh > 0) {
      applyScreenOrientation(nw > nh);
    }
  }

  // ==================== Health & Stream ====================
  let pollTimer = null;
  let healthTimer = null;
  let orientTimer = null;
  let snapshotInFlight = false;

  async function refreshHealth() {
    try {
      const data = await apiGet("/api/health");
      state.connected = Boolean(data.connected);
      state.locked = Boolean(data.locked);
      $("haltTask").textContent = data.active?.task ? "停止 · " + data.active.task : "停止任务";
      state.fast = data.fast ?? null;
      state.transport = data.transport || "-";
      state.activeBackend = data.active_backend || (state.connected ? "wda" : "none");
      state.fps = Number(data.fps || 0);
      if (Array.isArray(data.screen) && data.screen.length === 2) {
        setScreenSize(data.screen[0], data.screen[1]);
      }

      if (typeof data.keep_awake === "boolean") {
        state.keepAwake = data.keep_awake;
      } else if (data.keep_awake === undefined) {
        state.keepAwake = true;
      }
      updateKeepAwakeUI();

      if (data.recording) {
        const rec = data.recording;
        state.recording.active = Boolean(rec.active ?? rec.recording);
        state.recording.session = rec.session ?? state.recording.session;
        state.recording.count = Number(rec.count ?? rec.event_count ?? state.recording.count);
        updateRecorderUI();
      }

      // Status pill
      let pillState = "standby";
      let pillText = "Standby";
      if (state.activeBackend === "wda" || state.connected) {
        pillState = "wda";
        pillText = state.locked ? "手机已锁屏" : state.fast ? `Fast WDA (${state.fast})` : "Fast WDA";
      } else if (state.activeBackend === "mirror") {
        pillState = "mirror";
        pillText = "iPhone Mirroring";
      }
      elMap.statusPill.setAttribute("data-state", pillState);
      elMap.statusText.textContent = pillText;
      elMap.devTransport.textContent = state.transport && state.transport !== "-" ? state.transport : (state.activeBackend === "mirror" ? "Mirror" : "USB");
      elMap.metricFps.textContent = state.fps > 0 ? state.fps.toFixed(0) : (state.streamPlaying && state.activeBackend !== "none" ? "live" : "--");

      // Auto-clear stale Device Card warning once backend is healthy again
      if (state.connected || state.activeBackend === "mirror") {
        const curModel = elMap.devModel.textContent || "";
        const looksStale = state.deviceInfoStale || /未检测到|失败|异常|unavailable|offline/i.test(curModel);
        if (looksStale) {
          state.deviceInfoStale = false;
          elMap.devModel.textContent = state.fast ? `Fast WDA (${state.fast})` : (state.activeBackend === "mirror" ? "iPhone Mirroring" : "已连接");
          loadDeviceInfo(true);
        }
      }

      syncStreamSource();
    } catch {
      elMap.statusPill.setAttribute("data-state", "standby");
      elMap.statusText.textContent = "Offline";
    }
  }

  function hasLiveVisualBackend() {
    if (state.backend === "wda") return state.connected;
    if (state.backend === "mirror") return true;
    return state.connected || state.activeBackend === "mirror";
  }

  function syncStreamSource() {
    const canStream = hasLiveVisualBackend() && state.streamPlaying && !document.hidden && !state.locked;
    elMap.streamDot.classList.toggle("live", canStream);
    elMap.streamLabel.textContent = state.streamPlaying ? (canStream ? "Live" : "Idle") : "Paused";
    elMap.railStreamPause.classList.toggle("hidden", !state.streamPlaying);
    elMap.railStreamPlay.classList.toggle("hidden", state.streamPlaying);

    if (!canStream) {
      stopSnapshotPoll();
      state.streamMode = "off";
      state.pointer = null;
      elMap.screenImg.removeAttribute("src");
      elMap.screenImg.classList.add("hidden");
      elMap.screenEmpty.classList.toggle("hidden", !state.streamPlaying || state.locked);
      const old = elMap.screenImg.dataset.blobUrl;
      if (old) URL.revokeObjectURL(old);
      delete elMap.screenImg.dataset.blobUrl;
      return;
    }

    if (state.connected && state.backend !== "mirror" && state.mjpegErrorCount < 2) {
      if (state.streamMode !== "mjpeg" || !elMap.screenImg.getAttribute("src")?.startsWith("/api/stream")) {
        stopSnapshotPoll();
        state.streamMode = "mjpeg";
        elMap.screenImg.src = `/api/stream?t=${Date.now()}`;
      }
      return;
    }

    state.streamMode = "poll";
    startSnapshotPoll();
  }

  function startSnapshotPoll() {
    if (pollTimer) return;
    fetchSnapshotFrame();
    pollTimer = setInterval(fetchSnapshotFrame, 420);
  }

  function stopSnapshotPoll() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  async function fetchSnapshotFrame(fresh = 0) {
    if (snapshotInFlight || document.hidden) return;
    snapshotInFlight = true;
    try {
      const url = `/api/screen.jpg?backend=${encodeURIComponent(state.backend)}&quality=60&fresh=${fresh}&_=${Date.now()}`;
      const res = await fetch(url, { cache: "no-store" });
      if (!res.ok) return;
      const w = res.headers.get("X-Screen-Width");
      const hVal = res.headers.get("X-Screen-Height");
      if (w && hVal) setScreenSize(w, hVal);
      const blob = await res.blob();
      if (blob.size < 200 || document.hidden || state.streamMode === "off") return;
      const objUrl = URL.createObjectURL(blob);
      const prev = elMap.screenImg.dataset.blobUrl;
      elMap.screenImg.dataset.blobUrl = objUrl;
      elMap.screenImg.src = objUrl;
      elMap.screenEmpty.classList.add("hidden");
      if (prev) setTimeout(() => URL.revokeObjectURL(prev), 300);
    } catch {
      // ignore transient poll errors
    } finally {
      snapshotInFlight = false;
    }
  }

  elMap.screenImg.addEventListener("load", () => {
    if (elMap.screenImg.naturalWidth > 0) {
      elMap.screenImg.classList.remove("hidden");
      elMap.screenEmpty.classList.add("hidden");
      if (state.streamMode === "mjpeg") state.mjpegErrorCount = 0;
      syncStreamOrientation();
    }
  });

  elMap.screenImg.addEventListener("error", () => {
    elMap.screenImg.classList.add("hidden");
    if (state.streamMode === "mjpeg") {
      state.mjpegErrorCount += 1;
      if (state.mjpegErrorCount >= 2 && state.streamPlaying) {
        state.streamMode = "poll";
        startSnapshotPoll();
      }
    }
  });

  // ==================== Device Info & Quick Launch ====================
  async function loadDeviceInfo(silent = false) {
    try {
      const res = await apiAct("device_info", {}, { includeBackend: false, silent });
      if (!res.ok) {
        state.deviceInfoStale = true;
        elMap.devModel.textContent = res.error || "未检测到设备";
        return;
      }
      state.deviceInfoStale = false;
      const d = res.info || res.device || res;
      const b = res.battery && typeof res.battery === "object" ? res.battery : {};
      elMap.devName.textContent = d.device_name || d.name || d.DeviceName || res.device_name || "iPhone";
      const model = d.model || d.product_type || d.ProductType || d.hardware_model || res.model || "iPhone";
      const ios = d.ios_version || d.product_version || d.ProductVersion || res.ios_version || "--";
      elMap.devModel.textContent = model;
      elMap.devIos.textContent = `iOS ${ios}`;

      const rawBatt = b.level ?? b.percent ?? d.battery_percent ?? d.battery ?? d.battery_level ?? d.BatteryCurrentCapacity;
      const batt = rawBatt !== null && rawBatt !== undefined && rawBatt !== "" ? Number(rawBatt) : NaN;
      const charging = Boolean(b.is_charging ?? b.charging ?? d.charging ?? d.is_charging ?? d.BatteryIsCharging);
      if (Number.isFinite(batt)) {
        const pct = Math.max(0, Math.min(100, Math.round(batt <= 1 && batt > 0 ? batt * 100 : batt)));
        elMap.devBatteryPct.textContent = `${pct}%`;
        elMap.devBatteryFill.style.width = `${pct}%`;
        elMap.devBatteryFill.classList.toggle("warn", pct <= 30 && pct > 15);
        elMap.devBatteryFill.classList.toggle("low", pct <= 15);
      } else {
        elMap.devBatteryPct.textContent = "--%";
        elMap.devBatteryFill.style.width = "0%";
      }
      elMap.batteryBolt.classList.toggle("hidden", !charging);
    } catch {
      state.deviceInfoStale = true;
      elMap.devModel.textContent = "设备信息读取失败";
    }
  }

  function renderQuickGrid() {
    clearNode(elMap.quickGrid);
    for (const q of QUICK_ACTIONS) {
      const btn = h("button", {
        type: "button",
        class: "quick-tile",
        "data-tone": q.tone,
        title: q.label,
      }, [
        h("span", { class: "quick-tile-icon", text: q.icon }),
        h("span", { class: "quick-tile-label", text: q.label }),
      ]);
      btn.addEventListener("click", () => runQuickAction(q));
      elMap.quickGrid.appendChild(btn);
    }
  }

  async function runQuickAction(q) {
    if (q.kind === "go") {
      const res = await apiAct("go", { spec: q.spec });
      toast(res.ok ? `已直达: ${q.label}` : (res.error || "执行失败"), res.ok ? "ok" : "err");
    } else if (q.kind === "open") {
      const res = await apiAct("open", { app: q.app });
      toast(res.ok ? `已打开: ${q.app}` : (res.error || "打开失败"), res.ok ? "ok" : "err");
    } else if (q.kind === "screenshot") {
      downloadScreenshot();
    } else if (q.kind === "stop") {
      await stopWda();
    }
  }

  function updateKeepAwakeUI() {
    if (!elMap.btnKeepAwake) return;
    const on = Boolean(state.keepAwake);
    elMap.btnKeepAwake.classList.toggle("active", on);
    elMap.btnKeepAwake.setAttribute("aria-pressed", String(on));
    elMap.btnKeepAwake.title = on ? "防锁屏: 开 (20s 静默保活)" : "防锁屏: 关";
    if (elMap.keepAwakeLabel) {
      elMap.keepAwakeLabel.textContent = on ? "防锁屏: 开" : "防锁屏: 关";
    }
  }

  async function toggleKeepAwake() {
    const next = !state.keepAwake;
    elMap.btnKeepAwake.disabled = true;
    try {
      const res = await apiAct("keep_awake", { enabled: next }, { includeBackend: false });
      if (res.ok) {
        state.keepAwake = typeof res.keep_awake === "boolean" ? res.keep_awake : next;
        updateKeepAwakeUI();
        const interval = res.idle_interval_s ?? 20;
        toast(state.keepAwake ? `防锁屏已开启（${interval}s 静默保活）` : "防锁屏已关闭", "ok");
      } else {
        toast(res.error || "切换防锁屏失败", "err");
      }
    } catch {
      toast("切换防锁屏失败", "err");
    } finally {
      elMap.btnKeepAwake.disabled = false;
    }
  }

  async function startWda() {
    elMap.btnStartWda.disabled = true;
    toast("正在启动 Fast WDA…");
    try {
      const res = await apiAct("start", {}, { includeBackend: false });
      toast(res.ok ? "Fast WDA 已就绪" : (res.error || "启动失败"), res.ok ? "ok" : "err");
      state.mjpegErrorCount = 0;
      await refreshHealth();
    } finally {
      elMap.btnStartWda.disabled = false;
    }
  }

  async function stopWda() {
    elMap.btnStopWda.disabled = true;
    try {
      const res = await apiAct("stop", {}, { includeBackend: false });
      toast(res.ok ? "已释放手机（遮罩已清除）" : (res.error || "停止失败"), res.ok ? "ok" : "err");
      await refreshHealth();
    } finally {
      elMap.btnStopWda.disabled = false;
    }
  }

  async function runBenchmark() {
    elMap.btnBench.disabled = true;
    elMap.benchSummary.classList.remove("hidden");
    clearNode(elMap.benchSummary);
    elMap.benchSummary.appendChild(h("span", { text: "正在测速…" }));
    try {
      const res = await apiAct("bench", {});
      clearNode(elMap.benchSummary);
      if (!res.ok) {
        elMap.benchSummary.appendChild(h("span", { text: res.error || "测速失败（请先启动 WDA）" }));
        toast(res.error || "测速失败", "err");
        return;
      }
      const values = res.metrics || {};
      const metrics = [
        ["连接", values.ping?.avg_ms], ["截图", values.screen?.avg_e2e_ms],
        ["控件树", values.tree?.avg_e2e_ms], ["识字", values.ocr?.accurate_ms],
        ["总计", res.total_ms]
      ].filter(([,ms]) => Number.isFinite(ms)).map(([name,ms]) => name + " " + Math.round(ms) + "ms");
      for (const m of metrics) {
        elMap.benchSummary.appendChild(h("span", { text: m }));
      }
      toast("测速完成", "ok");
    } finally {
      elMap.btnBench.disabled = false;
    }
  }

  function downloadScreenshot() {
    const url = `/api/screen.jpg?backend=${encodeURIComponent(state.backend)}&quality=90&fresh=1&_=${Date.now()}`;
    const a = document.createElement("a");
    a.href = url;
    a.download = `iphone-${Date.now()}.jpg`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    toast("已触发截屏下载", "ok");
    addLog("screenshot", url, true, null, null);
  }

  // ==================== Apps & DeepLinks ====================
  async function loadApps(refresh = false) {
    try {
      const res = await apiAct("apps", refresh ? { refresh: true } : {}, { includeBackend: false, silent: !refresh });
      if (!res.ok) return;
      state.apps = Array.isArray(res.apps) ? res.apps : [];
      elMap.appCount.textContent = String(state.apps.length);
      renderApps();
    } catch {
      // ignore
    }
  }

  function renderApps() {
    const q = elMap.appSearch.value.trim().toLowerCase();
    clearNode(elMap.appsList);
    const filtered = q
      ? state.apps.filter((a) => (a.name || "").toLowerCase().includes(q) || (a.bundleId || "").toLowerCase().includes(q))
      : state.apps;

    if (filtered.length === 0) {
      elMap.appsList.appendChild(h("div", { class: "empty-hint", text: state.apps.length ? "无匹配应用" : "暂无应用缓存" }));
      return;
    }

    const frag = document.createDocumentFragment();
    for (const app of filtered) {
      const name = app.name || app.bundleId || "?";
      const bid = app.bundleId || "";
      const row = h("button", { type: "button", class: "app-item", title: `${name}\n${bid}` }, [
        h("span", {
          class: "app-avatar",
          style: { background: colorForString(bid || name) },
          text: name.slice(0, 1).toUpperCase(),
        }),
        h("span", { class: "app-meta" }, [
          h("div", { class: "app-name", text: name }),
          h("div", { class: "app-bundle", text: bid }),
        ]),
      ]);
      row.addEventListener("click", async () => {
        const res = await apiAct("open", { app: bid || name });
        toast(res.ok ? `已启动 ${name}` : (res.error || `启动 ${name} 失败`), res.ok ? "ok" : "err");
      });
      frag.appendChild(row);
    }
    elMap.appsList.appendChild(frag);
  }

  async function loadDeeplinks() {
    try {
      const res = await apiAct("deeplinks", {}, { includeBackend: false, silent: true });
      if (!res.ok) return;
      state.deeplinks = Array.isArray(res.items) ? res.items : (Array.isArray(res.deeplinks) ? res.deeplinks : []);
    } catch {
      // ignore
    }
  }

  // ==================== Phone Pointer & Keyboard Interaction ====================
  function clientToDevice(clientX, clientY) {
    const rect = elMap.phoneScreen.getBoundingClientRect();
    const rx = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    const ry = Math.max(0, Math.min(1, (clientY - rect.top) / rect.height));
    return {
      x: Math.round(rx * state.screenW),
      y: Math.round(ry * state.screenH),
      px: rx * rect.width,
      py: ry * rect.height,
    };
  }

  function showRipple(px, py, isLong = false) {
    const dot = h("div", {
      class: `touch-ripple${isLong ? " long" : ""}`,
      style: { left: `${px}px`, top: `${py}px` },
    });
    elMap.rippleLayer.appendChild(dot);
    setTimeout(() => dot.remove(), 500);
  }

  function updateSwipeTrail(points) {
    let line = elMap.overlaySvg.querySelector(".swipe-trail");
    let dot = elMap.overlaySvg.querySelector(".swipe-dot");
    if (!points || points.length < 2) {
      line?.remove();
      dot?.remove();
      return;
    }
    const d = points.map((p, i) => `${i === 0 ? "M" : "L"} ${p[0]} ${p[1]}`).join(" ");
    if (!line) {
      line = svgEl("path", { class: "swipe-trail" });
      elMap.overlaySvg.appendChild(line);
    }
    line.setAttribute("d", d);
    const last = points[points.length - 1];
    if (!dot) {
      dot = svgEl("circle", { class: "swipe-dot", r: "6" });
      elMap.overlaySvg.appendChild(dot);
    }
    dot.setAttribute("cx", last[0]);
    dot.setAttribute("cy", last[1]);
  }

  elMap.phoneScreen.addEventListener("pointermove", (ev) => {
    const pos = clientToDevice(ev.clientX, ev.clientY);
    elMap.coordReadout.textContent = `x: ${String(pos.x).padStart(3, " ")}  y: ${String(pos.y).padStart(3, " ")}`;
    if (!state.pointer) return;
    const dist = Math.hypot(pos.px - state.pointer.startPx, pos.py - state.pointer.startPy);
    if (dist >= DRAG_THRESHOLD_PX) {
      state.pointer.dragging = true;
    }
    if (state.pointer.dragging) {
      const t = Math.round(performance.now() - state.pointer.t0);
      const last = state.pointer.points[state.pointer.points.length - 1];
      if (!last || Math.hypot(pos.x - last[0], pos.y - last[1]) >= 4) {
        state.pointer.points.push([pos.x, pos.y, t]);
        updateSwipeTrail(state.pointer.points);
      }
    }
  });

  function canControlScreen() {
    return state.streamPlaying && !state.locked && !document.hidden &&
      hasLiveVisualBackend() && elMap.screenImg.naturalWidth > 0 &&
      !elMap.screenImg.classList.contains("hidden");
  }

  elMap.phoneScreen.addEventListener("pointerdown", (ev) => {
    if (!canControlScreen() || ev.target.closest("button")) return;
    if (ev.button !== 0) return;
    if (ev.target.classList?.contains("overlay-box")) return; // handled by overlay box click
    elMap.phoneScreen.focus({ preventScroll: true });
    elMap.phoneScreen.setPointerCapture(ev.pointerId);
    const pos = clientToDevice(ev.clientX, ev.clientY);
    state.pointer = {
      id: ev.pointerId,
      t0: performance.now(),
      startX: pos.x,
      startY: pos.y,
      startPx: pos.px,
      startPy: pos.py,
      dragging: false,
      points: [[pos.x, pos.y, 0]],
    };
  });

  elMap.phoneScreen.addEventListener("pointerup", async (ev) => {
    const p = state.pointer;
    if (!canControlScreen() || !p || p.id !== ev.pointerId) return;
    state.pointer = null;
    updateSwipeTrail(null);

    const pos = clientToDevice(ev.clientX, ev.clientY);
    const elapsed = performance.now() - p.t0;

    if (p.dragging && p.points.length >= 2) {
      const last = p.points[p.points.length - 1];
      if (last[0] !== pos.x || last[1] !== pos.y) {
        p.points.push([pos.x, pos.y, Math.round(elapsed)]);
      }
      await apiAct("swipe", { points: p.points });
    } else if (elapsed >= LONG_PRESS_MS) {
      showRipple(p.startPx, p.startPy, true);
      await apiAct("tap", { x: p.startX, y: p.startY, hold_ms: Math.min(2000, Math.round(elapsed)) });
    } else {
      showRipple(p.startPx, p.startPy, false);
      await apiAct("tap", { x: p.startX, y: p.startY });
    }
    if (state.recording.active) refreshRecorderStatus();
  });

  elMap.phoneScreen.addEventListener("pointercancel", () => {
    state.pointer = null;
    updateSwipeTrail(null);
  });

  elMap.phoneScreen.addEventListener("wheel", async (ev) => {
    ev.preventDefault();
    if (!canControlScreen()) return;
    const now = performance.now();
    if (now - state.lastWheelTs < 180) return;
    state.lastWheelTs = now;
    const direction = ev.deltaY > 0 ? "down" : "up";
    const amount = Math.max(0.18, Math.min(0.75, Math.abs(ev.deltaY) / 360));
    await apiAct("scroll", { direction, amount: Number(amount.toFixed(2)), duration_ms: 260 });
  }, { passive: false });

  elMap.phoneScreen.addEventListener("keydown", async (ev) => {
    if (!canControlScreen() || ev.metaKey || ev.ctrlKey || ev.altKey) return;
    if (state.cmdkOpen) return;
    if (ev.key === "Enter") {
      ev.preventDefault();
      await apiAct("key", { button: "enter" });
    } else if (ev.key === "Backspace") {
      ev.preventDefault();
      await apiAct("key", { button: "backspace" });
    } else if (ev.key === "Escape") {
      ev.preventDefault();
      await apiAct("key", { button: "escape" });
    } else if (ev.key.length === 1) {
      ev.preventDefault();
      await apiAct("type", { text: ev.key });
    }
  });

  // Hardware Side Rail
  document.querySelector(".hw-rail").addEventListener("click", async (ev) => {
    const btn = ev.target.closest("[data-hw]");
    if (!btn) return;
    const act = btn.dataset.hw;
    if (act === "home") await apiAct("key", { button: "home" });
    else if (act === "back") {
      await apiAct("swipe", {
        x1: 8,
        y1: Math.round(state.screenH * 0.5),
        x2: Math.round(state.screenW * 0.72),
        y2: Math.round(state.screenH * 0.5),
        duration_ms: 240,
      });
    } else if (act === "switcher") {
      if (state.backend === "mirror" || state.activeBackend === "mirror") {
        await apiAct("key", { button: "switcher" });
      } else {
        await apiAct("swipe", {
          x1: Math.round(state.screenW * 0.5),
          y1: Math.round(state.screenH * 0.98),
          x2: Math.round(state.screenW * 0.5),
          y2: Math.round(state.screenH * 0.56),
          duration_ms: 360,
        });
      }
    } else if (act === "screenshot") downloadScreenshot();
    else if (act === "volumeUp") await apiAct("key", { button: "volumeUp" });
    else if (act === "volumeDown") await apiAct("key", { button: "volumeDown" });
    else if (act === "lock") await apiAct("lock", {});
    else if (act === "unlock") await apiAct("unlock", {});
    else if (act === "stream") toggleStream();
  });

  function toggleStream() {
    state.streamPlaying = !state.streamPlaying;
    if (state.streamPlaying) state.mjpegErrorCount = 0;
    syncStreamSource();
  }

  // ==================== Overlay & Live Inspector ====================
  async function capturePerception(mode) {
    const target = mode || state.inspectorMode;
    elMap.btnInspectorCapture.disabled = true;
    elMap.inspectorMeta.textContent = "采集中…";
    try {
      if (target === "ocr") {
        const res = await apiAct("ocr", { fast: state.ocrFast });
        if (!res.ok) {
          elMap.inspectorMeta.textContent = "OCR 失败";
          toast(res.error || "OCR 失败", "err");
          return;
        }
        state.ocrItems = Array.isArray(res.items) ? res.items : [];
        state.ocrMs = Number(res.ms ?? 0);
        elMap.metricOcr.textContent = `${Math.round(state.ocrMs)}ms`;
        elMap.inspectorMeta.textContent = `${state.ocrItems.length} 项 · ${Math.round(state.ocrMs)}ms`;
        elMap.inspectorAppPill.classList.add("hidden");
      } else {
        const res = await apiAct("tree", { max_lines: 250, json: true });
        if (!res.ok) {
          elMap.inspectorMeta.textContent = "控件树失败";
          toast(res.error || "获取 UI 控件树失败", "err");
          return;
        }
        state.treeElements = Array.isArray(res.elements) ? res.elements : [];
        state.treeMs = Number(res.ms ?? 0);
        state.treeApp = res.app || null;
        elMap.inspectorMeta.textContent = `${state.treeElements.length} 节点 · ${Math.round(state.treeMs)}ms`;
        if (state.treeApp?.name || state.treeApp?.bundleId) {
          elMap.inspectorAppPill.textContent = state.treeApp.name || state.treeApp.bundleId;
          elMap.inspectorAppPill.classList.remove("hidden");
        } else {
          elMap.inspectorAppPill.classList.add("hidden");
        }
      }
      state.activeOverlayIdx = -1;
      renderOverlaySvg();
      renderInspectorList();
    } finally {
      elMap.btnInspectorCapture.disabled = false;
    }
  }

  function renderOverlaySvg() {
    // Keep any live swipe trail intact
    const swipeLine = elMap.overlaySvg.querySelector(".swipe-trail");
    const swipeDot = elMap.overlaySvg.querySelector(".swipe-dot");
    clearNode(elMap.overlaySvg);

    if (state.overlayMode === "ocr") {
      state.ocrItems.forEach((it, idx) => {
        const x = Number(it.x || 0);
        const y = Number(it.y || 0);
        const w = Math.max(4, Number(it.w || 0));
        const hVal = Math.max(4, Number(it.h || 0));
        const cx = Number(it.cx ?? x + w / 2);
        const cy = Number(it.cy ?? y + hVal / 2);
        const rect = svgEl("rect", {
          x, y, width: w, height: hVal, rx: 3,
          class: `overlay-box${state.activeOverlayIdx === idx ? " active" : ""}`,
          "data-idx": idx,
        });
        attachOverlayBoxEvents(rect, {
          idx,
          kind: "ocr",
          label: it.text || "",
          sub: `${it.conf ? `${Math.round(it.conf * 100)}% · ` : ""}(${Math.round(cx)}, ${Math.round(cy)})`,
          cx, cy,
        });
        elMap.overlaySvg.appendChild(rect);
      });
    } else if (state.overlayMode === "tree") {
      state.treeElements.forEach((it, idx) => {
        const w = Number(it.w || 0);
        const hVal = Number(it.h || 0);
        if (w <= 0 || hVal <= 0) return;
        // /fast/tree?json=1 returns CENTER coordinates (x, y)
        const cx = Number(it.x || 0);
        const cy = Number(it.y || 0);
        const x = cx - w / 2;
        const y = cy - hVal / 2;
        const label = it.l || it.v || it.t || "";
        const rect = svgEl("rect", {
          x, y, width: w, height: hVal, rx: 3,
          class: `overlay-box tree${state.activeOverlayIdx === idx ? " active" : ""}`,
          "data-idx": idx,
        });
        attachOverlayBoxEvents(rect, {
          idx,
          kind: "tree",
          label: label || "(element)",
          sub: `${it.t || "UI"} · (${Math.round(cx)}, ${Math.round(cy)})`,
          cx, cy,
        });
        elMap.overlaySvg.appendChild(rect);
      });
    }

    if (swipeLine) elMap.overlaySvg.appendChild(swipeLine);
    if (swipeDot) elMap.overlaySvg.appendChild(swipeDot);
  }

  function attachOverlayBoxEvents(rect, info) {
    rect.addEventListener("pointerenter", () => {
      elMap.overlayTooltip.classList.remove("hidden");
      clearNode(elMap.overlayTooltip);
      elMap.overlayTooltip.appendChild(h("div", { style: { fontWeight: "650" }, text: info.label }));
      elMap.overlayTooltip.appendChild(h("div", { style: { color: "#94a3b8", fontFamily: "var(--font-mono)", fontSize: "10px" }, text: info.sub }));
      const leftPct = Math.min(72, Math.max(2, (info.cx / state.screenW) * 100));
      const topPct = info.cy > state.screenH * 0.82 ? Math.max(4, (info.cy / state.screenH) * 100 - 11) : Math.min(88, (info.cy / state.screenH) * 100 + 3);
      elMap.overlayTooltip.style.left = `${leftPct}%`;
      elMap.overlayTooltip.style.top = `${topPct}%`;
    });

    rect.addEventListener("pointerleave", () => {
      elMap.overlayTooltip.classList.add("hidden");
    });

    rect.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      state.activeOverlayIdx = info.idx;
      renderOverlaySvg();
      if (ev.shiftKey) {
        const dslLine = info.label && info.label !== "(element)"
          ? `tap-text "${info.label.replace(/"/g, "")}"`
          : `tap ${Math.round(info.cx)} ${Math.round(info.cy)}`;
        appendDslLine(dslLine);
        navigator.clipboard?.writeText(`${Math.round(info.cx)}, ${Math.round(info.cy)}`).catch(() => {});
        toast(`已写入 DSL: ${dslLine}`, "ok");
        return;
      }
      const sr = elMap.phoneScreen.getBoundingClientRect();
      showRipple((info.cx / state.screenW) * sr.width, (info.cy / state.screenH) * sr.height);
      await apiAct("tap", { x: Math.round(info.cx), y: Math.round(info.cy) });
    });
  }

  function appendDslLine(line) {
    const cur = elMap.dslEditor.value.trim();
    elMap.dslEditor.value = cur ? `${cur}\n${line}` : line;
  }

  function renderInspectorList() {
    clearNode(elMap.inspectorList);
    const q = elMap.inspectorFilter.value.trim().toLowerCase();
    const isOcr = state.inspectorMode === "ocr";
    const src = isOcr ? state.ocrItems : state.treeElements;

    if (src.length === 0) {
      elMap.inspectorList.appendChild(h("div", { class: "empty-hint", text: "暂无采集数据，点击「刷新采集」" }));
      return;
    }

    let rendered = 0;
    src.forEach((it, idx) => {
      const label = isOcr ? (it.text || "") : (it.l || it.v || "");
      const type = isOcr ? (it.conf ? `${Math.round(it.conf * 100)}%` : "OCR") : (it.t || "Element");
      if (q && !label.toLowerCase().includes(q) && !type.toLowerCase().includes(q)) return;
      rendered++;

      const cx = isOcr ? Number(it.cx ?? Number(it.x || 0) + Number(it.w || 0) / 2) : Number(it.x || 0);
      const cy = isOcr ? Number(it.cy ?? Number(it.y || 0) + Number(it.h || 0) / 2) : Number(it.y || 0);

      const row = h("div", { class: `insp-row${state.activeOverlayIdx === idx ? " active" : ""}` }, [
        h("div", { class: "insp-top" }, [
          h("span", { class: "insp-text", text: label || "(无文字)", title: label }),
          h("span", { class: "insp-type", text: type }),
        ]),
        h("div", { class: "insp-bottom" }, [
          h("span", { class: "insp-coord tabular", text: `(${Math.round(cx)}, ${Math.round(cy)})` }),
          h("div", { class: "insp-actions" }, [
            btnMini("点击", async (e) => {
              e.stopPropagation();
              await apiAct("tap", { x: Math.round(cx), y: Math.round(cy) });
            }),
            label ? btnMini("按字点", async (e) => {
              e.stopPropagation();
              await apiAct(isOcr ? "ocr_tap" : "tap_text", { text: label });
            }) : null,
            btnMini("+DSL", (e) => {
              e.stopPropagation();
              const line = label ? `tap-text "${label.replace(/"/g, "")}"` : `tap ${Math.round(cx)} ${Math.round(cy)}`;
              appendDslLine(line);
              toast(`已加入 DSL: ${line}`, "ok");
            }),
          ]),
        ]),
      ]);

      row.addEventListener("click", () => {
        state.activeOverlayIdx = idx;
        if (state.overlayMode !== state.inspectorMode) {
          setOverlayMode(state.inspectorMode, false);
        } else {
          renderOverlaySvg();
        }
        renderInspectorList();
      });

      elMap.inspectorList.appendChild(row);
    });

    if (rendered === 0) {
      elMap.inspectorList.appendChild(h("div", { class: "empty-hint", text: "没有匹配过滤条件的元素" }));
    }
  }

  function btnMini(label, onClick) {
    const b = h("button", { type: "button", class: "mini-btn", text: label });
    b.addEventListener("click", onClick);
    return b;
  }

  function setOverlayMode(mode, shouldCapture = true) {
    state.overlayMode = mode;
    for (const btn of elMap.overlayModeSeg.querySelectorAll(".seg-btn")) {
      btn.classList.toggle("active", btn.dataset.overlay === mode);
    }
    elMap.btnOcrSpeed.classList.toggle("hidden", mode !== "ocr");
    if (mode === "none") {
      elMap.overlayTooltip.classList.add("hidden");
      renderOverlaySvg();
      return;
    }
    state.inspectorMode = mode;
    for (const btn of elMap.inspectorModeSeg.querySelectorAll(".seg-btn")) {
      btn.classList.toggle("active", btn.dataset.inspector === mode);
    }
    elMap.ocrFastToggleWrap.classList.toggle("hidden", mode !== "ocr");
    if (shouldCapture) {
      capturePerception(mode);
    } else {
      renderOverlaySvg();
      renderInspectorList();
    }
  }

  // ==================== Skills Studio & Recorder ====================
  async function loadSkills() {
    try {
      const res = await apiAct("skill_list", {}, { includeBackend: false, silent: true });
      if (!res.ok) return;
      state.skills = Array.isArray(res.skills) ? res.skills : [];
      renderSkills();
    } catch {
      // ignore
    }
  }

  function renderSkills(highlightName = null) {
    const q = elMap.skillSearch.value.trim().toLowerCase();
    clearNode(elMap.skillsList);
    const list = q
      ? state.skills.filter((s) => (s.name || "").toLowerCase().includes(q) || (s.description || "").toLowerCase().includes(q))
      : state.skills;

    if (list.length === 0) {
      elMap.skillsList.appendChild(h("div", { class: "empty-hint", text: "暂无匹配技能，可通过上方录制器编译生成" }));
      return;
    }

    for (const skill of list) {
      const card = h("div", {
        class: `skill-card${highlightName === skill.name ? " highlight" : ""}`,
        "data-skill": skill.name,
      });

      const paramsSpec = skill.params && typeof skill.params === "object" ? skill.params : {};
      const paramInputs = {};
      const paramsWrap = h("div", { class: "skill-params" });

      for (const [pname, pmeta] of Object.entries(paramsSpec)) {
        const meta = typeof pmeta === "object" && pmeta !== null ? pmeta : { required: Boolean(pmeta) };
        const input = h("input", {
          type: "text",
          class: "input input-sm",
          placeholder: meta.description || meta.default || pname,
          value: meta.default ?? "",
        });
        paramInputs[pname] = input;
        paramsWrap.appendChild(h("div", { class: "skill-param-row" }, [
          h("span", { class: "skill-param-name", title: meta.description || pname }, [
            pname,
            meta.required ? h("span", { class: "req-star", text: "*" }) : null,
          ]),
          input,
        ]));
      }

      const isConfirmingDel = state.deleteConfirmName === skill.name;
      const runBtn = h("button", { type: "button", class: "btn btn-primary btn-xs", text: "▶ 运行" });
      const delBtn = h("button", {
        type: "button",
        class: isConfirmingDel ? "btn btn-danger-soft btn-xs" : "btn btn-ghost btn-xs",
        text: isConfirmingDel ? "确认删除?" : "删除",
      });

      runBtn.addEventListener("click", async () => {
        const params = {};
        for (const [k, inp] of Object.entries(paramInputs)) {
          if (inp.value.trim() !== "") params[k] = inp.value.trim();
        }
        runBtn.disabled = true;
        runBtn.textContent = "运行中…";
        try {
          const res = await apiAct("skill_run", { name: skill.name, params });
          state.skillResults[skill.name] = res;
          toast(res.ok ? `技能 ${skill.name} 完成` : (res.error || "技能执行失败"), res.ok ? "ok" : "err");
          renderSkills(skill.name);
        } finally {
          runBtn.disabled = false;
          runBtn.textContent = "▶ 运行";
        }
      });

      delBtn.addEventListener("click", async () => {
        if (state.deleteConfirmName !== skill.name) {
          state.deleteConfirmName = skill.name;
          renderSkills();
          setTimeout(() => {
            if (state.deleteConfirmName === skill.name) {
              state.deleteConfirmName = null;
              renderSkills();
            }
          }, 3500);
          return;
        }
        state.deleteConfirmName = null;
        const res = await apiAct("skill_delete", { name: skill.name }, { includeBackend: false });
        if (res.ok) {
          toast(`已删除技能 ${skill.name}`, "ok");
          loadSkills();
        } else {
          toast(res.error || "删除失败", "err");
        }
      });

      card.appendChild(h("div", { class: "skill-head" }, [
        h("div", null, [
          h("div", { class: "skill-name", text: skill.name }),
          h("div", { class: "skill-desc", text: skill.description || "" }),
        ]),
        h("div", { class: "skill-badges" }, [
          h("span", { class: "count-badge tabular", text: `${skill.step_count ?? 0} 步` }),
        ]),
      ]));

      if (Object.keys(paramsSpec).length > 0) card.appendChild(paramsWrap);
      card.appendChild(h("div", { class: "skill-actions" }, [runBtn, delBtn]));

      const prevRes = state.skillResults[skill.name];
      if (prevRes) {
        const msg = prevRes.ok
          ? `✓ 完成 ${prevRes.completed_steps?.length ?? 0} 步 · ${Math.round(Number(prevRes.ms ?? prevRes.total_ms ?? 0))}ms`
          : `✕ 失败于第 ${(prevRes.failed_step_index ?? 0) + 1} 步: ${prevRes.error || "未知错误"}`;
        card.appendChild(h("div", { class: `skill-result ${prevRes.ok ? "ok" : "err"}`, text: msg }));
      }

      elMap.skillsList.appendChild(card);
    }
  }

  async function refreshRecorderStatus() {
    try {
      const res = await apiAct("record_status", {}, { includeBackend: false, silent: true });
      if (!res.ok) return;
      state.recording.active = Boolean(res.active ?? res.recording);
      state.recording.session = res.session ?? null;
      state.recording.count = Number(res.count ?? res.event_count ?? 0);
      if (Array.isArray(res.events)) state.recording.events = res.events;
      updateRecorderUI();
    } catch {
      // ignore
    }
  }

  function updateRecorderUI() {
    const rec = state.recording;
    elMap.recorderCard.classList.toggle("recording", rec.active);
    elMap.recTitle.textContent = rec.active ? "正在录制操作…" : "轨迹录制器";
    elMap.recCount.textContent = `${rec.count} 步`;
    elMap.btnRecToggle.textContent = rec.active ? "停止并编译" : "开始录制";
    elMap.btnRecToggle.classList.toggle("active", rec.active);
    elMap.btnRecCompileToggle.classList.toggle("hidden", rec.active || rec.count === 0);

    clearNode(elMap.recChips);
    if (rec.events.length > 0) {
      elMap.recChips.classList.remove("hidden");
      for (const ev of rec.events.slice(-16)) {
        const op = ev.op || ev.action || "step";
        const arg = ev.params?.text || ev.params?.app || ev.params?.target || ev.params?.button || (ev.params?.x !== undefined ? `${ev.params.x},${ev.params.y}` : "");
        elMap.recChips.appendChild(h("span", { class: "rec-chip", text: arg ? `${op}:${arg}` : op }));
      }
    } else {
      elMap.recChips.classList.add("hidden");
    }
  }

  function renderParamMaps() {
    clearNode(elMap.paramMapList);
    state.paramMaps.forEach((row, idx) => {
      const valInp = h("input", { type: "text", class: "input input-sm", placeholder: "原始值 (如 虹桥)", value: row.value });
      const keyInp = h("input", { type: "text", class: "input input-sm", placeholder: "参数名 (如 destination)", value: row.param });
      valInp.addEventListener("input", () => { state.paramMaps[idx].value = valInp.value; });
      keyInp.addEventListener("input", () => { state.paramMaps[idx].param = keyInp.value; });
      const rmBtn = h("button", { type: "button", class: "icon-btn icon-btn-xs", text: "×", title: "移除" });
      rmBtn.addEventListener("click", () => {
        state.paramMaps.splice(idx, 1);
        renderParamMaps();
      });
      elMap.paramMapList.appendChild(h("div", { class: "param-map-row" }, [
        valInp,
        h("span", { text: "→", style: { textAlign: "center" } }),
        keyInp,
        rmBtn,
      ]));
    });
  }

  // ==================== DSL Pipeline & Files ====================
  async function runDsl() {
    const dsl = elMap.dslEditor.value.trim();
    if (!dsl) {
      toast("请先输入 DSL 指令", "err");
      return;
    }
    elMap.btnRunDsl.disabled = true;
    try {
      const res = await apiAct("run_dsl", { dsl });
      const totalMs = Number(res.total_ms ?? res.ms ?? 0);
      elMap.dslTotalMs.textContent = `${Math.round(totalMs)}ms`;
      elMap.dslTotalMs.classList.remove("hidden");

      const results = Array.isArray(res.results) ? res.results : (Array.isArray(res.steps) ? res.steps : []);
      clearNode(elMap.dslWaterfall);
      if (results.length > 0) {
        const maxMs = Math.max(1, ...results.map((r) => Number(r.ms || 0)));
        elMap.dslWaterfall.classList.remove("hidden");
        results.forEach((r, idx) => {
          const ms = Number(r.ms || 0);
          const pct = Math.max(4, Math.min(100, (ms / maxMs) * 100));
          const label = r.op || r.step?.op || `step ${idx + 1}`;
          elMap.dslWaterfall.appendChild(h("div", { class: "wf-row" }, [
            h("span", { class: "wf-label", text: label }),
            h("div", { class: "wf-track" }, [
              h("div", { class: `wf-bar${r.ok === false ? " err" : ""}`, style: { width: `${pct}%` } }),
            ]),
            h("span", { class: "wf-ms tabular", text: `${Math.round(ms)}ms` }),
          ]));
        });
      } else {
        elMap.dslWaterfall.classList.add("hidden");
      }

      toast(res.ok ? `DSL 执行完成 (${Math.round(totalMs)}ms)` : (res.error || "DSL 执行失败"), res.ok ? "ok" : "err");
    } finally {
      elMap.btnRunDsl.disabled = false;
    }
  }

  async function loadFiles(path) {
    state.currentPath = path || "/DCIM";
    renderBreadcrumbs();
    clearNode(elMap.filesList);
    elMap.filesList.appendChild(h("div", { class: "empty-hint", text: "读取中…" }));
    try {
      const res = await apiAct("files", { path: state.currentPath }, { includeBackend: false, silent: true });
      clearNode(elMap.filesList);
      if (!res.ok) {
        elMap.filesList.appendChild(h("div", { class: "empty-hint", text: res.error || "无法读取设备文件" }));
        return;
      }
      state.files = Array.isArray(res.entries) ? res.entries : [];
      if (state.files.length === 0) {
        elMap.filesList.appendChild(h("div", { class: "empty-hint", text: "目录为空" }));
        return;
      }
      const isEntryDir = (e) => Boolean(e && (e.is_dir || e.type === "dir"));
      const sorted = [...state.files].sort((a, b) => Number(isEntryDir(b)) - Number(isEntryDir(a)) || String(a.name).localeCompare(String(b.name)));
      for (const entry of sorted) {
        const isDir = isEntryDir(entry);
        const isImg = !isDir && IMAGE_EXT_RE.test(entry.name || "");
        const row = h("button", { type: "button", class: "file-row" }, [
          h("span", { class: "file-icon", text: isDir ? "📁" : (isImg ? "🖼️" : "📄") }),
          h("span", { class: "file-name", text: entry.name || "" }),
          h("span", { class: "file-size tabular", text: isDir ? "" : formatBytes(entry.size) }),
        ]);
        row.addEventListener("click", () => {
          if (isDir) {
            loadFiles(entry.path);
          } else if (isImg) {
            openPreviewModal(entry);
          } else {
            const url = `/api/files/download?path=${encodeURIComponent(entry.path)}`;
            const a = document.createElement("a");
            a.href = url;
            a.download = entry.name || "file";
            document.body.appendChild(a);
            a.click();
            a.remove();
            toast(`正在下载 ${entry.name}`, "ok");
          }
        });
        elMap.filesList.appendChild(row);
      }
    } catch {
      clearNode(elMap.filesList);
      elMap.filesList.appendChild(h("div", { class: "empty-hint", text: "读取失败" }));
    }
  }

  function renderBreadcrumbs() {
    clearNode(elMap.fileBreadcrumbs);
    const parts = state.currentPath.split("/").filter(Boolean);
    const rootBtn = h("button", { type: "button", class: "crumb-btn", text: "/" });
    rootBtn.addEventListener("click", () => loadFiles("/"));
    elMap.fileBreadcrumbs.appendChild(rootBtn);

    let acc = "";
    for (const part of parts) {
      acc += `/${part}`;
      const target = acc;
      elMap.fileBreadcrumbs.appendChild(h("span", { text: "›" }));
      const btn = h("button", { type: "button", class: "crumb-btn", text: part });
      btn.addEventListener("click", () => loadFiles(target));
      elMap.fileBreadcrumbs.appendChild(btn);
    }
  }

  function openPreviewModal(entry) {
    const dlUrl = `/api/files/download?path=${encodeURIComponent(entry.path)}`;
    elMap.previewTitle.textContent = entry.name || "预览";
    elMap.previewMeta.textContent = `${entry.path} · ${formatBytes(entry.size)}`;
    elMap.previewDownload.href = dlUrl;
    elMap.previewDownload.download = entry.name || "photo";
    elMap.previewImg.src = dlUrl;
    elMap.previewModal.classList.remove("hidden");
  }

  // ==================== Tab Switching ====================
  function switchTab(name) {
    for (const btn of document.querySelectorAll(".tab-btn")) {
      const active = btn.dataset.tab === name;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", String(active));
    }
    for (const panel of document.querySelectorAll(".tab-panel")) {
      panel.classList.toggle("active", panel.id === `tab-${name}`);
    }
    if (name === "pipeline" && state.files.length === 0) {
      loadFiles(state.currentPath);
    }
    if (name === "agent") {
      refreshAgentStatus();
      loadAgentSessions();
    }
  }

  // ==================== Local Autonomous Agent (RTX 5090 SGLang) ====================
  function setAgentVision(vision) {
    state.agent.vision = ["auto", "on", "off"].includes(vision) ? vision : "auto";
    for (const btn of elMap.agentVisionSeg.querySelectorAll(".seg-btn")) {
      btn.classList.toggle("active", btn.dataset.vision === state.agent.vision);
    }
  }

  function setAgentMode(mode) {
    state.agent.mode = mode === "jcc" || mode === "game" ? "jcc" : "general";
    for (const btn of elMap.agentModeSeg.querySelectorAll(".seg-btn")) {
      btn.classList.toggle("active", btn.dataset.mode === state.agent.mode);
    }
  }

  function formatAgentActionChip(act) {
    if (!act || typeof act !== "object") return String(act ?? "");
    const op = act.op || act.action || "act";
    if (op === "tap") {
      const x = act.lx ?? act.x ?? "";
      const y = act.ly ?? act.y ?? "";
      return `tap ${x},${y}`;
    }
    if (op === "drag" || op === "swipe") {
      const x1 = act.lx1 ?? act.x1 ?? "";
      const y1 = act.ly1 ?? act.y1 ?? "";
      const x2 = act.lx2 ?? act.x2 ?? "";
      const y2 = act.ly2 ?? act.y2 ?? "";
      return `${op} ${x1},${y1}→${x2},${y2}`;
    }
    if (op === "type") return `type "${act.text || ""}"`;
    if (op === "open") return `open ${act.app || ""}`;
    if (op === "go") return `go ${act.spec || act.target || ""}`;
    if (op === "key") return `key ${act.button || act.key || ""}`;
    if (op === "sleep") return `sleep ${act.ms ?? 0}ms`;
    if (op === "wait") return `wait ${act.text || act.ms || ""}`;
    if (op === "done") return act.summary ? `done: ${act.summary}` : "done";
    return op;
  }

  function scheduleAgentPoll(intervalMs) {
    if (state.agent.pollTimer && state.agent.pollIntervalMs === intervalMs) return;
    if (state.agent.pollTimer) {
      clearInterval(state.agent.pollTimer);
      state.agent.pollTimer = null;
    }
    state.agent.pollIntervalMs = intervalMs;
    state.agent.pollTimer = setInterval(() => {
      if (!document.hidden) refreshAgentStatus();
    }, intervalMs);
  }

  function renderAgentStatus(data) {
    const running = Boolean(data.running);
    const st = String(data.state || (running ? "running" : "idle"));
    state.agent.running = running;
    state.agent.state = st;

    const cfg = data.config && typeof data.config === "object" ? data.config : {};
    if (!state.agent.configHydrated) {
      if (cfg.base_url) elMap.agentBaseUrl.value = cfg.base_url;
      if (cfg.model) elMap.agentModel.value = cfg.model;
      if (typeof cfg.thinking === "boolean") elMap.agentThinking.checked = cfg.thinking;
      if (cfg.vision) setAgentVision(cfg.vision);
      if (cfg.max_steps) elMap.agentMaxSteps.value = String(cfg.max_steps);
      state.agent.configHydrated = true;
    }
    elMap.agentApiKeyLabel.textContent = cfg.has_api_key ? "API Key (已保存)" : "API Key (可选)";
    elMap.agentApiKey.placeholder = cfg.has_api_key ? "保存在本地配置文件，仅同一地址复用" : "留空则无鉴权";

    // Connection pill
    if (running || st === "stopping") {
      elMap.agentConnPill.setAttribute("data-state", "running");
      elMap.agentConnText.textContent = st === "stopping" ? "急停中…" : `运行中 · ${cfg.model || "模型"}`;
    } else if (st === "error") {
      elMap.agentConnPill.setAttribute("data-state", "err");
      elMap.agentConnText.textContent = "运行异常";
    } else if (state.agent.lastTestOk === true) {
      elMap.agentConnPill.setAttribute("data-state", "ok");
      const rtt = state.agent.lastTestRttMs !== null ? ` · ${Math.round(state.agent.lastTestRttMs)}ms` : "";
      elMap.agentConnText.textContent = `已连接 · ${cfg.model || elMap.agentModel.value || "SGLang"}${rtt}`;
    } else if (cfg.base_url) {
      elMap.agentConnPill.setAttribute("data-state", "ok");
      elMap.agentConnText.textContent = cfg.model || "已配置";
    } else {
      elMap.agentConnPill.setAttribute("data-state", "idle");
      elMap.agentConnText.textContent = "未配置";
    }

    elMap.agentStateBadge.textContent = `${st}${running ? " · live" : ""}`;
    elMap.btnAgentStart.disabled = running;
    elMap.btnAgentStop.disabled = !running;
    elMap.agentSessionSelect.disabled = running;
    elMap.btnAgentNewSession.disabled = running;
    elMap.btnAgentCompact.disabled = running || Number(data.turns || 0) <= 4;
    elMap.btnAgentDeleteSession.disabled = running || !data.session_id;

    // Session & context metadata
    const prevSid = state.agent.sessionId;
    if (typeof data.session_id === "string") {
      state.agent.sessionId = data.session_id;
    }
    if (typeof data.mode === "string" && data.mode) {
      state.agent.sessionMode = data.mode;
    }
    const pTok = Number(data.prompt_tokens || 0);
    const compactions = Number(data.compactions || 0);
    const turns = Number(data.turns || 0);
    const tokLabel = pTok >= 1000 ? `${(pTok / 1000).toFixed(1)}k` : String(pTok);
    elMap.agentCtxBadge.textContent = `ctx: ${tokLabel}${turns > 0 ? ` · ${turns}轮` : ""}${compactions > 0 ? ` · 压${compactions}` : ""}`;
    if (state.agent.sessionId !== prevSid) {
      loadAgentSessions();
    }

    // KPIs
    const stats = data.stats && typeof data.stats === "object" ? data.stats : {};
    elMap.agentKpiPerceive.textContent = Number(stats.avg_perceive_ms) > 0 ? `${Math.round(stats.avg_perceive_ms)}ms` : "--";
    elMap.agentKpiLlm.textContent = Number(stats.avg_llm_ms) > 0 ? `${Math.round(stats.avg_llm_ms)}ms` : "--";
    elMap.agentKpiAct.textContent = Number(stats.avg_act_ms) > 0 ? `${Math.round(stats.avg_act_ms)}ms` : "--";
    elMap.agentKpiTps.textContent = Number(stats.last_tps) > 0 ? `${Number(stats.last_tps).toFixed(0)}` : "--";
    elMap.agentKpiStep.textContent = `${Number(data.step || 0)}/${Number(data.max_steps || cfg.max_steps || 120)}`;

    // Error banner
    if (data.last_error) {
      elMap.agentErrorBanner.textContent = String(data.last_error);
      elMap.agentErrorBanner.classList.remove("hidden");
    } else {
      elMap.agentErrorBanner.classList.add("hidden");
    }

    // Timeline waterfall (newest first)
    const events = Array.isArray(data.events) ? [...data.events].reverse() : [];
    clearNode(elMap.agentTimeline);
    if (events.length === 0) {
      elMap.agentTimeline.appendChild(h("div", {
        class: "empty-hint",
        text: "配置 SGLang 地址并启动任务后，每步思考、批量动作与耗时将实时显示在这里",
      }));
    } else {
      const frag = document.createDocumentFragment();
      for (const ev of events) {
        const ok = ev.ok !== false;
        const pMs = Math.round(Number(ev.perceive_ms || 0));
        const lMs = Math.round(Number(ev.llm_ms || 0));
        const aMs = Math.round(Number(ev.act_ms || 0));
        const tps = Number(ev.tps || 0);
        const latText = `${pMs}/${lMs}/${aMs}ms${tps > 0 ? ` · ${tps.toFixed(0)}t/s` : ""}`;
        const actions = Array.isArray(ev.actions) ? ev.actions : [];

        const card = h("div", { class: `agent-step-card${ok ? "" : " err"}` }, [
          h("div", { class: "agent-step-head" }, [
            h("div", { class: "agent-step-left" }, [
              h("span", { class: "agent-step-num tabular", text: `#${ev.step ?? 0}` }),
              h("span", { class: "agent-step-ts tabular", text: ev.ts || "" }),
            ]),
            h("span", { class: "agent-step-lat tabular", text: latText, title: "感知 / 5090推理 / 执行" }),
          ]),
          ev.reasoning ? h("details", { class: "agent-reasoning" }, [
            h("summary", { text: "💭 思维链" }),
            h("div", { class: "agent-reasoning-body", text: String(ev.reasoning) }),
          ]) : null,
          ev.thought ? h("div", { class: "agent-step-thought", text: String(ev.thought) }) : null,
          ev.error ? h("div", { class: "agent-step-thought", style: { color: "var(--rose)" }, text: String(ev.error) }) : null,
          actions.length > 0
            ? h("div", { class: "agent-step-actions" }, actions.map((a) => h("span", {
                class: `agent-action-chip${a && a.op === "done" ? " done" : ""}`,
                text: formatAgentActionChip(a),
              })))
            : null,
        ]);
        frag.appendChild(card);
      }
      elMap.agentTimeline.appendChild(frag);
    }

    scheduleAgentPoll(running || st === "stopping" ? 1000 : 5000);
  }

  async function refreshAgentStatus() {
    try {
      const res = await fetch("/api/agent/status", { cache: "no-store" });
      if (res.status === 404) {
        elMap.agentConnPill.setAttribute("data-state", "idle");
        elMap.agentConnText.textContent = "待重启加载后端";
        scheduleAgentPoll(5000);
        return;
      }
      if (!res.ok) return;
      const data = await res.json();
      if (data && data.ok !== false) renderAgentStatus(data);
    } catch {
      // ignore transient network errors
    }
  }

  async function loadAgentSessions() {
    try {
      const res = await fetch("/api/agent/sessions", { cache: "no-store" });
      if (!res.ok) return;
      const data = await res.json();
      if (!data || data.ok === false) return;
      state.agent.sessions = Array.isArray(data.sessions) ? data.sessions : [];
      const activeId = data.active_session_id || state.agent.sessionId || "";
      clearNode(elMap.agentSessionSelect);
      if (state.agent.sessions.length === 0) {
        elMap.agentSessionSelect.appendChild(h("option", { value: "", text: "(新对话)" }));
        return;
      }
      if (!activeId) {
        elMap.agentSessionSelect.appendChild(h("option", { value: "", text: "(新对话)" }));
      }
      for (const s of state.agent.sessions) {
        const sid = s.session_id || "";
        const tok = Number(s.prompt_tokens || 0);
        const tokTxt = tok >= 1000 ? `${(tok / 1000).toFixed(1)}k` : String(tok);
        const title = (s.title || sid).slice(0, 22);
        const label = `${title} · ${s.turns ?? 0}轮 · ${tokTxt}`;
        const opt = h("option", { value: sid, text: label });
        if (sid === activeId) opt.selected = true;
        elMap.agentSessionSelect.appendChild(opt);
      }
    } catch {
      // ignore transient errors
    }
  }

  async function createNewAgentSession() {
    if (state.agent.running) return;
    elMap.btnAgentNewSession.disabled = true;
    try {
      const res = await fetch("/api/agent/sessions/new", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      const data = await res.json();
      if (data.ok) {
        state.agent.sessionId = "";
        state.agent.sessionMode = "";
        toast("已新建空白对话", "ok");
        await refreshAgentStatus();
        await loadAgentSessions();
      } else {
        toast(data.error || "新建会话失败", "err");
      }
    } catch (err) {
      toast(`新建会话失败: ${err}`, "err");
    } finally {
      elMap.btnAgentNewSession.disabled = false;
    }
  }

  async function selectAgentSession(sessionId) {
    if (!sessionId || state.agent.running) return;
    try {
      const res = await fetch("/api/agent/sessions/load", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sessionId }),
      });
      const data = await res.json();
      if (data.ok) {
        state.agent.sessionId = sessionId;
        toast("已加载历史会话", "ok");
        await refreshAgentStatus();
        await loadAgentSessions();
      } else {
        toast(data.error || "加载会话失败", "err");
      }
    } catch (err) {
      toast(`加载会话失败: ${err}`, "err");
    }
  }

  async function compactAgentSession() {
    if (state.agent.running) return;
    elMap.btnAgentCompact.disabled = true;
    try {
      const res = await fetch("/api/agent/compact", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      const data = await res.json();
      if (data.ok) {
        toast(`上下文已压缩: ${data.prompt_tokens ?? 0} tok · ${data.turns ?? 0} 轮`, "ok");
        await refreshAgentStatus();
        await loadAgentSessions();
      } else {
        toast(data.error || "压缩失败", "err");
      }
    } catch (err) {
      toast(`压缩失败: ${err}`, "err");
    } finally {
      elMap.btnAgentCompact.disabled = false;
    }
  }

  async function deleteCurrentAgentSession() {
    const sid = state.agent.sessionId;
    if (!sid || state.agent.running) return;
    if (state.agent.deleteConfirmId !== sid) {
      state.agent.deleteConfirmId = sid;
      toast("再次点击删除按钮确认删除此会话");
      setTimeout(() => {
        if (state.agent.deleteConfirmId === sid) state.agent.deleteConfirmId = null;
      }, 3000);
      return;
    }
    state.agent.deleteConfirmId = null;
    try {
      const res = await fetch("/api/agent/sessions/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sid }),
      });
      const data = await res.json();
      if (data.ok) {
        state.agent.sessionId = "";
        state.agent.sessionMode = "";
        toast("已删除会话", "ok");
        await refreshAgentStatus();
        await loadAgentSessions();
      } else {
        toast(data.error || "删除失败", "err");
      }
    } catch (err) {
      toast(`删除失败: ${err}`, "err");
    }
  }

  function gatherAgentConfigPayload(test = false) {
    const payload = {
      base_url: elMap.agentBaseUrl.value.trim(),
      model: elMap.agentModel.value.trim(),
      thinking: elMap.agentThinking.checked,
      vision: state.agent.vision,
      max_steps: Math.max(1, Math.min(500, Number(elMap.agentMaxSteps.value) || 120)),
      test,
    };
    const keyVal = elMap.agentApiKey.value;
    if (keyVal !== "") payload.api_key = keyVal;
    return payload;
  }

  async function saveAndTestAgentConfig() {
    elMap.btnAgentTest.disabled = true;
    elMap.agentConnMeta.classList.remove("hidden");
    elMap.agentConnMeta.textContent = "探测中…";
    try {
      const res = await fetch("/api/agent/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(gatherAgentConfigPayload(true)),
      });
      const data = await res.json();
      if (data.ok && data.config) {
        if (data.config.base_url) elMap.agentBaseUrl.value = data.config.base_url;
        if (data.config.model) elMap.agentModel.value = data.config.model;
        if (data.config.has_api_key) elMap.agentApiKey.value = "";
        state.agent.configHydrated = true;
      }
      const test = data.test || {};
      if (Array.isArray(test.models) && test.models.length > 0) {
        clearNode(elMap.agentModelList);
        for (const m of test.models) {
          elMap.agentModelList.appendChild(h("option", { value: m }));
        }
        if (test.selected_model) elMap.agentModel.value = test.selected_model;
      }
      if (test.ok) {
        state.agent.lastTestOk = true;
        state.agent.lastTestRttMs = Number(test.rtt_ms ?? 0);
        elMap.agentConnMeta.textContent = `RTT ${Math.round(state.agent.lastTestRttMs)}ms · ${(test.models || []).length} 模型`;
        toast(`已连接 SGLang: ${test.selected_model || elMap.agentModel.value}`, "ok");
      } else {
        state.agent.lastTestOk = false;
        state.agent.lastTestRttMs = null;
        elMap.agentConnMeta.textContent = test.error ? "连接失败" : "已保存";
        toast(test.error || data.error || "连接测试失败", "err");
      }
      addLog("agent_config", test.ok ? `${test.selected_model || ""} ${Math.round(test.rtt_ms || 0)}ms` : (test.error || data.error || ""), Boolean(test.ok), test.rtt_ms ?? null, test.rtt_ms ?? null);
      await refreshAgentStatus();
    } catch (err) {
      state.agent.lastTestOk = false;
      elMap.agentConnMeta.textContent = "请求失败";
      toast(`配置失败: ${err}`, "err");
    } finally {
      elMap.btnAgentTest.disabled = false;
    }
  }

  async function startLocalAgent() {
    const goal = elMap.agentGoal.value.trim();
    if (!goal) {
      toast("请先输入任务目标", "err");
      elMap.agentGoal.focus();
      return;
    }
    elMap.btnAgentStart.disabled = true;
    try {
      const payload = {
        goal,
        mode: state.agent.mode,
        backend: state.backend,
        max_steps: Math.max(1, Math.min(500, Number(elMap.agentMaxSteps.value) || 120)),
        thinking: elMap.agentThinking.checked,
        vision: state.agent.vision,
      };
      const urlVal = elMap.agentBaseUrl.value.trim();
      const modelVal = elMap.agentModel.value.trim();
      if (elMap.agentApiKey.value) payload.api_key = elMap.agentApiKey.value;
      if (urlVal) payload.base_url = urlVal;
      if (modelVal) payload.model = modelVal;
      const sameMode = !state.agent.sessionMode || state.agent.sessionMode === state.agent.mode || (state.agent.sessionMode === "game" && state.agent.mode === "jcc");
      if (state.agent.sessionId && sameMode) {
        payload.session_id = state.agent.sessionId;
        payload.continue_session = true;
      } else {
        payload.new_session = true;
      }

      const res = await fetch("/api/agent/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (data.ok) {
        toast(`本地 Agent 已启动 (${state.agent.mode})`, "ok");
        addLog("agent_start", `${state.agent.mode}: ${goal}`, true, null, null);
        scheduleAgentPoll(1000);
        await refreshAgentStatus();
      } else {
        elMap.btnAgentStart.disabled = false;
        toast(data.error || "启动本地 Agent 失败", "err");
        addLog("agent_start", data.error || "failed", false, null, null);
      }
    } catch (err) {
      elMap.btnAgentStart.disabled = false;
      toast(`启动失败: ${err}`, "err");
    }
  }

  async function stopLocalAgent() {
    elMap.btnAgentStop.disabled = true;
    try {
      const res = await fetch("/api/agent/stop", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      const data = await res.json();
      toast(data.ok ? `已急停 (第 ${data.stopped_at_step ?? 0} 步)` : (data.error || "停止失败"), data.ok ? "ok" : "err");
      addLog("agent_stop", `step=${data.stopped_at_step ?? 0}`, Boolean(data.ok), null, null);
      await refreshAgentStatus();
    } catch (err) {
      toast(`急停失败: ${err}`, "err");
    }
  }

  // ==================== Raycast Cmd+K Command Palette ====================
  function openCmdk() {
    state.cmdkOpen = true;
    elMap.cmdkModal.classList.remove("hidden");
    elMap.cmdkInput.value = "";
    state.cmdkIndex = 0;
    renderCmdk();
    requestAnimationFrame(() => elMap.cmdkInput.focus());
  }

  function closeCmdk() {
    state.cmdkOpen = false;
    elMap.cmdkModal.classList.add("hidden");
  }

  function buildCmdkItems(query) {
    const q = query.trim().toLowerCase();
    const groups = [];

    if (query.trim()) {
      groups.push({
        label: "智能执行 (自然语言 · 0-LLM)",
        items: [{
          icon: "✨",
          title: `执行指令: "${query.trim()}"`,
          sub: "通过 do 意图路由直接下发（如 导航去虹桥站 / 淘宝搜耳机 / 查看电量）",
          tag: "DO",
          run: async () => {
            const res = await apiAct("do", { text: query.trim() });
            toast(res.ok ? `已执行: ${query.trim()}` : (res.error || "执行失败"), res.ok ? "ok" : "err");
          },
        }],
      });
    }

    const sysActions = [
      { icon: "▶", title: "启动 Fast WDA", sub: "建立超低延迟直连与实时流", tag: "SYS", run: startWda },
      { icon: "■", title: "释放手机 (清除遮罩)", sub: "停止 WDA 并移除 Automation Running", tag: "SYS", run: stopWda },
      { icon: "⏱", title: "运行延迟测速 (Benchmark)", sub: "测量 ping / tap / screen / tree / OCR", tag: "SYS", run: runBenchmark },
      { icon: "📸", title: "截取并下载屏幕", sub: "保存高质量 JPEG 到 Mac", tag: "SYS", run: downloadScreenshot },
      { icon: "🔋", title: "刷新设备电量与信息", sub: "零 WDA 读取设备状态", tag: "SYS", run: () => loadDeviceInfo(false) },
      { icon: "🏠", title: "回到桌面 (Home)", sub: "发送 Home 键", tag: "KEY", run: () => apiAct("key", { button: "home" }) },
      { icon: "🔒", title: "锁屏", sub: "锁定 iPhone", tag: "KEY", run: () => apiAct("lock", {}) },
      { icon: "🔓", title: "解锁", sub: "唤醒并解锁 iPhone", tag: "KEY", run: () => apiAct("unlock", {}) },
      { icon: "🌗", title: "切换深色 / 浅色主题", sub: `当前: ${state.theme}`, tag: "UI", run: () => applyTheme(state.theme === "dark" ? "light" : "dark") },
    ];
    const matchedSys = q ? sysActions.filter((i) => `${i.title} ${i.sub}`.toLowerCase().includes(q)) : sysActions.slice(0, 6);
    if (matchedSys.length) groups.push({ label: "系统控制", items: matchedSys });

    const matchedSkills = state.skills
      .filter((s) => !q || `${s.name} ${s.description || ""}`.toLowerCase().includes(q))
      .slice(0, 8)
      .map((s) => ({
        icon: "⚡",
        title: s.name,
        sub: s.description || `${s.step_count ?? 0} 步技能`,
        tag: "SKILL",
        run: async () => {
          const hasReq = Object.values(s.params || {}).some((p) => (typeof p === "object" ? p.required : Boolean(p)));
          if (hasReq) {
            switchTab("skills");
            renderSkills(s.name);
            toast(`请填写技能 ${s.name} 的参数后运行`);
          } else {
            const res = await apiAct("skill_run", { name: s.name, params: {} });
            toast(res.ok ? `技能 ${s.name} 完成` : (res.error || "执行失败"), res.ok ? "ok" : "err");
          }
        },
      }));
    if (matchedSkills.length) groups.push({ label: "已编译技能", items: matchedSkills });

    const matchedLinks = state.deeplinks
      .filter((d) => {
        if (!q) return true;
        const hay = `${d.key || ""} ${d.label || ""} ${d.category || ""} ${(d.aliases || []).join(" ")}`.toLowerCase();
        return hay.includes(q);
      })
      .slice(0, q ? 12 : 8)
      .map((d) => ({
        icon: "↗",
        title: d.label || d.key,
        sub: `${d.category || "deeplink"} · ${d.key}${d.requires_query ? " (需参数)" : ""}`,
        tag: "L0",
        run: async () => {
          if (d.requires_query) {
            elMap.cmdkInput.value = `${d.label || d.key} `;
            elMap.cmdkInput.focus();
            renderCmdk();
            return "keep";
          }
          const res = await apiAct("go", { spec: d.key });
          toast(res.ok ? `已直达 ${d.label || d.key}` : (res.error || "执行失败"), res.ok ? "ok" : "err");
        },
      }));
    if (matchedLinks.length) groups.push({ label: "L0 零点击深链", items: matchedLinks });

    const matchedApps = state.apps
      .filter((a) => !q || `${a.name || ""} ${a.bundleId || ""}`.toLowerCase().includes(q))
      .slice(0, q ? 12 : 8)
      .map((a) => ({
        icon: (a.name || "?").slice(0, 1).toUpperCase(),
        title: a.name || a.bundleId,
        sub: a.bundleId || "",
        tag: "APP",
        run: async () => {
          const res = await apiAct("open", { app: a.bundleId || a.name });
          toast(res.ok ? `已启动 ${a.name || a.bundleId}` : (res.error || "启动失败"), res.ok ? "ok" : "err");
        },
      }));
    if (matchedApps.length) groups.push({ label: "已安装应用", items: matchedApps });

    return groups;
  }

  function renderCmdk() {
    const groups = buildCmdkItems(elMap.cmdkInput.value);
    const flat = [];
    clearNode(elMap.cmdkList);

    if (groups.length === 0) {
      elMap.cmdkList.appendChild(h("div", { class: "empty-hint", text: "无匹配结果" }));
      state.cmdkItems = [];
      return;
    }

    for (const g of groups) {
      elMap.cmdkList.appendChild(h("div", { class: "cmdk-group-label", text: g.label }));
      for (const item of g.items) {
        const idx = flat.length;
        flat.push(item);
        const btn = h("button", {
          type: "button",
          class: `cmdk-item${idx === state.cmdkIndex ? " active" : ""}`,
          "data-idx": idx,
        }, [
          h("span", { class: "cmdk-item-icon", text: item.icon }),
          h("span", { class: "cmdk-item-body" }, [
            h("div", { class: "cmdk-item-title", text: item.title }),
            h("div", { class: "cmdk-item-sub", text: item.sub }),
          ]),
          h("span", { class: "cmdk-item-tag", text: item.tag }),
        ]);
        btn.addEventListener("pointerenter", () => {
          state.cmdkIndex = idx;
          highlightCmdk();
        });
        btn.addEventListener("click", () => executeCmdkItem(item));
        elMap.cmdkList.appendChild(btn);
      }
    }

    state.cmdkItems = flat;
    if (state.cmdkIndex >= flat.length) state.cmdkIndex = 0;
    highlightCmdk();
  }

  function highlightCmdk() {
    for (const node of elMap.cmdkList.querySelectorAll(".cmdk-item")) {
      const active = Number(node.dataset.idx) === state.cmdkIndex;
      node.classList.toggle("active", active);
      if (active) node.scrollIntoView({ block: "nearest" });
    }
  }

  async function executeCmdkItem(item) {
    if (!item) return;
    const out = await item.run();
    if (out !== "keep") closeCmdk();
  }

  // ==================== Event Bindings ====================
  function bindEvents() {
    elMap.btnTheme.addEventListener("click", () => applyTheme(state.theme === "dark" ? "light" : "dark"));
    elMap.btnStartWda.addEventListener("click", startWda);
    elMap.btnStopWda.addEventListener("click", stopWda);
    elMap.btnEmptyStart.addEventListener("click", startWda);
    elMap.btnEmptyMirror.addEventListener("click", async () => {
      const res = await apiAct("mirror", { subcmd: "status", subaction: "status" }, { includeBackend: false });
      toast(res.running ? "iPhone Mirroring 运行中" : (res.error || "未检测到 iPhone Mirroring 窗口"), res.running ? "ok" : "err");
      if (res.running) applyBackend("mirror");
    });

    elMap.backendSelector.addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-backend]");
      if (btn) applyBackend(btn.dataset.backend);
    });

    elMap.btnRefreshDevice.addEventListener("click", () => loadDeviceInfo(false));
    elMap.btnKeepAwake.addEventListener("click", toggleKeepAwake);
    elMap.btnBench.addEventListener("click", runBenchmark);
    elMap.btnRefreshApps.addEventListener("click", () => loadApps(true));
    elMap.appSearch.addEventListener("input", renderApps);

    elMap.overlayModeSeg.addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-overlay]");
      if (btn) setOverlayMode(btn.dataset.overlay, true);
    });
    elMap.btnOcrSpeed.addEventListener("click", () => {
      state.ocrFast = !state.ocrFast;
      elMap.chkOcrFast.checked = state.ocrFast;
      elMap.ocrSpeedLabel.textContent = state.ocrFast ? "极速 7ms" : "精准中文";
      if (state.overlayMode === "ocr") capturePerception("ocr");
    });
    elMap.btnRefreshOverlay.addEventListener("click", () => {
      capturePerception(state.overlayMode === "none" ? state.inspectorMode : state.overlayMode);
    });
    elMap.btnToggleStream.addEventListener("click", toggleStream);

    // Tabs
    for (const btn of document.querySelectorAll(".tab-btn")) {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    }

    // Recorder
    elMap.btnRecToggle.addEventListener("click", async () => {
      if (state.recording.active) {
        await apiAct("record_stop", {}, { includeBackend: false });
        await refreshRecorderStatus();
        elMap.compileForm.classList.remove("hidden");
        renderParamMaps();
        toast("录制已停止，可编译为 0-LLM 技能", "ok");
      } else {
        const res = await apiAct("record_start", {}, { includeBackend: false });
        if (res.ok) {
          state.recording.events = [];
          await refreshRecorderStatus();
          toast("开始录制操作轨迹", "ok");
        } else {
          toast(res.error || "启动录制失败", "err");
        }
      }
    });
    elMap.btnRecCompileToggle.addEventListener("click", () => {
      elMap.compileForm.classList.toggle("hidden");
      renderParamMaps();
    });
    elMap.btnCancelCompile.addEventListener("click", () => elMap.compileForm.classList.add("hidden"));
    elMap.btnAddParamMap.addEventListener("click", () => {
      state.paramMaps.push({ value: "", param: "" });
      renderParamMaps();
    });
    elMap.compileForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const name = elMap.compileName.value.trim();
      if (!name) return;
      const paramValues = {};
      for (const m of state.paramMaps) {
        if (m.value.trim() && m.param.trim()) paramValues[m.value.trim()] = m.param.trim();
      }
      const res = await apiAct("record_compile", {
        name,
        description: elMap.compileDesc.value.trim() || `Compiled skill ${name}`,
        param_values: paramValues,
        params: paramValues,
        end_expect: elMap.compileExpect.value.trim(),
      }, { includeBackend: false });
      if (res.ok) {
        toast(`技能 ${name} 编译保存成功`, "ok");
        elMap.compileForm.classList.add("hidden");
        elMap.compileName.value = "";
        elMap.compileDesc.value = "";
        elMap.compileExpect.value = "";
        await loadSkills();
      } else {
        toast(res.error || "编译失败", "err");
      }
    });

    // Skills
    elMap.skillSearch.addEventListener("input", () => renderSkills());
    elMap.btnRefreshSkills.addEventListener("click", loadSkills);

    // Inspector
    elMap.inspectorModeSeg.addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-inspector]");
      if (!btn) return;
      state.inspectorMode = btn.dataset.inspector;
      for (const b of elMap.inspectorModeSeg.querySelectorAll(".seg-btn")) {
        b.classList.toggle("active", b.dataset.inspector === state.inspectorMode);
      }
      elMap.ocrFastToggleWrap.classList.toggle("hidden", state.inspectorMode !== "ocr");
      renderInspectorList();
    });
    elMap.chkOcrFast.addEventListener("change", () => {
      state.ocrFast = elMap.chkOcrFast.checked;
      elMap.ocrSpeedLabel.textContent = state.ocrFast ? "极速 7ms" : "精准中文";
    });
    elMap.btnInspectorCapture.addEventListener("click", () => capturePerception(state.inspectorMode));
    elMap.inspectorFilter.addEventListener("input", renderInspectorList);

    // DSL & Files
    elMap.dslPresets.addEventListener("click", (ev) => {
      const chip = ev.target.closest("[data-preset]");
      if (chip && DSL_PRESETS[chip.dataset.preset]) {
        elMap.dslEditor.value = DSL_PRESETS[chip.dataset.preset];
      }
    });
    elMap.btnRunDsl.addEventListener("click", runDsl);
    elMap.btnClearDsl.addEventListener("click", () => {
      elMap.dslEditor.value = "";
      elMap.dslWaterfall.classList.add("hidden");
      elMap.dslTotalMs.classList.add("hidden");
    });
    elMap.btnRefreshFiles.addEventListener("click", () => loadFiles(state.currentPath));

    // Local Autonomous Agent
    elMap.agentVisionSeg.addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-vision]");
      if (btn) setAgentVision(btn.dataset.vision);
    });
    elMap.agentModeSeg.addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-mode]");
      if (btn) setAgentMode(btn.dataset.mode);
    });
    elMap.agentPresets.addEventListener("click", (ev) => {
      const chip = ev.target.closest("[data-goal]");
      if (!chip) return;
      elMap.agentGoal.value = chip.dataset.goal || "";
      if (chip.dataset.mode) setAgentMode(chip.dataset.mode);
    });
    elMap.btnAgentTest.addEventListener("click", saveAndTestAgentConfig);
    elMap.agentSessionSelect.addEventListener("change", () => selectAgentSession(elMap.agentSessionSelect.value));
    elMap.btnAgentNewSession.addEventListener("click", createNewAgentSession);
    elMap.btnAgentCompact.addEventListener("click", compactAgentSession);
    elMap.btnAgentDeleteSession.addEventListener("click", deleteCurrentAgentSession);
    elMap.btnAgentStart.addEventListener("click", startLocalAgent);
    elMap.btnAgentStop.addEventListener("click", stopLocalAgent);

    // Activity Drawer
    elMap.logDrawerToggle.addEventListener("click", (ev) => {
      if (ev.target.closest("#btnClearLog")) return;
      const open = elMap.logDrawer.getAttribute("data-open") === "true";
      elMap.logDrawer.setAttribute("data-open", String(!open));
    });
    elMap.btnClearLog.addEventListener("click", (ev) => {
      ev.stopPropagation();
      state.logs = [];
      elMap.logCount.textContent = "0";
      elMap.logLatest.textContent = "就绪";
      renderLogs();
    });

    // Modals & Cmd+K
    elMap.cmdkTrigger.addEventListener("click", openCmdk);
    elMap.cmdkModal.addEventListener("click", (ev) => {
      if (ev.target === elMap.cmdkModal) closeCmdk();
    });
    elMap.cmdkInput.addEventListener("input", () => {
      state.cmdkIndex = 0;
      renderCmdk();
    });
    elMap.cmdkInput.addEventListener("keydown", (ev) => {
      if (ev.key === "ArrowDown") {
        ev.preventDefault();
        state.cmdkIndex = (state.cmdkIndex + 1) % Math.max(1, state.cmdkItems.length);
        highlightCmdk();
      } else if (ev.key === "ArrowUp") {
        ev.preventDefault();
        state.cmdkIndex = (state.cmdkIndex - 1 + Math.max(1, state.cmdkItems.length)) % Math.max(1, state.cmdkItems.length);
        highlightCmdk();
      } else if (ev.key === "Enter") {
        ev.preventDefault();
        executeCmdkItem(state.cmdkItems[state.cmdkIndex]);
      } else if (ev.key === "Escape") {
        ev.preventDefault();
        closeCmdk();
      }
    });

    elMap.btnClosePreview.addEventListener("click", () => elMap.previewModal.classList.add("hidden"));
    elMap.previewModal.addEventListener("click", (ev) => {
      if (ev.target === elMap.previewModal) elMap.previewModal.classList.add("hidden");
    });

    document.addEventListener("keydown", (ev) => {
      if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "k") {
        ev.preventDefault();
        if (state.cmdkOpen) closeCmdk();
        else openCmdk();
      } else if (ev.key === "Escape") {
        if (state.cmdkOpen) closeCmdk();
        if (!elMap.previewModal.classList.contains("hidden")) elMap.previewModal.classList.add("hidden");
      }
    });
  }

  // ==================== Boot ====================
  async function init() {
    applyTheme(state.theme);
    applyBackend(state.backend);
    renderQuickGrid();
    renderLogs();
    renderParamMaps();
    bindEvents();
    document.addEventListener("visibilitychange", syncStreamSource);
    $("haltTask").addEventListener("click", async () => {
      const res = await apiAct("halt", {});
      toast(res.ok ? "已要求停止后续动作" : (res.error || "停止失败"), res.ok ? "ok" : "err");
      await refreshHealth();
    });

    await refreshHealth();
    loadDeviceInfo(true);
    loadApps(false);
    loadDeeplinks();
    loadSkills();
    refreshRecorderStatus();
    refreshAgentStatus();
    loadAgentSessions();

    healthTimer = setInterval(refreshHealth, 3500);
    orientTimer = setInterval(() => {
      if (!document.hidden && state.streamPlaying) syncStreamOrientation();
    }, 1000);
    window.addEventListener("beforeunload", () => {
      stopSnapshotPoll();
      if (healthTimer) clearInterval(healthTimer);
      if (orientTimer) clearInterval(orientTimer);
      if (state.agent.pollTimer) clearInterval(state.agent.pollTimer);
    });
  }

  init();
})();
