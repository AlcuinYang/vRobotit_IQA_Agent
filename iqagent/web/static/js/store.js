import { prepareReview, rerank } from "./review.js";
// Reactive Vue 3 Store for IQAgent Web App
import { reactive, computed } from "vue";
import {
  fetchInfo,
  fetchCapabilities,
  updateMount,
  uploadImageFile,
  deleteBackendSession,
  fetchRuns,
  fetchRunDetail,
  streamChat,
  openLocalFile,
} from "./api.js";

const guestId = document.documentElement.dataset.guest;
const STORAGE_SESSIONS = guestId ? "iqagent-guest-" + guestId : "iqagent-sessions";
const STORAGE_THEME = "iqagent-theme";
const STORAGE_SIDEBAR = "iqagent-sidebar";

function loadStoredSessions() {
  try {
    const list = JSON.parse(localStorage.getItem(STORAGE_SESSIONS) || "[]");
    for (const s of list) {
      s.items = (s.items || [])
        .filter((i) => i.role !== "thinking")
        .map((i) => {
          if (i.review?.kind === "screening") prepareReview(i.review);
          return { ...i, streaming: false };
        });
    }
    return list;
  } catch {
    return [];
  }
}

function saveStoredSessions(list) {
  try {
    localStorage.setItem(STORAGE_SESSIONS, JSON.stringify(list));
  } catch {}
}

function makeUuid() {
  if (typeof crypto !== "undefined" && crypto.randomUUID) return crypto.randomUUID();
  return "s-" + Date.now() + "-" + Math.random().toString(16).slice(2, 10);
}

export const state = reactive({
  guest: Boolean(guestId),
  theme: localStorage.getItem(STORAGE_THEME) || "light",
  sidebarCollapsed: localStorage.getItem(STORAGE_SIDEBAR) === "0" || window.innerWidth < 820,
  activeView: "chat", // "chat" | "caps" | "traces" | "settings"

  // Server info
  info: { mode: "connecting", model: null, workspace: "", capabilities: [] },

  // Featured models & routing
  capData: { cards: [], capabilities: [] },

  // F16 Runs history & drawer inspector
  runs: [],
  runsLoading: false,
  drawer: {
    open: false,
    loading: false,
    assessmentId: null,
    detail: null,
    error: null,
  },

  // Image Inspector Modal (Histogram + 100% Zoom + ROI Crop + Split Compare)
  inspector: {
    open: false,
    imagePath: null,
    secondImagePath: null,
    overlayImagePath: null,
    showOverlay: true,
    initialRegion: null,
    mode: "view", // "view" | "crop" | "split"
  },

  // Sessions & Chat
  sessions: loadStoredSessions(),
  currentSessionId: null,
  inputText: "",
  pendingFiles: [], // [{ name, path }]
  pendingRegion: null, // { imagePath, imageName, x, y, width, height }
  busy: false,

  // Toast
  toastMsg: "",
  toastVisible: false,
});

export const currentSession = computed(() => {
  return state.sessions.find((s) => s.id === state.currentSessionId) || state.sessions[0] || null;
});

export const currentScenario = computed(() =>
  state.info.scenarios?.find((s) => s.id === currentSession.value?.scenarioId)
);

export function saveSessions() {
  saveStoredSessions(state.sessions);
}

export function selectScenario(id) {
  const session = currentSession.value;
  if (!session) return;
  // A different preset starts a separate conversation. Cancellation stays in place.
  if (id && id !== session.scenarioId && session.items.length) {
    startConversation(id);
    return;
  }
  session.scenarioId = id;
  state.activeView = "chat";
  saveStoredSessions(state.sessions);
}

export const mountedModelCount = computed(() => {
  return (state.capData.cards || []).filter((c) => c.mounted).length;
});

let toastTimer = null;
export function showToast(msg, duration = 2300) {
  state.toastMsg = msg;
  state.toastVisible = true;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    state.toastVisible = false;
  }, duration);
}

export function applyTheme(theme) {
  state.theme = theme;
  document.documentElement.dataset.theme = theme;
  localStorage.setItem(STORAGE_THEME, theme);
}

export function toggleTheme() {
  applyTheme(state.theme === "dark" ? "light" : "dark");
}

export function setSidebarCollapsed(collapsed) {
  state.sidebarCollapsed = collapsed;
  localStorage.setItem(STORAGE_SIDEBAR, collapsed ? "0" : "1");
}

export function switchView(view) {
  state.activeView = view;
  if (view === "caps") {
    refreshCapabilities();
  } else if (view === "traces") {
    refreshRuns();
  }
}

export function initSessionIfNeeded() {
  if (!state.sessions.length) {
    const first = { id: makeUuid(), title: "新会话", items: [] };
    state.sessions.push(first);
    state.currentSessionId = first.id;
    saveStoredSessions(state.sessions);
  } else if (!state.currentSessionId) {
    state.currentSessionId = state.sessions[0].id;
  }
}

function startConversation(scenarioId) {
  const session = { id: makeUuid(), title: "新会话", items: [], scenarioId };
  state.sessions.unshift(session);
  state.currentSessionId = session.id;
  saveStoredSessions(state.sessions);
  state.activeView = "chat";
}

export function createNewSession() {
  const cur = currentSession.value;
  if (cur && !cur.items.length) {
    state.activeView = "chat";
    return;
  }
  startConversation(cur?.scenarioId ?? null);
  state.inputText = "";
  state.pendingFiles = [];
  state.pendingRegion = null;
}

export function selectSession(id) {
  state.currentSessionId = id;
  state.activeView = "chat";
}

export async function removeSession(id) {
  state.sessions = state.sessions.filter((s) => s.id !== id);
  deleteBackendSession(id);
  if (!state.sessions.length) {
    const fresh = { id: makeUuid(), title: "新会话", items: [] };
    state.sessions.push(fresh);
    state.currentSessionId = fresh.id;
  } else if (state.currentSessionId === id) {
    state.currentSessionId = state.sessions[0].id;
  }
  saveStoredSessions(state.sessions);
}

export async function bootstrapApp() {
  applyTheme(state.theme);
  initSessionIfNeeded();
  try {
    state.info = await fetchInfo();
  } catch {
    state.info = { mode: "disconnected", model: null, workspace: "", capabilities: [] };
  }
  refreshCapabilities();
  refreshRuns();
}

// 设置页保存后重新读取模式（离线 / 在线模型）和能力目录
export async function refreshInfo() {
  try {
    state.info = await fetchInfo();
  } catch {
    state.info = { mode: "disconnected", model: null, workspace: "", capabilities: [] };
  }
  refreshCapabilities();
}

// 桌面客户端里打开导出的报告：用系统默认程序（PDF 用预览、Word 用 Word）直接打开
export async function openReportFile(path) {
  try {
    await openLocalFile("report", path);
  } catch (err) {
    showToast(err.message || "打开报告失败");
  }
}

export async function refreshCapabilities() {
  try {
    state.capData = await fetchCapabilities();
  } catch {}
}

export async function toggleModelMount(id, mounted) {
  try {
    state.capData = await updateMount(id, mounted);
    showToast(mounted ? "已启用特色模型" : "已切换为基础实现");
  } catch {
    showToast("切换挂载状态失败");
  }
}

export async function refreshRuns() {
  state.runsLoading = true;
  try {
    const data = await fetchRuns(60);
    state.runs = data.runs || [];
  } catch {
    state.runs = [];
  } finally {
    state.runsLoading = false;
  }
}

export async function openTraceDrawer(assessmentId) {
  if (!assessmentId) return;
  state.drawer.open = true;
  state.drawer.loading = true;
  state.drawer.assessmentId = assessmentId;
  state.drawer.error = null;
  state.drawer.detail = null;
  try {
    state.drawer.detail = await fetchRunDetail(assessmentId);
  } catch (e) {
    state.drawer.error = String(e.message || e);
  } finally {
    state.drawer.loading = false;
  }
}

export function closeTraceDrawer() {
  state.drawer.open = false;
}

export function openImageInspector(imagePath, options = {}) {
  if (!imagePath) return;
  state.inspector.imagePath = imagePath;
  state.inspector.secondImagePath = options.secondImagePath || null;
  state.inspector.overlayImagePath = options.overlayImagePath || null;
  state.inspector.showOverlay = options.showOverlay !== undefined ? Boolean(options.showOverlay) : Boolean(options.overlayImagePath);
  state.inspector.initialRegion = options.region || null;
  state.inspector.mode = options.mode || (options.secondImagePath ? "split" : "view");
  state.inspector.open = true;
}

export function closeImageInspector() {
  state.inspector.open = false;
}

export function applyRegionForAssessment(imagePath, regionBox) {
  const imageName = String(imagePath).split("/").pop().replace(/^[0-9a-f]{8}-/, "");
  state.pendingRegion = {
    imagePath,
    imageName,
    ...regionBox,
  };
  if (!state.pendingFiles.some((f) => f.path === imagePath)) {
    state.pendingFiles = [{ name: imageName, path: imagePath }];
  }
  state.inspector.open = false;
  state.activeView = "chat";
  showToast(`已选定局部区域 (${regionBox.width}×${regionBox.height})，可直接发送评估`);
}

export async function handleFileUpload(fileList) {
  const files = [...(fileList || [])].filter((f) => f && f.type && f.type.startsWith("image/"));
  if (!files.length) return;
  state.activeView = "chat";
  let count = 0;
  for (const file of files) {
    try {
      const uploaded = await uploadImageFile(file);
      state.pendingFiles.push(uploaded);
      count++;
    } catch {
      showToast("图片上传失败");
    }
  }
  if (count > 0 && state.pendingRegion && !state.pendingFiles.some((f) => f.path === state.pendingRegion.imagePath)) {
    state.pendingRegion = null;
  }
}

export function removePendingFile(index) {
  const removed = state.pendingFiles[index];
  state.pendingFiles.splice(index, 1);
  if (removed && state.pendingRegion && state.pendingRegion.imagePath === removed.path) {
    state.pendingRegion = null;
  }
}

export async function sendMessage(overrideText = null, onScrollBottom = null, original = null) {
  if (state.busy) return;
  const session = currentSession.value;
  if (!session) return;

  const scenario = currentScenario.value;
  if (scenario?.unavailable) return showToast(scenario.unavailable);
  const rawInput = overrideText !== null ? String(overrideText).trim() : state.inputText.trim();


  const uploadedPaths = original ? (original.uploadedPaths || original.images || []) : state.pendingFiles.map((p) => p.path);
  const regionSpec = original ? original.region : state.pendingRegion;
  if (!rawInput && !uploadedPaths.length && !regionSpec) return;

  let defaultPrompt = "评估这张图的画质";
  if (scenario?.id === "screening" && !regionSpec) defaultPrompt = "逐张筛查技术质量缺陷";
  else if (scenario?.id === "competitive" && uploadedPaths.length > 2) defaultPrompt = "核对同场景样张，按机型或版本比较画质";
  else if (uploadedPaths.length === 2) defaultPrompt = "对比这两张图的画质表现";
  else if (regionSpec) defaultPrompt = "评估选中局部区域的画质";

  const displayText = rawInput || defaultPrompt;
  const inlineMatches = displayText.match(/[^\s'"，。、；：（）()]+\.(?:jpe?g|png|bmp|tiff?|webp)/gi) || [];
  const images = [...uploadedPaths, ...inlineMatches.filter((p) => !uploadedPaths.includes(p))];

  let wireMessage = displayText;
  if (uploadedPaths.length) {
    wireMessage += uploadedPaths.map((p) => `\n[已上传图片: ${p}]`).join("");
  }
  if (regionSpec) {
    wireMessage += `\n[局部区域: x=${regionSpec.x}, y=${regionSpec.y}, width=${regionSpec.width}, height=${regionSpec.height}]`;
  }

  session.items.push({
    role: "user",
    text: displayText,
    images,
    uploadedPaths: [...uploadedPaths],
    region: regionSpec ? { x: regionSpec.x, y: regionSpec.y, width: regionSpec.width, height: regionSpec.height } : null,
  });

  if (session.title === "新会话") {
    const fallbackName = state.pendingFiles[0]?.name || "图片评估";
    session.title = (rawInput || fallbackName).slice(0, 22);
  }

  const previousReview = scenario?.id === "competitive" && !images.length && !regionSpec &&
    session.items.slice().reverse().find(item => item.review?.kind === "competitive")?.review;
  // Reactive assistant message item updated live during SSE stream
  const assistantItem = reactive({
    role: "assistant",
    text: "",
    streaming: true,
    tools: [],
    assessment: null,
    assessmentId: null,
    suggestions: [],
  });
  session.items.push(assistantItem);

  if (!original) {
    if (overrideText === null) state.inputText = "";
    state.pendingFiles = [];
    state.pendingRegion = null;
  }
  state.busy = true;
  if (onScrollBottom) onScrollBottom();

  try {
    if (previousReview) {
      const answer = rerank(previousReview, displayText);
      if (answer) {
        assistantItem.text = answer;
        return;
      }
    }
    await streamChat(session.id, wireMessage, {
      onToolCall(ev) {
        assistantItem.tools.push({
          name: ev.name,
          status: "running",
          ok: true,
          detail: ev.arguments || {},
        });
        if (onScrollBottom) onScrollBottom();
      },
      onToolResult(ev) {
        const running = [...assistantItem.tools].reverse().find((t) => t.name === ev.name && t.status === "running");
        if (running) {
          running.status = ev.ok ? "done" : "error";
          running.ok = ev.ok;
          running.detail = ev.ok ? ev.output : ev.error;
        } else {
          assistantItem.tools.push({
            name: ev.name,
            status: ev.ok ? "done" : "error",
            ok: ev.ok,
            detail: ev.ok ? ev.output : ev.error,
          });
        }
        if (
          ev.ok &&
          (ev.name === "assess_image" || ev.name === "compare_images" || ev.name === "analyze_regions") &&
          ev.output &&
          ev.output.assessment_id &&
          (Array.isArray(ev.output.results) || Array.isArray(ev.output.regions))
        ) {
          assistantItem.assessment = ev.output;
          assistantItem.assessmentId = ev.output.assessment_id;
        } else if (ev.ok && ev.name === "get_assessment" && ev.output && ev.output.assessment_id) {
          assistantItem.assessmentId = assistantItem.assessmentId || ev.output.assessment_id;
        }
        if (onScrollBottom) onScrollBottom();
      },
      onDelta(chunk) {
        assistantItem.text += chunk;
        if (onScrollBottom) onScrollBottom();
      },
      onDone(payload) {
        if (payload.review) assistantItem.review = prepareReview(payload.review);
        if (payload.reply && !assistantItem.text) {
          assistantItem.text = payload.reply;
        }
        assistantItem.suggestions = Array.isArray(payload.suggestions) ? payload.suggestions : [];
      },
      onError(err) {
        assistantItem.text = assistantItem.text
          ? `${assistantItem.text}\n\n请求中断：${err.message}`
          : `请求出错：${err.message}`;
      },
    }, Boolean(original), scenario?.id);
  } catch (err) {
    assistantItem.text = `请求出错：${err.message || err}`;
  } finally {
    assistantItem.streaming = false;
    state.busy = false;
    saveStoredSessions(state.sessions);
    refreshRuns();
    if (onScrollBottom) onScrollBottom();
  }
}
